# Quickstart

This page schedules a job that deletes old entries of the Django admin's log, in five steps. It assumes that the app is [installed](installation.md) in your project.

## 1. Write a handler

A handler is a function, or a class, that does the work. Its keyword arguments come from the job.

```python
# myapp/jobs.py
from datetime import timedelta

from django.contrib.admin.models import LogEntry
from django.utils import timezone


def prune_admin_log(days):
    """Delete the admin log entries older than ``days`` days."""
    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = LogEntry.objects.filter(action_time__lt=cutoff).delete()
    return {"deleted": deleted}
```

## 2. Register it

Handlers are registered in settings, under a key called the job type:

```python
# settings.py
CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
    },
}
```

## 3. Schedule a job

A job binds a job type and its arguments to a schedule. Create one in the admin, under *Cron tools › Jobs*, or in `python manage.py shell`:

```python
from django_cron_tools.models import Job

Job.objects.schedule(
    "prune_admin_log",
    cron="0 3 * * *",
    kwargs={"days": 90},
    name="Prune the admin log",
)
```

This job runs every day at 03:00 in your `TIME_ZONE`. Saving it raises a `ValidationError` if the job type is not registered, the cron expression is invalid, or the handler does not accept the arguments.

## 4. Run the scheduler

```console
$ python manage.py cron_worker
```

`cron_worker` checks for due jobs every 10 seconds and runs them, in threads by default. Stop it with Ctrl-C or SIGTERM: it lets runs in progress finish first, for up to 30 seconds. You can run several schedulers, on one host or on several; each occurrence still runs once. See [Running the scheduler](deployment.md) for production setups with docker-compose, Kubernetes or system cron.

## 5. Check what happens

To try a handler without waiting for its schedule, run it in your terminal with `cron_run`. The run is recorded like a scheduled one, and its result is printed:

```console
$ python manage.py cron_run prune_admin_log --kwargs '{"days": 90}'
Run 1 succeeded.
{
  "deleted": 0
}
```

In the admin, *Cron tools › Job runs* lists every run with its status, result and traceback, and *Cron tools › Workers* lists the workers, the `cron_worker`, `cron_tick` and `cron_run` processes. The [admin guide](admin.md) explains these screens to admin users, who manage jobs there. To check from a script that a scheduler is alive, use `cron_health`. It exits with 0 if a scheduler was seen in the last two minutes, and with 1 otherwise:

```console
$ python manage.py cron_health
$ echo $?
0
```

Where to go next:

- [Writing handlers](handlers.md): the registry, function and class handlers, the run context, argument validation, results and failures.
- [Scheduling jobs](scheduling.md): recurring and one-shot jobs, cron syntax, time zones and daylight-saving time, missed occurrences, retries, overlap and manual runs.
- [Configuration](configuration.md): every `CRON_TOOLS` setting and system check.
- [Running the scheduler](deployment.md): `cron_worker` and `cron_tick`, executors, databases, shutdown, and recipes for docker-compose, Kubernetes and system cron.
- [Monitoring and debugging](observability.md): the admin, `cron_health`, `cron_run`, signals, logging, Sentry and run retention.
- [Recipes](recipes.md): relating your models to jobs, creating jobs in data migrations, and testing handlers.
