from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone as django_timezone

from django_cron_tools.models import Job, JobRun, Worker
from django_cron_tools.retention import run_retention

HANDLERS = {"echo": "tests.handlers.echo"}

NOW = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
# NOW minus the 30 days of RUN_RETENTION_DAYS.
CUTOFF = datetime(2026, 5, 2, 12, tzinfo=timezone.utc)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("thirty_days"),
]


@pytest.fixture
def thirty_days():
    with override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, "RUN_RETENTION_DAYS": 30}):
        yield


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def create_run(created_at, status, finished_at=None, job=None):
    with time_machine.travel(created_at, tick=False):
        return JobRun.objects.create(
            job=job,
            job_type="echo",
            kwargs={},
            status=status,
            trigger=JobRun.Trigger.SCHEDULE,
            finished_at=finished_at,
        )


def create_job(updated_at, **fields):
    with time_machine.travel(updated_at, tick=False):
        return Job.objects.create(job_type="echo", **fields)


def concluded_job(updated_at):
    """A one-shot job whose only occurrence has been claimed (SPEC §6.5)."""
    job = create_job(updated_at, run_at=updated_at)
    # update() leaves updated_at alone, as the claim does.
    Job.objects.filter(pk=job.pk).update(next_run_at=None)
    return job


def finished_run(job, finished_at):
    return create_run(
        finished_at, JobRun.Status.SUCCEEDED, finished_at=finished_at, job=job
    )


def create_worker(last_seen_at):
    return Worker.objects.create(
        hostname="host",
        pid=1,
        executor="thread",
        started_at=utc(2026, 1, 1),
        last_seen_at=last_seen_at,
    )


def exists(obj):
    return type(obj).objects.filter(pk=obj.pk).exists()


@pytest.mark.parametrize(
    "status",
    [JobRun.Status.SUCCEEDED, JobRun.Status.FAILED, JobRun.Status.SKIPPED],
)
def test_terminal_run_that_finished_before_the_cutoff_is_deleted(status):
    old = create_run(utc(2026, 4, 1), status, finished_at=utc(2026, 5, 2, 11, 59))
    at_cutoff = create_run(utc(2026, 4, 1), status, finished_at=CUTOFF)

    run_retention(now=NOW)

    assert not exists(old)
    assert exists(at_cutoff)


def test_pending_run_created_before_the_cutoff_is_deleted():
    old = create_run(utc(2026, 5, 2, 11, 59), JobRun.Status.PENDING)
    at_cutoff = create_run(CUTOFF, JobRun.Status.PENDING)

    run_retention(now=NOW)

    assert not exists(old)
    assert exists(at_cutoff)


def test_running_run_is_never_deleted():
    running = create_run(utc(2025, 1, 1), JobRun.Status.RUNNING)

    run_retention(now=NOW)

    assert exists(running)


def test_concluded_job_whose_last_run_finished_before_the_cutoff_is_deleted():
    job = concluded_job(utc(2026, 4, 1))
    finished_run(job, utc(2026, 4, 1))
    finished_run(job, utc(2026, 5, 2, 11, 59))

    run_retention(now=NOW)

    assert not exists(job)


def test_concluded_job_whose_last_run_finished_after_the_cutoff_is_kept():
    job = concluded_job(utc(2026, 4, 1))
    finished_run(job, utc(2026, 4, 1))
    finished_run(job, utc(2026, 5, 20))

    run_retention(now=NOW)

    assert exists(job)


@pytest.mark.parametrize("status", [JobRun.Status.PENDING, JobRun.Status.RUNNING])
def test_concluded_job_with_a_pending_or_running_run_is_kept(status):
    job = concluded_job(utc(2026, 4, 1))
    finished_run(job, utc(2026, 4, 1))
    create_run(CUTOFF, status, job=job)

    run_retention(now=NOW)

    assert exists(job)


