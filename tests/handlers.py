import io
import threading
import time
from datetime import datetime, timedelta, timezone

from django.core.exceptions import ValidationError
from django.db import DEFAULT_DB_ALIAS, connections

from django_cron_tools.models import Job, JobRun


class Opaque:
    def __repr__(self):
        return "<Opaque>"


def echo(**kwargs):
    return kwargs


def nothing():
    return None


def fixed_datetime():
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


def opaque():
    return Opaque()


def text(length):
    return "x" * length


def not_a_number():
    return float("nan")


def fail(message):
    raise ValueError(message)


class Unrepresentable:
    def __repr__(self):
        raise RuntimeError("no repr")


def unrepresentable():
    return Unrepresentable()


def describe_context(context, **kwargs):
    """Return what the handler sees of its run."""
    return {
        "job": context.job.pk,
        "run": context.run.pk,
        "job_type": context.job_type,
        "kwargs": context.kwargs,
        "scheduled_for": context.scheduled_for,
        "attempt": context.attempt,
        "trigger": context.trigger,
        "passed": kwargs,
    }


class DescribeContext:
    def __init__(self, context):
        self.context = context

    def __call__(self, **kwargs):
        return describe_context(self.context, **kwargs)


def reassign_attempt(context):
    context.attempt = 2


def append_tag(context, tags):
    context.kwargs["tags"].append("changed")


def log_hello(context):
    context.logger.info("hello", extra={"greeting": "hello"})


def log_error(context):
    context.logger.error("something went wrong")


def countdown(days):
    return days


def _reject_negative_days(kwargs):
    if kwargs["days"] < 0:
        raise ValidationError("days must not be negative")


countdown.validate_kwargs = _reject_negative_days


class Window:
    """A class handler whose validate_kwargs reports an error by field."""

    def __init__(self, context):
        pass

    def __call__(self, start, end=0):
        return end - start

    @staticmethod
    def validate_kwargs(kwargs):
        if kwargs.get("end", 0) <= kwargs["start"]:
            raise ValidationError({"end": "end must be after start"})


def fail_first_attempt(context):
    if context.attempt == 1:
        raise ValueError("first attempt")


def edit_job_then_fail(context, **changes):
    """Save ``changes`` to the run's job, as a user would during the run, then fail."""
    job = Job.objects.get(pk=context.job.pk)
    for field, value in changes.items():
        setattr(job, field, value)
    job.save()
    raise ValueError("job edited")


def in_main_thread(delay=0):
    """Return whether the run executes in the main thread, after ``delay`` seconds."""
    time.sleep(delay)
    return threading.current_thread() is threading.main_thread()


class Gate:
    """Holds the runs of ``wait_at_gate`` until it opens, counting them."""

    def __init__(self):
        self._lock = threading.Lock()
        self._opened = threading.Event()
        self.waiting = 0
        self.most_waiting = 0

    def pass_through(self):
        with self._lock:
            self.waiting += 1
            self.most_waiting = max(self.most_waiting, self.waiting)
        try:
            if not self._opened.wait(timeout=10):
                raise TimeoutError("The gate was never opened.")
        finally:
            with self._lock:
                self.waiting -= 1

    def open(self):
        self._opened.set()


gate = Gate()


def wait_at_gate():
    gate.pass_through()
    return threading.current_thread() is threading.main_thread()


def statuses_of_all_runs():
    """Return the status of every run, oldest first."""
    return list(JobRun.objects.order_by("pk").values_list("status", flat=True))


connections_used = []


def remember_connection():
    """Remember the database connection of the run's thread."""
    connections_used.append(connections[DEFAULT_DB_ALIAS])


def delete_own_run(context):
    """Delete the run's row, so that its outcome cannot be recorded."""
    JobRun.objects.filter(pk=context.run.pk).delete()


def outlive_own_worker(context):
    """Stop the run's worker and let a pass take the run for abandoned, then return.

    This is a run that goes on executing after its worker was taken for dead.
    """
    from django_cron_tools.models import Worker
    from django_cron_tools.scheduler import run_due_jobs

    Worker.objects.filter(pk=context.run.worker_id).update(
        stopped_at=context.run.started_at
    )
    run_due_jobs()
    return "finished"


def tick_meanwhile():
    """Run a pass while this run executes, as an overlapping cron_tick would."""
    from django_cron_tools.scheduler import run_due_jobs

    run_due_jobs()


# The time_machine traveller of the test, which ``take_minutes`` moves.
traveller = None


def take_minutes(minutes):
    """Take ``minutes`` minutes by the test's clock, as a long run would."""
    traveller.shift(timedelta(minutes=minutes))


def request_another_run(context, limit):
    """Ask for another run of the run's job, until the job has had ``limit`` runs."""
    if context.job.runs.count() < limit:
        context.job.run_now()


def check_health():
    """Return the exit code of ``cron_health``, run while this run executes."""
    from django.core.management import call_command

    try:
        call_command("cron_health", stdout=io.StringIO())
    except SystemExit as exc:
        return exc.code
    return 0
