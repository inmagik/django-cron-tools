from datetime import datetime, timezone

import pytest
import time_machine
from django.core.exceptions import ValidationError
from django.test import override_settings

from django_cron_tools.models import Job
from django_cron_tools.scheduler import run_due_jobs

HANDLERS = {
    "echo": "tests.handlers.echo",
    "countdown": "tests.handlers.countdown",
}

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    # Sequential runs execute in the test's thread, so they see its transaction.
    with override_settings(CRON_TOOLS={"HANDLERS": HANDLERS, "EXECUTOR": "sequential"}):
        yield


def at(hour, minute=0, second=0, day=1):
    return datetime(2026, 1, day, hour, minute, second, tzinfo=timezone.utc)


def errors(**fields):
    """The errors, by field, that ``Job.objects.create(**fields)`` raises."""
    with pytest.raises(ValidationError) as excinfo:
        Job.objects.create(**fields)
    return excinfo.value.message_dict


def test_valid_job_is_saved():
    job = Job.objects.create(job_type="countdown", run_at=at(10), kwargs={"days": 3})

    assert Job.objects.get(pk=job.pk).kwargs == {"days": 3}


@pytest.mark.parametrize(
    "schedule",
    [
        pytest.param({}, id="neither"),
        pytest.param({"cron_expression": ""}, id="empty cron expression"),
        pytest.param({"cron_expression": "0 3 * * *", "run_at": at(10)}, id="both"),
    ],
)
def test_job_needs_exactly_one_of_cron_expression_and_run_at(schedule):
    assert errors(job_type="echo", **schedule) == {
        "__all__": ["Set exactly one of cron expression and run at."]
    }


def test_empty_cron_expression_is_stored_as_null():
    job = Job.objects.create(job_type="echo", cron_expression="", run_at=at(10))

    assert Job.objects.get(pk=job.pk).cron_expression is None


def test_invalid_cron_expression_is_invalid():
    assert errors(job_type="echo", cron_expression="0 3 * * * *") == {
        "cron_expression": ["'0 3 * * * *' is not a valid cron expression."]
    }


def test_unregistered_job_type_is_invalid():
    assert errors(job_type="nope", run_at=at(10)) == {
        "job_type": ["'nope' is not a registered job type."]
    }


@pytest.mark.parametrize(
    "path, error",
    [
        (
            "tests.handlers.no_such_handler",
            (
                'ImportError: Module "tests.handlers" does not define a '
                '"no_such_handler" attribute/class'
            ),
        ),
        (
            "tests.no_such_module.handler",
            "ModuleNotFoundError: No module named 'tests.no_such_module'",
        ),
        ("tests.broken_handlers.handler", "RuntimeError: broken on import"),
    ],
)
def test_job_type_whose_handler_cannot_be_imported_is_invalid(path, error):
    with override_settings(CRON_TOOLS={"HANDLERS": {"broken": path}}):
        assert errors(job_type="broken", run_at=at(10)) == {
            "job_type": [f"The handler {path!r} cannot be imported: {error}."]
        }


@pytest.mark.parametrize("kwargs", [None, [1, 2], "days=30", 42])
def test_kwargs_that_are_not_a_dict_are_invalid(kwargs):
    assert errors(job_type="echo", run_at=at(10), kwargs=kwargs) == {
        "kwargs": ["The kwargs must be a JSON object."]
    }


def test_kwargs_with_a_context_key_are_invalid():
    # echo accepts any kwargs, so only the reserved name can be at fault.
    assert errors(job_type="echo", run_at=at(10), kwargs={"context": 1}) == {
        "kwargs": ["'context' is reserved and cannot be a key of the kwargs."]
    }


@pytest.mark.parametrize(
    "kwargs, error",
    [
        ({}, "missing a required argument: 'days'"),
        ({"days": 1, "weeks": 2}, "got an unexpected keyword argument 'weeks'"),
    ],
)
def test_kwargs_that_do_not_bind_to_the_handler_are_invalid(kwargs, error):
    assert errors(job_type="countdown", run_at=at(10), kwargs=kwargs) == {
        "kwargs": [f"The kwargs do not match the handler: {error}."]
    }


def test_kwargs_rejected_by_validate_kwargs_are_invalid():
    assert errors(job_type="countdown", run_at=at(10), kwargs={"days": -1}) == {
        "kwargs": ["days must not be negative"]
    }


def test_errors_by_field_from_validate_kwargs_are_reported_under_kwargs():
    with override_settings(
        CRON_TOOLS={"HANDLERS": {"window": "tests.handlers.Window"}}
    ):
        assert errors(job_type="window", run_at=at(10), kwargs={"start": 2}) == {
            "kwargs": ["end must be after start"]
        }


