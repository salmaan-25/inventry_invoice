from django.apps import AppConfig


def _invalidate_blocked_ip(sender, instance, **kwargs):
    from apps.accounts.security import invalidate_blocked_ip_cache

    invalidate_blocked_ip_cache(instance.ip_address)


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    label = "accounts"

    def ready(self):
        from django.db.models.signals import post_delete, post_save

        from apps.accounts.models import BlockedIP

        post_save.connect(
            _invalidate_blocked_ip,
            sender=BlockedIP,
            weak=False,
            dispatch_uid="accounts_blocked_ip_save",
        )
        post_delete.connect(
            _invalidate_blocked_ip,
            sender=BlockedIP,
            weak=False,
            dispatch_uid="accounts_blocked_ip_delete",
        )
