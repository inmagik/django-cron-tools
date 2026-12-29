import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sentry_sdk
import time_machine
from django.conf import settings
from django.db import connection
from django.test import override_settings
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport

from django_cron_tools.execution import execute_run
from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "fail": "tests.handlers.fail",
    "log_error": "tests.handlers.log_error",
}

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    # Sequential runs execute in the test's thread, so they see its transaction.
    with override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, "EXECUTOR": "sequential"}):
        yield


class StubTransport(Transport):
    """Keeps the events that Sentry would send, instead of sending them."""

    def __init__(self):
        super().__init__()
        self.events = []

    def capture_envelope(self, envelope):
        event = envelope.get_event()
        if event is not None:
            self.events.append(event)


@pytest.fixture
def sentry_events():
    """Initialise Sentry as docs/observability.md does, with a stub transport."""
    transport = StubTransport()
    sentry_sdk.init(
        dsn="https://key@sentry.invalid/1",
        transport=transport,
        integrations=[LoggingIntegration(event_level=logging.ERROR)],
        auto_enabling_integrations=False,
    )
    yield transport.events
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


@pytest.fixture
def sentry_app():
    installed_apps = [*settings.INSTALLED_APPS, "django_cron_tools.contrib.sentry"]
    with override_settings(INSTALLED_APPS=installed_apps):
        yield


def at(hour, minute=0):
    return datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)


def create_job(job_type, **kwargs):
    with time_machine.travel(at(10), tick=False):
        return Job.objects.create(job_type=job_type, run_at=at(10), kwargs=kwargs)


def cron_tags(event):
    return {
        key: value
        for key, value in event.get("tags", {}).items()
        if key.startswith("cron.")
    }


@pytest.mark.usefixtures("sentry_app")
def test_failure_event_is_tagged_with_the_run(sentry_events):
    job = create_job("fail", message="boom")

    [run] = run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert cron_tags(event) == {
        "cron.job_type": "fail",
        "cron.job_id": str(job.pk),
        "cron.run_id": str(run.pk),
        "cron.trigger": "schedule",
    }


def test_without_the_contrib_app_events_are_not_tagged(sentry_events):
    create_job("fail", message="boom")

    run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert cron_tags(event) == {}


@pytest.mark.usefixtures("sentry_app")
@pytest.mark.parametrize(
    "schedule, expected_schedule",
    [
        pytest.param({"cron_expression": "0 10 * * *"}, "0 10 * * *", id="recurring"),
        pytest.param({"run_at": at(10)}, "2026-01-01T10:00:00+00:00", id="one-shot"),
    ],
)
def test_failure_event_has_the_job_context(sentry_events, schedule, expected_schedule):
    with time_machine.travel(at(9), tick=False):
        Job.objects.create(job_type="fail", kwargs={"message": "boom"}, **schedule)

    run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert event["contexts"]["cron_job"] == {
        "schedule": expected_schedule,
        "attempt": 1,
        "kwargs": {"message": "boom"},
    }


@pytest.mark.usefixtures("sentry_app")
@pytest.mark.parametrize(
    "handlers_at_run, exception_type",
    [
        pytest.param(HANDLERS, "ValueError", id="exception"),
        pytest.param({}, "HandlerNotRegistered", id="not_registered"),
        pytest.param(
            {"fail": "tests.handlers.countdown"}, "InvalidKwargs", id="invalid_kwargs"
        ),
        pytest.param(
            {"fail": "tests.handlers.missing"}, "ImportError", id="import failure"
        ),
    ],
)
def test_failing_run_produces_exactly_one_event(
    sentry_events, handlers_at_run, exception_type
):
    create_job("fail", message="boom")

    with override_settings(
        CRON_TOOLS={"HANDLERS": handlers_at_run, "EXECUTOR": "sequential"}
    ):
        [run] = run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert event["exception"]["values"][-1]["type"] == exception_type
    assert event["tags"]["cron.run_id"] == str(run.pk)


@pytest.mark.usefixtures("sentry_app")
def test_each_run_executes_in_its_own_scope(sentry_events):
    first = create_job("fail", message="first")
    second = create_job("fail", message="second")

    first_run, second_run = run_due_jobs(now=at(10, 5))
    sentry_sdk.capture_message("after the runs")

    assert [
        (cron_tags(event).get("cron.job_id"), cron_tags(event).get("cron.run_id"))
        for event in sentry_events
    ] == [
        (str(first.pk), str(first_run.pk)),
        (str(second.pk), str(second_run.pk)),
        (None, None),
    ]


