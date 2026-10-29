import json
import logging
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from django.db import connection

ROOT = Path(__file__).resolve().parent.parent

# Seconds to wait for a command started by a test to exit.
COMMAND_TIMEOUT = 30


class _ExecutorErrors(logging.Handler):
    """Collects the records of ``django_cron_tools.executors``, which are errors."""

    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        if record.name == "django_cron_tools.executors":
            self.records.append(record)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "executor_errors: the test expects a pool thread to fail to execute a run",
    )


@pytest.fixture(autouse=True)
def runs_could_be_executed(request):
    """Fail the test if a pool thread could not execute or supervise a run.

    The executors only log that error, which a test would not notice: for
    instance, a thread run cannot see the test's transaction, so it fails to
    record its start, and the test could pass all the same. The handler is on
    the root logger, as the library's loggers must have none. A test that
    expects the error is marked ``executor_errors``.
    """
    errors = _ExecutorErrors()
    root = logging.getLogger()
    root.addHandler(errors)
    yield
    root.removeHandler(errors)
    if errors.records and not request.node.get_closest_marker("executor_errors"):
        pytest.fail(
            "A pool thread could not execute or supervise a run:\n"
            + "\n".join(logging.Formatter().format(r) for r in errors.records)
        )


@pytest.fixture
def child_processes(transactional_db, monkeypatch, settings):
    """Let child processes run this checkout's code on the test database.

    Children inherit the environment (SPEC §7.2), which points them at both.
    The test's data is committed, since children cannot see a transaction.

    Children cannot see ``override_settings`` either: set ``CRON_TOOLS`` with
    the function returned, which hands it to them through the environment.
    """
    path = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH", str(ROOT) if not path else os.pathsep.join([str(ROOT), path])
    )
    database = "POSTGRES_DB" if connection.vendor == "postgresql" else "SQLITE_NAME"
    monkeypatch.setenv(database, connection.settings_dict["NAME"])

    def set_cron_tools(cron_tools):
        settings.CRON_TOOLS = cron_tools
        monkeypatch.setenv("TEST_CRON_TOOLS", json.dumps(cron_tools))

    return set_cron_tools


@pytest.fixture
def signals_sent(tmp_path, monkeypatch):
    """The signals sent so far, here or in other processes, as tuples of:

    signal name, PID of its sender, run ID and the exception's type name.

    Signals are logged by tests.process_handlers, once a process has imported
    it, which loading one of its handlers does.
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


class CommandProcess:
    """A management command running in a process of its own."""

    def __init__(self, args, log):
        self.log = log
        with open(log, "wb") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "django", *args],
                cwd=ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        self.pid = self.process.pid

    def output(self):
        """What the command wrote so far, to stdout or stderr."""
        return self.log.read_text()

    def wait(self):
        """Wait for the command to exit; return its exit code."""
        return self.process.wait(COMMAND_TIMEOUT)

    def stop(self, signum=signal.SIGTERM):
        """Send ``signum`` to the command, then wait for it to exit."""
        self.process.send_signal(signum)
        return self.wait()


@pytest.fixture
def start_command(child_processes, tmp_path):
    """Start ``manage.py`` commands in processes of their own.

    They run on the test database, with the CRON_TOOLS set through
    ``child_processes``. A command still running when the test ends gets
    SIGTERM, which shuts a worker down along with its children, then SIGKILL
    if it does not exit.
    """
    started = []

    def start(*args):
        command = CommandProcess(args, tmp_path / f"command-{len(started)}.log")
        started.append(command)
        return command

    yield start
    for command in started:
        if command.process.poll() is None:
            command.process.terminate()
            try:
                command.wait()
            except subprocess.TimeoutExpired:
                command.process.kill()
                command.process.wait()
