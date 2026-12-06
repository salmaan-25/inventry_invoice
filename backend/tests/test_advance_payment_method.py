"""
Tests for advance payment method synchronization across invoices, payments,
and other income.
"""

import datetime
from decimal import Decimal

import pytest
from rest_framework import status

from apps.common.constants import (
    ItemType,
    PaymentMethod,
    resolve_payment_method_from_terms,
)
from apps.company.models import CompanySettings
from apps.customers.models import Customer, CustomerCodeCounter
from apps.other_income.models import OtherIncome
from apps.payments.models import Payment
from apps.products.models import Product, ProductCodeCounter, Unit

INVOICES_URL = "/api/invoices/"
PAYMENTS_URL = "/api/payments/"
OTHER_INCOME_URL = "/api/other-income/"

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def base_setup(db):
    Unit.objects.get_or_create(name="pcs")
    ProductCodeCounter.objects.get_or_create(pk=1, defaults={"next_value": 1})
    CustomerCodeCounter.objects.get_or_create(pk=1, defaults={"next_value": 1})
    CompanySettings.objects.get_or_create(
        pk=1,
        defaults={
            "business_name": "Anifa Traders",
            "address": "Padappai",
            "phone": "6379565931",
            "state": "Tamil Nadu",
        },
    )


def make_customer() -> Customer:
    counter, _ = CustomerCodeCounter.objects.get_or_create(
        pk=1, defaults={"next_value": 1}
    )
    code = f"C{counter.next_value:04d}"
    counter.next_value += 1
    counter.save(update_fields=["next_value"])
    return Customer.objects.create(
        code=code,
        name="Mohamed",
        phone="9876543210",
        state="Tamil Nadu",
        billing_address="Pallavaram, Chennai",
        is_active=True,
    )


def make_product() -> Product:
    unit = Unit.objects.get(name="pcs")
    counter, _ = ProductCodeCounter.objects.get_or_create(
        pk=1, defaults={"next_value": 1}
    )
    code = f"P{counter.next_value:04d}"
    counter.next_value += 1
    counter.save(update_fields=["next_value"])
    return Product.objects.create(
        code=code,
        name="Teak Door",
        item_type=ItemType.GOODS,
        unit=unit,
        selling_price=Decimal("10000.00"),
        is_active=True,
    )


@pytest.mark.parametrize(
    "terms,expected",
    [
        ("UPI", PaymentMethod.UPI),
        ("upi", PaymentMethod.UPI),
        ("UPI (Baroda Bank)", PaymentMethod.UPI),
        ("GPay", PaymentMethod.UPI),
        ("PhonePe", PaymentMethod.UPI),
        ("Paytm", PaymentMethod.UPI),
        ("Bank Transfer", PaymentMethod.BANK_TRANSFER),
        ("BANK_TRANSFER", PaymentMethod.BANK_TRANSFER),
        ("NEFT / HDFC", PaymentMethod.BANK_TRANSFER),
        ("RTGS", PaymentMethod.BANK_TRANSFER),
        ("Cheque", PaymentMethod.CHEQUE),
        ("Check #1234", PaymentMethod.CHEQUE),
        ("Cash", PaymentMethod.CASH),
        ("30 Days", PaymentMethod.CASH),
        ("", PaymentMethod.CASH),
        (None, PaymentMethod.CASH),
    ],
)
def test_resolve_payment_method_from_terms(terms, expected):
    assert resolve_payment_method_from_terms(terms) == expected


@pytest.mark.parametrize(
    "payment_terms,expected_method",
    [
        ("UPI", PaymentMethod.UPI),
        ("UPI (Baroda Bank)", PaymentMethod.UPI),
        ("Bank Transfer", PaymentMethod.BANK_TRANSFER),
        ("Cheque", PaymentMethod.CHEQUE),
        ("Cash", PaymentMethod.CASH),
        ("", PaymentMethod.CASH),
    ],
)
def test_invoice_advance_syncs_method_to_payment_and_other_income(
    staff_client, payment_terms, expected_method
):
    customer = make_customer()
    product = make_product()
    today = datetime.date.today().isoformat()

    resp = staff_client.post(
        INVOICES_URL,
        {
            "customer": customer.id,
            "invoice_date": today,
            "invoice_type": "NON_GST",
            "payment_terms": payment_terms,
            "advance_amount": "2000.00",
            "lines": [
                {"product": product.id, "quantity": "1.000", "rate": "10000.00"}
            ],
        },
        format="json",
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.data
    invoice_id = resp.data["id"]

    ref = f"ADVANCE-INV-{invoice_id}"
    payment = Payment.objects.get(reference=ref)
    income = OtherIncome.objects.get(reference=ref)

    assert payment.method == expected_method
    assert income.payment_method == expected_method

    # Also verify API list endpoints return the same method
    pay_list = staff_client.get(PAYMENTS_URL).data
    pay_row = next(r for r in pay_list["results"] if r["id"] == payment.id)
    assert pay_row["method"] == expected_method

    inc_list = staff_client.get(OTHER_INCOME_URL).data
    inc_row = next(r for r in inc_list["results"] if r["id"] == income.id)
    assert inc_row["payment_method"] == expected_method


def test_editing_invoice_payment_terms_updates_existing_advance_method(
    staff_client,
):
    customer = make_customer()
    product = make_product()
    today = datetime.date.today().isoformat()

    created = staff_client.post(
        INVOICES_URL,
        {
            "customer": customer.id,
            "invoice_date": today,
            "invoice_type": "NON_GST",
            "payment_terms": "Cash",
            "advance_amount": "2000.00",
            "lines": [
                {"product": product.id, "quantity": "1.000", "rate": "10000.00"}
            ],
        },
        format="json",
    )
    assert created.status_code == status.HTTP_201_CREATED, created.data
    invoice_id = created.data["id"]
    ref = f"ADVANCE-INV-{invoice_id}"

    assert Payment.objects.get(reference=ref).method == PaymentMethod.CASH
    assert OtherIncome.objects.get(reference=ref).payment_method == PaymentMethod.CASH

    # Update payment_terms to UPI and issue the invoice
    patched = staff_client.patch(
        f"{INVOICES_URL}{invoice_id}/",
        {"payment_terms": "UPI"},
        format="json",
    )
    assert patched.status_code == status.HTTP_200_OK, patched.data

    assert Payment.objects.get(reference=ref).method == PaymentMethod.UPI
    assert OtherIncome.objects.get(reference=ref).payment_method == PaymentMethod.UPI

    issued = staff_client.post(f"{INVOICES_URL}{invoice_id}/issue/")
    assert issued.status_code == status.HTTP_200_OK, issued.data
    assert Payment.objects.get(reference=ref).method == PaymentMethod.UPI
    assert OtherIncome.objects.get(reference=ref).payment_method == PaymentMethod.UPI
