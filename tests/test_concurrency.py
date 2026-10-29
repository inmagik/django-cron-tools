"""Claims under contention, on PostgreSQL (SPEC §1.1, §6.3, §6.8, §14).

The tests hold the row locks of the jobs, so that the scheduler passes they
start reach the same claim and wait there, then release the locks to let the
passes race for it.
"""

import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import time_machine
from django.db import connection, connections, transaction
from django.test import override_settings
from django.utils import timezone as django_timezone

from django_cron_tools import signals
from django_cron_tools.models import Job, JobRun, Worker
from django_cron_tools.scheduler import run_due_jobs

from . import handlers as test_handlers

HANDLERS = {
    "echo": "tests.handlers.echo",
    "wait_at_gate": "tests.handlers.wait_at_gate",
}

ROOT = Path(__file__).resolve().parent.parent

# Scheduler passes that race for each claim.
PASSES = 4

# Seconds to wait for something that the test expects to happen.
TIMEOUT = 30

pytestmark = [
    pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="Concurrent claims are tested on PostgreSQL (SPEC §14).",
    ),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    with override_settings(CRON_TOOLS={"HANDLERS": HANDLERS}):
        yield


def at(hour, minute=0, second=0):
    return datetime(2026, 1, 1, hour, minute, second, tzinfo=timezone.utc)


def create_job(created_at, **fields):
    with time_machine.travel(created_at, tick=False):
        return Job.objects.create(**fields)


def run_now(job, requested_at):
    with time_machine.travel(requested_at, tick=False):
        return job.run_now()


