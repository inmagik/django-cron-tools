import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django.core.management import call_command
from django.db import connection, connections
from django.test import override_settings
from django.utils import timezone as django_timezone

from django_cron_tools import signals
from django_cron_tools.exceptions import RunAbandoned
from django_cron_tools.execution import execute_run
from django_cron_tools.liveness import running_worker
from django_cron_tools.models import Job, JobRun, Worker
from tests import handlers

HANDLERS = {
    "echo": "tests.handlers.echo",
    "outlive_own_worker": "tests.handlers.outlive_own_worker",
    "wait_at_gate": "tests.handlers.wait_at_gate",
}

# Sequential runs execute in the test's thread, so they see its transaction.
SEQUENTIAL = {"HANDLERS": HANDLERS, "EXECUTOR": "sequential", "WORKER_TIMEOUT": 120}

NOW = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)

pytestmark = pytest.mark.django_db


def seconds_ago(seconds):
    return NOW - timedelta(seconds=seconds)


def create_worker(last_seen_at, stopped_at=None):
    return Worker.objects.create(
        hostname="host",
        pid=4242,
        executor="thread",
        started_at=last_seen_at,
        last_seen_at=last_seen_at,
        stopped_at=stopped_at,
    )


@override_settings(CRON_TOOLS={"WORKER_TIMEOUT": 120})
@pytest.mark.parametrize(
    "last_seen_ago, stopped, alive",
    [
        pytest.param(0, False, True, id="seen now"),
        pytest.param(120, False, True, id="seen WORKER_TIMEOUT ago"),
        pytest.param(121, False, False, id="seen longer ago"),
        pytest.param(0, True, False, id="stopped"),
    ],
)
def test_worker_is_alive_while_it_runs_and_was_seen_within_worker_timeout(
    last_seen_ago, stopped, alive
):
    worker = create_worker(
        last_seen_at=seconds_ago(last_seen_ago),
        stopped_at=NOW if stopped else None,
    )

    with time_machine.travel(NOW, tick=False):
        assert worker.is_alive is alive
        assert list(Worker.objects.alive()) == ([worker] if alive else [])


def run_of(worker, **fields):
    """A run of a daily job that ``worker`` claimed at 9:00 and is executing."""
    with time_machine.travel(seconds_ago(3600), tick=False):
        job = Job.objects.create(job_type="echo", cron_expression="0 9 * * *", **fields)
    return JobRun.objects.create(
        job=job,
        job_type="echo",
        kwargs={},
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.SCHEDULE,
        scheduled_for=seconds_ago(3600),
        next_run_at_after_claim=job.next_run_at,  # 9:00 the next day
        started_at=seconds_ago(3600),
        worker=worker,
    )


def tick():
    with time_machine.travel(NOW, tick=False):
        call_command("cron_tick")


DEAD_WORKERS = [
    pytest.param(lambda: None, id="no worker"),
    pytest.param(
        lambda: create_worker(last_seen_at=seconds_ago(60), stopped_at=seconds_ago(60)),
        id="stopped worker",
    ),
    pytest.param(
        lambda: create_worker(last_seen_at=seconds_ago(121)),
        id="worker not seen for WORKER_TIMEOUT",
    ),
]


@override_settings(CRON_TOOLS=SEQUENTIAL)
@pytest.mark.parametrize("dead_worker", DEAD_WORKERS)
def test_tick_fails_the_runs_of_dead_workers_as_abandoned(dead_worker):
    run = run_of(dead_worker())

    tick()

    run.refresh_from_db()
    assert (run.status, run.failure_reason, run.finished_at) == (
        JobRun.Status.FAILED,
        JobRun.FailureReason.ABANDONED,
        NOW,
    )


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_tick_leaves_the_runs_of_alive_workers_alone():
    run = run_of(create_worker(last_seen_at=seconds_ago(120)))

    tick()

    run.refresh_from_db()
    assert (run.status, run.finished_at) == (JobRun.Status.RUNNING, None)


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_abandoned_run_is_retried_as_any_failed_run():
    run = run_of(None, max_retries=1, retry_delay=300)

    tick()

    run.job.refresh_from_db()
    assert (run.job.retry_count, run.job.next_run_at) == (1, seconds_ago(-300))


