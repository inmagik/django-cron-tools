"""The one code path that executes a run and records its outcome (SPEC §7.1)."""

import json
import logging
import os
import traceback
from contextlib import ExitStack, contextmanager
from datetime import timedelta

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from . import registry, signals
from .conf import cron_settings
from .context import RunContext, log_extra
from .exceptions import HandlerNotRegistered, InvalidKwargs
from .invocation import check_kwargs, invoke
from .models import Job, JobRun

logger = logging.getLogger(__name__)

# The failure reasons that the retry rules retry (SPEC §5.5, §6.6).
_RETRIED_REASONS = frozenset(
    {
        JobRun.FailureReason.EXCEPTION,
        JobRun.FailureReason.TIMEOUT,
        JobRun.FailureReason.INTERRUPTED,
        JobRun.FailureReason.ABANDONED,
    }
)

# The fields that hold the outcome of a run.
_OUTCOME_FIELDS = (
    "status",
    "result",
    "failure_reason",
    "error",
    "traceback",
    "finished_at",
)


def execute_run(run):
    with _run_wrappers(run):
        _execute(run)


@contextmanager
def _run_wrappers(run):
    """Enter the run wrappers of the installed apps around the run's execution.

    This is the internal hook that wraps run execution (SPEC §10.3), for the
    library's own contrib apps; it is not a public API. An installed app's
    config takes part by defining ``_wrap_cron_run(run)``, which returns a
    context manager, so that installing the app is all it takes to switch it
    on. ``django_cron_tools.contrib.sentry`` uses it to execute each run in its
    own Sentry scope.
    """
    with ExitStack() as stack:
        for config in apps.get_app_configs():
            wrap = getattr(config, "_wrap_cron_run", None)
            if wrap is not None:
                stack.enter_context(wrap(run))
        yield


def _execute(run):
    run.started_at = timezone.now()
    run.pid = os.getpid()
    run.save(update_fields=["started_at", "pid"])
    logger.info("Run %s of %r started.", run.pk, run.job_type, extra=log_extra(run))

    try:
        handler = _checked_handler(run)
    except HandlerNotRegistered as exc:
        record_failure(run, JobRun.FailureReason.NOT_REGISTERED, exc)
    except InvalidKwargs as exc:
        record_failure(run, JobRun.FailureReason.INVALID_KWARGS, exc)
    except Exception as exc:  # noqa: BLE001 - an import failure is recorded (§5.1)
        record_failure(run, JobRun.FailureReason.EXCEPTION, exc, traceback.format_exc())
    else:
        _invoke(run, handler)


def _checked_handler(run):
    """Load the run's handler, once the pre-invocation checks pass (SPEC §5.5)."""
    handler = registry.get_entry(run.job_type).load()
    check_kwargs(handler, run.kwargs)
    return handler


def _invoke(run, handler):
    """Invoke the handler and record its outcome, with the signals of SPEC §10.1."""
    signals.job_started.send_robust(JobRun, job=run.job, run=run)
    try:
        value = invoke(handler, RunContext.for_run(run), run.kwargs)
        result = _stored_result(value)
    except Exception as exc:  # noqa: BLE001 - any handler failure is recorded (§5.5)
        record_failure(run, JobRun.FailureReason.EXCEPTION, exc, traceback.format_exc())
    else:
        run.status = JobRun.Status.SUCCEEDED
        run.result = result
        if not _finish(run):
            return
        logger.info(
            "Run %s of %r succeeded.", run.pk, run.job_type, extra=log_extra(run)
        )
        signals.job_succeeded.send_robust(JobRun, job=run.job, run=run, result=value)


