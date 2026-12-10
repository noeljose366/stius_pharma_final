"""Business details (name, address, GSTIN, home state ...) kept in the settings table."""
from django.core.cache import cache

from .models import DEFAULT_SETTINGS, Setting

_KEY = "situs_settings"


def get_settings():
    data = cache.get(_KEY)
    if data is None:
        data = dict(DEFAULT_SETTINGS)
        data.update({s.key: s.value for s in Setting.objects.all()})
        cache.set(_KEY, data, 300)
    return data


def save_settings(values):
    for key in DEFAULT_SETTINGS:
        if key in values:
            Setting.objects.update_or_create(key=key, defaults={"value": values[key][:400]})
    cache.delete(_KEY)