@pytest.mark.parametrize(
    "fields, failed_check",
    [
        pytest.param(
            {"job_type": "nope", "cron_expression": "0 3 * * * *"},
            "cron_expression",
            id="cron syntax before job type",
        ),
        pytest.param(
            {"job_type": "nope", "run_at": at(10), "kwargs": {"context": 1}},
            "job_type",
            id="job type before kwargs",
        ),
    ],
)
def test_checks_run_in_order_and_stop_at_the_first_failure(fields, failed_check):
    assert list(errors(**fields)) == [failed_check]


@pytest.mark.parametrize(
    "fields, field_errors",
    [
        pytest.param(
            {"job_type": "x" * 101, "run_at": at(10)},
            {
                "job_type": [
                    "Ensure this value has at most 100 characters (it has 101)."
                ]
            },
            id="job type",
        ),
        pytest.param(
            # A set is not JSON, and countdown needs days rather than day.
            {"job_type": "countdown", "run_at": at(10), "kwargs": {"day": {1}}},
            {"kwargs": ["Value must be valid JSON."]},
            id="kwargs",
        ),
        pytest.param(
            {"job_type": "echo", "cron_expression": "*" * 101},
            {
                "cron_expression": [
                    "Ensure this value has at most 100 characters (it has 101)."
                ]
            },
            id="cron expression",
        ),
    ],
)
def test_field_that_fails_its_own_validation_shows_only_its_own_error(
    fields, field_errors
):
    assert errors(**fields) == field_errors


def test_validation_runs_when_an_existing_job_is_saved():
    job = Job.objects.create(job_type="countdown", run_at=at(10), kwargs={"days": 3})
    job.kwargs = {"days": -1}

    with pytest.raises(ValidationError) as excinfo:
        job.save()

    assert excinfo.value.message_dict == {"kwargs": ["days must not be negative"]}
    assert Job.objects.get(pk=job.pk).kwargs == {"days": 3}


def create_at(when, **fields):
    with time_machine.travel(when, tick=False):
        return Job.objects.create(job_type="echo", **fields)


def save_at(when, job, update_fields=None, **changes):
    """Apply ``changes`` to ``job`` and save it at ``when``; return the stored job."""
    for name, value in changes.items():
        setattr(job, name, value)
    with time_machine.travel(when, tick=False):
        job.save(update_fields=update_fields)
    return Job.objects.get(pk=job.pk)


def as_left_by_scheduler(job, next_run_at, retry_count=0):
    """Reload ``job`` after the scheduler's own update() of its managed fields."""
    Job.objects.filter(pk=job.pk).update(
        next_run_at=next_run_at, retry_count=retry_count
    )
    return Job.objects.get(pk=job.pk)


@pytest.mark.parametrize(
    "created_at, next_run_at",
    [(at(10, 0, 30), at(11)), (at(11), at(12))],
)
def test_new_recurring_job_is_scheduled_for_its_first_occurrence_after_now(
    created_at, next_run_at
):
    job = create_at(created_at, cron_expression="0 * * * *")

    assert (job.next_run_at, job.retry_count) == (next_run_at, 0)


@pytest.mark.parametrize("run_at", [at(9), at(12)])
def test_new_one_shot_job_is_scheduled_at_run_at(run_at):
    job = create_at(at(10), run_at=run_at)

    assert job.next_run_at == run_at


def test_editing_the_cron_expression_reschedules_from_now():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(12, 10), job, cron_expression="45 * * * *")

    assert (job.next_run_at, job.retry_count) == (at(12, 45), 0)


def test_editing_run_at_reschedules_at_the_new_run_at():
    job = create_at(at(10), run_at=at(12))
    job = as_left_by_scheduler(job, next_run_at=at(12, 30), retry_count=2)

    job = save_at(at(12, 10), job, run_at=at(15))

    assert (job.next_run_at, job.retry_count) == (at(15), 0)


def test_editing_run_at_of_a_concluded_job_reschedules_it():
    job = create_at(at(10), run_at=at(12))
    job = as_left_by_scheduler(job, next_run_at=None)
    assert job.is_concluded

    job = save_at(at(13), job, run_at=at(9))

    assert job.next_run_at == at(9)
    assert not job.is_concluded


def test_reenabled_recurring_job_does_not_catch_up_the_time_it_was_disabled():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)
    job = save_at(at(10, 20), job, enabled=False)

    job = save_at(at(13, 30), job, enabled=True)

    assert (job.next_run_at, job.retry_count) == (at(14), 0)


