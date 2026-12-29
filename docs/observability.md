# Monitoring and debugging

Every run is recorded as a `JobRun`, every worker (a running `cron_worker`, `cron_tick` or `cron_run`) as a `Worker`, and both are visible in the Django admin. This page covers the admin, the `cron_health` and `cron_run` commands, signals, logging, Sentry and how long the history is kept.

The examples on this page build on the [quickstart](quickstart.md).

## The admin

The library registers three model admins, under *Cron tools*: *Jobs*, *Job runs* and *Workers*. Runs and workers are read-only. The [admin guide](admin.md) describes these screens for admin users, the people who manage jobs there without writing code.

The *Run now* action asks for a [manual run](scheduling.md#manual-runs) of each selected job. It needs the `django_cron_tools.run_job` permission, *Can run job manually*. *Enable* saves each job, so it is validated, and rescheduled if it was disabled. *Disable* updates the jobs without saving them ([Validation](scheduling.md#validation)).

The classes are `JobAdmin`, `JobRunAdmin` and `WorkerAdmin`, in `django_cron_tools.admin`. Subclass them to change them, for instance to show a model of yours on the job's page ([Recipes](recipes.md#relating-your-models-to-jobs)).

### Giving admin users access

An admin user needs *Staff status*, to log in to the admin, and the permissions of what they do there. Grant them to the user, in *Authentication and Authorization › Users*, or to a group of theirs:

| To | Grant |
|---|---|
| See jobs, runs and workers | *Can view job*, *Can view job run* and *Can view worker*. |
| Create jobs | *Can add job*. |
| Edit, enable and disable jobs | *Can change job*. |
| Delete jobs | *Can delete job*. |
| Use *Run now* | *Can run job manually*. With *Can view job*, it is enough to run jobs without changing them. |

The admin's lists of permissions show each one after its app and model, as in `Cron tools | job | Can run job manually`, where older versions of Django write the app as `django_cron_tools`. Runs and workers stay read-only whatever the permissions. Retention deletes the old ones ([Run history and retention](#run-history-and-retention)), so admin users need neither *Can delete job run* nor *Can delete worker*.

## Checking that a scheduler is alive: `cron_health`

`python manage.py cron_health` exits with 0 if some scheduler, `cron_worker` or `cron_tick`, sent a heartbeat in the last `WORKER_TIMEOUT` seconds (120), and with 1 otherwise. Use it as a container health check, or from your monitoring. If no scheduler was seen, it prints why:

```console
$ python manage.py cron_health
No scheduler seen in the last 120 seconds. The last one seen, on ..., was seen at ... (UTC).
$ echo $?
1
```

- `--max-age SECONDS` sets another limit. With `cron_tick`, use one longer than the interval between ticks plus your longest run ([System cron](deployment.md#system-cron)).
- A scheduler that has stopped still counts if it was seen recently enough, which is what makes the check work with `cron_tick`.
- `cron_run` registers itself as a worker while it runs, so that its run is not taken for abandoned, but it does not count: it is not a scheduler.
- It checks the schedulers as a whole: whether *any* scheduler is alive, not a given one.

## Running a handler by hand: `cron_run`

`cron_run` runs a handler now, in your terminal, and prints the run's result or error. The run is recorded like any other, with trigger `manual`.

| Invocation | Runs |
|---|---|
| `cron_run <job type> [--kwargs '<json>']` | The handler of the job type, with these kwargs (`{}` by default), as an ad-hoc run with no job. The kwargs are [validated](handlers.md#validating-arguments) first. |
| `cron_run --job <id>` | The job's handler, with the job's kwargs. The job's schedule and retries are left alone, and the [overlap](scheduling.md#overlap) rule applies. |

The handler always executes in the `cron_run` process, whatever its executor, so no timeout applies. The exit code is 0 if the run succeeded, and 1 if it failed, was skipped or could not start:

```console
$ python manage.py cron_run --job 1
Run 2 succeeded.
{
  "deleted": 0
}
$ python manage.py cron_run prune_admin_log --kwargs '{"days": "ninety"}'
...
Run 3 failed (exception): TypeError: unsupported type for timedelta days component: str
Traceback (most recent call last):
...
TypeError: unsupported type for timedelta days component: str
$ echo $?
1
$ python manage.py cron_run backup
job_type: 'backup' is not a registered job type.
$ echo $?
1
```

The failed run also logged an error, which shows above the run's report: Python prints warnings and errors to standard error when logging is not configured ([Logging](#logging)).

## Signals

`django_cron_tools.signals` sends three signals, with the `JobRun` class as sender:

| Signal | Arguments | Sent |
|---|---|---|
| `job_started` | `job`, `run` | Right before the handler is called. |
| `job_succeeded` | `job`, `run`, `result` | Once the success is recorded. `result` is the handler's return value, before it is stored. |
| `job_failed` | `job`, `run`, `exception` | Once the failure is recorded. `exception` is the exception the handler raised, or one from `django_cron_tools.exceptions` for a failure that the library detected. |

- `job` is `None` for an ad-hoc run of `cron_run`.
- A run that fails before its handler is called, because its job type is not registered, its kwargs are invalid or its handler cannot be imported, gets `job_failed` without `job_started`.
- Skipped runs send no signal.
- Signals are sent with `send_robust`: a receiver that raises cannot change the outcome of the run, and its error is logged by Django, under the `django.dispatch` logger.

The exceptions for failures that the library detects are `HandlerNotRegistered` (`not_registered`), `InvalidKwargs` (`invalid_kwargs`), `RunTimeout` (`timeout`), `RunInterrupted` (`interrupted`), `RunAbandoned` (`abandoned`) and `ChildProcessFailed` (`exception`, when the child of a `process` run exits without recording an outcome).

Signals are sent in the process that records the outcome. With the `process` executor, that is the child process, except for timeouts and crashes, which the scheduler records. Abandoned and interrupted runs are recorded by the scheduler that finds them.

For example, to email your `ADMINS` about every failure, connect a receiver when your app is ready:

```python
# myapp/signals.py
from django.core.mail import mail_admins
from django.dispatch import receiver

from django_cron_tools.signals import job_failed


@receiver(job_failed)
def email_admins(sender, job, run, exception, **kwargs):
    """Email the ADMINS about every failed run."""
    mail_admins(
        f"Run {run.pk} of {run.job_type} failed",
        f"Reason: {run.failure_reason}\n\n{run.error}\n\n{run.traceback}",
    )
```

```python
# myapp/apps.py
from django.apps import AppConfig


class MyappConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "myapp"

    def ready(self):
        from . import signals  # noqa: F401
```

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "myapp",
]
```

The next failure sends an email:

```console
$ python manage.py cron_run prune_admin_log --kwargs '{"days": "ninety"}'
...
Run 4 failed (exception): TypeError: unsupported type for timedelta days component: str
...
$ echo $?
1
```

## Logging

The library logs under the `django_cron_tools` logger and its children:

| Level | Logged |
|---|---|
| INFO | The start and the end of each run. |
| WARNING | Skipped runs, handlers that fail to import when a scheduler starts, missed heartbeats, and outcomes dropped because the run had already ended. |
| ERROR | Failed runs, with the exception's traceback when there is one, and due jobs left unscheduled because their cron expression is invalid ([Validation](scheduling.md#validation)). |

Every record about a run carries the `extra` fields `job_id`, `job_type` and `run_id`, for structured logging, and so does a record about a job, with `run_id` set to `None`. `context.logger` adds them to your handlers' records too, under the logger `django_cron_tools.handlers.<job type>`.

The library does not configure logging. Without configuration, Python prints warnings and errors to standard error, and drops the rest. To see the INFO records too, configure the logger in your settings:

```python
# settings.py
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "{levelname} {name}: {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
    },
    "loggers": {
        "django_cron_tools": {"handlers": ["console"], "level": "INFO"},
    },
}
```

```console
$ python manage.py cron_run prune_admin_log --kwargs '{"days": 90}'
INFO django_cron_tools.execution: Run 5 of 'prune_admin_log' started.
INFO django_cron_tools.execution: Run 5 of 'prune_admin_log' succeeded.
Run 5 succeeded.
{
  "deleted": 0
}
```

Handlers' standard output and standard error are not captured. Under the `process` executor, children write to the scheduler's.

## Sentry

The optional Sentry integration executes each run in a Sentry scope of its own. Install the `sentry` extra:

```console
$ pip install "django-cron-tools[sentry]"
```

Then initialise the Sentry SDK with its logging integration, and add this library's integration to your apps:

```python
# settings.py
import logging
import os

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

sentry_sdk.init(
    dsn=os.environ.get("SENTRY_DSN"),
    integrations=[LoggingIntegration(event_level=logging.ERROR)],
)

INSTALLED_APPS = [
    # ...
    "django_cron_tools.contrib.sentry",
]
```

```console
$ python manage.py check
System check identified no issues (0 silenced).
```

Every event captured during a run then carries the tags `cron.job_type`, `cron.job_id` (except for ad-hoc runs), `cron.run_id` and `cron.trigger`, and a `cron_job` context with the job's schedule, the attempt and the kwargs. Failures recorded outside the run, such as timeouts and abandoned runs, carry them too.

The integration captures nothing itself: a failed run reaches Sentry once, as the ERROR record that the library logs, through Sentry's `LoggingIntegration`. Pass it to `sentry_sdk.init()` with its `event_level`, as above: version 3 of the Sentry SDK does not enable it by default, and without it failed runs do not reach Sentry. In version 3 it also sends records of level `INFO` and above as Sentry logs; pass it `level=None` as well to turn that off. Since the context holds the kwargs, keep secrets out of them.

## Run history and retention

Runs, concluded one-shot jobs and workers are deleted once they are old, so that the tables do not grow forever. `cron_worker` does it once an hour, and `cron_tick` on every pass. With `RUN_RETENTION_DAYS` set to its default of 30, retention deletes:

1. finished runs (succeeded, failed or skipped) that finished more than 30 days ago, and runs still pending that were created more than 30 days ago;
2. concluded one-shot jobs with no run pending or in progress, whose last run finished more than 30 days ago, or, if they have no run, that were last changed more than 30 days ago;
3. workers not seen for more than 24 hours.

Rows are deleted 1000 at a time, to keep locks short. Recurring jobs are never deleted, nor are runs in progress. Set `RUN_RETENTION_DAYS` to `None` to keep everything.
