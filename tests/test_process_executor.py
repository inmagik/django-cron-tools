import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from django.db import connections

from django_cron_tools.executors import Executors
from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "environment": "tests.process_handlers.environment",
    "process_group": "tests.process_handlers.process_group",
    "write": "tests.process_handlers.write",
    "fail": "tests.process_handlers.fail",
    "sleep": "tests.process_handlers.sleep",
    "exit_abruptly": "tests.process_handlers.exit_abruptly",
    "kill_itself": "tests.process_handlers.kill_itself",
    "wait_for_release": "tests.process_handlers.wait_for_release",
    # Children take a fraction of a second to start, which counts against
    # their timeout: these leave them time to start their run.
    "sleep_for_1s_at_most": {"handler": "tests.process_handlers.sleep", "timeout": 1},
    "sleep_for_60s_at_most": {
        "handler": "tests.process_handlers.sleep",
        "timeout": 60,
    },
    "raise_on_sigterm_for_1s_at_most": {
        "handler": "tests.process_handlers.raise_on_sigterm",
        "timeout": 1,
    },
    "survive_sigterm_for_1s_at_most": {
        "handler": "tests.process_handlers.survive_sigterm",
        "timeout": 1,
    },
}

NOW = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)

pytestmark = pytest.mark.usefixtures("cron_tools")


@pytest.fixture
def cron_tools(child_processes):
    """Set CRON_TOOLS, here and in children, with ``cron_tools(**settings)``."""

    def set_cron_tools(**settings):
        child_processes({"HANDLERS": HANDLERS, "EXECUTOR": "process", **settings})

    set_cron_tools()
    return set_cron_tools


@pytest.fixture
def signals_sent(tmp_path, monkeypatch):
    """The signals sent so far, here or in children, as tuples of:

    signal name, PID of its sender, run ID and the exception's type name.
    """
    log = tmp_path / "signals.jsonl"
    monkeypatch.setenv("SIGNAL_LOG", str(log))

    def read():
        if not log.exists():
            return []
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        return [
            (entry["signal"], entry["pid"], entry["run"], entry["exception"])
            for entry in entries
        ]

    return read


def due_job(job_type, **kwargs):
    return Job.objects.create(job_type=job_type, run_at=NOW, kwargs=kwargs)


def eventually(condition, timeout=30):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "The condition never held."
        time.sleep(0.01)


def test_run_executes_in_a_child_that_inherits_the_environment(monkeypatch):
    monkeypatch.setenv("CRON_TOOLS_TEST_VARIABLE", "inherited")
    due_job("environment", names=["DJANGO_SETTINGS_MODULE", "CRON_TOOLS_TEST_VARIABLE"])

    [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.pid != os.getpid()
    assert run.result == {
        "pid": run.pid,
        "DJANGO_SETTINGS_MODULE": "tests.settings",
        "CRON_TOOLS_TEST_VARIABLE": "inherited",
    }


def test_child_has_a_process_group_of_its_own():
    # A Ctrl-C in a terminal reaches the whole foreground process group. It is
    # for the worker alone to decide when its children stop (SPEC §7.5).
    due_job("process_group")

    [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result != os.getpgid(0)


def test_child_writes_to_the_stdout_and_stderr_of_the_worker(capfd):
    due_job("write", stdout="to stdout", stderr="to stderr")

    [run] = run_due_jobs(now=NOW)

    stdout, stderr = capfd.readouterr()
    assert stdout == f"to stdout\nRun {run.pk} succeeded.\nnull\n"
    assert stderr == "to stderr\n"


def test_child_sends_the_signals_of_a_run_that_succeeds(signals_sent):
    due_job("environment", names=[])

    [run] = run_due_jobs(now=NOW)

    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_succeeded", run.pid, run.pk, None),
    ]


def test_child_records_a_handler_failure_and_sends_its_signals(signals_sent):
    due_job("fail", message="boom")

    [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert run.error == "ValueError: boom"
    assert run.traceback.endswith("ValueError: boom\n")
    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_failed", run.pid, run.pk, "ValueError"),
    ]


# Timeouts (SPEC §7.3)


def test_child_is_stopped_by_sigterm_at_its_timeout_and_the_parent_records_it(
    cron_tools, signals_sent
):
    # A SIGKILL would wait for the grace; SIGTERM ends the child straight away.
    cron_tools(KILL_GRACE=60)
    due_job("sleep_for_1s_at_most", seconds=60)

    started = time.monotonic()
    [run] = run_due_jobs(now=NOW)

    assert time.monotonic() - started < 30
    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.TIMEOUT
    assert run.error == "RunTimeout: The run exceeded its timeout of 1s."
    assert run.finished_at is not None
    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_failed", os.getpid(), run.pk, "RunTimeout"),
    ]


@pytest.mark.parametrize(
    "job_type, default_timeout, outcome",
    [
        pytest.param("sleep", 0.5, ("failed", "timeout"), id="default timeout"),
        pytest.param(
            "sleep_for_60s_at_most", 0.5, ("succeeded", ""), id="handler timeout"
        ),
    ],
)
def test_timeout_is_the_handler_entry_timeout_otherwise_the_default(
    cron_tools, job_type, default_timeout, outcome
):
    cron_tools(DEFAULT_TIMEOUT=default_timeout)
    due_job(job_type, seconds=1)

    [run] = run_due_jobs(now=NOW)

    assert (run.status, run.failure_reason) == outcome


