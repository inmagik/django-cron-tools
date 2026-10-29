import pytest
from django.core.checks import Error, run_checks
from django.test import override_settings

# Model checks query SQLite to see whether it supports JSONField.
pytestmark = pytest.mark.django_db


def messages_with_id(check_id):
    return [message for message in run_checks() if message.id == check_id]


@override_settings(USE_TZ=False)
def test_e001_reports_an_error_when_use_tz_is_false():
    [message] = messages_with_id("django_cron_tools.E001")

    assert isinstance(message, Error)


@override_settings(USE_TZ=True)
def test_e001_is_silent_when_use_tz_is_true():
    assert messages_with_id("django_cron_tools.E001") == []
