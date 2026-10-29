import logging
import os
from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django.test import override_settings
from django.utils import timezone as django_timezone

from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs
from tests import handlers as test_handlers

HANDLERS = {
    "echo": "tests.handlers.echo",
    "nothing": "tests.handlers.nothing",
    "fixed_datetime": "tests.handlers.fixed_datetime",
    "opaque": "tests.handlers.opaque",
    "text": "tests.handlers.text",
    "not_a_number": "tests.handlers.not_a_number",
    "fail": "tests.handlers.fail",
    "unrepresentable": "tests.handlers.unrepresentable",
    "take_minutes": "tests.handlers.take_minutes",
}

# Sequential runs execute in the test's thread, so they see its transaction.
SEQUENTIAL = {"HANDLERS": HANDLERS, "EXECUTOR": "sequential"}

# Europe/Rome springs forward on 2026-03-29 and falls back on 2026-10-25.
IN_ROME = {**SEQUENTIAL, "TIME_ZONE": "Europe/Rome"}

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    with override_settings(CRON_TOOLS=SEQUENTIAL):
        yield


def at(hour, minute=0, second=0, day=1):
    return datetime(2026, 1, day, hour, minute, second, tzinfo=timezone.utc)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def create_job(created_at, **fields):
    with time_machine.travel(created_at, tick=False):
        return Job.objects.create(**fields)


def test_recurring_job_runs_when_due():
    create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")

    [run] = run_due_jobs(now=at(11, 0, 10))

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.scheduled_for == at(11)


def test_job_that_is_not_due_yet_does_not_run():
    create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")

    assert run_due_jobs(now=at(10, 59, 59)) == []


def test_run_records_how_and_where_it_was_executed():
    job = create_job(
        at(10, 0, 30),
        job_type="echo",
        cron_expression="0 * * * *",
        kwargs={"greeting": "hello"},
    )

    with time_machine.travel(at(11, 0, 10), tick=False):
        [run] = run_due_jobs()

    run.refresh_from_db()
    assert run.job == job
    assert run.job_type == "echo"
    assert run.kwargs == {"greeting": "hello"}
    assert run.trigger == JobRun.Trigger.SCHEDULE
    assert run.attempt == 1
    assert run.worker is not None
    assert run.pid == os.getpid()
    assert run.started_at == at(11, 0, 10)
    assert run.finished_at == at(11, 0, 10)


def test_worker_of_the_pass_is_stopped_when_the_pass_ends():
    create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")

    [run] = run_due_jobs(now=at(11, 0, 10))

    run.worker.refresh_from_db()
    assert run.worker.stopped_at is not None


def test_pass_with_a_now_days_ahead_of_the_clock_keeps_its_own_worker():
    # Retention runs at the pass's now, two days after the worker was last seen.
    job = Job.objects.create(job_type="echo", run_at=django_timezone.now())

    [run] = run_due_jobs(now=job.run_at + timedelta(days=2))

    assert run.status == JobRun.Status.SUCCEEDED
    run.worker.refresh_from_db()
    assert run.worker.stopped_at is not None


def test_missed_occurrences_produce_one_run_for_the_oldest():
    job = create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")

    [run] = run_due_jobs(now=at(13, 30))

    job.refresh_from_db()
    assert run.scheduled_for == at(11)
    assert job.next_run_at == at(14)


def test_second_pass_with_the_same_now_creates_no_run():
    create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")
    run_due_jobs(now=at(13, 30))

    assert run_due_jobs(now=at(13, 30)) == []


def test_due_jobs_run_in_next_run_at_order():
    hourly = create_job(at(10, 0, 30), job_type="echo", cron_expression="0 * * * *")
    half_past = create_job(
        at(10, 0, 30), job_type="echo", cron_expression="30 10 * * *"
    )

    runs = run_due_jobs(now=at(11, 5))

    assert [run.job for run in runs] == [half_past, hourly]


@pytest.fixture
def traveller():
    """Freeze the clock for ``take_minutes`` to move, at a time unrelated to ``now``."""
    with time_machine.travel(at(8, day=20), tick=False) as traveller:
        test_handlers.traveller = traveller
        yield traveller
    test_handlers.traveller = None


def test_job_claimed_after_a_long_run_moves_on_from_the_time_of_its_claim(traveller):
    slow = create_job(
        at(9, 59, 30), job_type="take_minutes", run_at=at(10), kwargs={"minutes": 6}
    )
    every_minute = create_job(
        at(9, 59, 30), job_type="echo", cron_expression="* * * * *"
    )

    runs = run_due_jobs(now=at(10, 0, 30))

    # The slow run took 6 minutes, so the job was claimed at 10:06:30.
    assert [run.job for run in runs] == [slow, every_minute]
    every_minute.refresh_from_db()
    assert every_minute.next_run_at == at(10, 7)


