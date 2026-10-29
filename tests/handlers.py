from datetime import datetime, timezone

from django.core.exceptions import ValidationError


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
    from django_cron_tools.models import Job

    job = Job.objects.get(pk=context.job.pk)
    for field, value in changes.items():
        setattr(job, field, value)
    job.save()
    raise ValueError("job edited")
