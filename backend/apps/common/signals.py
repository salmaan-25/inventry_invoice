"""
Automatic cache invalidation hooks.

Every saved/deleted model bumps the cache namespaces whose responses can be
affected by it. This keeps versioned list/dashboard caches coherent without
scattering invalidation calls through the business logic.
"""

from django.apps import apps
from django.db.models.signals import post_delete, post_save

from apps.common.cache import bump_namespaces

# label_lower -> namespaces that must be invalidated when the model mutates.
MODEL_NAMESPACES = {
    "invoices.invoice": ("dashboard", "invoices", "customers"),
    "invoices.invoiceitem": ("dashboard", "invoices", "customers"),
    "payments.payment": ("dashboard", "invoices", "customers", "payments"),
    "payments.paymentallocation": (
        "dashboard",
        "invoices",
        "customers",
        "payments",
    ),
    "delivery.deliverychallan": ("invoices", "delivery"),
    "delivery.deliverychallanitem": ("invoices", "delivery"),
    "products.product": ("dashboard", "products"),
    "products.unit": ("dashboard", "products"),
    "inventory.stockmovement": ("dashboard", "products"),
    # Customer names appear on the dashboard's recent invoices.
    "customers.customer": ("dashboard", "customers", "invoices"),
    "expenses.expense": ("dashboard", "expenses"),
    "expenses.expensecategory": ("dashboard", "expenses"),
    "other_income.otherincome": ("dashboard", "other_income"),
    "other_income.incomecategory": ("dashboard", "other_income"),
    "company.companysettings": ("company",),
    "accounts.employee": ("staff",),
}


def _make_handler(namespaces: tuple[str, ...]):
    def _invalidate(sender, instance, **kwargs):
        bump_namespaces(*namespaces)

    return _invalidate


def connect_cache_invalidation() -> None:
    """Connect post_save/post_delete handlers for every mapped model."""
    for label, namespaces in MODEL_NAMESPACES.items():
        model = apps.get_model(label)
        handler = _make_handler(namespaces)
        post_save.connect(
            handler,
            sender=model,
            weak=False,
            dispatch_uid=f"cache_invalidate_save_{label}",
        )
        post_delete.connect(
            handler,
            sender=model,
            weak=False,
            dispatch_uid=f"cache_invalidate_delete_{label}",
        )
