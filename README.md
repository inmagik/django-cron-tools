# django-cron-tools

Run Python functions on a schedule in Django. Schedules are cron expressions or single points in time, stored in your database, editable at runtime from the Django admin or from Python, and checked against the function that will run them. Only Django and [croniter](https://pypi.org/project/croniter/) are required: there is no message broker, no Redis and no Celery.

## What it is

- **Schedules in the database.** A recurring job has a cron expression; a one-shot job has a date and time. Saving a job checks that its function exists and accepts its arguments.
- **Correct timing.** Cron expressions are evaluated in your time zone, across daylight-saving changes. Occurrences missed while no scheduler was running run once when one starts again.
- **Safe with several schedulers.** Each occurrence runs once, even with several schedulers on several hosts. A job does not overlap with itself unless you allow it.
- **A record of every run**, with its status, timing, result and traceback, kept for 30 days by default. A command reports whether a scheduler is alive, for health checks.
- **Your choice of execution:** in sequence, in threads, or in subprocesses with hard timeouts.
- **Retries** with a fixed delay, **manual runs** from the admin or from Python, **signals**, **logging** and optional **Sentry** integration.

## Installation

```console
$ pip install django-cron-tools
```

## Documentation

The documentation is at <https://django-cron-tools.readthedocs.io/>: installation, a quickstart, a guide for developers, and a guide for admin users, who manage jobs in the Django admin without writing code. The [changelog](https://django-cron-tools.readthedocs.io/en/stable/changelog/) lists the changes of each release.

## License

MIT. See [LICENSE](LICENSE).
