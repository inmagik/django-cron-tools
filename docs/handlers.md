# Writing handlers

A handler is the Python callable that does a job's work: a function, or a class whose instances are called. A job stores the handler's job type and the keyword arguments to call it with, so one handler can serve many jobs.

The examples on this page build on the [quickstart](../README.md#quickstart).

## Registering handlers

Handlers are registered in `CRON_TOOLS["HANDLERS"]`, a dict that maps each job type to an entry. An entry is either the dotted import path of the handler, or a dict:

```python
# settings.py
from django.utils.translation import gettext_lazy as _

CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
        "deactivate_users": "myapp.accounts.deactivate_users",
        "count_signups": {
            "handler": "myapp.reports.count_signups",
            "label": _("Count sign-ups"),
        },
        "export_users": {
            "handler": "myapp.reports.ExportUsers",
            "label": _("Export users"),
            "executor": "process",
            "timeout": 600,
            "extra": {"category": "reports"},
        },
    },
}
```

| Key | Required | Meaning |
|---|---|---|
| `handler` | yes | Dotted import path of a function or a class. |
| `label` | no | Human-readable name, shown in the admin. Defaults to the job type. Wrap it in `gettext_lazy` to translate it. |
| `executor` | no | `"sequential"`, `"thread"` or `"process"`. Overrides `CRON_TOOLS["EXECUTOR"]` for this handler ([Executors](#executors-and-timeouts)). |
| `timeout` | no | Seconds. Overrides `CRON_TOOLS["DEFAULT_TIMEOUT"]`. Only the `process` executor enforces it. |
| `extra` | no | A dict that the library does not interpret, for your own metadata. Read it through the [registry API](#the-registry-api). |

The job type is stored in each job, so pick keys you will keep. It can be at most 100 characters long. System checks report entries with unknown keys, a missing `handler`, an invalid `executor`, or a `timeout` that the executor will not enforce ([System checks](configuration.md#system-checks)).

Handlers are imported lazily, the first time they are needed:

- **When a job is saved,** to validate it. This happens in the process that saves the job, such as your web server.
- **When a run executes.** If the handler cannot be imported, the run fails with reason `exception` and the import traceback.
- **When a scheduler starts.** `cron_worker` and `cron_tick` import every registered handler and log a warning for each one that fails, but keep running. `python manage.py check --deploy` reports them too.

If you remove a job type from the registry, its jobs stay in the database. Their runs fail with reason `not_registered`, saving them raises a `ValidationError`, and the admin shows the job type as *(not registered)*.

## Function handlers

A function handler is called with the job's `kwargs` as keyword arguments. Any signature works: required and optional parameters, keyword-only parameters, `**kwargs`.

```python
# myapp/accounts.py
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone


def deactivate_users(days, dry_run=False):
    """Deactivate the users who have not logged in for ``days`` days."""
    cutoff = timezone.now() - timedelta(days=days)
    users = get_user_model().objects.filter(is_active=True, last_login__lt=cutoff)
    if dry_run:
        return {"would_deactivate": users.count()}
    return {"deactivated": users.update(is_active=False)}


def validate_deactivate_users(kwargs):
    days = kwargs["days"]
    if not isinstance(days, int) or days < 30:
        raise ValidationError("days must be a whole number of at least 30.")


deactivate_users.validate_kwargs = validate_deactivate_users
```

If the function declares a parameter named `context`, it also gets the [run context](#the-run-context). The parameter must be one that can be passed by keyword:

```python
# myapp/reports.py
import csv
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone


def count_signups(context, days=1):
    """Count the users who joined in the ``days`` days before the occurrence."""
    # scheduled_for is None for manual runs.
    end = context.scheduled_for or timezone.now()
    start = end - timedelta(days=days)
    users = get_user_model().objects.filter(date_joined__gte=start, date_joined__lt=end)
    count = users.count()
    context.logger.info("%d users joined between %s and %s.", count, start, end)
    return {"start": start, "end": end, "signups": count}


class ExportUsers:
    """Write the active users to a CSV file."""

    def __init__(self, context):
        self.context = context

    def __call__(self, path):
        users = get_user_model().objects.filter(is_active=True).order_by("username")
        rows = users.values_list("username", "email")
        with open(path, "w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["username", "email"])
            writer.writerows(rows)
        self.context.logger.info("Exported %d users to %s.", len(rows), path)
        return {"path": path, "users": len(rows)}

    @staticmethod
    def validate_kwargs(kwargs):
        if not str(kwargs["path"]).endswith(".csv"):
            raise ValidationError("path must end with .csv.")
```

`count_signups` counts the sign-ups of the day before its occurrence, not the day before `now`. When the scheduler runs a missed occurrence late ([Missed occurrences](scheduling.md#missed-occurrences)), it still reports on the day before that occurrence.

## Class handlers

A class handler, such as `ExportUsers` above, is instantiated with the run context, and the instance is then called with the job's `kwargs`: `ExportUsers(context)(**kwargs)`. The arguments are checked against the signature of `__call__`. Use a class when the work is easier to split into methods, or to share code between handlers through inheritance.

A class is detected with `inspect.isclass`, so any other callable, such as a `functools.partial`, is treated as a function.

## The run context

The context is a frozen `django_cron_tools.context.RunContext` dataclass:

| Attribute | Type | Meaning |
|---|---|---|
| `job` | `Job` or `None` | The job. `None` for an ad-hoc run of `cron_run`, or once the job has been deleted. |
| `run` | `JobRun` | The run being executed. |
| `job_type` | `str` | The job type. |
| `kwargs` | `dict` | A copy of the run's kwargs: changing it changes nothing. |
| `scheduled_for` | `datetime` or `None` | The occurrence this run serves: for a retry, the time the retry was due. `None` for manual runs. |
| `attempt` | `int` | 1 for the first attempt at an occurrence, 2 for the first retry, and so on. |
| `trigger` | `str` | `"schedule"`, `"retry"` or `"manual"`. |
| `logger` | `logging.LoggerAdapter` | A logger named `django_cron_tools.handlers.<job type>`, which adds `job_id`, `job_type` and `run_id` to the `extra` of every record. |

`context` is a reserved name: it cannot be a key of a job's `kwargs`.

## Validating arguments

When a job is saved, its `kwargs` are checked against the handler, in this order:

1. `kwargs` is a dict, with no `context` key.
2. The handler's signature accepts them: no required argument is missing and, unless the handler takes `**kwargs`, no key is unknown. The `context` parameter is left out of this check.
3. If the handler has a `validate_kwargs(kwargs)` hook, it accepts them.

The hook is where checks on values go. On a function, it is an attribute of the function, as for `deactivate_users` above. On a class, it is a `staticmethod` or a `classmethod`, as for `ExportUsers`. It receives the kwargs once they match the signature, and rejects them by raising `django.core.exceptions.ValidationError`. Its messages are reported under the job's `kwargs` field, in the admin and in the error raised by `save()`. It should raise nothing else: any other exception goes up through `save()` unchanged.

`cron_run` applies the same checks before an ad-hoc run:

```console
$ python manage.py cron_run deactivate_users --kwargs '{"days": 7}'
kwargs: days must be a whole number of at least 30.
$ echo $?
1
$ python manage.py cron_run deactivate_users --kwargs '{"days": 365, "dry_run": true}'
Run 2 succeeded.
{
  "would_deactivate": 0
}
```

Jobs can still reach the database without these checks, through `QuerySet.update()` for instance ([Validation](scheduling.md#validation)), and the handler's code can change after a job was saved. So before each run, the executing process checks again that the job type is registered and that the kwargs pass checks 2 and 3. If not, the run fails with reason `not_registered` or `invalid_kwargs`, without calling the handler.

## Results

What a handler returns is stored in the run's `result`, a JSON field:

- `None` is stored as null.
- Any other value is encoded with Django's `DjangoJSONEncoder`, which also handles dates, times, decimals and UUIDs. If it can be encoded and the encoded JSON fits in `CRON_TOOLS["RESULT_MAX_SIZE"]` bytes (64 KiB by default), it is stored as JSON. It is stored as it decodes: tuples become lists, and dates become strings.
- Otherwise its `repr()`, cut to `RESULT_MAX_SIZE` characters, is stored as a JSON string.

The `job_succeeded` signal gets the value itself, before it is encoded.

```console
$ python manage.py cron_run count_signups
Run 3 succeeded.
{
  "start": "...",
  "end": "...",
  "signups": 0
}
```

## Failures

A handler fails by raising an exception. The run is then stored with status `failed`, reason `exception`, an `error` such as `ValueError: days must be positive`, and the formatted traceback. Every run ends with one of these failure reasons, or none if it succeeded:

| Reason | Cause | Retried |
|---|---|---|
| `exception` | The handler raised an exception, or could not be imported, or the child process of a `process` run exited without recording an outcome (the error gives its exit code). | yes |
| `timeout` | The `process` executor stopped the child after the run's timeout. | yes |
| `interrupted` | The worker shut down before the run completed. | yes |
| `abandoned` | The worker running it stopped sending heartbeats, for instance because it was killed. | yes |
| `not_registered` | The job type is missing from the registry. | no |
| `invalid_kwargs` | The kwargs no longer match the handler's signature, or its `validate_kwargs` rejects them. | no |

"Retried" means that the job's retries apply, if it has any ([Retries](scheduling.md#retries)). A run that is `interrupted` or `abandoned` may have done some or all of its work before it stopped, so write handlers that can safely run again.

The library does not capture what handlers print. Use logging: `context.logger`, or any logger of your own ([Logging](observability.md#logging)).

## Executors and timeouts

The executor decides where a run executes. It is the handler entry's `executor`, or `CRON_TOOLS["EXECUTOR"]`, which defaults to `"thread"`:

| Executor | Where the handler runs | Timeout |
|---|---|---|
| `sequential` | In the scheduler's main thread. The scheduler claims nothing else until the run ends. | Not enforced. |
| `thread` | In a thread pool of `MAX_WORKERS` threads. Each run gets a fresh database connection, closed when the run ends. Handlers must be thread-safe. | Not enforced. |
| `process` | In a child process: `python -m django cron_run --run <id>` by default ([`PROCESS_COMMAND`](configuration.md#settings)). | Enforced. |

A scheduler process executes at most `MAX_WORKERS` runs at a time, whatever their executors. `cron_run` always executes the handler in its own process, whatever its executor, and so never enforces a timeout.

The `process` executor isolates the handler: a crash or a memory leak in it does not affect the scheduler, and a run that hangs can be stopped at its timeout. The child inherits the scheduler's environment, working directory, standard output and standard error. A run's timeout is the handler entry's `timeout`, otherwise `CRON_TOOLS["DEFAULT_TIMEOUT"]` (none by default). It counts from the child's start, so it includes Django's startup. When it expires, the scheduler sends SIGTERM to the child, then SIGKILL after `KILL_GRACE` seconds, and records the run as failed with reason `timeout`.

`export_users` above uses the `process` executor. To see it at work, add a user and a one-shot job due now, in `python manage.py shell`:

```python
from django.contrib.auth import get_user_model
from django.utils import timezone

from django_cron_tools.models import Job

get_user_model().objects.create_user("alice", "alice@example.com")
Job.objects.schedule(
    "export_users", run_at=timezone.now(), kwargs={"path": "users.csv"}
)
```

Then run the due jobs once with `cron_tick`, which waits for them to finish:

```console
$ python manage.py cron_tick
```

The run executed in a child process, and wrote `users.csv`:

```pycon
>>> from django_cron_tools.models import JobRun
>>> run = JobRun.objects.get(job_type="export_users")
>>> run.status, run.result
('succeeded', {'path': 'users.csv', 'users': 1})
```

## The registry API

`django_cron_tools.registry` reads the registry, for instance to use the `extra` metadata in your own code:

```pycon
>>> from django_cron_tools import registry
>>> entry = registry.get_entry("export_users")
>>> str(entry.label), entry.path, entry.executor, entry.timeout, entry.extra
('Export users', 'myapp.reports.ExportUsers', 'process', 600, {'category': 'reports'})
>>> entry.load()
<class 'myapp.reports.ExportUsers'>
>>> [entry.key for entry in registry.entries()]
['prune_admin_log', 'deactivate_users', 'count_signups', 'export_users']
>>> registry.get_entry("nightly_backup")
Traceback (most recent call last):
  ...
django_cron_tools.exceptions.HandlerNotRegistered: Job type 'nightly_backup' is not registered.
```

`get_entry(job_type)` returns a frozen `HandlerEntry` with the fields `key`, `label`, `path`, `executor`, `timeout` and `extra`, where `executor` and `timeout` already fall back to the defaults. Its `load()` method imports the handler. `entries()` returns every entry, in the order of the settings.
