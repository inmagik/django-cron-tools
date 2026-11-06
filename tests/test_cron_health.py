import io
from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django.core.management import call_command
from django.test import override_settings

from django_cron_tools.models import Worker

NOW = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)

pytestmark = pytest.mark.django_db


def seconds_ago(seconds):
    return NOW - timedelta(seconds=seconds)


def create_scheduler(last_seen_at, stopped_at=None, hostname="host-a"):
    return Worker.objects.create(
        hostname=hostname,
        pid=4242,
        executor="thread",
        is_scheduler=True,
        started_at=last_seen_at,
        last_seen_at=last_seen_at,
        stopped_at=stopped_at,
    )


def cron_health(*args):
    """Run ``cron_health`` at NOW; return its exit code and its stdout."""
    stdout = io.StringIO()
    with time_machine.travel(NOW, tick=False):
        try:
            call_command("cron_health", *args, stdout=stdout)
        except SystemExit as exc:
            code = exc.code
        else:
            code = 0
    return code, stdout.getvalue()


@override_settings(CRON_TOOLS={"WORKER_TIMEOUT": 120})
@pytest.mark.parametrize(
    "stopped_at",
    [
        pytest.param(None, id="running scheduler"),
        pytest.param(seconds_ago(120), id="stopped scheduler"),
    ],
)
def test_scheduler_seen_within_worker_timeout_is_healthy(stopped_at):
    create_scheduler(last_seen_at=seconds_ago(120), stopped_at=stopped_at)

    assert cron_health() == (0, "")


@override_settings(CRON_TOOLS={"WORKER_TIMEOUT": 120, "TIME_ZONE": "Europe/Rome"})
def test_no_scheduler_seen_within_worker_timeout_is_unhealthy():
    create_scheduler(last_seen_at=seconds_ago(300), hostname="host-a")
    create_scheduler(last_seen_at=seconds_ago(121), hostname="host-b")

    assert cron_health() == (
        1,
        (
            "No scheduler seen in the last 120 seconds. The last one seen, on host-b "
            "(PID 4242), was seen at 2026-01-01 10:57:59 (Europe/Rome).\n"
        ),
    )


def test_no_scheduler_at_all_is_unhealthy():
    assert cron_health() == (
        1,
        "No scheduler seen in the last 120 seconds. No scheduler has ever been seen.\n",
    )


@override_settings(CRON_TOOLS={"WORKER_TIMEOUT": 120})
@pytest.mark.parametrize(
    "max_age, code",
    [
        pytest.param("300", 0, id="seen within max age"),
        pytest.param("299", 1, id="seen before max age"),
    ],
)
def test_max_age_replaces_worker_timeout(max_age, code):
    create_scheduler(last_seen_at=seconds_ago(300))

    assert cron_health("--max-age", max_age)[0] == code
