import logging
from datetime import datetime, timezone

import pytest
import time_machine
from django.test import override_settings

from django_cron_tools import signals
from django_cron_tools.exceptions import HandlerNotRegistered, InvalidKwargs
from django_cron_tools.execution import execute_run
from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs
from tests.handlers import Opaque

HANDLERS = {
    "echo": "tests.handlers.echo",
    "opaque": "tests.handlers.opaque",
    "fail": "tests.handlers.fail",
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


@pytest.fixture
def received():
    """Every signal sent, with its arguments and the run's status in the database."""
    sent = []

    def receiver(signal, sender, **kwargs):
        recorded = JobRun.objects.get(pk=kwargs["run"].pk)
        sent.append(
            {
                "signal": signal,
                "sender": sender,
                "recorded_status": recorded.status,
                **kwargs,
            }
        )

    all_signals = (signals.job_started, signals.job_succeeded, signals.job_failed)
    for signal in all_signals:
        signal.connect(receiver)
    yield sent
    for signal in all_signals:
        signal.disconnect(receiver)


def at(hour, minute=0):
    return datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)


def create_job(job_type, **kwargs):
    with time_machine.travel(at(10), tick=False):
        return Job.objects.create(job_type=job_type, run_at=at(10), kwargs=kwargs)


def run_job():
    [run] = run_due_jobs(now=at(10, 5))
    return run


def test_successful_run_sends_started_then_succeeded_with_the_result(received):
    job = create_job("echo", greeting="hi")

    run = run_job()

    assert received == [
        {
            "signal": signals.job_started,
            "sender": JobRun,
            "recorded_status": JobRun.Status.RUNNING,
            "job": job,
            "run": run,
        },
        {
            "signal": signals.job_succeeded,
            "sender": JobRun,
            "recorded_status": JobRun.Status.SUCCEEDED,
            "job": job,
            "run": run,
            "result": {"greeting": "hi"},
        },
    ]


def test_succeeded_carries_the_handler_return_value_rather_than_what_was_stored(
    received,
):
    create_job("opaque")

    run = run_job()

    run.refresh_from_db()
    assert run.result == "<Opaque>"
    assert isinstance(received[-1]["result"], Opaque)


def test_handler_exception_sends_started_then_failed_with_that_exception(received):
    job = create_job("fail", message="boom")

    run = run_job()

    started, failed = received
    assert (started["signal"], started["job"], started["run"]) == (
        signals.job_started,
        job,
        run,
    )
    exception = failed.pop("exception")
    assert failed == {
        "signal": signals.job_failed,
        "sender": JobRun,
        "recorded_status": JobRun.Status.FAILED,
        "job": job,
        "run": run,
    }
    assert (type(exception), str(exception)) == (ValueError, "boom")


def test_unregistered_job_type_sends_only_failed_with_handler_not_registered(
    received,
):
    job = create_job("echo")

    with override_settings(CRON_TOOLS={"HANDLERS": {}, "EXECUTOR": "sequential"}):
        run = run_job()

    [failed] = received
    assert (failed["signal"], failed["job"], failed["run"]) == (
        signals.job_failed,
        job,
        run,
    )
    assert failed["recorded_status"] == JobRun.Status.FAILED
    assert isinstance(failed["exception"], HandlerNotRegistered)


def test_rejected_kwargs_send_only_failed_with_invalid_kwargs(received):
    job = create_job("countdown", days=1)
    # QuerySet.update() bypasses the validation of Job.save() (SPEC §5.4).
    Job.objects.filter(pk=job.pk).update(kwargs={"days": -1})

    run = run_job()

    [failed] = received
    assert (failed["signal"], failed["job"], failed["run"]) == (
        signals.job_failed,
        job,
        run,
    )
    assert failed["recorded_status"] == JobRun.Status.FAILED
    assert isinstance(failed["exception"], InvalidKwargs)
    assert str(failed["exception"]) == "days must not be negative"


def test_ad_hoc_run_sends_none_as_job(received):
    # The shape of a `cron_run <job_type>` run (SPEC §8.3).
    run = JobRun.objects.create(
        job=None,
        job_type="echo",
        kwargs={"a": 1},
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
    )

    execute_run(run)

    assert [(sent["signal"], sent["job"]) for sent in received] == [
        (signals.job_started, None),
        (signals.job_succeeded, None),
    ]


class ReceiverError(Exception):
    pass


@pytest.fixture
def raising_receiver(request):
    signal = request.param

    def receiver(**kwargs):
        raise ReceiverError("receiver broke")

    signal.connect(receiver)
    yield signal
    signal.disconnect(receiver)


@pytest.mark.parametrize(
    "raising_receiver, job_type, kwargs, status, result",
    [
        (signals.job_started, "echo", {"a": 1}, JobRun.Status.SUCCEEDED, {"a": 1}),
        (signals.job_succeeded, "echo", {"a": 1}, JobRun.Status.SUCCEEDED, {"a": 1}),
        (signals.job_failed, "fail", {"message": "x"}, JobRun.Status.FAILED, None),
    ],
    indirect=["raising_receiver"],
    ids=["job_started", "job_succeeded", "job_failed"],
)
def test_raising_receiver_is_logged_and_does_not_change_the_outcome(
    raising_receiver, received, caplog, job_type, kwargs, status, result
):
    create_job(job_type, **kwargs)

    run = run_job()

    run.refresh_from_db()
    assert (run.status, run.result) == (status, result)
    assert [sent["signal"] for sent in received].count(raising_receiver) == 1
    [record] = [r for r in caplog.records if r.name == "django.dispatch"]
    assert record.levelno == logging.ERROR
    assert isinstance(record.exc_info[1], ReceiverError)
