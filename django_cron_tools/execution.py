"""The one code path that executes a run and records its outcome (SPEC §7.1)."""

import json
import logging
import os
import traceback
from contextlib import ExitStack, contextmanager

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from . import registry, signals
from .conf import cron_settings
from .context import RunContext, log_extra
from .exceptions import HandlerNotRegistered, InvalidKwargs
from .invocation import check_kwargs, invoke
from .models import JobRun

logger = logging.getLogger(__name__)


def execute_run(run):
    with _run_wrappers(run):
        _execute(run)


@contextmanager
def _run_wrappers(run):
    """Enter the run wrappers of the installed apps around the run's execution.

    This is the internal hook that wraps run execution (SPEC §10.3): an app
    config takes part by defining ``wrap_cron_run(run)``, which returns a
    context manager. ``django_cron_tools.contrib.sentry`` uses it to execute
    each run in its own Sentry scope.
    """
    with ExitStack() as stack:
        for config in apps.get_app_configs():
            wrap = getattr(config, "wrap_cron_run", None)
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
        _finish(run)
        logger.info(
            "Run %s of %r succeeded.", run.pk, run.job_type, extra=log_extra(run)
        )
        signals.job_succeeded.send_robust(JobRun, job=run.job, run=run, result=value)


def record_failure(run, reason, exception, formatted_traceback=""):
    """Record that ``run`` failed for ``reason``, log it, then send ``job_failed``.

    ``exception`` is the handler's own, or a library exception (SPEC §9.5) for a
    failure that the library detected.
    """
    run.status = JobRun.Status.FAILED
    run.failure_reason = reason
    run.error = f"{type(exception).__name__}: {exception}"
    run.traceback = formatted_traceback
    _finish(run)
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


def _finish(run):
    run.finished_at = timezone.now()
    run.save(
        update_fields=[
            "status",
            "result",
            "failure_reason",
            "error",
            "traceback",
            "finished_at",
        ]
    )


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
