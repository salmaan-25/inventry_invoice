"""
Performance and cache-integrity tests.

These cover the guarantees from the Redis/DB performance plan:

1. The dashboard has a small, fixed query budget and a cache hit performs no
   business SQL.
2. Every financial/stock flow invalidates the versioned caches immediately, so
   no list or dashboard ever serves stale data.
3. Cached paginated responses keep exact next/previous links and filters.
4. Cached sessions are removed from the cache (not only the database) when a
   password changes.
5. A Redis outage is fail-open: requests still succeed from Postgres.
"""

import datetime
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.services import set_user_password
from apps.common.constants import (
    DeliveryStatus,
    ItemType,
    MovementType,
    PaymentStatus,
    Role,
)
from apps.company.models import CompanySettings
from apps.customers.models import Customer, CustomerCodeCounter
from apps.expenses.models import ExpenseCategory
from apps.inventory.models import StockMovement
from apps.invoices.models import Invoice
from apps.other_income.models import IncomeCategory
from apps.products.models import Product, ProductCodeCounter, Unit

DASHBOARD_URL = "/api/dashboard/"
INVOICES_URL = "/api/invoices/"
CUSTOMERS_URL = "/api/customers/"
PRODUCTS_URL = "/api/products/"
PAYMENTS_URL = "/api/payments/"
CHALLANS_URL = "/api/challans/"
EXPENSES_URL = "/api/expenses/"
OTHER_INCOME_URL = "/api/other-income/"
SETTINGS_URL = "/api/settings/company/"

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reference_data(db):
    """Ensure units, code counters and company settings exist."""
    Unit.objects.get_or_create(name="pcs")
    ProductCodeCounter.objects.get_or_create(pk=1, defaults={"next_value": 1})
    CustomerCodeCounter.objects.get_or_create(pk=1, defaults={"next_value": 1})
    CompanySettings.objects.update_or_create(
        pk=1,
        defaults={
            "business_name": "Cache Test Supplies",
            "address": "1 Test Street, Chennai",
            "phone": "9876543210",
            "email": "cache@example.com",
            "gstin": "33AAAAA0000A1Z5",
        },
    )


def make_customer(**kwargs) -> Customer:
    defaults = {
        "name": "Cache Customer",
        "phone": "9998887776",
        "gstin": "",
        "state": "Tamil Nadu",
        "billing_address": "456 Trade Road, Chennai",
        "is_active": True,
    }
    defaults.update(kwargs)
    if "code" not in defaults:
        counter, _ = CustomerCodeCounter.objects.get_or_create(
            pk=1, defaults={"next_value": 1}
        )
        defaults["code"] = f"C{counter.next_value:04d}"
        counter.next_value += 1
        counter.save(update_fields=["next_value"])
    return Customer.objects.create(**defaults)


def make_product(current_stock="1000.000", **kwargs) -> Product:
    unit = Unit.objects.get(name=kwargs.pop("unit_name", "pcs"))
    defaults = {
        "name": "Cache Widget",
        "item_type": ItemType.GOODS,
        "unit": unit,
        "selling_price": Decimal("100.00"),
        "gst_rate": Decimal("18.00"),
        "hsn_sac": "8471",
        "is_active": True,
    }
    defaults.update(kwargs)

    if "code" not in defaults:
        counter = ProductCodeCounter.objects.get(pk=1)
        defaults["code"] = f"P{counter.next_value:04d}"
        counter.next_value += 1
        counter.save(update_fields=["next_value"])

    initial_stock = Decimal(str(current_stock))
    defaults["current_stock"] = initial_stock
    product = Product.objects.create(**defaults)

    if initial_stock > 0:
        creator = get_user_model().objects.first()
        StockMovement.objects.create(
            product=product,
            movement_type=MovementType.OPENING,
            quantity_change=initial_stock,
            balance_after=initial_stock,
            reason="Initial stock",
            created_by=creator,
        )
    return product


def create_issued_invoice(
    client,
    customer,
    *,
    invoice_date=None,
    quantity="10.000",
    rate="100.00",
):
    """Create and issue a NON_GST invoice through the API."""
    invoice_date = invoice_date or datetime.date.today()
    product = make_product(current_stock="1000.000")
    response = client.post(
        INVOICES_URL,
        {
            "customer": customer.id,
            "invoice_date": invoice_date.isoformat(),
            "invoice_type": "NON_GST",
            "lines": [
                {
                    "product": product.id,
                    "quantity": str(quantity),
                    "rate": str(rate),
                }
            ],
        },
        format="json",
    )
    assert response.status_code == status.HTTP_201_CREATED, response.data
    invoice_id = response.data["id"]

    issued = client.post(f"{INVOICES_URL}{invoice_id}/issue/")
    assert issued.status_code == status.HTTP_200_OK, issued.data
    return Invoice.objects.get(pk=invoice_id)


