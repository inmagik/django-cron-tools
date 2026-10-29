import pytest
from django.core.checks import Error, Warning, run_checks
from django.test import override_settings

# Model checks query SQLite to see whether it supports JSONField.
pytestmark = pytest.mark.django_db


def messages_with_id(check_id, deploy=False):
    messages = run_checks(include_deployment_checks=deploy)
    return [message for message in messages if message.id == check_id]


@override_settings(USE_TZ=False)
def test_e001_reports_an_error_when_use_tz_is_false():
    [message] = messages_with_id("django_cron_tools.E001")

    assert isinstance(message, Error)


@override_settings(USE_TZ=True)
def test_e001_is_silent_when_use_tz_is_true():
    assert messages_with_id("django_cron_tools.E001") == []


@pytest.mark.parametrize(
    "handlers",
    [
        pytest.param({"cleanup": {"label": "Cleanup"}}, id="missing handler"),
        pytest.param(
            {"cleanup": {"handler": "tests.handlers.echo", "schedule": "@daily"}},
            id="unknown key",
        ),
        pytest.param({"x" * 101: "tests.handlers.echo"}, id="key too long"),
        pytest.param(
            {"cleanup": {"handler": "tests.handlers.echo", "executor": "celery"}},
            id="invalid executor",
        ),
        pytest.param({"cleanup": None}, id="neither a path nor a dict"),
    ],
)
def test_e002_reports_a_malformed_handlers_entry(handlers):
    with override_settings(CRON_TOOLS={"HANDLERS": handlers}):
        [message] = messages_with_id("django_cron_tools.E002")

    assert isinstance(message, Error)


@override_settings(
    CRON_TOOLS={
        "HANDLERS": {
            "x" * 100: "tests.handlers.echo",
            "sync": {
                "handler": "tests.handlers.echo",
                "label": "Sync",
                "executor": "process",
                "timeout": 3600,
                "extra": {"category": "sync"},
            },
        }
    }
)
def test_e002_is_silent_for_well_formed_entries():
    assert messages_with_id("django_cron_tools.E002") == []


@override_settings(CRON_TOOLS={"EXECUTOR": "celery"})
def test_e003_reports_an_invalid_executor():
    [message] = messages_with_id("django_cron_tools.E003")

    assert isinstance(message, Error)


@pytest.mark.parametrize("executor", ["sequential", "thread", "process"])
def test_e003_is_silent_for_a_valid_executor(executor):
    with override_settings(CRON_TOOLS={"EXECUTOR": executor}):
        assert messages_with_id("django_cron_tools.E003") == []


@pytest.mark.parametrize(
    "global_executor, entry",
    [
        pytest.param(
            "thread",
            {"handler": "tests.handlers.echo", "timeout": 60},
            id="global executor",
        ),
        pytest.param(
            "process",
            {"handler": "tests.handlers.echo", "timeout": 60, "executor": "thread"},
            id="entry executor",
        ),
    ],
)
def test_w001_warns_about_a_timeout_that_will_not_be_enforced(global_executor, entry):
    with override_settings(
        CRON_TOOLS={"EXECUTOR": global_executor, "HANDLERS": {"echo": entry}}
    ):
        [message] = messages_with_id("django_cron_tools.W001")

    assert isinstance(message, Warning)


@pytest.mark.parametrize(
    "global_executor, entry",
    [
        pytest.param(
            "thread",
            {"handler": "tests.handlers.echo", "timeout": 60, "executor": "process"},
            id="entry executor is process",
        ),
        pytest.param(
            "process",
            {"handler": "tests.handlers.echo", "timeout": 60},
            id="global executor is process",
        ),
        pytest.param(
            "thread",
            {"handler": "tests.handlers.echo", "timeout": None},
            id="no timeout declared",
        ),
        pytest.param("thread", "tests.handlers.echo", id="string entry"),
    ],
)
def test_w001_is_silent_when_the_timeout_is_enforced_or_absent(global_executor, entry):
    with override_settings(
        CRON_TOOLS={
            "EXECUTOR": global_executor,
            "DEFAULT_TIMEOUT": 300,
            "HANDLERS": {"echo": entry},
        }
    ):
        assert messages_with_id("django_cron_tools.W001") == []


@pytest.mark.parametrize(
    "path", ["tests.handlers.no_such_handler", "tests.no_such_module.handler"]
)
def test_w002_warns_on_deploy_about_a_handler_that_cannot_be_imported(path):
    with override_settings(CRON_TOOLS={"HANDLERS": {"broken": path}}):
        [message] = messages_with_id("django_cron_tools.W002", deploy=True)

    assert isinstance(message, Warning)


@override_settings(CRON_TOOLS={"HANDLERS": {"broken": "tests.handlers.no_such"}})
def test_w002_is_a_deploy_check_only():
    assert messages_with_id("django_cron_tools.W002") == []


@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_w002_is_silent_when_every_handler_imports():
    assert messages_with_id("django_cron_tools.W002", deploy=True) == []


@override_settings(CRON_TOOLS={"HANDLERS": {"cleanup": {"timeout": 60}}})
def test_malformed_entry_is_reported_only_as_e002():
    messages = run_checks(include_deployment_checks=True)

    assert [m.id for m in messages if m.id.startswith("django_cron_tools.")] == [
        "django_cron_tools.E002"
    ]
