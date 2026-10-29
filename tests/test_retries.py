from datetime import datetime, timezone

import pytest
import time_machine
from django.test import override_settings

from django_cron_tools.exceptions import (
    ChildProcessFailed,
    RunAbandoned,
    RunInterrupted,
    RunTimeout,
)
from django_cron_tools.execution import record_failure
from django_cron_tools.models import Job, JobRun, Worker
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "echo": "tests.handlers.echo",
    "countdown": "tests.handlers.countdown",
    "fail": "tests.handlers.fail",
    "fail_first_attempt": "tests.handlers.fail_first_attempt",
    "edit_job_then_fail": "tests.handlers.edit_job_then_fail",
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


def pass_at(now):
    with time_machine.travel(now, tick=False):
        return run_due_jobs()


def run_now(job, requested_at):
    with time_machine.travel(requested_at, tick=False):
        return job.run_now()


def failing_hourly_job(**fields):
    """A job created at 09:00:30 that is due at 10:00 and whose handler raises."""
    return create_job(
        at(9, 0, 30),
        job_type="fail",
        kwargs={"message": "boom"},
        cron_expression="0 * * * *",
        **fields,
    )


def test_failure_with_retries_left_schedules_a_retry_after_the_delay():
    job = failing_hourly_job(max_retries=2, retry_delay=300)

    pass_at(at(10, 0, 10))

    job.refresh_from_db()
    assert job.retry_count == 1
    assert job.next_run_at == at(10, 5, 10)


def test_each_retry_is_claimed_as_a_retry_run_numbered_by_its_attempt():
    failing_hourly_job(max_retries=2, retry_delay=300)

    runs = pass_at(at(10, 0, 10)) + pass_at(at(10, 5, 10)) + pass_at(at(10, 10, 10))

    assert [(run.trigger, run.attempt, run.scheduled_for) for run in runs] == [
        (JobRun.Trigger.SCHEDULE, 1, at(10)),
        (JobRun.Trigger.RETRY, 2, at(10, 5, 10)),
        (JobRun.Trigger.RETRY, 3, at(10, 10, 10)),
    ]


def test_exhausted_retries_reset_the_count_and_leave_the_next_occurrence():
    job = failing_hourly_job(max_retries=1, retry_delay=300)
    pass_at(at(10, 0, 10))

    pass_at(at(10, 5, 10))

    job.refresh_from_db()
    assert job.retry_count == 0
    assert job.next_run_at == at(11)


def test_success_resets_the_count():
    job = create_job(
        at(9, 0, 30),
        job_type="fail_first_attempt",
        cron_expression="0 * * * *",
        max_retries=2,
        retry_delay=300,
    )
    pass_at(at(10, 0, 10))

    [retry] = pass_at(at(10, 5, 10))

    job.refresh_from_db()
    assert retry.status == JobRun.Status.SUCCEEDED
    assert job.retry_count == 0
    assert job.next_run_at == at(11)


@pytest.mark.parametrize(
    "schedule, edit, edited_next_run_at",
    [
        pytest.param(
            {"cron_expression": "0 * * * *"},
            {"cron_expression": "30 * * * *"},
            at(10, 30),
            id="recurring",
        ),
        pytest.param(
            {"run_at": at(10)},
            {"run_at": "2026-01-01T12:00:00Z"},
            at(12),
            id="one-shot",
        ),
    ],
)
def test_schedule_edited_during_the_run_cancels_the_retry(
    schedule, edit, edited_next_run_at
):
    job = create_job(
        at(9, 0, 30),
        job_type="edit_job_then_fail",
        kwargs=edit,
        max_retries=2,
        **schedule,
    )

    [run] = pass_at(at(10, 0, 10))

    job.refresh_from_db()
    assert run.status == JobRun.Status.FAILED
    assert job.retry_count == 0
    assert job.next_run_at == edited_next_run_at


def test_pending_retry_replaces_the_occurrences_that_fall_before_it():
    job = create_job(
        at(9, 59, 30),
        job_type="fail",
        kwargs={"message": "boom"},
        cron_expression="*/5 * * * *",
        max_retries=1,
        retry_delay=720,
    )

    runs = []
    for now in (at(10, 0, 10), at(10, 5, 10), at(10, 10, 10), at(10, 12, 10)):
        runs += pass_at(now)

    job.refresh_from_db()
    assert [(run.trigger, run.scheduled_for) for run in runs] == [
        (JobRun.Trigger.SCHEDULE, at(10)),
        (JobRun.Trigger.RETRY, at(10, 12, 10)),
    ]
    assert job.next_run_at == at(10, 15)


