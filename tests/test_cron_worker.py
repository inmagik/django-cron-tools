"""cron_worker, the long-running scheduler (SPEC §7.1, §7.5, §8.1).

The command runs in a process of its own. The polls of its loop, which take
an injectable ``now``, are also tested in this process.
"""

import os
import signal
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from django.utils import timezone as django_timezone

from django_cron_tools.executors import Executors
from django_cron_tools.models import Job, JobRun, Worker
from django_cron_tools.scheduler import run_due_jobs
from django_cron_tools.worker import WorkerLoop

HANDLERS = {
    "echo": "tests.handlers.echo",
    "wait_for_release": "tests.process_handlers.wait_for_release",
    "sleep": "tests.process_handlers.sleep",
    "survive_sigterm": "tests.process_handlers.survive_sigterm",
    "missing_module": "tests.no_such_module.handler",
}

# Short intervals, so that the worker polls, beats and stops fast.
FAST = {
    "POLL_INTERVAL": 0.05,
    "HEARTBEAT_INTERVAL": 0.05,
    "SHUTDOWN_GRACE": 10,
    "KILL_GRACE": 10,
}

# Seconds to wait for something that the test expects to happen.
TIMEOUT = 30

PAST = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)


pytestmark = pytest.mark.usefixtures("cron_tools")


@pytest.fixture
def cron_tools(child_processes):
    """Set CRON_TOOLS, here and in the worker, with ``cron_tools(**settings)``."""

    def set_cron_tools(**settings):
        child_processes({"HANDLERS": HANDLERS, **FAST, **settings})

    set_cron_tools()
    return set_cron_tools


@pytest.fixture
def start_worker(start_command):
    return lambda: start_command("cron_worker")


def wait_until(condition):
    deadline = time.monotonic() + TIMEOUT
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("The condition did not become true.")
        time.sleep(0.01)


def ended(run):
    run.refresh_from_db()
    return run.status not in (JobRun.Status.PENDING, JobRun.Status.RUNNING)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until_runs(job, count):
    """Wait until ``count`` runs of ``job`` have ended; return them, oldest first."""
    runs = job.runs.order_by("pk")
    wait_until(lambda: runs.exclude(status=JobRun.Status.RUNNING).count() >= count)
    return list(runs)


@pytest.mark.parametrize(
    "signum",
    [
        pytest.param(signal.SIGTERM, id="SIGTERM"),
        pytest.param(signal.SIGINT, id="SIGINT"),
    ],
)
def test_worker_runs_jobs_until_a_stop_signal_then_stops_cleanly(
    cron_tools, start_worker, signum
):
    # The signal must wake the worker up: it would not poll again in time.
    cron_tools(POLL_INTERVAL=600)
    job = Job.objects.create(job_type="echo", run_at=PAST, kwargs={"due": True})
    manual = Job.objects.create(
        job_type="echo", cron_expression="0 3 * * *", kwargs={"manual": True}
    ).run_now()

    worker = start_worker()
    [run] = wait_until_runs(job, 1)
    wait_until(lambda: ended(manual))
    row = Worker.objects.get(pid=worker.pid)
    # The heartbeat keeps the worker alive.
    wait_until(lambda: Worker.objects.get(pk=row.pk).last_seen_at > row.started_at)

    assert worker.stop(signum) == 0, worker.output()
    assert (run.status, run.result) == (JobRun.Status.SUCCEEDED, {"due": True})
    assert (manual.status, manual.result) == (JobRun.Status.SUCCEEDED, {"manual": True})
    assert run.worker_id == manual.worker_id == row.pk
    row.refresh_from_db()
    assert row.stopped_at is not None