def business_queries(captured_queries):
    """Queries excluding the unavoidable session/user lookup for auth."""
    return [
        query
        for query in captured_queries
        if "django_session" not in query["sql"]
        and '"accounts_user"' not in query["sql"]
    ]


# ---------------------------------------------------------------------------
# 1. Dashboard query budget and cache hit
# ---------------------------------------------------------------------------

def test_dashboard_query_budget_and_cache_hit(admin_client):
    with CaptureQueriesContext(connection) as miss:
        first = admin_client.get(DASHBOARD_URL)

    assert first.status_code == status.HTTP_200_OK
    assert len(business_queries(miss.captured_queries)) <= 7

    with CaptureQueriesContext(connection) as hit:
        second = admin_client.get(DASHBOARD_URL)

    assert second.status_code == status.HTTP_200_OK
    assert business_queries(hit.captured_queries) == []
    assert first.json() == second.json()


# ---------------------------------------------------------------------------
# 2. Zero-stale-data invalidation
# ---------------------------------------------------------------------------

def test_invoice_create_patch_and_issue_invalidate_list_and_dashboard(
    staff_client,
):
    today = datetime.date.today()

    # Warm both caches with the empty state.
    assert staff_client.get(INVOICES_URL).data["count"] == 0
    empty_dashboard = staff_client.get(DASHBOARD_URL).data
    assert empty_dashboard["month_sales"]["invoice_count"] == 0

    customer = make_customer()
    product = make_product(current_stock="1000.000")

    created = staff_client.post(
        INVOICES_URL,
        {
            "customer": customer.id,
            "invoice_date": today.isoformat(),
            "invoice_type": "NON_GST",
            "lines": [
                {
                    "product": product.id,
                    "quantity": "1.000",
                    "rate": "100.00",
                }
            ],
        },
        format="json",
    )
    assert created.status_code == status.HTTP_201_CREATED, created.data
    invoice_id = created.data["id"]

    listing = staff_client.get(INVOICES_URL).data
    assert listing["count"] == 1
    assert listing["results"][0]["grand_total"] == "100.00"

    # PATCH a draft line: the cached list must show the recalculated total.
    patched = staff_client.patch(
        f"{INVOICES_URL}{invoice_id}/",
        {
            "lines": [
                {
                    "product": product.id,
                    "quantity": "2.000",
                    "rate": "100.00",
                }
            ]
        },
        format="json",
    )
    assert patched.status_code == status.HTTP_200_OK, patched.data
    listing = staff_client.get(INVOICES_URL).data
    assert listing["results"][0]["grand_total"] == "200.00"

    issued = staff_client.post(f"{INVOICES_URL}{invoice_id}/issue/")
    assert issued.status_code == status.HTTP_200_OK, issued.data

    dashboard = staff_client.get(DASHBOARD_URL).data
    assert dashboard["month_sales"]["invoice_count"] == 1
    assert dashboard["today_sales"] == "200.00"
    assert any(
        row["id"] == invoice_id for row in dashboard["recent_invoices"]
    )


def test_payment_invalidates_invoice_dashboard_and_customer(staff_client):
    today = datetime.date.today()
    customer = make_customer()
    invoice = create_issued_invoice(staff_client, customer, invoice_date=today)

    # Warm all three caches.
    staff_client.get(INVOICES_URL)
    staff_client.get(DASHBOARD_URL)
    staff_client.get(CUSTOMERS_URL)

    paid = staff_client.post(
        PAYMENTS_URL,
        {
            "customer": customer.id,
            "payment_date": today.isoformat(),
            "amount": "300.00",
            "method": "UPI",
            "reference": "CACHE-TEST",
            "note": "",
            "allocations": [
                {"invoice": invoice.id, "amount": "300.00"},
            ],
        },
        format="json",
    )
    assert paid.status_code == status.HTTP_201_CREATED, paid.data

    detail = staff_client.get(f"{INVOICES_URL}{invoice.id}/").data
    assert detail["payment_status"] == PaymentStatus.PARTIALLY_PAID
    assert detail["balance_due"] == "700.00"

    dashboard = staff_client.get(DASHBOARD_URL).data
    assert dashboard["month_payments_received"] == "300.00"

    customers = staff_client.get(CUSTOMERS_URL).data
    row = next(c for c in customers["results"] if c["id"] == customer.id)
    assert row["outstanding_amount"] == "700.00"


