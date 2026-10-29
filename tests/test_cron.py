from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import ValidationError
from django.test import override_settings

from django_cron_tools.cron import next_occurrence, upcoming, validate_expression
from django_cron_tools.models import Job

# Europe/Rome springs forward at 02:00 on 2026-03-29 and falls back at 03:00
# on 2026-10-25, when 02:00-03:00 happens twice: first CEST, then CET.
ROME = "Europe/Rome"


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "expr",
    [
        "0 3 * * *",
        "*/15 * * * *",
        "0 9-17 * * 1-5",
        "0 9-17/2 * * *",
        "0,30 * 1,15 * *",
        "0 0 * jan,jul *",
        "0 0 * * mon-fri",
        "0 0 * JAN SUN",
        "0 0 * * 7",
    ],
)
def test_standard_syntax_is_valid(expr):
    validate_expression(expr)


@pytest.mark.parametrize(
    "alias",
    ["@yearly", "@annually", "@monthly", "@weekly", "@daily", "@midnight", "@hourly"],
)
def test_aliases_are_valid(alias):
    validate_expression(alias)


@pytest.mark.parametrize(
    "expr",
    [
        # Excluded by SPEC §6.2.
        "0 0 * * * *",
        "0 0 * * * * 2026",
        "0 0 L * *",
        "0 0 15W * *",
        "0 0 * * 1#2",
        "0 0 ? * *",
        "@reboot",
        # Other extensions that croniter understands.
        "R * * * *",
        "5/15 * * * *",
        "0 0 * * mon/2",
        "0 0 30-5 * *",
        "0 0 * * fri-mon",
        # Out of range for their field.
        "0 0 * mon *",
        "0 0 * * jan",
        "*/0 * * * *",
        "60 * * * *",
    ],
)
def test_unsupported_syntax_is_invalid(expr):
    with pytest.raises(ValidationError):
        validate_expression(expr)


@override_settings(CRON_TOOLS={"TIME_ZONE": ROME})
def test_occurrences_are_wall_clock_times_in_the_configured_time_zone():
    assert next_occurrence("0 9 * * *", utc(2026, 1, 10)) == utc(2026, 1, 10, 8)


@override_settings(CRON_TOOLS={}, TIME_ZONE=ROME)
def test_configured_time_zone_defaults_to_django_time_zone():
    assert next_occurrence("0 9 * * *", utc(2026, 1, 10)) == utc(2026, 1, 10, 8)


@pytest.mark.parametrize("tz", ["America/New_York", ZoneInfo("America/New_York")])
@override_settings(CRON_TOOLS={"TIME_ZONE": ROME})
def test_tz_argument_overrides_the_configured_time_zone(tz):
    assert next_occurrence("0 9 * * *", utc(2026, 1, 10), tz=tz) == utc(2026, 1, 10, 14)


def test_occurrences_of_an_invalid_expression_raise_validation_error():
    with pytest.raises(ValidationError):
        next_occurrence("0 0 * * * *", utc(2026, 1, 10))


def test_expression_that_never_matches_is_invalid():
    with pytest.raises(ValidationError):
        validate_expression("0 0 30 2 *")


def test_occurrences_of_an_expression_that_never_matches_raise_validation_error():
    with pytest.raises(ValidationError):
        next_occurrence("0 0 30 2 *", utc(2026, 1, 10))


def test_next_occurrence_is_strictly_after_the_given_time():
    after = utc(2026, 1, 10, 9)

    assert next_occurrence("0 9 * * *", after, tz="UTC") == utc(2026, 1, 11, 9)


def test_upcoming_returns_the_next_occurrences_in_order():
    assert upcoming("0 */6 * * *", 3, after=utc(2026, 1, 10, 1), tz="UTC") == [
        utc(2026, 1, 10, 6),
        utc(2026, 1, 10, 12),
        utc(2026, 1, 10, 18),
    ]


def test_upcoming_starts_from_now_by_default():
    with time_machine.travel(utc(2026, 1, 10, 7), tick=False):
        assert upcoming("0 */6 * * *", 1, tz="UTC") == [utc(2026, 1, 10, 12)]


def test_wall_clock_time_skipped_by_spring_forward_has_no_occurrence():
    assert upcoming("30 2 * * *", 3, after=utc(2026, 3, 27, 12), tz=ROME) == [
        utc(2026, 3, 28, 1, 30),  # 02:30 CET
        utc(2026, 3, 30, 0, 30),  # 02:30 CEST
        utc(2026, 3, 31, 0, 30),
    ]


def test_wall_clock_time_repeated_by_fall_back_fires_once_in_its_first_instance():
    assert upcoming("30 2 * * *", 3, after=utc(2026, 10, 23, 12), tz=ROME) == [
        utc(2026, 10, 24, 0, 30),
        utc(2026, 10, 25, 0, 30),  # 02:30 CEST, and not 02:30 CET
        utc(2026, 10, 26, 1, 30),
    ]


def test_frequent_expression_skips_the_second_pass_of_the_repeated_hour():
    assert upcoming("*/15 * * * *", 6, after=utc(2026, 10, 25, 0, 20), tz=ROME) == [
        utc(2026, 10, 25, 0, 30),  # 02:30 CEST
        utc(2026, 10, 25, 0, 45),
        utc(2026, 10, 25, 2, 0),  # 03:00 CET
        utc(2026, 10, 25, 2, 15),
        utc(2026, 10, 25, 2, 30),
        utc(2026, 10, 25, 2, 45),
    ]


def test_occurrence_after_a_time_in_the_second_pass_is_after_the_repeated_hour():
    after = utc(2026, 10, 25, 1, 5)  # 02:05 CET

    assert next_occurrence("*/15 * * * *", after, tz=ROME) == utc(2026, 10, 25, 2)


@pytest.mark.django_db
@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_job_with_a_seconds_field_fails_validation_on_cron_expression():
    with pytest.raises(ValidationError) as excinfo:
        Job.objects.create(job_type="echo", cron_expression="0 0 * * * *")

    assert list(excinfo.value.message_dict) == ["cron_expression"]
