import logging
from datetime import datetime, timezone

import pytest
import time_machine
from django.test import override_settings

from django_cron_tools import signals
from django_cron_tools.models import Job, JobRun, Worker
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "echo": "tests.handlers.echo",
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


def at(hour, minute=0, second=0):
    return datetime(2026, 1, 1, hour, minute, second, tzinfo=timezone.utc)


def create_job(created_at, **fields):
    with time_machine.travel(created_at, tick=False):
        return Job.objects.create(**fields)


def run_in_progress(job, since):
    """A run of ``job`` that another, live worker has been executing since ``since``."""
    worker = Worker.objects.create(
        hostname="elsewhere",
        pid=4242,
        executor="thread",
        started_at=since,
        last_seen_at=since,
    )
    return JobRun.objects.create(
        job=job,
        job_type=job.job_type,
        kwargs=job.kwargs,
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.SCHEDULE,
        scheduled_for=since,
        started_at=since,
        worker=worker,
    )


def pass_at(now):
    with time_machine.travel(now, tick=False):
        # The workers of the runs in progress are alive: their heartbeats keep
        # them seen, so the pass does not take their runs for abandoned.
        Worker.objects.filter(stopped_at=None).update(last_seen_at=now)
        return run_due_jobs()


def test_scheduled_run_is_skipped_while_another_run_of_the_job_is_in_progress():
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    in_progress = run_in_progress(job, since=at(10, 25))

    [run] = pass_at(at(11, 0, 10))

    run.refresh_from_db()
    assert run.status == JobRun.Status.SKIPPED
    assert run.error == f"Run {in_progress.pk} of this job is still running."
    assert run.trigger == JobRun.Trigger.SCHEDULE
    assert run.scheduled_for == at(10)
    assert run.worker is not None
    assert run.started_at is None
    assert run.finished_at == at(11, 0, 10)
    in_progress.refresh_from_db()
    assert in_progress.status == JobRun.Status.RUNNING


def test_skipped_run_consumes_its_occurrence():
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    Job.objects.filter(pk=job.pk).update(retry_count=1)
    run_in_progress(job, since=at(10, 25))
    pass_at(at(11, 0, 10))

    job.refresh_from_db()
    assert job.next_run_at == at(12)
    assert job.retry_count == 1
    assert pass_at(at(11, 0, 10)) == []


def library_warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name.startswith("django_cron_tools")
    ]


def test_skipped_run_is_logged_as_a_warning(caplog):
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    in_progress = run_in_progress(job, since=at(10, 25))

    with caplog.at_level(logging.WARNING, logger="django_cron_tools"):
        [run] = pass_at(at(11, 0, 10))

    [record] = library_warnings(caplog)
    assert f"Run {in_progress.pk} of this job is still running." in record.getMessage()
    assert record.job_id == job.pk
    assert record.job_type == "echo"
    assert record.run_id == run.pk


@pytest.fixture
def signals_sent():
    sent = []

    def receiver(signal, sender, **kwargs):
        sent.append(signal)

    all_signals = (signals.job_started, signals.job_succeeded, signals.job_failed)
    for signal in all_signals:
        signal.connect(receiver)
    yield sent
    for signal in all_signals:
        signal.disconnect(receiver)


def test_skipped_runs_send_no_signal(signals_sent):
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    run_in_progress(job, since=at(10, 25))
    with time_machine.travel(at(10, 30), tick=False):
        job.run_now()

    runs = pass_at(at(11, 0, 10))

    assert [(run.trigger, run.status) for run in runs] == [
        (JobRun.Trigger.MANUAL, JobRun.Status.SKIPPED),
        (JobRun.Trigger.SCHEDULE, JobRun.Status.SKIPPED),
    ]
    assert signals_sent == []


def test_job_that_allows_overlap_runs_while_another_of_its_runs_is_in_progress():
    job = create_job(
        at(9, 0, 30),
        job_type="echo",
        cron_expression="0 * * * *",
        allow_overlap=True,
    )
    in_progress = run_in_progress(job, since=at(10, 25))

    [run] = pass_at(at(11, 0, 10))

    in_progress.refresh_from_db()
    assert run.status == JobRun.Status.SUCCEEDED
    assert in_progress.status == JobRun.Status.RUNNING


def test_run_in_progress_of_another_job_does_not_cause_a_skip():
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    other = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 12 * * *")
    run_in_progress(other, since=at(10, 25))

    [run] = pass_at(at(11, 0, 10))

    assert run.job == job
    assert run.status == JobRun.Status.SUCCEEDED


def test_manual_run_is_skipped_while_another_run_of_the_job_is_in_progress(caplog):
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 12 * * *")
    in_progress = run_in_progress(job, since=at(10, 25))
    with time_machine.travel(at(10, 30), tick=False):
        requested = job.run_now()

    with caplog.at_level(logging.WARNING, logger="django_cron_tools"):
        [run] = pass_at(at(10, 31))

    assert run == requested
    run.refresh_from_db()
    assert run.status == JobRun.Status.SKIPPED
    assert run.error == f"Run {in_progress.pk} of this job is still running."
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.worker is not None
    assert run.started_at is None
    assert run.finished_at == at(10, 31)
    [record] = library_warnings(caplog)
    assert record.run_id == run.pk
    assert pass_at(at(10, 32)) == []


def test_manual_run_of_a_job_that_allows_overlap_runs_while_another_is_in_progress():
    job = create_job(
        at(9, 0, 30),
        job_type="echo",
        cron_expression="0 12 * * *",
        allow_overlap=True,
    )
    run_in_progress(job, since=at(10, 25))
    with time_machine.travel(at(10, 30), tick=False):
        job.run_now()

    [run] = pass_at(at(10, 31))

    assert run.status == JobRun.Status.SUCCEEDED
