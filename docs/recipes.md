# Recipes

The examples on this page build on the [quickstart](../README.md#quickstart), in an app called `myapp`.

## Relating your models to jobs

A job's kwargs suit plain values, such as ids and options. When a job needs more, such as a relation to your own models or data that changes between runs, keep that data in a model of yours with a `OneToOneField` to `Job`. The handler reaches it through the [run context](handlers.md#the-run-context), as `context.job.<related name>`.

For example, reminders that users schedule for themselves, each delivered by a one-shot job:

```python
# myapp/models.py
from django.conf import settings
from django.db import models

from django_cron_tools.models import Job


class Reminder(models.Model):
    """A message for a user, delivered when its job runs."""

    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="reminder")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    message = models.TextField()
    delivered_at = models.DateTimeField(null=True, blank=True)
```

```python
# myapp/reminders.py
from django.db import transaction
from django.utils import timezone

from django_cron_tools.models import Job

from .models import Reminder


def deliver_reminder(context):
    """Deliver the reminder of the job."""
    reminder = context.job.reminder
    # Send it by email, as a push notification...
    reminder.delivered_at = timezone.now()
    reminder.save(update_fields=["delivered_at"])
    return {"user": reminder.user.get_username()}


def remind(user, message, when):
    """Schedule a reminder of ``message`` for ``user`` at ``when``."""
    with transaction.atomic():
        job = Job.objects.schedule(
            "deliver_reminder", run_at=when, name=f"Remind {user}"
        )
        return Reminder.objects.create(job=job, user=user, message=message)
```

`remind()` creates the job and its reminder in one transaction: otherwise a scheduler could claim a job due now before its reminder exists.

Register the handler, and install the app so that Django finds its models:

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "myapp",
]

CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
        "deliver_reminder": "myapp.reminders.deliver_reminder",
    },
}
```

```console
$ python manage.py makemigrations myapp
$ python manage.py migrate
```

```pycon
>>> from datetime import timedelta
>>> from django.contrib.auth import get_user_model
>>> from django.utils import timezone
>>> from myapp.reminders import remind
>>> alice = get_user_model().objects.create_user("alice")
>>> reminder = remind(alice, "Renew your subscription", timezone.now() + timedelta(days=7))
>>> reminder.job
<Job: Remind alice>
>>> reminder.job.pk
2
```

To try the handler without waiting a week, run the job now:

```console
$ python manage.py cron_run --job 2
Run 2 succeeded.
{
  "user": "alice"
}
```

The relation's `on_delete` matters, because [retention](observability.md#run-history-and-retention) deletes concluded one-shot jobs once their runs are old. With `CASCADE`, as here, the reminder goes with its job. With `SET_NULL`, on a nullable field, it stays. Do not use `PROTECT` or `RESTRICT`: retention could not delete the job, and would fail.

### Showing your model in the admin

To edit a reminder on its job's page, subclass the library's `JobAdmin` with an inline, and register the subclass in its place:

```python
# myapp/admin.py
from django.contrib import admin

from django_cron_tools.admin import JobAdmin
from django_cron_tools.models import Job

from .models import Reminder


class ReminderInline(admin.StackedInline):
    model = Reminder


admin.site.unregister(Job)


@admin.register(Job)
class ProjectJobAdmin(JobAdmin):
    inlines = [ReminderInline, *JobAdmin.inlines]
```

Importing `django_cron_tools.admin` registers the library's admin classes, so `unregister()` works wherever `myapp` is in `INSTALLED_APPS`. `JobAdmin.inlines` holds the inline of the job's recent runs. `JobRunAdmin` and `WorkerAdmin` can be replaced the same way.

## Creating jobs in data migrations

Jobs live in the database, not in settings. To create the jobs that your project needs everywhere it is deployed, write a data migration:

```console
$ python manage.py makemigrations myapp --empty --name schedule_pruning
```

```python
# myapp/migrations/0002_schedule_pruning.py
from django.db import migrations
from django.utils import timezone

from django_cron_tools import cron

NAME = "Prune the admin log weekly"
CRON = "0 4 * * sun"


def schedule_pruning(apps, schema_editor):
    Job = apps.get_model("django_cron_tools", "Job")
    Job.objects.create(
        name=NAME,
        job_type="prune_admin_log",
        kwargs={"days": 365},
        cron_expression=CRON,
        # The models of migrations do not run Job.save(), which computes it.
        next_run_at=cron.next_occurrence(CRON, timezone.now()),
    )


def unschedule_pruning(apps, schema_editor):
    Job = apps.get_model("django_cron_tools", "Job")
    Job.objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("myapp", "0001_initial"),
        ("django_cron_tools", "0001_initial"),
    ]

    operations = [migrations.RunPython(schedule_pruning, unschedule_pruning)]
```

```console
$ python manage.py migrate
```

Migrations work on historical models, which have the fields of `Job` but not its methods: `Job.objects.schedule()` does not exist there, and `save()` neither validates the job nor computes its `next_run_at`. A job created without a `next_run_at` never runs, so set it yourself: `cron.next_occurrence(expression, timezone.now())` for a recurring job, `run_at` for a one-shot job. Since nothing validates the job type and the kwargs, check the job's first run, or run it once with [`cron_run --job`](observability.md#running-a-handler-by-hand-cron_run).

```pycon
>>> from django_cron_tools.models import Job
>>> job = Job.objects.get(name="Prune the admin log weekly")
>>> job.next_run_at.strftime("%A %H:%M")
'Sunday 04:00'
```

The migration also runs when your tests create their database, so its jobs exist in your tests too.

## Testing handlers and schedules

A handler is a function or a class: test it by calling it. To test a job end to end, in the scheduler, call `run_due_jobs(now)` from `django_cron_tools.scheduler`: it does one pass, as `cron_tick` does, at the time you give it, and returns once the runs have finished.

```python
# myapp/tests.py
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from django_cron_tools.models import JobRun
from django_cron_tools.scheduler import run_due_jobs

from .reminders import remind


@override_settings(
    CRON_TOOLS={
        **settings.CRON_TOOLS,
        "EXECUTOR": "sequential",
        "RUN_RETENTION_DAYS": None,
    }
)
class ReminderTests(TestCase):
    def test_reminder_is_delivered_when_due(self):
        alice = get_user_model().objects.create_user("alice")
        when = timezone.now() + timedelta(days=7)
        reminder = remind(alice, "Renew your subscription", when)

        run_due_jobs(now=when - timedelta(minutes=1))
        self.assertFalse(reminder.job.runs.exists())

        run_due_jobs(now=when)
        run = reminder.job.runs.get()
        self.assertEqual(run.status, JobRun.Status.SUCCEEDED)
        self.assertEqual(run.result, {"user": "alice"})
        reminder.refresh_from_db()
        self.assertIsNotNone(reminder.delivered_at)
```

```console
$ python manage.py test myapp
```

- Use the `sequential` executor in tests. With the default `thread` executor, runs execute in other threads, on other database connections, which cannot see the data of a `TestCase`'s transaction.
- Turn retention off with `"RUN_RETENTION_DAYS": None` when `now` is more than a day ahead. Each pass ends with retention, at the same `now`, and would delete the pass's own worker as one not seen for a day: the pass then fails.
- `run_due_jobs()` runs every job due at `now`, including those of your data migrations: look runs up by job rather than expecting a given number.
- Missed occurrences are [coalesced](scheduling.md#missed-occurrences): a `now` far in the future gives one run per job, not one per occurrence.
