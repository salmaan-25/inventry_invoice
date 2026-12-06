"""
Dashboard views — Phase 10.

Provides a single endpoint returning all dashboard figures:
  GET /api/dashboard/

The response is cached for five minutes per calendar day. Cache keys include
the dashboard namespace version, which every Invoice, Payment, Product,
Expense and OtherIncome mutation bumps automatically, so mutations are
reflected immediately.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import (
    Count,
    DecimalField,
    F,
    Q,
    Sum,
    Value as Value_expr,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.cache import cached_get
from apps.common.constants import InvoiceStatus
from apps.invoices.models import Invoice
from apps.invoices.serializers import _invoice_payment_status
from apps.payments.models import Payment
from apps.payments.selectors import annotate_invoice_paid
from apps.products.models import Product
from apps.expenses.models import Expense
from apps.other_income.models import OtherIncome


def _today_kolkata():
    """Return today's date in Asia/Kolkata timezone."""
    return timezone.localdate()


def _this_month_start_end(today: date | None = None):
    """Return (month_start, month_end) for the calendar month of ``today``."""
    today = today or _today_kolkata()
    month_start = today.replace(day=1)
    # last day of month
    if today.month == 12:
        month_end = today.replace(month=12, day=31)
    else:
        month_end = today.replace(month=today.month + 1, day=1) - timedelta(days=1)
    return month_start, month_end


# ---------------------------------------------------------------------------
# Dashboard API
# ---------------------------------------------------------------------------

class DashboardAPIView(APIView):
    """
    GET /api/dashboard/ — All dashboard values.

    Anonymous access is allowed (per Phase 10 spec: ``| Any |``).
    """

    CACHE_TTL = 300

    def get(self, request):
        today = _today_kolkata()
        response_data = cached_get(
            ["dashboard"],
            f"as_of:{today.isoformat()}",
            self.CACHE_TTL,
            lambda: self._build_dashboard(today),
        )
        return Response(response_data)

    def _build_dashboard(self, today: date) -> dict:
        month_start, month_end = _this_month_start_end(today)

        _money_zero = Value_expr(Decimal("0.00"), output_field=DecimalField())

        # ---- sales / outstanding ----
        # One conditional aggregate replaces three separate Invoice queries.
        invoice_totals = Invoice.objects.aggregate(
            today_sales=Coalesce(
                Sum(
                    "grand_total",
                    filter=Q(
                        status=InvoiceStatus.ISSUED,
                        invoice_date=today,
                    ),
                ),
                _money_zero,
                output_field=DecimalField(),
            ),
            month_sales_amount=Coalesce(
                Sum(
                    "grand_total",
                    filter=Q(
                        status=InvoiceStatus.ISSUED,
                        invoice_date__gte=month_start,
                        invoice_date__lte=month_end,
                    ),
                ),
                _money_zero,
                output_field=DecimalField(),
            ),
            month_sales_count=Count(
                "id",
                filter=Q(
                    status=InvoiceStatus.ISSUED,
                    invoice_date__gte=month_start,
                    invoice_date__lte=month_end,
                ),
            ),
            # Proxy: sum of grand_total for ISSUED invoices.
            # (Full payment-offset computation is deferred to a future phase.)
            outstanding_amount=Coalesce(
                Sum(
                    "grand_total",
                    filter=Q(status=InvoiceStatus.ISSUED),
                ),
                _money_zero,
                output_field=DecimalField(),
            ),
        )

        today_sales = invoice_totals["today_sales"]
        month_sales_amount = invoice_totals["month_sales_amount"]
        month_sales_count = invoice_totals["month_sales_count"]
        outstanding_amount = invoice_totals["outstanding_amount"]

        # ---- month_payments_received ----
        # sum of payments with payment_date in this month
        month_payments_received = (
            Payment.objects.filter(
                payment_date__gte=month_start, payment_date__lte=month_end,
            )
            .aggregate(total=Coalesce(Sum("amount"), _money_zero))
            ["total"]
        )

        # ---- stock ----
        # count of active Goods/Goods-Hardware products, and how many are low-stock
        stock_qs = Product.objects.filter(
            is_active=True,
            item_type__in=["GOODS", "GOODS_HARDWARE"],
        )
        tracked_product_count = stock_qs.count()

        # ---- open_challans_to_dispatch ----
        # Placeholder: delivery challan dispatch-status tracking not yet implemented in V1.
        open_challans_to_dispatch = 0

        # ---- month_expenses ----
        month_expenses = (
            Expense.objects.filter(
                date__gte=month_start, date__lte=month_end,
            )
            .aggregate(total=Coalesce(Sum("amount"), _money_zero))
            ["total"]
        )

        # ---- month_other_income ----
        month_other_income = (
            OtherIncome.objects.filter(
                date__gte=month_start, date__lte=month_end,
            )
            .aggregate(total=Coalesce(Sum("amount"), _money_zero))
            ["total"]
        )

        # ---- recent_invoices ----
        # last 5 issued invoices (by issued_at); paid_amount is annotated so
        # the serializer does not issue one aggregate query per row.
        recent_invoices = annotate_invoice_paid(
            Invoice.objects.filter(status=InvoiceStatus.ISSUED)
            .select_related("customer")
            .order_by("-issued_at")
        )[:5]

        recent_invoices_data = []
        for inv in recent_invoices:
            recent_invoices_data.append({
                "id": inv.id,
                "invoice_number": inv.invoice_number,
                "invoice_date": str(inv.invoice_date) if inv.invoice_date else None,
                "customer_name": inv.customer.name if inv.customer else "",
                "grand_total": str(inv.grand_total) if inv.grand_total else "0.00",
                "payment_status": _invoice_payment_status(inv),
            })

        # ---- low_stock_products ----
        low_stock_qs = stock_qs.filter(
            current_stock__lte=F("reorder_level"),
        ).select_related("unit")

        low_stock_products = []
        for p in low_stock_qs:
            low_stock_products.append({
                "id": p.id,
                "name": p.name,
                "current_stock": str(p.current_stock),
                "reorder_level": str(p.reorder_level) if p.reorder_level else "0.000",
                "unit": p.unit.name if p.unit else "",
            })
        # Sort by current_stock ascending (lowest stock first)
        low_stock_products.sort(key=lambda x: float(x["current_stock"]))
        # Derived from the already-fetched rows instead of a second COUNT(*).
        low_stock_count = len(low_stock_products)

        return {
            "as_of": today.isoformat(),
            "today_sales": str(today_sales),
            "month_sales": {
                "amount": str(month_sales_amount),
                "invoice_count": month_sales_count,
            },
            "month_payments_received": str(month_payments_received),
            "outstanding_amount": str(outstanding_amount),
            "stock": {
                "tracked_product_count": tracked_product_count,
                "low_stock_count": low_stock_count,
            },
            "month_expenses": str(month_expenses),
            "month_other_income": str(month_other_income),
            "open_challans_to_dispatch": open_challans_to_dispatch,
            "recent_invoices": recent_invoices_data,
            "low_stock_products": low_stock_products,
        }
