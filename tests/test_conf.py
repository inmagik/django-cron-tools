import sys

import pytest
from django.test import override_settings

from django_cron_tools.conf import cron_settings

SPEC_DEFAULTS = {
    "HANDLERS": {},
    "EXECUTOR": "thread",
    "MAX_WORKERS": 4,
    "POLL_INTERVAL": 10,
    "HEARTBEAT_INTERVAL": 15,
    "WORKER_TIMEOUT": 120,
    "SHUTDOWN_GRACE": 30,
    "DEFAULT_TIMEOUT": None,
    "KILL_GRACE": 10,
    "PROCESS_COMMAND": [sys.executable, "-m", "django", "cron_run"],
    "RUN_RETENTION_DAYS": 30,
    "RESULT_MAX_SIZE": 65536,
}


@pytest.mark.parametrize("key, expected", SPEC_DEFAULTS.items())
@override_settings(CRON_TOOLS={})
def test_missing_key_takes_its_default(key, expected):
    assert getattr(cron_settings, key) == expected


@override_settings(CRON_TOOLS={})
def test_mutating_a_returned_default_does_not_change_later_reads():
    cron_settings.HANDLERS["leaked"] = "myapp.jobs.leaked"

    assert cron_settings.HANDLERS == {}


def test_defaults_apply_when_cron_tools_is_not_defined(settings):
    del settings.CRON_TOOLS

    assert cron_settings.EXECUTOR == "thread"


def test_settings_are_read_when_used_not_at_import():
    with override_settings(CRON_TOOLS={"POLL_INTERVAL": 5}):
        assert cron_settings.POLL_INTERVAL == 5

    with override_settings(CRON_TOOLS={"POLL_INTERVAL": 60}):
        assert cron_settings.POLL_INTERVAL == 60


@override_settings(TIME_ZONE="Europe/Rome", CRON_TOOLS={"TIME_ZONE": None})
def test_time_zone_none_resolves_to_django_time_zone():
    assert cron_settings.TIME_ZONE == "Europe/Rome"


@override_settings(TIME_ZONE="Europe/Rome", CRON_TOOLS={})
def test_time_zone_defaults_to_django_time_zone():
    assert cron_settings.TIME_ZONE == "Europe/Rome"


@override_settings(TIME_ZONE="Europe/Rome", CRON_TOOLS={"TIME_ZONE": "Asia/Tokyo"})
def test_time_zone_set_in_cron_tools_wins():
    assert cron_settings.TIME_ZONE == "Asia/Tokyo"


@override_settings(CRON_TOOLS={"EXECUTOR": "sequential", "MAX_WORKERS": 8})
def test_max_workers_is_forced_to_one_with_sequential_executor():
    assert cron_settings.MAX_WORKERS == 1


@override_settings(CRON_TOOLS={"EXECUTOR": "thread", "MAX_WORKERS": 8})
def test_max_workers_is_kept_with_other_executors():
    assert cron_settings.MAX_WORKERS == 8


def test_unknown_setting_raises_attribute_error():
    with pytest.raises(AttributeError, match="NOT_A_SETTING"):
        cron_settings.NOT_A_SETTING  # noqa: B018