def test_worker_polls_for_abandoned_runs_and_new_work(start_worker):
    first = Job.objects.create(job_type="echo", run_at=PAST)
    worker = start_worker()
    wait_until_runs(first, 1)

    abandoned = JobRun.objects.create(
        job_type="echo",
        kwargs={},
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
    )
    second = Job.objects.create(job_type="echo", run_at=PAST)
    wait_until(lambda: ended(abandoned))
    [run] = wait_until_runs(second, 1)

    assert worker.stop() == 0, worker.output()
    assert abandoned.failure_reason == JobRun.FailureReason.ABANDONED
    assert run.status == JobRun.Status.SUCCEEDED


def test_worker_logs_handlers_that_cannot_be_imported_and_runs_the_others(
    start_worker,
):
    job = Job.objects.create(job_type="echo", run_at=PAST)

    worker = start_worker()
    [run] = wait_until_runs(job, 1)

    assert worker.stop() == 0
    assert run.status == JobRun.Status.SUCCEEDED
    assert (
        "Cannot import handler 'tests.no_such_module.handler' of job type "
        "'missing_module'." in worker.output()
    )


# Shutdown (SPEC §7.5)


def test_shutdown_waits_for_runs_that_end_within_the_grace_and_claims_nothing_new(
    cron_tools, start_worker, tmp_path
):
    cron_tools(MAX_WORKERS=1)
    in_flight = Job.objects.create(
        job_type="wait_for_release", run_at=PAST, kwargs={"directory": str(tmp_path)}
    )
    # Due too, but the run in flight takes the worker's only slot.
    waiting = Job.objects.create(job_type="echo", run_at=PAST)

    worker = start_worker()
    wait_until(lambda: any(tmp_path.glob("started-*")))
    worker.process.send_signal(signal.SIGTERM)
    (tmp_path / "release").touch()

    assert worker.wait() == 0, worker.output()
    [run] = in_flight.runs.all()
    assert run.status == JobRun.Status.SUCCEEDED
    assert not waiting.runs.exists()


def test_sequential_run_still_executing_after_the_grace_ends_before_the_shutdown(
    cron_tools, start_worker, signals_sent
):
    cron_tools(EXECUTOR="sequential", SHUTDOWN_GRACE=0.2)
    job = Job.objects.create(job_type="sleep", run_at=PAST, kwargs={"seconds": 2})

    worker = start_worker()
    wait_until(lambda: signals_sent() != [])  # job_started

    assert worker.stop() == 0, worker.output()
    [run] = job.runs.all()
    row = Worker.objects.get(pid=worker.pid)
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.finished_at <= row.stopped_at
    assert signals_sent() == [
        ("job_started", worker.pid, run.pk, None),
        ("job_succeeded", worker.pid, run.pk, None),
    ]


def test_sequential_run_of_a_worker_killed_while_stopping_is_found_abandoned(
    cron_tools, start_worker, signals_sent
):
    cron_tools(EXECUTOR="sequential", SHUTDOWN_GRACE=0.2, WORKER_TIMEOUT=1)
    job = Job.objects.create(job_type="sleep", run_at=PAST, kwargs={"seconds": 60})
    worker = start_worker()
    wait_until(lambda: signals_sent() != [])  # job_started

    # As a process manager does when the worker outlives its grace period.
    worker.process.send_signal(signal.SIGTERM)
    assert worker.stop(signal.SIGKILL) == -signal.SIGKILL
    time.sleep(1.5)  # WORKER_TIMEOUT
    run_due_jobs()

    [run] = job.runs.all()
    assert (run.status, run.failure_reason) == (
        JobRun.Status.FAILED,
        JobRun.FailureReason.ABANDONED,
    )