@pytest.fixture
def received():
    """Every job_succeeded and job_failed sent, with its arguments."""
    sent = []

    def receiver(signal, sender, **kwargs):
        sent.append({"signal": signal, **kwargs})

    for signal in (signals.job_succeeded, signals.job_failed):
        signal.connect(receiver)
    yield sent
    for signal in (signals.job_succeeded, signals.job_failed):
        signal.disconnect(receiver)


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_tick_that_finds_an_abandoned_run_sends_job_failed_with_run_abandoned(
    received,
):
    worker = create_worker(last_seen_at=seconds_ago(121))
    run = run_of(worker)

    tick()

    [failed] = received
    assert (failed["signal"], failed["job"], failed["run"]) == (
        signals.job_failed,
        run.job,
        run,
    )
    assert isinstance(failed["exception"], RunAbandoned)
    assert str(failed["exception"]) == (
        f"Worker {worker.pk} was last seen at 2026-01-01T09:57:59+00:00."
    )


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_run_taken_for_abandoned_keeps_that_outcome_when_it_finishes(received, caplog):
    with time_machine.travel(seconds_ago(60), tick=False):
        job = Job.objects.create(job_type="outlive_own_worker", run_at=seconds_ago(60))

    with caplog.at_level(logging.WARNING, logger="django_cron_tools"):
        tick()

    run = job.runs.get()
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.getMessage() == (
        f"Run {run.pk} of 'outlive_own_worker' had already ended as failed "
        "(abandoned); the outcome succeeded is dropped."
    )
    assert (run.status, run.failure_reason, run.result) == (
        JobRun.Status.FAILED,
        JobRun.FailureReason.ABANDONED,
        None,
    )
    assert [(sent["signal"], sent["run"]) for sent in received] == [
        (signals.job_failed, run)
    ]


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_run_that_finishes_while_a_tick_marks_abandoned_runs_is_not_marked(
    received,
):
    first = run_of(None)
    second = run_of(None)

    def finish_second(sender, run, **kwargs):
        if run == first:  # the second run's process records its outcome now
            execute_run(JobRun.objects.get(pk=second.pk))

    signals.job_failed.connect(finish_second)
    try:
        tick()
    finally:
        signals.job_failed.disconnect(finish_second)

    second.refresh_from_db()
    assert second.status == JobRun.Status.SUCCEEDED
    assert [(sent["signal"], sent["run"]) for sent in received] == [
        (signals.job_failed, first),
        (signals.job_succeeded, second),
    ]


# The heartbeat thread uses its own connection, so it can only see the worker
# once the test has committed it.
@pytest.mark.django_db(transaction=True)
@override_settings(CRON_TOOLS={"HEARTBEAT_INTERVAL": 0.05})
def test_heartbeat_keeps_the_worker_seen_while_the_main_thread_is_busy():
    beats = set()
    with running_worker() as worker:
        # A long run executing in the main thread, which only watches the row.
        # Waiting for beats, rather than sleeping a fixed time, keeps a slow
        # first connection of the heartbeat thread from failing the test.
        deadline = time.monotonic() + 5
        while len(beats) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
            last_seen_at = Worker.objects.get(pk=worker.pk).last_seen_at
            if last_seen_at > worker.started_at:
                beats.add(last_seen_at)

    assert len(beats) >= 3


@pytest.mark.django_db(transaction=True)
@override_settings(CRON_TOOLS={"HEARTBEAT_INTERVAL": 0.05})
def test_worker_is_stopped_and_stops_heartbeating_when_its_process_is_done():
    with running_worker() as worker:
        pass
    worker.refresh_from_db()
    last_seen_at = worker.last_seen_at

    time.sleep(0.2)

    worker.refresh_from_db()
    assert worker.stopped_at is not None
    assert worker.last_seen_at == last_seen_at


@pytest.fixture
def gate(monkeypatch):
    gate = handlers.Gate()
    monkeypatch.setattr(handlers, "gate", gate)
    yield gate
    gate.open()


def eventually(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "The condition never held."
        time.sleep(0.01)


def tick_in_background():
    """Start ``cron_tick`` in another thread; return its future."""

    def run_tick():
        try:
            call_command("cron_tick")
        finally:
            connections.close_all()

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(run_tick)
    pool.shutdown(wait=False)
    return future


# Two ticks write concurrently, which SQLite does not support (SPEC §13.2).
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Concurrent ticks need PostgreSQL."
)
@override_settings(
    CRON_TOOLS={
        **SEQUENTIAL,
        "HEARTBEAT_INTERVAL": 0.05,
        "WORKER_TIMEOUT": 0.5,
    }
)
def test_overlapping_tick_leaves_the_long_run_of_another_tick_alone(gate):
    job = Job.objects.create(job_type="wait_at_gate", run_at=django_timezone.now())
    first_tick = tick_in_background()
    eventually(lambda: gate.waiting == 1)
    time.sleep(1)  # the run outlasts WORKER_TIMEOUT

    call_command("cron_tick")
    gate.open()
    first_tick.result(timeout=10)

    run = job.runs.get()
    assert (run.status, run.failure_reason) == (JobRun.Status.SUCCEEDED, "")
