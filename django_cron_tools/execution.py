"""The one code path that executes a run and records its outcome (SPEC §7.1)."""

import json
import os
import traceback

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from . import registry
from .conf import cron_settings
from .context import RunContext
from .exceptions import HandlerNotRegistered, InvalidKwargs
from .invocation import check_kwargs, invoke
from .models import JobRun


def execute_run(run):
    run.started_at = timezone.now()
    run.pid = os.getpid()
    run.save(update_fields=["started_at", "pid"])

    try:
        handler = _checked_handler(run)
    except HandlerNotRegistered as exc:
        _record_failure(run, JobRun.FailureReason.NOT_REGISTERED, exc)
    except InvalidKwargs as exc:
        _record_failure(run, JobRun.FailureReason.INVALID_KWARGS, exc)
    except Exception as exc:  # noqa: BLE001 - an import failure is recorded (§5.1)
        _record_failure(
            run, JobRun.FailureReason.EXCEPTION, exc, traceback.format_exc()
        )
    else:
        try:
            result = _stored_result(
                invoke(handler, RunContext.for_run(run), run.kwargs)
            )
        except Exception as exc:  # noqa: BLE001 - any handler failure is recorded (§5.5)
            _record_failure(
                run, JobRun.FailureReason.EXCEPTION, exc, traceback.format_exc()
            )
        else:
            run.status = JobRun.Status.SUCCEEDED
            run.result = result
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


def _checked_handler(run):
    """Load the run's handler, once the pre-invocation checks pass (SPEC §5.5)."""
    handler = registry.get_entry(run.job_type).load()
    check_kwargs(handler, run.kwargs)
    return handler


def _record_failure(run, reason, exc, formatted_traceback=""):
    run.status = JobRun.Status.FAILED
    run.failure_reason = reason
    run.error = f"{type(exc).__name__}: {exc}"
    run.traceback = formatted_traceback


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
