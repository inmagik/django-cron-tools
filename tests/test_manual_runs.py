import os
from datetime import datetime, timezone

import pytest
import time_machine
from django.test import override_settings

from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "echo": "tests.handlers.echo",
    "request_another_run": "tests.handlers.request_another_run",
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


def test_run_now_creates_a_pending_manual_run():
    job = create_job(
        at(10), job_type="echo", cron_expression="0 * * * *", kwargs={"days": 30}
    )

    run = job.run_now()

    run.refresh_from_db()
    assert run.job == job
    assert run.status == JobRun.Status.PENDING
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.attempt == 1
    assert run.scheduled_for is None
    assert run.job_type == "echo"
    assert run.kwargs == {"days": 30}


def test_manual_run_keeps_the_kwargs_the_job_had_when_it_was_requested():
    job = create_job(
        at(10), job_type="echo", cron_expression="0 * * * *", kwargs={"tags": ["a"]}
    )
    run = job.run_now()

    job.kwargs["tags"].append("b")
    job.save()

    assert run.kwargs == {"tags": ["a"]}
    run.refresh_from_db()
    assert run.kwargs == {"tags": ["a"]}


def test_run_now_does_not_run_the_handler():
    job = create_job(at(10), job_type="echo", cron_expression="0 * * * *")

    run = job.run_now()

    run.refresh_from_db()
    assert run.status == JobRun.Status.PENDING
    assert run.started_at is None
    assert run.pid is None
    assert run.worker is None


def test_pass_claims_and_executes_a_pending_manual_run():
    job = create_job(
        at(10), job_type="echo", cron_expression="0 * * * *", kwargs={"days": 30}
    )
    requested = job.run_now()

    [run] = run_due_jobs(now=at(10, 30))

    assert run == requested
    run.refresh_from_db()
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result == {"days": 30}
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.scheduled_for is None
    assert run.worker is not None
    assert run.pid == os.getpid()
    assert run.started_at is not None


def run_now(job, requested_at):
    with time_machine.travel(requested_at, tick=False):
        return job.run_now()


def test_pass_claims_manual_runs_oldest_first_and_before_due_jobs():
    due = create_job(at(9), job_type="echo", cron_expression="0 10 * * *")
    first = create_job(at(9), job_type="echo", cron_expression="0 12 * * *")
    second = create_job(at(9), job_type="echo", cron_expression="0 12 * * *")
    run_now(second, at(10, 20))
    run_now(first, at(10, 10))
    run_now(second, at(10, 15))

    runs = run_due_jobs(now=at(10, 30))

    assert [(run.job, run.trigger) for run in runs] == [
        (first, JobRun.Trigger.MANUAL),
        (second, JobRun.Trigger.MANUAL),
        (second, JobRun.Trigger.MANUAL),
        (due, JobRun.Trigger.SCHEDULE),
    ]
    assert [run.created_at for run in runs[:3]] == [
        at(10, 10),
        at(10, 15),
        at(10, 20),
    ]


def test_pass_leaves_manual_runs_requested_after_it_started_to_the_next_pass():
    job = Job.objects.create(
        job_type="request_another_run",
        cron_expression="0 3 * * *",
        kwargs={"limit": 3},
    )
    requested = job.run_now()

    assert run_due_jobs() == [requested]
    [next_request] = job.runs.filter(status=JobRun.Status.PENDING)
    assert run_due_jobs() == [next_request]


def test_run_now_leaves_the_schedule_and_retry_count_alone():
    job = create_job(at(10), job_type="echo", cron_expression="0 12 * * *")
    Job.objects.filter(pk=job.pk).update(retry_count=1)

    job.run_now()

    job.refresh_from_db()
    assert job.next_run_at == at(12)
    assert job.retry_count == 1


def test_disabled_job_can_be_run_manually():
    job = create_job(
        at(10), job_type="echo", cron_expression="0 12 * * *", enabled=False
    )
    run_now(job, at(10, 10))

    [run] = run_due_jobs(now=at(10, 30))

    job.refresh_from_db()
    assert run.status == JobRun.Status.SUCCEEDED
    assert not job.enabled
    assert job.next_run_at == at(12)


def test_concluded_job_can_be_run_manually_and_stays_concluded():
    job = create_job(at(10), job_type="echo", run_at=at(10))
    run_due_jobs(now=at(10))
    job.refresh_from_db()
    assert job.next_run_at is None
    run_now(job, at(11))

    [run] = run_due_jobs(now=at(11))

    job.refresh_from_db()
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.trigger == JobRun.Trigger.MANUAL
    assert job.next_run_at is None


def test_manual_run_still_runs_after_its_job_is_deleted():
    job = create_job(
        at(10), job_type="echo", cron_expression="0 12 * * *", kwargs={"days": 30}
    )
    run_now(job, at(10, 10))
    job.delete()

    [run] = run_due_jobs(now=at(10, 30))

    run.refresh_from_db()
    assert run.job is None
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result == {"days": 30}