def test_challan_invalidates_invoice_delivery_status(staff_client):
    customer = make_customer()
    invoice = create_issued_invoice(staff_client, customer)
    item = invoice.items.get()

    # Warm the cached invoice list.
    listing = staff_client.get(f"{INVOICES_URL}?status=ISSUED").data
    assert listing["results"][0]["delivery_status"] == DeliveryStatus.PENDING

    challan = staff_client.post(
        CHALLANS_URL,
        {
            "invoice": invoice.id,
            "delivery_date": datetime.date.today().isoformat(),
            "delivered_by": "Ravi",
            "received_by": "Site supervisor",
            "items": [
                {"invoice_item": item.id, "quantity": str(item.quantity)},
            ],
        },
        format="json",
    )
    assert challan.status_code == status.HTTP_201_CREATED, challan.data

    listing = staff_client.get(f"{INVOICES_URL}?status=ISSUED").data
    assert listing["results"][0]["delivery_status"] == DeliveryStatus.DELIVERED

    detail = staff_client.get(f"{INVOICES_URL}{invoice.id}/").data
    assert detail["delivery_status"] == DeliveryStatus.DELIVERED


def test_stock_changes_invalidate_product_list_and_dashboard(admin_client):
    product = make_product(
        current_stock="10.000",
        reorder_level=Decimal("20.000"),
    )

    # Warm the product list and dashboard.
    listing = admin_client.get(PRODUCTS_URL).data
    row = next(p for p in listing["results"] if p["id"] == product.id)
    assert row["current_stock"] == "10.000"
    dashboard = admin_client.get(DASHBOARD_URL).data
    assert any(
        p["id"] == product.id for p in dashboard["low_stock_products"]
    )

    stock_in = admin_client.post(
        f"{PRODUCTS_URL}{product.id}/stock-in/",
        {"quantity": "100.000", "reason": "Restock"},
        format="json",
    )
    assert stock_in.status_code == status.HTTP_200_OK, stock_in.data

    listing = admin_client.get(PRODUCTS_URL).data
    row = next(p for p in listing["results"] if p["id"] == product.id)
    assert row["current_stock"] == "110.000"

    dashboard = admin_client.get(DASHBOARD_URL).data
    assert not any(
        p["id"] == product.id for p in dashboard["low_stock_products"]
    )

    adjustment = admin_client.post(
        f"{PRODUCTS_URL}{product.id}/adjust/",
        {"quantity_change": "-100.000", "reason": "Damaged"},
        format="json",
    )
    assert adjustment.status_code == status.HTTP_200_OK, adjustment.data

    dashboard = admin_client.get(DASHBOARD_URL).data
    assert any(
        p["id"] == product.id for p in dashboard["low_stock_products"]
    )


def test_expense_and_income_changes_invalidate_dashboard_and_lists(
    admin_client,
):
    today = datetime.date.today()
    expense_category = ExpenseCategory.objects.create(name="Cache Rent")
    income_category = IncomeCategory.objects.create(name="Cache Scrap")

    # Warm the caches.
    admin_client.get(DASHBOARD_URL)
    admin_client.get(EXPENSES_URL)
    admin_client.get(OTHER_INCOME_URL)

    created = admin_client.post(
        EXPENSES_URL,
        {
            "date": today.isoformat(),
            "category": expense_category.id,
            "amount": "123.45",
            "payment_method": "CASH",
            "paid_to": "Landlord",
            "description": "Rent",
        },
        format="json",
    )
    assert created.status_code == status.HTTP_201_CREATED, created.data
    expense_id = created.data["id"]

    assert admin_client.get(DASHBOARD_URL).data["month_expenses"] == "123.45"
    assert admin_client.get(EXPENSES_URL).data["total_amount"] == "123.45"

    patched = admin_client.patch(
        f"{EXPENSES_URL}{expense_id}/",
        {"amount": "200.00"},
        format="json",
    )
    assert patched.status_code == status.HTTP_200_OK, patched.data
    assert admin_client.get(DASHBOARD_URL).data["month_expenses"] == "200.00"
    assert admin_client.get(EXPENSES_URL).data["total_amount"] == "200.00"

    income = admin_client.post(
        OTHER_INCOME_URL,
        {
            "date": today.isoformat(),
            "category": income_category.id,
            "amount": "50.00",
            "payment_method": "CASH",
            "received_from": "Scrap dealer",
            "description": "Scrap sale",
        },
        format="json",
    )
    assert income.status_code == status.HTTP_201_CREATED, income.data

    assert admin_client.get(DASHBOARD_URL).data["month_other_income"] == "50.00"
    assert admin_client.get(OTHER_INCOME_URL).data["total_amount"] == "50.00"


