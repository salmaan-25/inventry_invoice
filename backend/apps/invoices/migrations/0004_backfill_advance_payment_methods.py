"""
Data migration: sync `Payment.method` and `OtherIncome.payment_method` for
existing invoice advance records (`ADVANCE-INV-<id>`) from `Invoice.payment_terms`.
"""

from django.db import migrations

from apps.common.constants import resolve_payment_method_from_terms


def _invoice_id_from_reference(reference: str) -> int | None:
    if not reference or not reference.startswith("ADVANCE-INV-"):
        return None
    raw_id = reference[len("ADVANCE-INV-"):]
    return int(raw_id) if raw_id.isdigit() else None


def backfill_advance_payment_methods(apps, schema_editor):
    Invoice = apps.get_model("invoices", "Invoice")
    Payment = apps.get_model("payments", "Payment")
    OtherIncome = apps.get_model("other_income", "OtherIncome")

    terms_by_invoice_id = {}

    def _resolved_for(invoice_id: int) -> str | None:
        if invoice_id not in terms_by_invoice_id:
            terms_by_invoice_id[invoice_id] = (
                Invoice.objects.filter(pk=invoice_id)
                .values_list("payment_terms", flat=True)
                .first()
            )
        terms = terms_by_invoice_id[invoice_id]
        if terms is None:
            return None
        return resolve_payment_method_from_terms(terms)

    for payment in Payment.objects.filter(reference__startswith="ADVANCE-INV-"):
        invoice_id = _invoice_id_from_reference(payment.reference)
        if invoice_id is None:
            continue
        resolved = _resolved_for(invoice_id)
        if resolved and payment.method != resolved:
            payment.method = resolved
            payment.save(update_fields=["method"])

    for income in OtherIncome.objects.filter(reference__startswith="ADVANCE-INV-"):
        invoice_id = _invoice_id_from_reference(income.reference)
        if invoice_id is None:
            continue
        resolved = _resolved_for(invoice_id)
        if resolved and income.payment_method != resolved:
            income.payment_method = resolved
            income.save(update_fields=["payment_method"])


class Migration(migrations.Migration):

    dependencies = [
        ("invoices", "0003_invoice_inv_status_date_idx_invoice_inv_date_idx_and_more"),
        ("payments", "0002_payment_pay_date_id_idx"),
        ("other_income", "0003_otherincome_income_date_id_idx"),
    ]

    operations = [
        migrations.RunPython(
            backfill_advance_payment_methods,
            migrations.RunPython.noop,
        ),
    ]
