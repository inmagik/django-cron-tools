import argparse
import json
import sys

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext

from django_cron_tools.conf import Executor
from django_cron_tools.execution import execute_run
from django_cron_tools.invocation import validate_job_type_and_kwargs
from django_cron_tools.liveness import running_worker
from django_cron_tools.models import Job, JobRun
from django_cron_tools.scheduler import start_manual_run


class Command(BaseCommand):
    """Run a handler or a job by hand, for debugging and one-off work (SPEC §8.3).

    ``cron_run <job_type> [--kwargs '<json>']`` is an ad-hoc run, with no job.
    ``cron_run --job <id>`` runs a job with its kwargs. Either way the run is a
    manual run, recorded like any other, and is always executed inline, in
    this process, whatever executor its handler resolves to. The exit code is
    0 if the run succeeded, and 1 if it failed, was skipped or never started.
    """

    help = "Run a handler, or a job by id, now and in this process."

    def add_arguments(self, parser):
        # What to run: exactly one of these.
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("job_type", nargs="?", help="Run this job type's handler.")
        target.add_argument(
            "--job",
            type=int,
            metavar="ID",
            help="Run this job's handler with the job's kwargs.",
        )
        # Internal: the process executor's child executes a claimed run with
        # it (SPEC §7.2). Hidden from --help, as it is not for manual use.
        target.add_argument("--run", type=int, help=argparse.SUPPRESS)
        parser.add_argument(
            "--kwargs",
            help="The handler's kwargs, as a JSON object. Defaults to {}.",
        )

    def handle(self, *args, **options):
        for target in ("job", "run"):
            if options[target] is not None and options["kwargs"] is not None:
                raise CommandError(
                    f"--kwargs cannot be used with --{target}: "
                    f"the {target}'s kwargs are used."
                )
        if options["run"] is not None:
            # The run belongs to the worker of the parent process, whose
            # heartbeat covers it (SPEC §7.2, §7.4).
            run = self._running_run(options["run"])
            execute_run(run)
            self._report(run)
            return
        job_id, job_type = options["job"], options["job_type"]
        if job_id is None:
            kwargs = "{}" if options["kwargs"] is None else options["kwargs"]
            kwargs = self._valid_kwargs(job_type, kwargs)
        # This process is the worker of its run. Its heartbeat keeps the run
        # from being taken for abandoned while it executes (SPEC §7.4). It is
        # no scheduler, so it does not make the scheduler look alive (§8.4).
        with running_worker(executor=Executor.SEQUENTIAL, is_scheduler=False) as worker:
            if job_id is not None:
                run = self._start_job_run(job_id, worker)
            else:
                run = _start_ad_hoc_run(job_type, kwargs, worker)
            if run.status == JobRun.Status.RUNNING:
                execute_run(run)
        self._report(run)

    def _running_run(self, run_id):
        """The run ``run_id``, which must be running: claimed and not yet ended."""
        try:
            run = JobRun.objects.select_related("job").get(pk=run_id)
        except JobRun.DoesNotExist:
            self._refuse([gettext("Run %(run)s does not exist.") % {"run": run_id}])
        if run.status != JobRun.Status.RUNNING:
            self._refuse(
                [
                    gettext(
                        "Run %(run)s is %(status)s, not running: it cannot be executed."
                    )
                    % {"run": run_id, "status": run.status}
                ]
            )
        return run

    def _start_job_run(self, job_id, worker):
        """The job's manual run, started or skipped by the overlap rule."""
        try:
            return start_manual_run(job_id, worker=worker)
        except Job.DoesNotExist:
            self._refuse([gettext("Job %(job)s does not exist.") % {"job": job_id}])

    def _valid_kwargs(self, job_type, kwargs):
        """Decode ``kwargs``, once they pass SPEC §5.4 checks 3-6 for ``job_type``."""
        try:
            kwargs = _parse_kwargs(kwargs)
            validate_job_type_and_kwargs(job_type, kwargs)
        except ValidationError as exc:
            self._refuse(
                f"{field}: {message}"
                for field, messages in exc.message_dict.items()
                for message in messages
            )
        return kwargs

    def _refuse(self, errors):
        """Print why there is no run to execute, and exit with 1."""
        for error in errors:
            self.stdout.write(error, self.style.ERROR)
        sys.exit(1)

    def _report(self, run):
        """Print the run's result or error, and exit with 1 unless it succeeded."""
        if run.status == JobRun.Status.SUCCEEDED:
            self.stdout.write(
                gettext("Run %(run)s succeeded.") % {"run": run.pk},
                self.style.SUCCESS,
            )
            self.stdout.write(json.dumps(run.result, indent=2))
            return
        if run.status == JobRun.Status.SKIPPED:
            self.stdout.write(
                gettext("Run %(run)s skipped: %(error)s")
                % {"run": run.pk, "error": run.error},
                self.style.WARNING,
            )
            sys.exit(1)
        self.stdout.write(
            gettext("Run %(run)s failed (%(reason)s): %(error)s")
            % {"run": run.pk, "reason": run.failure_reason, "error": run.error},
            self.style.ERROR,
        )
        self.stdout.write(run.traceback, ending="")
        sys.exit(1)


def _start_ad_hoc_run(job_type, kwargs, worker):
    """A started run of ``job_type``, with no job, executed by ``worker``.

    The run is created as running, not pending, so that no scheduler claims it:
    it is this process's to execute.
    """
    return JobRun.objects.create(
        job_type=job_type,
        kwargs=kwargs,
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
        worker=worker,
    )


def _parse_kwargs(value):
    """Decode ``--kwargs``; invalid JSON fails validation under ``kwargs``."""
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValidationError(
            {
                "kwargs": ValidationError(
                    gettext("The kwargs are not valid JSON: %(error)s."),
                    code="invalid_json",
                    params={"error": exc},
                )
            }
        ) from exc