class InThread(threading.Thread):
    """Call ``function`` in a thread, which has a database connection of its own."""

    def __init__(self, function, *args, **kwargs):
        super().__init__(daemon=True)
        self.call = (function, args, kwargs)
        self.value = None
        self.exception = None

    def run(self):
        function, args, kwargs = self.call
        try:
            self.value = function(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - re-raised by result()
            self.exception = exc
        finally:
            connections.close_all()

    def result(self):
        self.join(TIMEOUT)
        assert not self.is_alive(), f"{self.call[0].__name__}() did not return."
        if self.exception is not None:
            raise self.exception
        return self.value


@pytest.fixture
def gate(monkeypatch):
    """The gate at which wait_at_gate runs wait until the test opens it."""
    gate = test_handlers.Gate()
    monkeypatch.setattr(test_handlers, "gate", gate)
    return gate


@pytest.fixture
def in_thread(gate):
    """Start a call in a thread. The test waits for every thread when it ends.

    The gate opens first, so that no thread outlives the test, even one that
    fails.
    """
    threads = []

    def start(function, *args, **kwargs):
        thread = InThread(function, *args, **kwargs)
        thread.start()
        threads.append(thread)
        return thread

    yield start
    gate.open()
    for thread in threads:
        thread.join(TIMEOUT)


@contextmanager
def rows_locked(*rows):
    """Hold a lock on each of ``rows`` until the block ends.

    A claim locks its job's row (SPEC §6.3), so claims of locked jobs wait.
    Creating a run of a locked job does not, so run_now() can still be used.
    """
    with transaction.atomic():
        for row in rows:
            type(row)._default_manager.select_for_update(no_key=True).get(pk=row.pk)
        yield


def wait_for_waiting_sessions(count):
    """Wait until ``count`` sessions on the test database wait for a lock."""
    deadline = time.monotonic() + TIMEOUT
    with connection.cursor() as cursor:
        while True:
            # Otherwise pg_stat_activity is read once per transaction.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            waiting = cursor.fetchone()[0]
            if waiting >= count:
                return
            if time.monotonic() > deadline:
                pytest.fail(f"{waiting} sessions wait for a lock, expected {count}.")
            time.sleep(0.01)


def wait_until(condition):
    deadline = time.monotonic() + TIMEOUT
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("The condition did not become true.")
        time.sleep(0.01)


def run_in_progress(job):
    """A run of ``job`` that another, live worker is executing."""
    now = django_timezone.now()
    worker = Worker.objects.create(
        hostname="elsewhere",
        pid=4242,
        executor="thread",
        started_at=now,
        last_seen_at=now,
    )
    return JobRun.objects.create(
        job=job,
        job_type=job.job_type,
        kwargs=job.kwargs,
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
        started_at=now,
        worker=worker,
    )


def statuses(job):
    return sorted(job.runs.values_list("status", flat=True))


# Due occurrences


def test_passes_in_several_threads_run_each_due_occurrence_once(in_thread):
    recurring = [
        create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
        for _ in range(10)
    ]
    one_shot = [
        create_job(at(9), job_type="echo", run_at=at(10, 30)) for _ in range(10)
    ]
    jobs = recurring + one_shot

    with rows_locked(*jobs):
        passes = [in_thread(run_due_jobs, now=at(11, 0, 10)) for _ in range(PASSES)]
        wait_for_waiting_sessions(PASSES)
    claimed = [run for scheduler_pass in passes for run in scheduler_pass.result()]

    assert sorted(run.job_id for run in claimed) == sorted(job.pk for job in jobs)
    assert sorted(
        JobRun.objects.values_list("job_id", "scheduled_for", "status")
    ) == sorted(
        [(job.pk, at(10), JobRun.Status.SUCCEEDED) for job in recurring]
        + [(job.pk, at(10, 30), JobRun.Status.SUCCEEDED) for job in one_shot]
    )


def start_tick():
    """Start ``cron_tick`` in a process of its own, on the test database."""
    database = connection.settings_dict
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "tests.subprocess_settings",
        "PYTHONPATH": str(ROOT),
        "DB_BACKEND": "postgresql",
        "POSTGRES_DB": database["NAME"],
        "POSTGRES_HOST": database["HOST"],
        "POSTGRES_PORT": str(database["PORT"]),
        "POSTGRES_USER": database["USER"],
        "POSTGRES_PASSWORD": database["PASSWORD"],
    }
    return subprocess.Popen(
        [sys.executable, "-m", "django", "cron_tick"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.fixture
def ticks():
    """Processes started by the test, killed if they outlive it."""
    processes = []
    yield processes
    for process in processes:
        if process.poll() is None:
            process.kill()
            process.wait()


def jobs_due_half_an_hour_ago():
    """Recurring and one-shot jobs for processes that claim at the real time.

    The jobs fell due half an hour ago, and the recurring ones are not due
    again for another day. Return the time they fell due, and the jobs.
    """
    due_at = (django_timezone.now() - timedelta(minutes=30)).replace(
        second=0, microsecond=0
    )
    daily = f"{due_at.minute} {due_at.hour} * * *"
    recurring = [
        create_job(
            due_at - timedelta(minutes=1), job_type="echo", cron_expression=daily
        )
        for _ in range(10)
    ]
    one_shot = [create_job(due_at, job_type="echo", run_at=due_at) for _ in range(10)]
    return due_at, recurring + one_shot


def test_ticks_in_several_processes_run_each_due_occurrence_once(ticks):
    due_at, jobs = jobs_due_half_an_hour_ago()

    with rows_locked(*jobs):
        ticks.extend(start_tick() for _ in range(PASSES))
        wait_for_waiting_sessions(PASSES)
    for tick in ticks:
        output, _ = tick.communicate(timeout=TIMEOUT)
        assert tick.returncode == 0, output

    assert sorted(
        JobRun.objects.values_list("job_id", "scheduled_for", "status")
    ) == sorted((job.pk, due_at, JobRun.Status.SUCCEEDED) for job in jobs)
    assert Worker.objects.count() == PASSES


@pytest.mark.parametrize(
    "neighbour",
    [
        pytest.param("cron_worker", id="next to a worker"),
        pytest.param("cron_tick", id="next to a tick"),
    ],
)
def test_worker_runs_each_due_occurrence_once_next_to_another_scheduler(
    child_processes, start_command, neighbour
):
    child_processes(
        {"HANDLERS": HANDLERS, "POLL_INTERVAL": 0.05, "HEARTBEAT_INTERVAL": 0.05}
    )
    due_at, jobs = jobs_due_half_an_hour_ago()

    with rows_locked(*jobs):
        worker = start_command("cron_worker")
        other = start_command(neighbour)
        wait_for_waiting_sessions(2)
    wait_until(
        lambda: (
            JobRun.objects.filter(status=JobRun.Status.SUCCEEDED).count() >= len(jobs)
        )
    )
    # The tick exits once it has run everything due; workers need a signal.
    if neighbour == "cron_tick":
        assert other.wait() == 0, other.output()
    else:
        assert other.stop() == 0, other.output()
    assert worker.stop() == 0, worker.output()

    assert sorted(
        JobRun.objects.values_list("job_id", "scheduled_for", "status")
    ) == sorted((job.pk, due_at, JobRun.Status.SUCCEEDED) for job in jobs)


# Manual runs


@pytest.fixture
def started():
    """The runs for which job_started was sent, from any thread."""
    runs = []

    def receiver(sender, run, **kwargs):
        runs.append(run.pk)

    signals.job_started.connect(receiver)
    yield runs
    signals.job_started.disconnect(receiver)


def test_passes_in_several_threads_start_a_pending_manual_run_once(in_thread, started):
    job = create_job(at(9), job_type="echo", cron_expression="0 12 * * *")
    requested = run_now(job, at(10, 10))

    with rows_locked(job):
        passes = [in_thread(run_due_jobs, now=at(10, 30)) for _ in range(PASSES)]
        wait_for_waiting_sessions(PASSES)
    claimed = [run for scheduler_pass in passes for run in scheduler_pass.result()]

    assert claimed == [requested]
    assert started == [requested.pk]
    requested.refresh_from_db()
    assert requested.status == JobRun.Status.SUCCEEDED


# Overlap


def test_scheduled_and_manual_runs_of_a_job_claimed_together_do_not_both_start(
    in_thread, gate
):
    job = create_job(at(9, 0, 30), job_type="wait_at_gate", cron_expression="0 * * * *")

    # The claim of the due occurrence waits first. Then a manual run is
    # requested, and its claim waits too. Neither has seen the other's run.
    with rows_locked(job):
        scheduled = in_thread(run_due_jobs, now=at(10, 0, 10))
        wait_for_waiting_sessions(1)
        in_thread(job.run_now).result()
        manual = in_thread(run_due_jobs, now=at(10, 0, 10))
        wait_for_waiting_sessions(2)
    wait_until(lambda: job.runs.exclude(status=JobRun.Status.PENDING).count() == 2)

    assert statuses(job) == [JobRun.Status.RUNNING, JobRun.Status.SKIPPED]
    gate.open()
    scheduled.result()
    manual.result()
    assert statuses(job) == [JobRun.Status.SKIPPED, JobRun.Status.SUCCEEDED]


@pytest.fixture(params=["scheduled", "manual"])
def job_to_claim(request):
    """A job with one run to claim at 10:00:10: a due occurrence or a manual run."""
    if request.param == "scheduled":
        return create_job(at(9, 0, 30), job_type="echo", cron_expression="0 * * * *")
    job = create_job(at(9, 0, 30), job_type="echo", cron_expression="0 12 * * *")
    run_now(job, at(10))
    return job


# In the tests below, the test holds the job's lock as the claim of another
# worker would, and changes what that claim could change before releasing it.


def test_claim_waiting_for_the_job_is_skipped_if_a_run_started_meanwhile(
    in_thread, job_to_claim
):
    job = job_to_claim

    with rows_locked(job):
        scheduler_pass = in_thread(run_due_jobs, now=at(10, 0, 10))
        wait_for_waiting_sessions(1)
        in_progress = run_in_progress(job)
    [run] = scheduler_pass.result()

    assert run.status == JobRun.Status.SKIPPED
    assert run.error == f"Run {in_progress.pk} of this job is still running."


def test_claim_waiting_for_the_job_applies_the_overlap_setting_saved_meanwhile(
    in_thread, job_to_claim
):
    job = job_to_claim
    job.allow_overlap = True
    job.save()
    run_in_progress(job)

    with rows_locked(job):
        scheduler_pass = in_thread(run_due_jobs, now=at(10, 0, 10))
        wait_for_waiting_sessions(1)
        job.allow_overlap = False
        job.save()
    [run] = scheduler_pass.result()

    assert run.status == JobRun.Status.SKIPPED


def test_scheduled_run_takes_the_kwargs_saved_while_its_claim_waited(in_thread):
    job = create_job(
        at(9, 0, 30),
        job_type="echo",
        cron_expression="0 * * * *",
        kwargs={"edition": 1},
    )

    with rows_locked(job):
        scheduler_pass = in_thread(run_due_jobs, now=at(10, 0, 10))
        wait_for_waiting_sessions(1)
        job.kwargs = {"edition": 2}
        job.save()
    [run] = scheduler_pass.result()

    assert run.kwargs == {"edition": 2}
    assert run.result == {"edition": 2}
    assert run.scheduled_for == at(10)
