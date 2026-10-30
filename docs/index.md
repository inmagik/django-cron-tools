# django-cron-tools

Run Python functions on a schedule in Django. Schedules are cron expressions or single points in time, stored in your database, editable at runtime from the Django admin or from Python, and checked against the function that will run them. Only Django and [croniter](https://pypi.org/project/croniter/) are required: there is no message broker, no Redis and no Celery.

To start, [install](installation.md) the app, then follow the [quickstart](quickstart.md). If you manage jobs in the Django admin without writing code, read the [admin guide](admin.md).

## What it is

- **Schedules in the database.** A recurring job has a cron expression; a one-shot job has a date and time. Saving a job checks that its function exists and accepts its arguments.
- **Correct timing.** Cron expressions are evaluated in your time zone, across daylight-saving changes. Occurrences missed while no scheduler was running run once when one starts again.
- **Safe with several schedulers.** Each occurrence runs once, even with several schedulers on several hosts. A job does not overlap with itself unless you allow it.
- **A record of every run**, with its status, timing, result and traceback, kept for 30 days by default. A command reports whether a scheduler is alive, for health checks.
- **Your choice of execution:** in sequence, in threads, or in subprocesses with hard timeouts.
- **Retries** with a fixed delay, **manual runs** from the admin or from Python, **signals**, **logging** and optional **Sentry** integration.

## What it is not

- **A task queue.** There is no broker and no backend for Celery, RQ or `django.tasks`. A handler can enqueue work on one of those itself.
- **A workflow engine.** Jobs do not depend on or trigger each other.
- **Code-defined schedules.** Jobs live in the database, not in settings. Create the ones your project needs in a [data migration](recipes.md#creating-jobs-in-data-migrations).
- **Second-precise.** Cron expressions have five fields and minute granularity. Non-standard extensions such as `L`, `W`, `#`, `?` and `@reboot` are rejected.
- **Tunable per job in every respect.** All jobs share one time zone, and retries use a fixed delay, with no backoff. Hard timeouts need the `process` executor.
- **A dashboard.** The user interface is the Django admin. Handlers' standard output is not captured: use logging.