@pytest.mark.parametrize(
    "job_type, kwargs, broken, reason",
    [
        (
            "echo",
            {},
            {"job_type": "missing"},
            JobRun.FailureReason.NOT_REGISTERED,
        ),
        (
            "countdown",
            {"days": 1},
            {"kwargs": {"days": -1}},
            JobRun.FailureReason.INVALID_KWARGS,
        ),
    ],
)
def test_failure_that_is_not_retriable_ends_the_retries(
    job_type, kwargs, broken, reason
):
    job = create_job(
        at(9, 0, 30),
        job_type=job_type,
        kwargs=kwargs,
        cron_expression="0 * * * *",
        max_retries=2,
    )
    # A retry is pending. QuerySet.update() bypasses the validation of
    # Job.save() (SPEC §5.4).
    Job.objects.filter(pk=job.pk).update(retry_count=1, **broken)

    [run] = pass_at(at(10, 0, 10))

    job.refresh_from_db()
    assert (run.trigger, run.failure_reason) == (JobRun.Trigger.RETRY, reason)
    assert job.retry_count == 0
    assert job.next_run_at == at(11)


def test_failed_manual_run_is_not_retried():
    job = create_job(
        at(9), job_type="fail", kwargs={"message": "boom"}, run_at=at(9), max_retries=2
    )
    Job.objects.filter(pk=job.pk).update(next_run_at=None)  # concluded
    run_now(job, at(9, 10))

    [run] = pass_at(at(9, 30))

    job.refresh_from_db()
    assert (run.trigger, run.status) == (JobRun.Trigger.MANUAL, JobRun.Status.FAILED)
    assert job.retry_count == 0
    assert job.next_run_at is None


def test_successful_manual_run_leaves_a_pending_retry_alone():
    job = create_job(
        at(9, 0, 30), job_type="echo", cron_expression="0 * * * *", max_retries=2
    )
    Job.objects.filter(pk=job.pk).update(retry_count=1, next_run_at=at(10, 5))
    run_now(job, at(10))

    [manual] = pass_at(at(10, 1))
    [retry] = pass_at(at(10, 5, 10))

    assert manual.status == JobRun.Status.SUCCEEDED
    assert (retry.trigger, retry.attempt) == (JobRun.Trigger.RETRY, 2)


@pytest.fixture
def unfinished_runs(monkeypatch):
    """Claimed runs stay running, as if their worker died before finishing them."""
    monkeypatch.setattr("django_cron_tools.executors.execute_run", lambda run: None)


@pytest.mark.usefixtures("unfinished_runs")
@pytest.mark.parametrize(
    "reason, exception",
    [
        (JobRun.FailureReason.TIMEOUT, RunTimeout()),
        (JobRun.FailureReason.INTERRUPTED, RunInterrupted()),
        (JobRun.FailureReason.ABANDONED, RunAbandoned()),
        (
            JobRun.FailureReason.EXCEPTION,
            ChildProcessFailed("Child process exited with code 1"),
        ),
    ],
)
def test_failure_recorded_by_another_process_is_retried(reason, exception):
    job = failing_hourly_job(max_retries=1, retry_delay=300)
    [run] = pass_at(at(10, 0, 10))

    with time_machine.travel(at(10, 2), tick=False):
        record_failure(JobRun.objects.get(pk=run.pk), reason, exception)

    job.refresh_from_db()
    assert job.retry_count == 1
    assert job.next_run_at == at(10, 7)


@pytest.mark.usefixtures("unfinished_runs")
def test_run_that_outlives_its_next_occurrence_is_not_retried():
    # The skipped claim of the next occurrence moves next_run_at away from the
    # value that the claim of the run wrote.
    job = failing_hourly_job(max_retries=1)
    [run] = pass_at(at(10, 0, 10))
    # The run's worker is still executing it, and heartbeating.
    Worker.objects.filter(pk=run.worker_id).update(
        stopped_at=None, last_seen_at=at(11, 0, 10)
    )
    [skipped] = pass_at(at(11, 0, 10))

    with time_machine.travel(at(11, 30), tick=False):
        record_failure(
            JobRun.objects.get(pk=run.pk),
            JobRun.FailureReason.ABANDONED,
            RunAbandoned(),
        )

    job.refresh_from_db()
    assert skipped.status == JobRun.Status.SKIPPED
    assert job.retry_count == 0
    assert job.next_run_at == at(12)


@pytest.mark.parametrize(
    "job_type, kwargs, attempts",
    [
        pytest.param("fail", {"message": "boom"}, [1, 2, 3], id="always fails"),
        pytest.param("fail_first_attempt", {}, [1, 2], id="succeeds on attempt 2"),
    ],
)
def test_one_shot_job_runs_until_success_or_its_last_retry_then_concludes(
    job_type, kwargs, attempts
):
    job = create_job(
        at(9),
        job_type=job_type,
        kwargs=kwargs,
        run_at=at(10),
        max_retries=2,
        retry_delay=60,
    )

    runs = []
    for minute in range(6):
        runs += pass_at(at(10, minute, 30))

    job.refresh_from_db()
    assert [run.attempt for run in runs] == attempts
    assert job.is_concluded
    assert job.retry_count == 0
