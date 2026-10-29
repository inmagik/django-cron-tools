"""The only module that talks to croniter (SPEC §6.2)."""

import re
from datetime import datetime
from datetime import timezone as dt_timezone
from itertools import islice
from typing import NamedTuple
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .conf import cron_settings

_ALIASES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


class _FieldSpec(NamedTuple):
    low: int
    high: int
    names: dict


_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec"
_WEEKDAYS = "sun mon tue wed thu fri sat"

# Minute, hour, day of month, month, day of week.
_FIELD_SPECS = [
    _FieldSpec(0, 59, {}),
    _FieldSpec(0, 23, {}),
    _FieldSpec(1, 31, {}),
    _FieldSpec(1, 12, {name: n for n, name in enumerate(_MONTHS.split(), 1)}),
    _FieldSpec(0, 7, {name: n for n, name in enumerate(_WEEKDAYS.split())}),
]

# One element of a comma-separated list: `*`, `a` or `a-b`, then an optional `/n`.
_ITEM = re.compile(
    r"(?:\*|(?P<start>[0-9a-z]+)(?:-(?P<end>[0-9a-z]+))?)(?:/(?P<step>[0-9]+))?"
)


def validate_expression(expr):
    next_occurrence(expr, timezone.now())


def _parse(expr):
    """Return ``expr`` as five space-separated fields, or raise ValidationError."""
    fields = _ALIASES.get(expr.strip(), expr).lower().split()
    if (
        len(fields) != 5
        or not all(
            _valid_item(item, spec)
            for field, spec in zip(fields, _FIELD_SPECS, strict=True)
            for item in field.split(",")
        )
        or not croniter.is_valid(" ".join(fields))
    ):
        raise ValidationError(
            _("%(expr)r is not a valid cron expression."),
            code="invalid",
            params={"expr": expr},
        )
    return " ".join(fields)


def _valid_item(item, spec):
    match = _ITEM.fullmatch(item)
    if match is None or (match["step"] is not None and int(match["step"]) == 0):
        return False
    if match["start"] is None:
        return True
    start = _value(match["start"], spec)
    if match["end"] is None:
        # A step needs `*` or a range: `5/15` means different things to different crons.
        return start is not None and match["step"] is None
    end = _value(match["end"], spec)
    # No wrap-around ranges such as `fri-mon`.
    return start is not None and end is not None and start <= end


def _value(token, spec):
    if token.isdigit():
        return int(token) if spec.low <= int(token) <= spec.high else None
    return spec.names.get(token)


def next_occurrence(expr, after, tz=None):
    """Return the first occurrence of ``expr`` strictly after ``after``."""
    return next(_occurrences(expr, after, tz))


def upcoming(expr, count, after=None, tz=None):
    """Return the next ``count`` occurrences of ``expr`` after ``after`` (default: now)."""
    if after is None:
        after = timezone.now()
    return list(islice(_occurrences(expr, after, tz), count))


def _occurrences(expr, after, tz):
    """Yield the occurrences of ``expr`` strictly after ``after``, in UTC.

    croniter walks naive wall-clock times in the zone (SPEC §6.2). A time that a
    DST gap skips does not survive the round trip through UTC, and is dropped. A
    time that a DST overlap repeats is taken in its first instance (``fold=0``);
    when ``after`` falls in the second instance, that one is already past.
    """
    zone = _zone(tz)
    after = after.astimezone(dt_timezone.utc)
    local_after = after.astimezone(zone).replace(tzinfo=None)
    wall_clock_times = croniter(_parse(expr), local_after)
    while True:
        try:
            local = wall_clock_times.get_next(datetime)
        except CroniterBadDateError:
            raise ValidationError(
                _("%(expr)r never matches a date."),
                code="never_matches",
                params={"expr": expr},
            ) from None
        occurrence = local.replace(tzinfo=zone, fold=0).astimezone(dt_timezone.utc)
        exists = occurrence.astimezone(zone).replace(tzinfo=None) == local
        if exists and occurrence > after:
            yield occurrence


def localtime(value):
    """``value``, an aware datetime, in the zone of cron expressions (SPEC §6.1)."""
    return value.astimezone(_zone(None))


def _zone(tz):
    """``tz`` (a name or a tzinfo), defaulting to the configured zone (SPEC §6.1)."""
    if tz is None:
        tz = cron_settings.TIME_ZONE
    return ZoneInfo(tz) if isinstance(tz, str) else tz
