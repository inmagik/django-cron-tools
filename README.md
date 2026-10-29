# django-cron-tools

Run Python functions on a schedule in Django. Schedules are cron expressions or single points in time, stored in your database, editable at runtime from the Django admin or from Python, and checked against the function that will run them. Only Django and [croniter](https://pypi.org/project/croniter/) are required: there is no message broker, no Redis and no Celery.

## What it is

- **Schedules in the database.** A recurring job has a cron expression; a one-shot job has a date and time. Saving a job checks that its function exists and accepts its arguments.
- **Correct timing.** Cron expressions are evaluated in your time zone, across daylight-saving changes. Occurrences missed while the scheduler was down run once when it comes back.
- **Safe with several schedulers.** Each occurrence runs once, even with several scheduler processes on several hosts. A job does not overlap with itself unless you allow it.
- **A record of every run**, with its status, timing, result and traceback, kept for 30 days by default. A command reports whether the scheduler is alive, for health checks.
- **Your choice of execution:** in sequence, in threads, or in subprocesses with hard timeouts.
- **Retries** with a fixed delay, **manual runs** from the admin or from Python, **signals**, **logging** and optional **Sentry** integration.

## What it is not

- **A task queue.** There is no broker and no backend for Celery, RQ or `django.tasks`. A handler can enqueue work on one of those itself.
- **A workflow engine.** Jobs do not depend on or trigger each other.
- **Code-defined schedules.** Jobs live in the database, not in settings. Create the ones your project needs in a [data migration](docs/recipes.md#creating-jobs-in-data-migrations).
- **Second-precise.** Cron expressions have five fields and minute granularity. Non-standard extensions such as `L`, `W`, `#`, `?` and `@reboot` are rejected.
- **Tunable per job in every respect.** All jobs share one time zone, and retries use a fixed delay, with no backoff. Hard timeouts need the `process` executor.
- **A dashboard.** The user interface is the Django admin. Handlers' standard output is not captured: use logging.

## Requirements

- Python 3.10 or later and Django 4.2 or later.
- PostgreSQL or SQLite. MySQL and MariaDB are expected to work but are not tested ([Databases](docs/deployment.md#databases)).
- `USE_TZ = True`, the default for new projects.
- The `cron_worker` command needs a POSIX system such as Linux or macOS.

## Installation

```console
$ pip install django-cron-tools
```

Add the app to your settings:

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_cron_tools",
]
```

Then create its tables:

```console
$ python manage.py migrate
```

## Quickstart

### 1. Write a handler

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

### 2. Register it

Handlers are registered in settings, under a key called the job type:

```python
# settings.py
CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
    },
}
```

### 3. Schedule a job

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

### 4. Run the scheduler

```console
$ python manage.py cron_worker
```

The worker checks for due jobs every 10 seconds and runs them, in threads by default. Stop it with Ctrl-C or SIGTERM: it lets runs in progress finish first, for up to 30 seconds. You can run several workers, on one host or on several; each occurrence still runs once. See [Running the scheduler](docs/deployment.md) for production setups with docker-compose, Kubernetes or system cron.

### 5. Check what happens

To try a handler without waiting for its schedule, run it in your terminal with `cron_run`. The run is recorded like a scheduled one, and its result is printed:

```console
$ python manage.py cron_run prune_admin_log --kwargs '{"days": 90}'
Run 1 succeeded.
{
  "deleted": 0
}
```

In the admin, *Cron tools › Job runs* lists every run with its status, result and traceback, and *Cron tools › Workers* lists the schedulers. To check from a script that a scheduler is alive, use `cron_health`. It exits with 0 if a worker was seen in the last two minutes, and with 1 otherwise:

```console
$ python manage.py cron_health
$ echo $?
0
```

## Documentation

- [Writing handlers](docs/handlers.md): the registry, function and class handlers, the run context, argument validation, results and failures.
- [Scheduling jobs](docs/scheduling.md): recurring and one-shot jobs, cron syntax, time zones and daylight-saving time, missed occurrences, retries, overlap and manual runs.
- [Configuration](docs/configuration.md): every `CRON_TOOLS` setting and system check.
- [Running the scheduler](docs/deployment.md): `cron_worker` and `cron_tick`, executors, databases, shutdown, and recipes for docker-compose, Kubernetes and system cron.
- [Monitoring and debugging](docs/observability.md): the admin, `cron_health`, `cron_run`, signals, logging, Sentry and run retention.
- [Recipes](docs/recipes.md): relating your models to jobs, creating jobs in data migrations, and testing handlers.

## Translations

User-facing strings, such as model and field names, admin labels and messages, are in English and marked for translation. This release ships no translations. Catalogues under `django_cron_tools/locale/<lang>/` are welcome as contributions.

## License

MIT. See [LICENSE](LICENSE).
