import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django import db
from django.core.management import call_command
from django.db import connection, connections
from django.test import override_settings

from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs
from tests import handlers

HANDLERS = {
    "in_main_thread": "tests.handlers.in_main_thread",
    "sequential_in_main_thread": {
        "handler": "tests.handlers.in_main_thread",
        "executor": "sequential",
    },
    "threaded_in_main_thread": {
        "handler": "tests.handlers.in_main_thread",
        "executor": "thread",
    },
    "sequential_statuses_of_all_runs": {
        "handler": "tests.handlers.statuses_of_all_runs",
        "executor": "sequential",
    },
    "remember_connection": "tests.handlers.remember_connection",
    "delete_own_run": "tests.handlers.delete_own_run",
    "wait_at_gate": "tests.handlers.wait_at_gate",
    "threaded_wait_at_gate": {
        "handler": "tests.handlers.wait_at_gate",
        "executor": "thread",
    },
    "sequential_wait_at_gate": {
        "handler": "tests.handlers.wait_at_gate",
        "executor": "sequential",
    },
}

NOW = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)


def threaded(test):
    """Run ``test`` on PostgreSQL only, outside a transaction.

    Thread runs use their own connections, so they cannot see the test's
    transaction, and they write concurrently, which SQLite does not support
    (SPEC §13.2).
    """
    test = pytest.mark.django_db(transaction=True)(test)
    return pytest.mark.skipif(
        connection.vendor != "postgresql", reason="Thread runs need PostgreSQL."
    )(test)


@pytest.fixture
def gate(monkeypatch):
    gate = handlers.Gate()
    monkeypatch.setattr(handlers, "gate", gate)
    yield gate
    gate.open()


@pytest.fixture
def connections_used(monkeypatch):
    used = []
    monkeypatch.setattr(handlers, "connections_used", used)
    return used


def cron_tools(**settings):
    return override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, **settings})


def due_jobs(job_type, count=1, **kwargs):
    return [
        Job.objects.create(job_type=job_type, run_at=NOW, kwargs=kwargs)
        for _ in range(count)
    ]


def run_due_jobs_in_background():
    """Start a pass in another thread; return the future of its runs."""

    def run_pass():
        try:
            return run_due_jobs(now=NOW)
        finally:
            connections.close_all()

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(run_pass)
    pool.shutdown(wait=False)
    return future