@pytest.mark.parametrize("executor", ["thread", "process"])
def test_runs_still_executing_after_the_grace_are_interrupted(
    cron_tools, start_worker, signals_sent, executor
):
    cron_tools(EXECUTOR=executor, SHUTDOWN_GRACE=0.2)
    job = Job.objects.create(
        job_type="sleep",
        run_at=PAST,
        kwargs={"seconds": 60},
        max_retries=1,
        retry_delay=60,
    )

    worker = start_worker()
    wait_until(lambda: signals_sent() != [])  # job_started

    assert worker.stop() == 0, worker.output()
    [run] = job.runs.all()
    row = Worker.objects.get(pid=worker.pid)
    assert (run.status, run.failure_reason, run.error) == (
        JobRun.Status.FAILED,
        JobRun.FailureReason.INTERRUPTED,
        f"RunInterrupted: Worker {row.pk} shut down before the run completed.",
    )
    assert run.finished_at <= row.stopped_at
    assert not alive(run.pid)  # the worker's child, or the worker
    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_failed", worker.pid, run.pk, "RunInterrupted"),
    ]
    job.refresh_from_db()
    assert job.retry_count == 1
    assert job.next_run_at == run.finished_at + timedelta(seconds=60)


def test_shutdown_kills_a_child_that_survives_sigterm_after_the_kill_grace(
    cron_tools, start_worker, signals_sent, tmp_path
):
    cron_tools(EXECUTOR="process", SHUTDOWN_GRACE=0.2, KILL_GRACE=0.5)
    marker = tmp_path / "sigterm"
    job = Job.objects.create(
        job_type="survive_sigterm",
        run_at=PAST,
        kwargs={"marker": str(marker), "seconds": 60},
    )

    worker = start_worker()
    wait_until(lambda: signals_sent() != [])  # job_started
    stopping = time.monotonic()

    assert worker.stop() == 0, worker.output()
    assert time.monotonic() - stopping >= 0.2 + 0.5
    assert marker.read_text() == "SIGTERM"
    [run] = job.runs.all()
    assert (run.status, run.failure_reason) == (
        JobRun.Status.FAILED,
        JobRun.FailureReason.INTERRUPTED,
    )
    assert not alive(run.pid)


# One poll of the loop, in this process


@contextmanager
def worker_loop():
    now = django_timezone.now()
    worker = Worker.objects.create(
        hostname="host", pid=4242, executor="thread", started_at=now, last_seen_at=now
    )
    with Executors() as executors:
        yield WorkerLoop(worker, executors)


def test_poll_claims_manual_runs_then_due_jobs_up_to_the_free_capacity(
    cron_tools, tmp_path
):
    cron_tools(EXECUTOR="process", MAX_WORKERS=2)
    kwargs = {"directory": str(tmp_path)}
    first, second = (
        Job.objects.create(
            job_type="wait_for_release",
            run_at=PAST + timedelta(minutes=minutes),
            kwargs=kwargs,
        )
        for minutes in (0, 1)
    )
    manual = Job.objects.create(
        job_type="wait_for_release", cron_expression="0 3 * * *", kwargs=kwargs
    ).run_now()

    with worker_loop() as loop:
        try:
            loop.poll()
        finally:
            (tmp_path / "release").touch()

    manual.refresh_from_db()
    assert manual.status == JobRun.Status.SUCCEEDED
    assert [run.status for run in first.runs.all()] == [JobRun.Status.SUCCEEDED]
    assert not second.runs.exists()
    second.refresh_from_db()
    assert second.next_run_at == second.run_at


def old_run(now):
    """A run that ended long enough before ``now`` for retention to delete it."""
    return JobRun.objects.create(
        job_type="echo",
        kwargs={},
        status=JobRun.Status.SUCCEEDED,
        trigger=JobRun.Trigger.MANUAL,
        finished_at=now - timedelta(days=31),
    )


def test_poll_runs_retention_when_an_hour_has_passed_since_the_last_time(cron_tools):
    cron_tools(EXECUTOR="sequential", RUN_RETENTION_DAYS=30)
    now = django_timezone.now()
    first = old_run(now)

    with worker_loop() as loop:
        loop.poll(now=now)
        assert not JobRun.objects.filter(pk=first.pk).exists()

        second = old_run(now)
        loop.poll(now=now + timedelta(minutes=59))
        assert JobRun.objects.filter(pk=second.pk).exists()

        loop.poll(now=now + timedelta(minutes=60))
        assert not JobRun.objects.filter(pk=second.pk).exists()
