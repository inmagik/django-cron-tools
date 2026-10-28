from django.conf import settings
from django.core.checks import Error, register


@register()
def check_use_tz(app_configs, **kwargs):
    if settings.USE_TZ:
        return []
    return [
        Error(
            "django_cron_tools requires USE_TZ = True.",
            hint="Set USE_TZ = True in your settings.",
            id="django_cron_tools.E001",
        )
    ]
