"""The only module that talks to croniter (SPEC §6.2)."""

from datetime import datetime
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .conf import cron_settings


def validate_expression(expr):
    if not croniter.is_valid(expr):
        raise ValidationError(
            _("%(expr)r is not a valid cron expression."),
            code="invalid",
            params={"expr": expr},
        )
    try:
        croniter(expr).get_next(datetime)
    except CroniterBadDateError:
        raise ValidationError(
            _("%(expr)r never matches a date."),
            code="never_matches",
            params={"expr": expr},
        ) from None


def next_occurrence(expr, after):
    """Return the first occurrence of ``expr`` strictly after ``after``."""
    local_after = after.astimezone(ZoneInfo(cron_settings.TIME_ZONE))
    return croniter(expr, local_after).get_next(datetime)
