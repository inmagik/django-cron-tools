import logging
from datetime import datetime, timezone

import pytest
import time_machine
from django.core.management import call_command
from django.test import override_settings

from django_cron_tools.models import Job, JobRun, Worker

HANDLERS = {
    "echo": "tests.handlers.echo",
    "missing_handler": "tests.handlers.no_such_handler",
    "missing_module": "tests.no_such_module.handler",
}

# Sequential runs execute in the test's thread, so they see its transaction.
SEQUENTIAL = {"HANDLERS": HANDLERS, "EXECUTOR": "sequential"}

NOW = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)

pytestmark = pytest.mark.django_db


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_tick_warns_about_each_handler_that_cannot_be_imported(caplog):
    with caplog.at_level(logging.WARNING, logger="django_cron_tools"):
        call_command("cron_tick")

    warned = {
        key
        for record in caplog.records
        if record.levelno == logging.WARNING
        for key in HANDLERS
        if repr(key) in record.getMessage()
    }
    assert warned == {"missing_handler", "missing_module"}


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_tick_runs_due_jobs_despite_handlers_that_cannot_be_imported():
    with time_machine.travel(NOW, tick=False):
        job = Job.objects.create(job_type="echo", run_at=NOW)
        call_command("cron_tick")

    assert job.runs.get().status == JobRun.Status.SUCCEEDED


@override_settings(CRON_TOOLS=SEQUENTIAL)
def test_tick_executes_manual_runs():
    with time_machine.travel(NOW, tick=False):
        job = Job.objects.create(job_type="echo", cron_expression="0 12 * * *")
        run = job.run_now()
        call_command("cron_tick")

    run.refresh_from_db()
    assert run.status == JobRun.Status.SUCCEEDED


@override_settings(CRON_TOOLS={**SEQUENTIAL, "RUN_RETENTION_DAYS": 30})
def test_tick_runs_retention():
    two_months_ago = datetime(2025, 11, 1, 10, tzinfo=timezone.utc)
    with time_machine.travel(two_months_ago, tick=False):
        old_job = Job.objects.create(job_type="echo", run_at=two_months_ago)
        call_command("cron_tick")
    old_run = old_job.runs.get()
    old_tick = Worker.objects.get()

    with time_machine.travel(NOW, tick=False):
        call_command("cron_tick")

    assert not Job.objects.filter(pk=old_job.pk).exists()
    assert not JobRun.objects.filter(pk=old_run.pk).exists()
    assert not Worker.objects.filter(pk=old_tick.pk).exists()
    assert Worker.objects.exists()  # this tick's own worker
