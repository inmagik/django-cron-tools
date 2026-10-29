import logging
from datetime import datetime, timezone

import pytest
import time_machine
from django.test import override_settings

from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "describe_context": "tests.handlers.describe_context",
    "DescribeContext": "tests.handlers.DescribeContext",
    "reassign_attempt": "tests.handlers.reassign_attempt",
    "append_tag": "tests.handlers.append_tag",
    "log_hello": "tests.handlers.log_hello",
    "countdown": "tests.handlers.countdown",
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


def at(hour, minute=0):
    return datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)


def create_job(job_type, **kwargs):
    with time_machine.travel(at(10), tick=False):
        return Job.objects.create(job_type=job_type, run_at=at(10), kwargs=kwargs)


def run_job():
    [run] = run_due_jobs(now=at(10, 5))
    run.refresh_from_db()
    return run


@pytest.mark.parametrize(
    "job_type",
    [
        pytest.param("describe_context", id="function declaring context"),
        pytest.param("DescribeContext", id="class built with context"),
    ],
)
def test_handler_receives_its_context_and_the_kwargs(job_type):
    job = create_job(job_type, report_id=42)

    run = run_job()

    assert run.result == {
        "job": job.pk,
        "run": run.pk,
        "job_type": job_type,
        "kwargs": {"report_id": 42},
        "scheduled_for": "2026-01-01T10:00:00Z",
        "attempt": 1,
        "trigger": "schedule",
        "passed": {"report_id": 42},
    }


def test_context_cannot_be_changed_by_the_handler():
    create_job("reassign_attempt")

    run = run_job()

    assert run.status == JobRun.Status.FAILED
    assert run.error.startswith("FrozenInstanceError:")


def test_context_kwargs_are_a_copy_of_the_run_kwargs():
    create_job("append_tag", tags=["original"])

    [run] = run_due_jobs(now=at(10, 5))

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.kwargs == {"tags": ["original"]}


def test_context_logger_tags_records_with_the_run(caplog):
    job = create_job("log_hello")

    with caplog.at_level(logging.INFO, logger="django_cron_tools"):
        run = run_job()

    [record] = [record for record in caplog.records if record.message == "hello"]
    assert (record.job_id, record.job_type, record.run_id) == (
        job.pk,
        "log_hello",
        run.pk,
    )
    assert record.greeting == "hello"


def test_run_of_an_unregistered_job_type_fails_as_not_registered():
    create_job("describe_context")

    with override_settings(CRON_TOOLS={"HANDLERS": {}, "EXECUTOR": "sequential"}):
        run = run_job()

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.NOT_REGISTERED
    assert run.error == (
        "HandlerNotRegistered: Job type 'describe_context' is not registered."
    )
    assert run.started_at is not None
    assert run.finished_at is not None


@pytest.mark.parametrize(
    "kwargs, error",
    [
        (
            {},
            (
                "InvalidKwargs: The kwargs do not match the handler: "
                "missing a required argument: 'days'."
            ),
        ),
        (
            {"days": 1, "weeks": 2},
            (
                "InvalidKwargs: The kwargs do not match the handler: "
                "got an unexpected keyword argument 'weeks'."
            ),
        ),
        ({"days": -1}, "InvalidKwargs: days must not be negative"),
    ],
)
def test_run_whose_kwargs_the_handler_rejects_fails_as_invalid_kwargs(kwargs, error):
    job = create_job("countdown", days=1)
    # QuerySet.update() bypasses the validation of Job.save() (SPEC §5.4).
    Job.objects.filter(pk=job.pk).update(kwargs=kwargs)

    run = run_job()

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.INVALID_KWARGS
    assert run.error == error


@pytest.mark.parametrize(
    "path",
    ["tests.handlers.no_such_handler", "tests.no_such_module.handler"],
)
def test_run_whose_handler_cannot_be_imported_fails_with_the_import_traceback(path):
    create_job("describe_context")

    with override_settings(
        CRON_TOOLS={"HANDLERS": {"describe_context": path}, "EXECUTOR": "sequential"}
    ):
        run = run_job()

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert run.error.startswith(("ImportError:", "ModuleNotFoundError:"))
    assert "import_string" in run.traceback