def test_company_settings_update_invalidates_cached_response(admin_client):
    first = admin_client.get(SETTINGS_URL)
    assert first.status_code == status.HTTP_200_OK
    assert first.data["business_name"] == "Cache Test Supplies"

    patched = admin_client.patch(
        SETTINGS_URL,
        {"business_name": "Cache Test Supplies Ltd"},
        format="json",
    )
    assert patched.status_code == status.HTTP_200_OK, patched.data

    refreshed = admin_client.get(SETTINGS_URL)
    assert refreshed.status_code == status.HTTP_200_OK
    assert refreshed.data["business_name"] == "Cache Test Supplies Ltd"


# ---------------------------------------------------------------------------
# 3. Pagination links and filters survive the cache
# ---------------------------------------------------------------------------

def test_paginated_cache_preserves_links_and_filters(admin_client):
    for index in range(25):
        make_customer(name=f"Page Customer {index:02d}")

    url = f"{CUSTOMERS_URL}?page_size=10&search=Page&is_active=true"
    first = admin_client.get(url)
    assert first.status_code == status.HTTP_200_OK
    assert first.data["count"] == 25
    assert len(first.data["results"]) == 10
    assert first.data["previous"] is None
    assert "page=2" in first.data["next"]
    assert "search=Page" in first.data["next"]

    # A second identical request is served from cache byte-for-byte.
    cached = admin_client.get(url)
    assert cached.json() == first.json()

    second_page = admin_client.get(
        f"{CUSTOMERS_URL}?page_size=10&page=2&search=Page&is_active=true"
    )
    assert second_page.status_code == status.HTTP_200_OK
    assert second_page.data["count"] == 25
    # DRF omits page=1 from the previous link (page 1 is the default), but the
    # filters and host must still be present.
    assert second_page.data["previous"] == (
        "http://testserver/api/customers/"
        "?is_active=true&page_size=10&search=Page"
    )
    assert "page=3" in second_page.data["next"]
    assert "search=Page" in second_page.data["next"]


# ---------------------------------------------------------------------------
# 4. cached_db session invalidation
# ---------------------------------------------------------------------------

def test_cached_db_session_is_removed_from_cache_on_password_change(settings):
    settings.SESSION_ENGINE = (
        "django.contrib.sessions.backends.cached_db"
    )

    user = get_user_model().objects.create_user(
        username="cache-session-user",
        password="OldPass123!",
        full_name="Cache Session",
        phone="9000000001",
        role=Role.STAFF,
    )

    client = APIClient()
    logged_in = client.post(
        "/api/auth/login/",
        {"username": "cache-session-user", "password": "OldPass123!"},
        format="json",
    )
    assert logged_in.status_code == status.HTTP_200_OK, logged_in.data

    from django.contrib.sessions.backends.cached_db import (
        SessionStore as CachedDbSessionStore,
    )

    session_key = client.cookies[settings.SESSION_COOKIE_NAME].value
    # Use the backend's own key property so the prefix always matches.
    cache_key = CachedDbSessionStore(session_key=session_key).cache_key
    assert cache.get(cache_key) is not None
    assert client.get("/api/auth/me/").status_code == status.HTTP_200_OK

    set_user_password(user, "NewPass123!")

    # The cached copy must be gone, not just the database row.
    assert cache.get(cache_key) is None
    assert client.get("/api/auth/me/").status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# 5. Redis fail-open
# ---------------------------------------------------------------------------

def test_cache_outage_is_fail_open(admin_client, monkeypatch):
    def fail(*args, **kwargs):
        raise ConnectionError("simulated Redis outage")

    # The version keys and the list/dashboard payloads all live in the cache.
    for method_name in ("get", "set", "add", "incr"):
        monkeypatch.setattr(cache, method_name, fail)

    invoices = admin_client.get(INVOICES_URL)
    assert invoices.status_code == status.HTTP_200_OK

    dashboard = admin_client.get(DASHBOARD_URL)
    assert dashboard.status_code == status.HTTP_200_OK

    created = admin_client.post(
        CUSTOMERS_URL,
        {
            "name": "Outage Customer",
            "phone": "9000000002",
            "state": "Tamil Nadu",
            "billing_address": "Outage Road",
        },
        format="json",
    )
    assert created.status_code == status.HTTP_201_CREATED, created.data
