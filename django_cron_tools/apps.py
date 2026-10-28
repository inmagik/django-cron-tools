from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CronToolsConfig(AppConfig):
    name = "django_cron_tools"
    label = "django_cron_tools"
    verbose_name = _("Cron tools")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import checks  # noqa: F401
