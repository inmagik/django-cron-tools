import logging
from datetime import datetime, timezone

import pytest
import time_machine
from django.core.management import call_command
from django.test import override_settings

from django_cron_tools.exceptions import HandlerNotRegistered, InvalidKwargs
from django_cron_tools.models import Job
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "echo": "tests.handlers.echo",
    "fail": "tests.handlers.fail",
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


def run_job(caplog):
    with caplog.at_level(logging.DEBUG, logger="django_cron_tools"):
        [run] = run_due_jobs(now=at(10, 5))
    return run


def library_records(caplog):
    return [
        record
        for record in caplog.records
        if record.name.startswith("django_cron_tools")
    ]


def test_successful_run_logs_its_start_and_end_at_info(caplog):
    job = create_job("echo")

    run = run_job(caplog)

    assert [
        (record.levelno, record.message, record.job_id, record.job_type, record.run_id)
        for record in library_records(caplog)
    ] == [
        (logging.INFO, f"Run {run.pk} of 'echo' started.", job.pk, "echo", run.pk),
        (logging.INFO, f"Run {run.pk} of 'echo' succeeded.", job.pk, "echo", run.pk),
    ]


@pytest.mark.parametrize(
    "job_type, kwargs, handlers_at_run, message, exception_class",
    [
        pytest.param(
            "fail",
            {"message": "boom"},
            HANDLERS,
            "failed (exception): ValueError: boom",
            ValueError,
            id="exception",
        ),
        pytest.param(
            "fail",
            {"message": "boom"},
            {},
            (
                "failed (not_registered): HandlerNotRegistered: "
                "Job type 'fail' is not registered."
            ),
            HandlerNotRegistered,
            id="not_registered",
        ),
        pytest.param(
            "fail",
            {"message": "boom"},
            {"fail": "tests.handlers.countdown"},
            (
                "failed (invalid_kwargs): InvalidKwargs: The kwargs do not match "
                "the handler: missing a required argument: 'days'."
            ),
            InvalidKwargs,
            id="invalid_kwargs",
        ),
    ],
)
def test_failed_run_logs_its_end_at_error_with_the_exception(
    caplog, job_type, kwargs, handlers_at_run, message, exception_class
):
    job = create_job(job_type, **kwargs)

    with override_settings(
        CRON_TOOLS={"HANDLERS": handlers_at_run, "EXECUTOR": "sequential"}
    ):
        run = run_job(caplog)

    started, failed = library_records(caplog)
    assert started.levelno == logging.INFO
    assert (failed.levelno, failed.message) == (
        logging.ERROR,
        f"Run {run.pk} of 'fail' {message}",
    )
    assert (failed.job_id, failed.job_type, failed.run_id) == (job.pk, "fail", run.pk)
    assert isinstance(failed.exc_info[1], exception_class)


def test_library_configures_no_logging_handlers():
    create_job("echo")
    call_command("cron_tick")

    configured = {
        name: logger.handlers
        for name, logger in logging.Logger.manager.loggerDict.items()
        if name.split(".")[0] == "django_cron_tools"
        and isinstance(logger, logging.Logger)
        and (logger.handlers or not logger.propagate)
    }
    assert configured == {}
