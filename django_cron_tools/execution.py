"""The one code path that executes a run and records its outcome (SPEC §7.1)."""

import json
import os
import traceback

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from . import registry
from .conf import cron_settings
from .models import JobRun


def execute_run(run):
    run.started_at = timezone.now()
    run.pid = os.getpid()
    run.save(update_fields=["started_at", "pid"])

    try:
        handler = registry.get_entry(run.job_type).load()
        result = _stored_result(handler(**run.kwargs))
    except Exception as exc:  # noqa: BLE001 - any handler failure is recorded (§5.5)
        run.status = JobRun.Status.FAILED
        run.failure_reason = JobRun.FailureReason.EXCEPTION
        run.error = f"{type(exc).__name__}: {exc}"
        run.traceback = traceback.format_exc()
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