def eventually(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "The condition never held."
        time.sleep(0.01)


def run_due_jobs_until_gate_holds(gate, waiting):
    """Run a pass until ``waiting`` runs wait at ``gate``, then open it.

    Return how many runs had been claimed by then, and the runs of the pass.
    """
    pass_ = run_due_jobs_in_background()
    eventually(lambda: gate.waiting == waiting)
    # Give a pass that ignores its capacity the time to claim more.
    time.sleep(0.1)
    claimed = JobRun.objects.exclude(status=JobRun.Status.PENDING).count()
    gate.open()
    return claimed, pass_.result(timeout=10)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "executor, job_type",
    [
        pytest.param("sequential", "in_main_thread", id="global executor"),
        pytest.param("thread", "sequential_in_main_thread", id="handler executor"),
    ],
)
def test_sequential_run_executes_in_the_main_thread(executor, job_type):
    with cron_tools(EXECUTOR=executor):
        due_jobs(job_type)
        [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result is True


@pytest.mark.django_db
@pytest.mark.parametrize("executor", ["sequential", "thread"])
def test_nothing_is_claimed_while_a_sequential_run_executes(executor):
    with cron_tools(EXECUTOR=executor, MAX_WORKERS=4):
        due_jobs("sequential_statuses_of_all_runs", count=2)
        runs = run_due_jobs(now=NOW)

    assert [run.result for run in runs] == [
        ["running"],
        ["succeeded", "running"],
    ]


@threaded
@pytest.mark.parametrize(
    "executor, job_type",
    [
        pytest.param("thread", "in_main_thread", id="global executor"),
        pytest.param("sequential", "threaded_in_main_thread", id="handler executor"),
    ],
)
def test_thread_run_executes_outside_the_main_thread(executor, job_type):
    with cron_tools(EXECUTOR=executor):
        due_jobs(job_type)
        [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result is False


@threaded
@pytest.mark.parametrize(
    "executor, job_type, capacity",
    [
        pytest.param("thread", "wait_at_gate", 3, id="thread executor"),
        # MAX_WORKERS is forced to 1 when the global executor is sequential.
        pytest.param("sequential", "threaded_wait_at_gate", 1, id="sequential"),
    ],
)
def test_thread_runs_proceed_concurrently_up_to_capacity(
    gate, executor, job_type, capacity
):
    with cron_tools(EXECUTOR=executor, MAX_WORKERS=3):
        due_jobs(job_type, count=5)
        claimed, runs = run_due_jobs_until_gate_holds(gate, waiting=capacity)

    assert claimed == capacity
    assert gate.most_waiting == capacity
    assert [run.status for run in runs] == [JobRun.Status.SUCCEEDED] * 5


@threaded
@cron_tools(EXECUTOR="thread", MAX_WORKERS=2)
def test_sequential_run_counts_against_the_capacity_of_thread_runs(gate):
    due_jobs("wait_at_gate", count=2)
    due_jobs("sequential_wait_at_gate")

    claimed, runs = run_due_jobs_until_gate_holds(gate, waiting=2)

    assert claimed == 2
    assert gate.most_waiting == 2
    assert [run.status for run in runs] == [JobRun.Status.SUCCEEDED] * 3


@threaded
@cron_tools(EXECUTOR="thread", MAX_WORKERS=2)
def test_manual_runs_are_claimed_only_up_to_free_capacity(gate):
    job = Job.objects.create(
        job_type="wait_at_gate", run_at=NOW + timedelta(days=1), allow_overlap=True
    )
    for _ in range(3):
        job.run_now()

    claimed, runs = run_due_jobs_until_gate_holds(gate, waiting=2)

    assert claimed == 2
    assert gate.most_waiting == 2
    assert [run.status for run in runs] == [JobRun.Status.SUCCEEDED] * 3


@threaded
@cron_tools(EXECUTOR="thread", MAX_WORKERS=1)
def test_thread_run_closes_old_connections_before_it_starts(
    monkeypatch, connections_used
):
    handlers_run_before_each_call = []
    close_old_connections = db.close_old_connections

    def spy():
        handlers_run_before_each_call.append(len(connections_used))
        close_old_connections()

    monkeypatch.setattr(db, "close_old_connections", spy)
    due_jobs("remember_connection", count=2)

    run_due_jobs(now=NOW)

    assert handlers_run_before_each_call == [0, 1]


@threaded
@cron_tools(EXECUTOR="thread", MAX_WORKERS=2)
def test_thread_run_closes_its_connection_when_done(connections_used):
    due_jobs("remember_connection", count=2)

    run_due_jobs(now=NOW)

    assert [used.connection for used in connections_used] == [None, None]


@threaded
@cron_tools(EXECUTOR="thread")
def test_cron_tick_executes_runs_with_their_executors_and_waits_for_them():
    with time_machine.travel(NOW, tick=False):
        [threaded_job] = due_jobs("in_main_thread", delay=0.2)
        [sequential_job] = due_jobs("sequential_in_main_thread")

        call_command("cron_tick")

    threaded_run = threaded_job.runs.get()
    sequential_run = sequential_job.runs.get()
    assert (threaded_run.status, threaded_run.result) == ("succeeded", False)
    assert (sequential_run.status, sequential_run.result) == ("succeeded", True)


@threaded
@cron_tools(EXECUTOR="thread")
@pytest.mark.executor_errors
def test_thread_run_whose_outcome_cannot_be_recorded_is_logged(caplog):
    due_jobs("delete_own_run")

    with caplog.at_level(logging.ERROR, logger="django_cron_tools"):
        [run] = run_due_jobs(now=NOW)

    [record] = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert record.run_id == run.pk
    assert record.exc_info is not None
