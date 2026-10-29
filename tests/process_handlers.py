"""Handlers that the tests of the ``process`` executor run in child processes.

Importing this module connects receivers that log each signal sent, in this
process or a child, with the PID of its sender, to the file named by the
``SIGNAL_LOG`` environment variable. A child imports the module to load its
handler, which happens before it sends ``job_started``.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path

from django_cron_tools import signals

_SIGNAL_NAMES = {
    signals.job_started: "job_started",
    signals.job_succeeded: "job_succeeded",
    signals.job_failed: "job_failed",
}


def _log_signal(signal, sender, run, exception=None, **kwargs):
    path = os.environ.get("SIGNAL_LOG")
    if not path:
        return
    entry = {
        "signal": _SIGNAL_NAMES[signal],
        "pid": os.getpid(),
        "run": run.pk,
        "exception": None if exception is None else type(exception).__name__,
    }
    with open(path, "a") as log:
        log.write(json.dumps(entry) + "\n")


for _signal in _SIGNAL_NAMES:
    _signal.connect(_log_signal, dispatch_uid=__name__)


def environment(names):
    """Return this process's PID and the values of the environment variables."""
    return {"pid": os.getpid(), **{name: os.environ.get(name) for name in names}}


def process_group():
    return os.getpgid(0)


def write(stdout, stderr):
    """Write to this process's stdout and stderr."""
    print(stdout)
    print(stderr, file=sys.stderr)


def fail(message):
    raise ValueError(message)


def sleep(seconds):
    time.sleep(seconds)


def survive_sigterm(marker, seconds):
    """Write "SIGTERM" to the file ``marker`` on SIGTERM, and keep sleeping."""
    signal.signal(signal.SIGTERM, lambda *args: Path(marker).write_text("SIGTERM"))
    time.sleep(seconds)


def exit_abruptly(code):
    """End this process with exit code ``code``, before the run's outcome is recorded."""
    os._exit(code)


def kill_itself():
    os.kill(os.getpid(), signal.SIGKILL)


def _raise_runtime_error(signum, frame):
    raise RuntimeError("SIGTERM")


def raise_on_sigterm(seconds):
    """Turn SIGTERM into an exception, which fails the run, while sleeping."""
    signal.signal(signal.SIGTERM, _raise_runtime_error)
    time.sleep(seconds)


def wait_for_release(directory):
    """Mark this process as started in ``directory``, then wait for "release" there."""
    directory = Path(directory)
    (directory / f"started-{os.getpid()}").touch()
    deadline = time.monotonic() + 30
    while not (directory / "release").exists():
        if time.monotonic() > deadline:
            raise TimeoutError("The run was never released.")
        time.sleep(0.01)