def test_job_with_an_invalid_stored_cron_expression_is_left_unscheduled(caplog):
    broken = create_job(at(9), job_type="echo", cron_expression="0 10 * * *")
    # update() bypasses the validation of save().
    Job.objects.filter(pk=broken.pk).update(cron_expression="0 10 * *")
    other = create_job(at(9), job_type="echo", run_at=at(10, 0, 1))

    with caplog.at_level(logging.ERROR, logger="django_cron_tools"):
        runs = run_due_jobs(now=at(10, 5))
        assert run_due_jobs(now=at(10, 6)) == []

    assert [(run.job, run.status) for run in runs] == [(other, JobRun.Status.SUCCEEDED)]
    broken.refresh_from_db()
    assert broken.next_run_at is None
    [record] = caplog.records
    assert (record.levelno, record.job_id, record.job_type) == (
        logging.ERROR,
        broken.pk,
        "echo",
    )
    assert record.getMessage() == (
        f"Job {broken.pk} of 'echo' cannot be scheduled, and will not run "
        "until its cron expression is fixed: '0 10 * *' is not a valid cron "
        "expression."
    )


def test_disabled_job_does_not_run():
    create_job(
        at(10, 0, 30), job_type="echo", cron_expression="0 * * * *", enabled=False
    )

    assert run_due_jobs(now=at(11, 5)) == []


def occurrences_run_between(start, end):
    """Run a pass every 15 minutes from ``start`` to ``end``; return each run's occurrence."""
    runs = []
    now = start
    while now <= end:
        runs += run_due_jobs(now=now)
        now += timedelta(minutes=15)
    return [run.scheduled_for for run in runs]


@override_settings(CRON_TOOLS=IN_ROME)
def test_daily_job_skips_the_night_its_time_does_not_exist():
    create_job(utc(2026, 3, 27, 12), job_type="echo", cron_expression="30 2 * * *")

    assert occurrences_run_between(utc(2026, 3, 27, 12), utc(2026, 3, 31)) == [
        utc(2026, 3, 28, 1, 30),  # 02:30 CET
        utc(2026, 3, 30, 0, 30),  # 02:30 CEST
    ]


@override_settings(CRON_TOOLS=IN_ROME)
def test_daily_job_runs_once_on_the_night_its_time_is_repeated():
    create_job(utc(2026, 10, 23, 12), job_type="echo", cron_expression="30 2 * * *")

    assert occurrences_run_between(utc(2026, 10, 23, 12), utc(2026, 10, 27)) == [
        utc(2026, 10, 24, 0, 30),
        utc(2026, 10, 25, 0, 30),  # 02:30 CEST, and not 02:30 CET
        utc(2026, 10, 26, 1, 30),
    ]


def test_one_shot_job_in_the_past_is_due_immediately():
    create_job(at(10), job_type="echo", run_at=at(9))

    [run] = run_due_jobs(now=at(10))

    assert run.scheduled_for == at(9)


def test_one_shot_job_runs_once_and_is_kept_as_concluded():
    job = create_job(at(10), job_type="echo", run_at=at(12))
    assert run_due_jobs(now=at(11, 59)) == []

    [run] = run_due_jobs(now=at(12, 0, 5))

    job.refresh_from_db()
    assert run.scheduled_for == at(12)
    assert job.next_run_at is None
    assert run_due_jobs(now=at(13)) == []


def run_once(job_type, **kwargs):
    create_job(at(10), job_type=job_type, run_at=at(10), kwargs=kwargs)
    [run] = run_due_jobs(now=at(10))
    run.refresh_from_db()
    return run


@pytest.mark.parametrize(
    "job_type, kwargs, stored",
    [
        ("nothing", {}, None),
        ("echo", {"greeting": "hello"}, {"greeting": "hello"}),
        ("fixed_datetime", {}, "2026-01-01T00:00:00Z"),
        ("opaque", {}, "<Opaque>"),
        ("not_a_number", {}, "nan"),
    ],
)
def test_result_is_stored_as_json_or_else_as_repr(job_type, kwargs, stored):
    run = run_once(job_type, **kwargs)

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result == stored


def test_result_over_the_size_limit_is_stored_as_truncated_repr():
    with override_settings(CRON_TOOLS={**SEQUENTIAL, "RESULT_MAX_SIZE": 20}):
        run = run_once("text", length=30)

    assert run.result == "'" + "x" * 19


def test_handler_that_raises_leaves_the_run_failed_with_its_traceback():
    run = run_once("fail", message="boom")

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert run.error == "ValueError: boom"
    assert run.traceback.startswith("Traceback (most recent call last):")
    assert run.traceback.rstrip().endswith("ValueError: boom")
    assert run.finished_at is not None


def test_failing_job_does_not_stop_the_pass():
    create_job(at(10), job_type="fail", run_at=at(10), kwargs={"message": "boom"})
    create_job(at(10), job_type="echo", run_at=at(10, 0, 1))

    runs = run_due_jobs(now=at(10, 5))

    assert [run.status for run in runs] == [
        JobRun.Status.FAILED,
        JobRun.Status.SUCCEEDED,
    ]


def test_result_that_cannot_be_stored_fails_the_run_without_stopping_the_pass():
    create_job(at(10), job_type="unrepresentable", run_at=at(10))
    create_job(at(10), job_type="echo", run_at=at(10, 0, 1))

    runs = run_due_jobs(now=at(10, 5))

    assert [run.status for run in runs] == [
        JobRun.Status.FAILED,
        JobRun.Status.SUCCEEDED,
    ]