def test_reenabled_one_shot_job_is_scheduled_at_run_at():
    job = create_at(at(10), run_at=at(12))
    job = as_left_by_scheduler(job, next_run_at=at(12, 30), retry_count=1)
    job = save_at(at(12, 10), job, enabled=False)

    job = save_at(at(13), job, enabled=True)

    assert (job.next_run_at, job.retry_count) == (at(12), 0)


def test_disabling_a_job_leaves_next_run_at_unchanged():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(12, 10), job, enabled=False)

    assert (job.next_run_at, job.retry_count) == (at(10, 30), 2)


@pytest.mark.parametrize(
    "changes",
    [
        {"job_type": "countdown", "kwargs": {"days": 1}},
        {"kwargs": {"greeting": "hello"}},
        {"name": "Renamed"},
        {"tag": "reports"},
        {"allow_overlap": True},
        {"max_retries": 3, "retry_delay": 5},
        {"cron_expression": "0 * * * *", "enabled": True},
    ],
    ids=lambda changes: ", ".join(changes),
)
def test_other_changes_leave_next_run_at_unchanged(changes):
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(12, 10), job, **changes)

    assert (job.next_run_at, job.retry_count) == (at(10, 30), 2)


@pytest.mark.parametrize(
    "changes, next_run_at",
    [({"name": "Renamed"}, at(11)), ({"cron_expression": "45 * * * *"}, at(12, 45))],
)
def test_job_saved_again_is_compared_with_what_it_saved(changes, next_run_at):
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")

    assert save_at(at(12, 10), job, **changes).next_run_at == next_run_at


def test_refreshed_job_is_compared_with_the_refreshed_values():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    Job.objects.filter(pk=job.pk).update(enabled=False)
    job.refresh_from_db()

    assert save_at(at(13, 30), job, enabled=True).next_run_at == at(14)


@pytest.mark.parametrize(
    "changes, next_run_at",
    [({"name": "Renamed"}, at(11)), ({"enabled": True}, at(14))],
)
def test_job_loaded_with_deferred_fields_is_compared_with_the_stored_values(
    changes, next_run_at
):
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    Job.objects.filter(pk=job.pk).update(enabled=False)
    job = Job.objects.only("job_type").get(pk=job.pk)

    assert save_at(at(13, 30), job, **changes).next_run_at == next_run_at


@pytest.mark.parametrize(
    "changes, next_run_at",
    [({"name": "Renamed"}, None), ({"cron_expression": "45 * * * *"}, at(12, 45))],
)
def test_job_created_by_bulk_create_is_compared_with_the_stored_values(
    changes, next_run_at
):
    # bulk_create() bypasses save(), so the job has no next_run_at.
    [job] = Job.objects.bulk_create([Job(job_type="echo", cron_expression="0 * * * *")])

    assert save_at(at(12, 10), job, **changes).next_run_at == next_run_at


def test_job_saved_after_a_claim_does_not_bring_back_the_claimed_occurrence():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = Job.objects.get(pk=job.pk)
    [run] = run_due_jobs(now=at(11, 0, 10))
    assert run.scheduled_for == at(11)

    job = save_at(at(11, 5), job, name="Renamed")

    assert job.next_run_at == at(12)
    assert run_due_jobs(now=at(11, 10)) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "Renamed"},
        {"kwargs": {"greeting": "hello"}},
        {"enabled": False},
        {"max_retries": 3},
    ],
    ids=lambda changes: ", ".join(changes),
)
def test_save_without_rescheduling_keeps_the_scheduler_writes(changes):
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = Job.objects.get(pk=job.pk)
    Job.objects.filter(pk=job.pk).update(next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(10, 20), job, **changes)

    assert (job.next_run_at, job.retry_count) == (at(10, 30), 2)


@pytest.mark.parametrize("update_fields", [None, ["next_run_at", "retry_count"]])
def test_managed_fields_set_by_the_caller_are_not_saved(update_fields):
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")

    job = save_at(at(10, 20), job, update_fields, next_run_at=at(15), retry_count=5)

    assert (job.next_run_at, job.retry_count) == (at(11), 0)


def test_save_with_update_fields_writes_only_those_fields():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = Job.objects.get(pk=job.pk)
    Job.objects.filter(pk=job.pk).update(next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(10, 20), job, ["name"], name="Renamed", tag="reports")

    assert (job.name, job.tag) == ("Renamed", "")
    assert (job.next_run_at, job.retry_count) == (at(10, 30), 2)


def test_save_with_update_fields_writes_what_it_recalculates():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *", enabled=False)
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)

    job = save_at(at(13, 30), job, ["enabled"], enabled=True)

    assert (job.enabled, job.next_run_at, job.retry_count) == (True, at(14), 0)


