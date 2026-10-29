import copy
import sys

from django.conf import settings
from django.db.models import TextChoices


class Executor(TextChoices):
    """The strategies that execute runs (SPEC §2, §7.2)."""

    SEQUENTIAL = "sequential"
    THREAD = "thread"
    PROCESS = "process"


DEFAULTS = {
    "HANDLERS": {},
    "EXECUTOR": Executor.THREAD.value,
    "MAX_WORKERS": 4,
    "POLL_INTERVAL": 10,
    "HEARTBEAT_INTERVAL": 15,
    "WORKER_TIMEOUT": 120,
    "SHUTDOWN_GRACE": 30,
    "DEFAULT_TIMEOUT": None,
    "KILL_GRACE": 10,
    "PROCESS_COMMAND": [sys.executable, "-m", "django", "cron_run"],
    "TIME_ZONE": None,
    "RUN_RETENTION_DAYS": 30,
    "RESULT_MAX_SIZE": 65536,
}


class CronToolsSettings:
    """Attribute access to ``settings.CRON_TOOLS``, with defaults for missing keys."""

    def __getattr__(self, name):
        if name not in DEFAULTS:
            raise AttributeError(f"Unknown CRON_TOOLS setting: {name!r}")
        user_settings = getattr(settings, "CRON_TOOLS", {})
        if name in user_settings:
            value = user_settings[name]
        else:
            value = copy.deepcopy(DEFAULTS[name])
        if name == "TIME_ZONE" and value is None:
            return settings.TIME_ZONE
        if name == "MAX_WORKERS" and self.EXECUTOR == Executor.SEQUENTIAL:
            return 1
        return value


cron_settings = CronToolsSettings()