# Thread runs use their own connections, so they cannot see the test's
# transaction, and they write concurrently, which SQLite does not support.
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Thread runs need PostgreSQL."
)
@pytest.mark.usefixtures("sentry_app")
@override_settings(
    CRON_TOOLS={"HANDLERS": HANDLERS, "EXECUTOR": "thread", "MAX_WORKERS": 2}
)
def test_each_thread_run_executes_in_its_own_scope(sentry_events):
    first = create_job("fail", message="first")
    second = create_job("fail", message="second")

    first_run, second_run = run_due_jobs(now=at(10, 5))

    # The two runs proceed concurrently, so their events arrive in any order.
    assert sorted(
        (event["tags"]["cron.job_id"], event["tags"]["cron.run_id"])
        for event in sentry_events
    ) == sorted(
        [(str(first.pk), str(first_run.pk)), (str(second.pk), str(second_run.pk))]
    )


@pytest.mark.usefixtures("sentry_app")
def test_events_the_handler_captures_are_tagged_with_the_run(sentry_events):
    job = create_job("log_error")

    [run] = run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert event["logger"] == "django_cron_tools.handlers.log_error"
    assert (event["tags"]["cron.job_id"], event["tags"]["cron.run_id"]) == (
        str(job.pk),
        str(run.pk),
    )


@pytest.mark.usefixtures("sentry_app")
def test_ad_hoc_run_event_has_no_job_id_and_no_schedule(sentry_events):
    # The shape of a `cron_run <job_type>` run (SPEC §8.3).
    run = JobRun.objects.create(
        job=None,
        job_type="fail",
        kwargs={"message": "boom"},
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
    )

    execute_run(run)

    [event] = sentry_events
    assert cron_tags(event) == {
        "cron.job_type": "fail",
        "cron.run_id": str(run.pk),
        "cron.trigger": "manual",
    }
    assert event["contexts"]["cron_job"] == {
        "schedule": None,
        "attempt": 1,
        "kwargs": {"message": "boom"},
    }


@pytest.mark.usefixtures("sentry_app")
def test_abandoned_run_event_is_tagged_with_the_run(sentry_events):
    # A run left running by a worker that has disappeared (SPEC §7.4).
    job = create_job("fail", message="boom")
    Job.objects.filter(pk=job.pk).update(next_run_at=None)
    run = JobRun.objects.create(
        job=job,
        job_type="fail",
        kwargs={"message": "boom"},
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.SCHEDULE,
        worker=None,
    )

    run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert event["exception"]["values"][-1]["type"] == "RunAbandoned"
    assert cron_tags(event) == {
        "cron.job_type": "fail",
        "cron.job_id": str(job.pk),
        "cron.run_id": str(run.pk),
        "cron.trigger": "schedule",
    }


@pytest.mark.usefixtures("sentry_app")
def test_event_of_a_failure_the_parent_records_is_tagged_with_the_run(
    sentry_events, child_processes
):
    # A process run whose child exits before recording the outcome (SPEC §7.2).
    child_processes(
        {
            "HANDLERS": {"exit_abruptly": "tests.process_handlers.exit_abruptly"},
            "EXECUTOR": "process",
        }
    )
    job = create_job("exit_abruptly", code=3)

    [run] = run_due_jobs(now=at(10, 5))

    [event] = sentry_events
    assert event["exception"]["values"][-1]["type"] == "ChildProcessFailed"
    assert cron_tags(event) == {
        "cron.job_type": "exit_abruptly",
        "cron.job_id": str(job.pk),
        "cron.run_id": str(run.pk),
        "cron.trigger": "schedule",
    }


IMPORT_THE_CORE = """
import importlib, pkgutil, sys
import django
django.setup()
import django_cron_tools
for module in pkgutil.walk_packages(django_cron_tools.__path__, "django_cron_tools."):
    if not module.name.startswith("django_cron_tools.contrib."):
        importlib.import_module(module.name)
print(sorted(name for name in sys.modules if name.split(".")[0] == "sentry_sdk"))
"""


def test_core_does_not_import_sentry_sdk():
    # A fresh interpreter, since this one has imported sentry_sdk for the tests.
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_THE_CORE],
        cwd=Path(__file__).resolve().parent.parent,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "tests.settings"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout == "[]\n"
