from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "api"

    def ready(self):
        from django.core.cache import cache
        from django.db.models.signals import post_delete, post_save

        from .models import Shop, ShopConfig
        from .shop_api import shop_config_cache_key

        def _drop(sender, instance, **kwargs):
            if sender is Shop:
                # Kitų shop'ų config'e yra šio shop'o domenas (locales).
                ids = list(Shop.objects.values_list("id", flat=True))
                cache.delete_many([shop_config_cache_key(i) for i in {*ids, instance.id}])
                return
            cache.delete(shop_config_cache_key(instance.shop_id))

        for model in (Shop, ShopConfig):
            post_save.connect(_drop, sender=model, dispatch_uid=f"shop_config_cache_{model.__name__}")
            post_delete.connect(_drop, sender=model, dispatch_uid=f"shop_config_cache_del_{model.__name__}")