def test_schedule_edit_left_out_of_update_fields_is_not_saved_until_later():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")

    stored = save_at(at(12, 10), job, ["name"], cron_expression="45 * * * *")
    assert (stored.cron_expression, stored.next_run_at) == ("0 * * * *", at(11))

    stored = save_at(at(12, 20), job)
    assert (stored.cron_expression, stored.next_run_at) == ("45 * * * *", at(12, 45))


def test_job_copied_by_clearing_its_pk_is_scheduled_as_a_new_job():
    job = create_at(at(10, 0, 30), cron_expression="0 * * * *")
    job = as_left_by_scheduler(job, next_run_at=at(10, 30), retry_count=2)
    job.pk = None

    copy = save_at(at(12, 10), job)

    assert Job.objects.count() == 2
    assert (copy.next_run_at, copy.retry_count) == (at(13), 0)


def test_schedule_saves_a_recurring_job():
    with time_machine.travel(at(10, 0, 30), tick=False):
        job = Job.objects.schedule(
            "countdown", cron="0 3 * * *", kwargs={"days": 30}, name="Nightly"
        )

    job = Job.objects.get(pk=job.pk)
    assert job.is_recurring
    assert (job.job_type, job.cron_expression, job.kwargs, job.name) == (
        "countdown",
        "0 3 * * *",
        {"days": 30},
        "Nightly",
    )
    assert job.next_run_at == at(3, day=2)


def test_schedule_saves_a_one_shot_job():
    job = Job.objects.schedule("echo", run_at=at(12), max_retries=3)

    job = Job.objects.get(pk=job.pk)
    assert job.is_one_shot
    assert (job.run_at, job.next_run_at, job.kwargs, job.max_retries) == (
        at(12),
        at(12),
        {},
        3,
    )


@pytest.mark.parametrize(
    "schedule",
    [
        pytest.param({}, id="neither"),
        pytest.param({"cron": "0 3 * * *", "run_at": at(10)}, id="both"),
    ],
)
def test_schedule_needs_exactly_one_of_cron_and_run_at(schedule):
    with pytest.raises(TypeError, match="exactly one of cron and run_at"):
        Job.objects.schedule("echo", **schedule)

    assert not Job.objects.exists()


def test_schedule_validates_the_job():
    with pytest.raises(ValidationError) as excinfo:
        Job.objects.schedule("countdown", run_at=at(10), kwargs={"days": -1})

    assert excinfo.value.message_dict == {"kwargs": ["days must not be negative"]}
    assert not Job.objects.exists()


LABELLED = {
    "HANDLERS": {
        "cleanup": {"handler": "tests.handlers.echo", "label": "Cleanup"},
        "send_report": {"handler": "tests.handlers.echo", "label": "Send report"},
        "echo": "tests.handlers.echo",
    },
    "TIME_ZONE": "Europe/Rome",
}


@pytest.mark.parametrize(
    "job, text",
    [
        pytest.param(
            Job(name="Nightly cleanup", job_type="cleanup", cron_expression="@daily"),
            "Nightly cleanup",
            id="name",
        ),
        pytest.param(
            Job(job_type="cleanup", cron_expression="0 3 * * *"),
            "Cleanup (0 3 * * *)",
            id="recurring",
        ),
        pytest.param(
            Job(
                job_type="send_report",
                run_at=datetime(2026, 11, 2, 7, tzinfo=timezone.utc),
            ),
            "Send report (at 2026-11-02 08:00)",
            id="one-shot, in the configured time zone",
        ),
        pytest.param(
            Job(job_type="echo", cron_expression="0 3 * * *"),
            "echo (0 3 * * *)",
            id="no label",
        ),
        pytest.param(
            Job(job_type="gone", cron_expression="0 3 * * *"),
            "gone (0 3 * * *)",
            id="unregistered",
        ),
        pytest.param(Job(job_type="cleanup"), "Cleanup", id="no schedule"),
    ],
)
def test_job_is_shown_by_name_or_by_handler_label_and_schedule(job, text):
    with override_settings(CRON_TOOLS=LABELLED):
        assert str(job) == text


@pytest.mark.parametrize(
    "job, recurring, one_shot, concluded",
    [
        (Job(cron_expression="0 3 * * *", next_run_at=at(3)), True, False, False),
        (Job(cron_expression="0 3 * * *", next_run_at=None), True, False, False),
        (Job(run_at=at(3), next_run_at=at(3)), False, True, False),
        (Job(run_at=at(3), next_run_at=None), False, True, True),
    ],
)
def test_job_is_recurring_or_one_shot_and_maybe_concluded(
    job, recurring, one_shot, concluded
):
    assert (job.is_recurring, job.is_one_shot, job.is_concluded) == (
        recurring,
        one_shot,
        concluded,
    )
