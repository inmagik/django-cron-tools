# Scheduling jobs

A job binds a job type and its kwargs to a schedule. A **recurring job** has a cron expression. A **one-shot job** has a `run_at` date and time. Jobs are rows of the `django_cron_tools.models.Job` model: create and edit them from Python, in the Django admin, or in [data migrations](recipes.md#creating-jobs-in-data-migrations).

The examples on this page build on the [quickstart](../README.md#quickstart) and run in `python manage.py shell`.

## Creating jobs

`Job.objects.schedule(job_type, *, cron=None, run_at=None, kwargs=None, **fields)` creates and returns a job. Pass exactly one of `cron` and `run_at`, otherwise it raises `TypeError`. `fields` are any other fields of the job:

```pycon
>>> from datetime import timedelta
>>> from django.utils import timezone
>>> from django_cron_tools.models import Job
>>> nightly = Job.objects.schedule(
...     "prune_admin_log",
...     cron="30 2 * * *",
...     kwargs={"days": 30},
...     tag="maintenance",
... )
>>> nightly.next_run_at
datetime.datetime(..., 2, 30, tzinfo=datetime.timezone.utc)
>>> once = Job.objects.schedule(
...     "prune_admin_log",
...     run_at=timezone.now() + timedelta(hours=2),
...     kwargs={"days": 7},
...     max_retries=3,
...     retry_delay=300,
... )
>>> once.next_run_at == once.run_at
True
>>> once.is_one_shot, once.is_concluded
(True, False)
```

| Field | Default | Meaning |
|---|---|---|
| `name` | `""` | Optional description, shown as the job's name in the admin. Without it, the job is shown by its handler's label and schedule, such as `prune_admin_log (30 2 * * *)`. |
| `job_type` | | The [registry](handlers.md#registering-handlers) key of the handler. |
| `kwargs` | `{}` | A JSON object, passed to the handler as keyword arguments. |
| `cron_expression` | `None` | Set for recurring jobs (the `cron` argument of `schedule()`). |
| `run_at` | `None` | Set for one-shot jobs: an aware `datetime`. |
| `enabled` | `True` | Disabled jobs are not scheduled. |
| `allow_overlap` | `False` | Whether a run may start while another run of the job is in progress ([Overlap](#overlap)). |
| `max_retries` | `0` | How many times a failed run is retried ([Retries](#retries)). |
| `retry_delay` | `60` | Seconds between a failure and its retry. |
| `tag` | `""` | A free label, for grouping and filtering. |

The library manages two more fields, which are read-only in the admin: `next_run_at`, when the job is next due, and `retry_count`, the number of retries already used for the current occurrence. `save()` ignores values you assign to them. A job also has `created_at` and `updated_at`, and the properties `is_recurring`, `is_one_shot` and `is_concluded` (a one-shot job with no run left to do).

`schedule()` is a shortcut for `Job.objects.create()`, which works too, as does `Job(...).save()`.

## Validation

`Job.save()` validates the job every time, including through `Job.objects.create()`, `schedule()` and the admin. It checks, in this order, and stops at the first problem:

1. Exactly one of `cron_expression` and `run_at` is set. An empty `cron_expression` counts as unset.
2. The cron expression is valid ([Cron expressions](#cron-expressions)).
3. The job type is registered, and its handler can be imported. Validation imports the handler's module, in the process that saves the job.
4. The kwargs suit the handler ([Validating arguments](handlers.md#validating-arguments)).

A problem raises `django.core.exceptions.ValidationError`, attached to the field it is about:

```pycon
>>> from django_cron_tools.models import Job
>>> Job.objects.schedule("prune_admin_log", cron="0 3 * * *", kwargs={"weeks": 12})
Traceback (most recent call last):
  ...
django.core.exceptions.ValidationError: {'kwargs': ["The kwargs do not match the handler: missing a required argument: 'days'."]}
>>> Job.objects.schedule("prune_admin_log", cron="0 3 * *", kwargs={"days": 90})
Traceback (most recent call last):
  ...
django.core.exceptions.ValidationError: {'cron_expression': ["'0 3 * *' is not a valid cron expression."]}
>>> Job.objects.schedule("backup", cron="0 3 * * *")
Traceback (most recent call last):
  ...
django.core.exceptions.ValidationError: {'job_type': ["'backup' is not a registered job type."]}
```

**`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL bypass validation.** They also bypass the computation of `next_run_at`, which happens in `save()`: a job created with `bulk_create()` has no `next_run_at` and never runs, and a `cron_expression` changed with `update()` keeps the old `next_run_at`, so the job runs once more on the old schedule. Saving such a job later does not repair it, since `save()` computes `next_run_at` only when the schedule changes ([Changing a job](#changing-disabling-and-deleting-jobs)). Before each run, the executing process checks the job type and the kwargs again ([Validating arguments](handlers.md#validating-arguments)). A job whose cron expression is invalid does not run: when it is next due, the scheduler empties its `next_run_at` and logs an error, and the job stays unscheduled until a `save()` gives it a valid expression. To create or change several jobs, save them one by one:

```pycon
>>> from django_cron_tools.models import Job
>>> for job in Job.objects.filter(tag="maintenance"):
...     job.cron_expression = "0 4 * * *"
...     job.save()
>>> Job.objects.get(tag="maintenance").next_run_at
datetime.datetime(..., 4, 0, tzinfo=datetime.timezone.utc)
```

`update()` is fine for fields that neither need validation nor change the schedule. The admin's *Disable* action uses `update(enabled=False)`: disabling a job leaves its `next_run_at` alone anyway ([Changing a job](#changing-disabling-and-deleting-jobs)).

## Cron expressions

A cron expression has five fields, separated by spaces:

| Field | Values |
|---|---|
| minute | 0–59 |
| hour | 0–23 |
| day of month | 1–31 |
| month | 1–12, or `jan`–`dec` |
| day of week | 0–7, or `sun`–`sat`. Both 0 and 7 are Sunday. |

Each field is `*`, a value, a range `a-b`, a step `*/n` or `a-b/n`, or a comma-separated list of those. Names are case-insensitive. These aliases are accepted, in lower case: `@yearly` and `@annually` (`0 0 1 1 *`), `@monthly` (`0 0 1 * *`), `@weekly` (`0 0 * * 0`), `@daily` and `@midnight` (`0 0 * * *`), and `@hourly` (`0 * * * *`).

| Expression | Runs |
|---|---|
| `*/15 * * * *` | Every 15 minutes. |
| `0 9 * * mon-fri` | At 09:00 on weekdays. |
| `30 2 1 * *` | At 02:30 on the first day of each month. |
| `0 8,20 * * *` | At 08:00 and 20:00. |
| `0 9 1 * mon` | At 09:00 on the first day of each month, and on every Monday. |

As in standard cron, when both the day of month and the day of week are restricted, a day that matches either of them is enough, as the last example shows.

Anything else is rejected when the job is saved: six- or seven-field expressions, the extensions `L`, `W`, `#` and `?`, `@reboot`, values out of range, ranges that wrap around such as `fri-mon` (write `mon,fri-sun`), steps on a single value such as `5/15` (write `5-59/15`), and expressions that never match, such as `0 0 30 2 *`. Validate an expression, or preview it, with the helpers of `django_cron_tools.cron`:

```pycon
>>> from datetime import datetime, timezone
>>> from django_cron_tools import cron
>>> cron.validate_expression("0 9 * * mon-fri")
>>> cron.validate_expression("0 9 * * mon#2")
Traceback (most recent call last):
  ...
django.core.exceptions.ValidationError: ["'0 9 * * mon#2' is not a valid cron expression."]
>>> after = datetime(2026, 1, 1, tzinfo=timezone.utc)
>>> cron.next_occurrence("0 9 * * mon-fri", after)
datetime.datetime(2026, 1, 1, 9, 0, tzinfo=datetime.timezone.utc)
>>> for occurrence in cron.upcoming("0 9 1 * mon", 3, after=after):
...     print(occurrence)
2026-01-01 09:00:00+00:00
2026-01-05 09:00:00+00:00
2026-01-12 09:00:00+00:00
```

`next_occurrence(expr, after, tz=None)` returns the first occurrence strictly after `after`. `upcoming(expr, count, after=None, tz=None)` returns the next `count` occurrences after `after`, which defaults to now. Both return aware datetimes in UTC. `tz` is a zone name or a `tzinfo`, and defaults to the configured zone.

## Time zones and daylight-saving time

Cron expressions are evaluated as wall-clock times in `CRON_TOOLS["TIME_ZONE"]`, which defaults to your `TIME_ZONE` setting. Every job uses that zone. Datetimes are stored in UTC, as Django does with `USE_TZ = True`. A one-shot job's `run_at` is a point in time, independent of the zone: pass an aware datetime.

Where daylight-saving time starts or ends, the wall clock skips or repeats an hour. The library handles both cases:

- **When the clock skips an hour,** the times in that hour do not exist and produce no occurrence. In `Europe/Rome`, `30 2 * * *` does not run on 29 March 2026, when the clock goes from 02:00 to 03:00.
- **When the clock repeats an hour,** a time in that hour runs once, the first time it comes. On 25 October 2026, `30 2 * * *` runs at 02:30 summer time (00:30 UTC), and not at 02:30 winter time an hour later.
- So an expression such as `*/15 * * * *` has no occurrences while the hour is repeated: it pauses for an hour.

```pycon
>>> from datetime import datetime, timezone
>>> from zoneinfo import ZoneInfo
>>> from django_cron_tools import cron
>>> rome = ZoneInfo("Europe/Rome")
>>> spring = datetime(2026, 3, 27, tzinfo=timezone.utc)
>>> for occurrence in cron.upcoming("30 2 * * *", 3, after=spring, tz=rome):
...     print(occurrence.astimezone(rome))
2026-03-27 02:30:00+01:00
2026-03-28 02:30:00+01:00
2026-03-30 02:30:00+02:00
>>> autumn = datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc)
>>> for occurrence in cron.upcoming("*/30 * * * *", 3, after=autumn, tz=rome):
...     print(occurrence, occurrence.astimezone(rome))
2026-10-25 00:30:00+00:00 2026-10-25 02:30:00+02:00
2026-10-25 02:00:00+00:00 2026-10-25 03:00:00+01:00
2026-10-25 02:30:00+00:00 2026-10-25 03:30:00+01:00
```

## When jobs run

A job is due when it is enabled and its `next_run_at` has passed. Each scheduler process, `cron_worker` or `cron_tick` ([Running the scheduler](deployment.md)), looks for due jobs and claims each one with a conditional update of its `next_run_at`. Only one process can win that update, so each occurrence produces one run, however many schedulers are running. A recurring job's `next_run_at` then moves to its first occurrence after the current time. A one-shot job's becomes empty.

Each run is recorded as a `django_cron_tools.models.JobRun`, with the occurrence it serves in `scheduled_for`.

### Missed occurrences

If no scheduler ran for a while, a recurring job may have missed several occurrences. When a scheduler comes back, it runs the job **once**: the run's `scheduled_for` is the oldest missed occurrence, and `next_run_at` jumps to the first occurrence after the current time. Late occurrences are never dropped, however late they are, and never run more than once. A handler that must cover each missed period can read `context.scheduled_for` and the previous run ([The run context](handlers.md#the-run-context)).

### One-shot jobs

- When it is created, a one-shot job's `next_run_at` is its `run_at`. If `run_at` is already past, the job is due at once.
- When it is claimed, `next_run_at` becomes empty.
- If the run succeeds, or fails without a retry left, the job is **concluded**: it stays in the database, with an empty `next_run_at`, and the admin lists it as concluded. It is never deleted before it has run. [Retention](observability.md#run-history-and-retention) deletes concluded jobs once their runs are older than `RUN_RETENTION_DAYS`.
- If the run fails for a reason that is retried, and the job has a retry left, `next_run_at` is set to the time of the retry.
- Editing a concluded job's `run_at` schedules it again, as does disabling and enabling it.

## Retries

With `max_retries` greater than 0, a run that fails for a reason that is retried ([Failures](handlers.md#failures)) is tried again `retry_delay` seconds later:

- `retry_count` grows by one, and `next_run_at` is set to the time of the retry. The retry is a run with trigger `retry`, and `attempt` 2 for the first retry, 3 for the second, and so on. Its `scheduled_for` is the time the retry was due.
- For a recurring job, a pending retry replaces the occurrences that fall before it, as a missed occurrence would. Once the retry is claimed, `next_run_at` moves to the first occurrence after the current time.
- Once the retries are used up, `retry_count` goes back to 0 and the job waits for its next occurrence: a one-shot job is concluded. A success also sets `retry_count` back to 0.

A retry is scheduled only if `next_run_at` still holds the value the run's claim gave it. If someone changed the job's schedule while the run was in progress, or another of its occurrences was claimed and [skipped](#overlap) meanwhile, the failure is not retried. Retries use a fixed delay, with no backoff.

Failures with reason `not_registered` or `invalid_kwargs` are never retried: they end the occurrence's retries at once. Manual runs and skipped runs are never retried either, and leave the job's retries alone.

## Overlap

By default, a job does not overlap with itself. When a run is about to start, whether scheduled, a retry or manual, and another run of the same job is still `running`:

- the new run is recorded with status `skipped`, and an `error` naming the run in progress;
- the occurrence counts as done: `next_run_at` moves on, and `retry_count` is unchanged;
- a warning is logged, and no signal is sent.

Set `allow_overlap=True` on a job to let its runs start regardless.

## Manual runs

`job.run_now()` asks for a run of the job now. It creates a pending run with trigger `manual`, which the next scheduler pass claims before any due job and executes. The calling process never runs the handler, so it is safe to call from a web request:

```pycon
>>> from django_cron_tools.models import Job
>>> job = Job.objects.get(name="Prune the admin log")
>>> run = job.run_now()
>>> print(run.status, run.trigger, run.scheduled_for)
pending manual None
```

A worker picks it up within `POLL_INTERVAL` seconds. Here, a single pass of `cron_tick` does it:

```console
$ python manage.py cron_tick
```

```pycon
>>> from django_cron_tools.models import Job
>>> job = Job.objects.get(name="Prune the admin log")
>>> [(run.trigger, run.status) for run in job.runs.all()]
[('manual', 'succeeded')]
```

Manual runs:

- work on disabled and concluded jobs too;
- leave `next_run_at` and `retry_count` unchanged, and are never retried;
- follow the [overlap](#overlap) rule;
- are claimed by the first scheduler pass that starts after they are requested: a run requested during a pass of `cron_tick`, for instance by a handler, waits for the next tick;
- stay pending while no scheduler is running.

The admin's *Run now* action calls `run_now()` for the selected jobs. To run a job in your terminal instead, and see its result there, use [`cron_run --job`](observability.md#running-a-handler-by-hand-cron_run).

## Changing, disabling and deleting jobs

`save()` computes `next_run_at` again, and sets `retry_count` back to 0, when:

- the job is being created;
- its `cron_expression` or `run_at` changed;
- `enabled` changed from false to true.

The new `next_run_at` is the first occurrence after the current time for a recurring job, and `run_at` for a one-shot job. So a recurring job does not catch up on the time it spent disabled. Disabling a job leaves `next_run_at` unchanged, and changes to other fields, such as `kwargs` or `job_type`, do not affect it. A run that is in progress keeps the kwargs it started with.

Deleting a job keeps its runs: their `job` becomes empty, and they keep the job type and kwargs they ran with.

## Python API

| API | Does |
|---|---|
| `Job.objects.schedule(job_type, *, cron=None, run_at=None, kwargs=None, **fields)` | Creates a job ([Creating jobs](#creating-jobs)). |
| `job.run_now()` | Creates a pending manual run, and returns it ([Manual runs](#manual-runs)). |
| `django_cron_tools.scheduler.run_due_jobs(now=None)` | Does one scheduler pass, as `cron_tick` does, and returns the runs it claimed, skipped ones included. `now` can be set for tests ([Testing](recipes.md#testing-handlers-and-schedules)). |
| `django_cron_tools.cron` | `validate_expression(expr)`, `next_occurrence(expr, after, tz=None)` and `upcoming(expr, count, after=None, tz=None)` ([Cron expressions](#cron-expressions)). |
| `django_cron_tools.registry` | `get_entry(job_type)` and `entries()` ([The registry API](handlers.md#the-registry-api)). |