def test_child_that_survives_sigterm_is_killed_after_the_grace(cron_tools, tmp_path):
    cron_tools(KILL_GRACE=0.5)
    marker = tmp_path / "sigterm"
    due_job("survive_sigterm_for_1s_at_most", marker=str(marker), seconds=60)

    started = time.monotonic()
    [run] = run_due_jobs(now=NOW)

    assert marker.read_text() == "SIGTERM"
    assert 1 + 0.5 <= time.monotonic() - started < 30
    assert (run.status, run.failure_reason) == ("failed", "timeout")


def test_outcome_that_the_child_records_when_stopped_stands(signals_sent):
    due_job("raise_on_sigterm_for_1s_at_most", seconds=60)

    [run] = run_due_jobs(now=NOW)

    assert (run.status, run.failure_reason, run.error) == (
        "failed",
        "exception",
        "RuntimeError: SIGTERM",
    )
    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_failed", run.pid, run.pk, "RuntimeError"),
    ]


# Child crashes (SPEC §7.2)


@pytest.mark.parametrize(
    "job_type, kwargs, code",
    [
        pytest.param("exit_abruptly", {"code": 3}, 3, id="exit"),
        pytest.param("kill_itself", {}, -9, id="signal"),
    ],
)
def test_child_that_exits_without_recording_the_outcome_fails_the_run(
    signals_sent, job_type, kwargs, code
):
    due_job(job_type, **kwargs)

    [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert run.error == f"Child process exited with code {code}"
    assert run.traceback == ""
    assert run.finished_at is not None
    assert signals_sent() == [
        ("job_started", run.pid, run.pk, None),
        ("job_failed", os.getpid(), run.pk, "ChildProcessFailed"),
    ]


def test_run_whose_child_cannot_start_fails(cron_tools, tmp_path, signals_sent):
    missing = tmp_path / "missing"
    cron_tools(PROCESS_COMMAND=[str(missing)])
    due_job("environment", names=[])

    [run] = run_due_jobs(now=NOW)

    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert run.error == (
        f"FileNotFoundError: [Errno 2] No such file or directory: '{missing}'"
    )
    assert run.traceback.startswith("Traceback (most recent call last):")
    assert signals_sent() == [
        ("job_failed", os.getpid(), run.pk, "FileNotFoundError"),
    ]


# Failures recorded by the parent


@pytest.mark.parametrize(
    "job_type, kwargs, reason",
    [
        pytest.param("sleep_for_1s_at_most", {"seconds": 60}, "timeout", id="timeout"),
        pytest.param("exit_abruptly", {"code": 3}, "exception", id="crash"),
    ],
)
def test_failure_recorded_by_the_parent_is_retried(job_type, kwargs, reason):
    job = Job.objects.create(
        job_type=job_type, run_at=NOW, kwargs=kwargs, max_retries=1, retry_delay=60
    )

    [run] = run_due_jobs(now=NOW)

    assert run.failure_reason == reason
    job.refresh_from_db()
    assert job.retry_count == 1
    assert job.next_run_at == run.finished_at + timedelta(seconds=60)


# Capacity (SPEC §7.2)


def run_due_jobs_in_background(pool):
    """Start a pass in a thread of ``pool``; return the future of its runs."""

    def run_pass():
        try:
            return run_due_jobs(now=NOW)
        finally:
            connections.close_all()

    return pool.submit(run_pass)


def test_run_takes_a_capacity_slot_while_its_child_is_alive(cron_tools, tmp_path):
    cron_tools(MAX_WORKERS=2)
    for _ in range(3):
        due_job("wait_for_release", directory=str(tmp_path))

    def children_started():
        return len(list(tmp_path.glob("started-*")))

    with ThreadPoolExecutor(max_workers=1) as pool:
        scheduler_pass = run_due_jobs_in_background(pool)
        try:
            eventually(lambda: children_started() >= 2)
            # Give a pass that ignores its capacity the time to start a third.
            time.sleep(0.5)
            started, claimed = children_started(), JobRun.objects.count()
        finally:
            (tmp_path / "release").touch()
        runs = scheduler_pass.result(timeout=30)

    assert (started, claimed) == (2, 2)
    assert [run.status for run in runs] == [JobRun.Status.SUCCEEDED] * 3


# Shutdown (SPEC §7.5)


def test_stopped_children_leave_their_runs_running_for_the_shutdown(
    cron_tools, signals_sent
):
    # A SIGKILL would wait for the grace; SIGTERM ends the child straight away.
    cron_tools(KILL_GRACE=60)
    job = due_job("sleep", seconds=60)
    run = JobRun.objects.create(
        job=job,
        job_type=job.job_type,
        kwargs=job.kwargs,
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.SCHEDULE,
        scheduled_for=NOW,
    )

    with Executors() as executors:
        executors.submit(run)
        eventually(lambda: signals_sent() != [])
        started = time.monotonic()
        executors.stop_children()
        stopped_in = time.monotonic() - started

    assert stopped_in < 30
    run.refresh_from_db()
    assert run.status == JobRun.Status.RUNNING
    assert signals_sent() == [("job_started", run.pid, run.pk, None)]