def record_failure(run, reason, exception, formatted_traceback="", *, error=None):
    """Record that ``run`` failed for ``reason``, log it, then send ``job_failed``.

    Recording applies the retry rules (SPEC §6.6). Every failure goes through
    here, including those detected outside the run, such as timeouts and
    abandoned runs, so ``run`` can be loaded afresh by the detecting process.
    ``exception`` is the handler's own, or a library exception (SPEC §9.5) for a
    failure that the library detected. The run's ``error`` is ``error`` if
    given, otherwise the exception's type and message. Nothing is recorded,
    logged as an error or sent if the run has already ended (see _finish()).
    """
    run.status = JobRun.Status.FAILED
    run.failure_reason = reason
    if error is None:
        error = f"{type(exception).__name__}: {exception}"
    run.error = error
    run.traceback = formatted_traceback
    if not _finish(run):
        return
    logger.error(
        "Run %s of %r failed (%s): %s",
        run.pk,
        run.job_type,
        reason,
        run.error,
        exc_info=exception,
        extra=log_extra(run),
    )
    signals.job_failed.send_robust(JobRun, job=run.job, run=run, exception=exception)


def record_failure_outside_run(
    run, reason, exception, formatted_traceback="", *, error=None
):
    """Record a failure of ``run`` found outside its execution, as record_failure().

    That is a failure that the run could not record itself, such as a timeout,
    a crashed child, or an abandoned or interrupted run. It is recorded inside
    the run wrappers, as if the run had failed itself (SPEC §10.3).
    """
    with _run_wrappers(run):
        record_failure(run, reason, exception, formatted_traceback, error=error)


def _finish(run):
    """Store the run's outcome and apply the retry rules, atomically (SPEC §7.1).

    Return whether the outcome was stored. It is stored only if the run is
    still running: two processes can find an outcome for the same run, such
    as the run's own process and a scheduler that took the run for abandoned
    (SPEC §7.4), and the first one to store it wins. The loser reloads the
    stored outcome into ``run`` and logs a warning.
    """
    run.finished_at = timezone.now()
    outcome = _describe_outcome(run)
    with transaction.atomic():
        stored = (
            JobRun.objects.filter(pk=run.pk, status=JobRun.Status.RUNNING).update(
                **{field: getattr(run, field) for field in _OUTCOME_FIELDS}
            )
            == 1
        )
        # Manual runs, and runs that have no job, are outside the schedule:
        # they leave the job's retries alone (SPEC §6.6, §6.8).
        if stored and run.job_id is not None and run.trigger != JobRun.Trigger.MANUAL:
            _retry_or_end_occurrence(run)
    if not stored:
        run.refresh_from_db(fields=_OUTCOME_FIELDS)  # DoesNotExist if deleted
        logger.warning(
            "Run %s of %r had already ended as %s; the outcome %s is dropped.",
            run.pk,
            run.job_type,
            _describe_outcome(run),
            outcome,
            extra=log_extra(run),
        )
    return stored


def _describe_outcome(run):
    if run.failure_reason:
        return f"{run.status} ({run.failure_reason})"
    return run.status


def _retry_or_end_occurrence(run):
    """Schedule a retry of the run's occurrence, or else end its retries (SPEC §6.6).

    The retry is scheduled only while the job's ``next_run_at`` still holds the
    value the claim wrote: a schedule edited during the run cancels it. When no
    retry is scheduled, the next claim starts a new occurrence at attempt 1.
    """
    jobs = Job.objects.filter(pk=run.job_id)
    if run.failure_reason not in _RETRIED_REASONS:
        jobs.update(retry_count=0)
        return
    retried = jobs.filter(
        next_run_at=run.next_run_at_after_claim,
        retry_count__lt=F("max_retries"),
    ).update(
        retry_count=F("retry_count") + 1,
        next_run_at=run.finished_at + timedelta(seconds=run.job.retry_delay),
    )
    if not retried:
        jobs.update(retry_count=0)


def _stored_result(value):
    """Store ``value`` as JSON if it fits in RESULT_MAX_SIZE, else as its repr (§5.5)."""
    if value is None:
        return None
    max_size = cron_settings.RESULT_MAX_SIZE
    try:
        encoded = json.dumps(value, cls=DjangoJSONEncoder, allow_nan=False)
    except (TypeError, ValueError):
        pass
    else:
        if len(encoded.encode()) <= max_size:
            return json.loads(encoded)
    return repr(value)[:max_size]
