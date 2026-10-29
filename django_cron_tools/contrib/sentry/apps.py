from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

from .scope import run_scope


class CronToolsSentryConfig(AppConfig):
    """Executes each run in its own Sentry scope (SPEC §10.3)."""

    name = "django_cron_tools.contrib.sentry"
    label = "django_cron_tools_sentry"
    verbose_name = _("Cron tools Sentry integration")

    def wrap_cron_run(self, run):
        return run_scope(run)
