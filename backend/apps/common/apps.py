from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.common"
    label = "common"

    def ready(self):
        # Connect the post_save/post_delete receivers for cache invalidation.
        from apps.common.signals import connect_cache_invalidation

        connect_cache_invalidation()