def test_concluded_job_without_runs_is_deleted_by_its_updated_at():
    old = concluded_job(utc(2026, 5, 2, 11, 59))
    at_cutoff = concluded_job(CUTOFF)

    run_retention(now=NOW)

    assert not exists(old)
    assert exists(at_cutoff)


def test_concluded_job_edited_after_its_last_run_is_deleted_by_the_run():
    job = concluded_job(utc(2026, 4, 1))
    finished_run(job, utc(2026, 4, 1))
    with time_machine.travel(utc(2026, 5, 20), tick=False):
        job.refresh_from_db()
        job.name = "Renamed after it ran"
        job.save()

    run_retention(now=NOW)

    assert not exists(job)


def test_recurring_job_is_never_deleted():
    job = create_job(utc(2025, 1, 1), cron_expression="0 3 * * *")
    Job.objects.filter(pk=job.pk).update(enabled=False, next_run_at=None)
    finished_run(job, utc(2025, 1, 1))

    run_retention(now=NOW)

    assert exists(job)


def test_one_shot_job_that_is_not_concluded_is_never_deleted():
    never_ran = create_job(utc(2025, 1, 1), run_at=utc(2025, 1, 1), enabled=False)
    awaiting_retry = create_job(utc(2025, 1, 1), run_at=utc(2025, 1, 1))
    finished_run(awaiting_retry, utc(2025, 1, 1))

    run_retention(now=NOW)

    assert exists(never_ran)
    assert exists(awaiting_retry)


def test_worker_last_seen_more_than_24_hours_ago_is_deleted():
    dead = create_worker(last_seen_at=utc(2026, 5, 31, 11, 59, 59))
    seen_24_hours_ago = create_worker(last_seen_at=utc(2026, 5, 31, 12))

    run_retention(now=NOW)

    assert not exists(dead)
    assert exists(seen_24_hours_ago)


def test_worker_alive_by_the_clock_is_kept_whatever_now():
    # A now days ahead of the clock, as a test may inject.
    alive = create_worker(last_seen_at=django_timezone.now())

    run_retention(now=django_timezone.now() + timedelta(days=2))

    assert exists(alive)


@override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, "RUN_RETENTION_DAYS": 7})
def test_cutoff_is_run_retention_days_before_now():
    eight_days_old = create_run(
        utc(2026, 5, 24), JobRun.Status.SUCCEEDED, finished_at=utc(2026, 5, 24)
    )
    six_days_old = create_run(
        utc(2026, 5, 26), JobRun.Status.SUCCEEDED, finished_at=utc(2026, 5, 26)
    )

    run_retention(now=NOW)

    assert not exists(eight_days_old)
    assert exists(six_days_old)


@pytest.mark.parametrize(
    "create_expired",
    [
        lambda: finished_run(None, utc(2026, 4, 1)),
        lambda: concluded_job(utc(2026, 4, 1)),
        lambda: create_worker(last_seen_at=utc(2026, 4, 1)),
    ],
    ids=["run", "job", "worker"],
)
def test_rows_are_deleted_in_batches(create_expired):
    expired = [create_expired() for _ in range(5)]
    table = type(expired[0])._meta.db_table

    with CaptureQueriesContext(connection) as queries:
        run_retention(now=NOW, batch_size=2)

    deletes = [q for q in queries if q["sql"].startswith(f'DELETE FROM "{table}"')]
    assert len(deletes) == 3
    assert not any(exists(obj) for obj in expired)


@override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, "RUN_RETENTION_DAYS": None})
def test_retention_set_to_none_deletes_nothing():
    job = concluded_job(utc(2020, 1, 1))
    run = finished_run(job, utc(2020, 1, 1))
    pending = create_run(utc(2020, 1, 1), JobRun.Status.PENDING)
    worker = create_worker(last_seen_at=utc(2020, 1, 1))

    run_retention(now=NOW)

    assert exists(job)
    assert exists(run)
    assert exists(pending)
    assert exists(worker)
