import html
import json
import re
from datetime import datetime, timedelta, timezone

import pytest
import time_machine
from django.contrib import admin
from django.contrib.admin.templatetags.admin_list import result_headers, results
from django.contrib.auth.models import Permission
from django.core.checks import run_checks
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.text import capfirst

from django_cron_tools.admin import JobAdmin
from django_cron_tools.models import Job, JobRun, Worker

HANDLERS = {
    "echo": "tests.handlers.echo",
    "countdown": {"handler": "tests.handlers.countdown", "label": "Count down"},
    "window": {"handler": "tests.handlers.Window", "label": "Window"},
}

# Cron expressions are evaluated in Rome, while the admin shows UTC.
CRON_TOOLS = {"HANDLERS": HANDLERS, "TIME_ZONE": "Europe/Rome"}

NOW = datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc)


def at(hour, minute=0):
    return datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)


pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    with override_settings(CRON_TOOLS=CRON_TOOLS):
        yield


@pytest.fixture
def now():
    with time_machine.travel(NOW, tick=False):
        yield NOW


def url(name, *args):
    return reverse(f"admin:django_cron_tools_{name}", args=args)


def cell_text(cell):
    """The text of a changelist cell, or the value of the boolean icon it shows."""
    icon = re.search(r'<img [^>]*alt="(True|False)"', cell)
    if icon:
        return icon[1]
    return html.unescape(strip_tags(cell)).strip()


def changelist_rows(response):
    """The changelist's rows, as dicts from column header to cell text."""
    changelist = response.context["cl"]
    headers = [
        capfirst(strip_tags(header["text"])) for header in result_headers(changelist)
    ]
    return [
        dict(zip(headers, map(cell_text, row), strict=True))
        for row in results(changelist)
    ]


def make_unregistered(job, job_type="gone"):
    """Give ``job`` a job type that is not registered, bypassing validation."""
    Job.objects.filter(pk=job.pk).update(job_type=job_type)
    job.refresh_from_db()
    return job


def test_admin_classes_are_registered_and_importable():
    from django_cron_tools.admin import JobAdmin, JobRunAdmin, WorkerAdmin

    assert isinstance(admin.site._registry[Job], JobAdmin)
    assert isinstance(admin.site._registry[JobRun], JobRunAdmin)
    assert isinstance(admin.site._registry[Worker], WorkerAdmin)


def test_admin_passes_the_admin_system_checks():
    messages = run_checks()

    assert [m for m in messages if m.id.startswith("admin.")] == []


def test_job_changelist_shows_schedule_next_run_in_cron_zone_and_last_run(
    admin_client, now
):
    recurring = Job.objects.schedule(
        "countdown", cron="30 14 * * *", kwargs={"days": 3}
    )
    Job.objects.schedule(
        "echo", run_at=datetime(2026, 1, 2, 7, tzinfo=timezone.utc), name="Report"
    )
    make_unregistered(Job.objects.schedule("echo", cron="0 * * * *", enabled=False))
    recurring.run_now()

    response = admin_client.get(url("job_changelist"))

    rows = {row["Job"]: row for row in changelist_rows(response)}
    assert rows["Count down (30 14 * * *)"] == {
        "": "",
        "Job": "Count down (30 14 * * *)",
        "Job type": "Count down",
        "Schedule": "30 14 * * *",
        "Next run at": "Jan. 1, 2026, 2:30 p.m. CET",
        "Last run": "Pending",
        "Last run at": "Jan. 1, 2026, 9:30 a.m.",
        "Enabled": "True",
    }
    assert rows["Report"] == {
        "": "",
        "Job": "Report",
        "Job type": "echo",
        "Schedule": "at Jan. 2, 2026, 8 a.m. CET",
        "Next run at": "Jan. 2, 2026, 8 a.m. CET",
        "Last run": "-",
        "Last run at": "-",
        "Enabled": "True",
    }
    assert rows["gone (0 * * * *)"]["Job type"] == "gone (not registered)"
    assert rows["gone (0 * * * *)"]["Enabled"] == "False"


def listed_names(response):
    return {job.name for job in response.context["cl"].result_list}


def conclude(job):
    """Conclude a one-shot job, as its run would."""
    Job.objects.filter(pk=job.pk).update(next_run_at=None)


@pytest.mark.parametrize(
    "state, names",
    [
        ("enabled", {"active"}),
        ("disabled", {"paused"}),
        ("concluded", {"done", "done and paused"}),
    ],
)
def test_job_changelist_filters_by_state(admin_client, now, state, names):
    Job.objects.schedule("echo", cron="0 * * * *", name="active")
    Job.objects.schedule("echo", cron="0 * * * *", name="paused", enabled=False)
    conclude(Job.objects.schedule("echo", run_at=NOW, name="done"))
    conclude(
        Job.objects.schedule("echo", run_at=NOW, name="done and paused", enabled=False)
    )

    response = admin_client.get(url("job_changelist"), {"state": state})

    assert listed_names(response) == names


def filter_choices(response, title):
    """The options the changelist offers in the filter titled ``title``."""
    changelist = response.context["cl"]
    [spec] = [spec for spec in changelist.filter_specs if spec.title == title]
    return [str(choice["display"]) for choice in spec.choices(changelist)]


def test_job_type_filter_offers_registered_types_by_label_then_unregistered_ones(
    admin_client, now
):
    make_unregistered(Job.objects.schedule("echo", cron="0 * * * *"))

    response = admin_client.get(url("job_changelist"))

    assert filter_choices(response, "job type") == [
        "All",
        "Count down",
        "echo",
        "Window",
        "gone (not registered)",
    ]


def test_job_changelist_filters_by_job_type(admin_client, now):
    Job.objects.schedule("echo", cron="0 * * * *", name="echo")
    Job.objects.schedule("countdown", cron="0 * * * *", kwargs={"days": 1}, name="c")

    response = admin_client.get(url("job_changelist"), {"job_type": "echo"})

    assert listed_names(response) == {"echo"}


def test_job_changelist_filters_by_tag(admin_client, now):
    Job.objects.schedule("echo", cron="0 * * * *", name="n", tag="nightly")
    Job.objects.schedule("echo", cron="0 * * * *", name="b", tag="billing")
    Job.objects.schedule("echo", cron="0 * * * *", name="untagged")

    everything = admin_client.get(url("job_changelist"))
    nightly = admin_client.get(url("job_changelist"), {"tag": "nightly"})

    assert filter_choices(everything, "tag") == ["All", "billing", "nightly"]
    assert listed_names(nightly) == {"n"}


@pytest.mark.parametrize(
    "query, names",
    [
        pytest.param("report", {"Weekly report"}, id="name"),
        pytest.param("countdown", {"Countdown job"}, id="job type"),
        pytest.param("billing", {"Billing job"}, id="tag"),
    ],
)
def test_job_changelist_searches_name_job_type_and_tag(admin_client, now, query, names):
    Job.objects.schedule("echo", cron="0 * * * *", name="Weekly report")
    Job.objects.schedule(
        "countdown", cron="0 * * * *", kwargs={"days": 1}, name="Countdown job"
    )
    Job.objects.schedule("echo", cron="0 * * * *", name="Billing job", tag="billing")

    response = admin_client.get(url("job_changelist"), {"q": query})

    assert listed_names(response) == names


def run_action(client, action, *jobs):
    return client.post(
        url("job_changelist"),
        {"action": action, "_selected_action": [job.pk for job in jobs]},
        follow=True,
    )


def offered_actions(response):
    form = response.context["action_form"]
    return [] if form is None else [name for name, _ in form.fields["action"].choices]


def messages_of(response):
    return [
        (message.level_tag, message.message) for message in response.context["messages"]
    ]


def create_worker(last_seen_at, stopped_at=None, **fields):
    return Worker.objects.create(
        hostname="worker-host",
        pid=4242,
        executor="thread",
        started_at=last_seen_at,
        last_seen_at=last_seen_at,
        stopped_at=stopped_at,
        **fields,
    )


def test_run_now_action_requests_a_manual_run_of_each_selected_job(admin_client, now):
    create_worker(last_seen_at=NOW)
    first = Job.objects.schedule("echo", cron="0 * * * *")
    second = Job.objects.schedule("echo", cron="0 * * * *", enabled=False)
    Job.objects.schedule("echo", cron="0 * * * *")

    response = run_action(admin_client, "run_now", first, second)

    runs = JobRun.objects.all()
    assert {run.job for run in runs} == {first, second}
    assert {(run.status, run.trigger) for run in runs} == {
        (JobRun.Status.PENDING, JobRun.Trigger.MANUAL)
    }
    assert messages_of(response) == [("success", "Requested 2 runs.")]


def test_run_now_action_warns_when_no_scheduler_is_alive(admin_client, now):
    create_worker(last_seen_at=NOW, stopped_at=NOW)
    job = Job.objects.schedule("echo", cron="0 * * * *")

    response = run_action(admin_client, "run_now", job)

    assert job.runs.count() == 1
    assert messages_of(response) == [
        ("warning", "Requested 1 run, but no scheduler is alive to execute it.")
    ]


def test_run_now_action_does_not_count_the_worker_of_cron_run(admin_client, now):
    # cron_run's worker executes only its own run.
    create_worker(last_seen_at=NOW, is_scheduler=False)
    job = Job.objects.schedule("echo", cron="0 * * * *")

    response = run_action(admin_client, "run_now", job)

    assert messages_of(response) == [
        ("warning", "Requested 1 run, but no scheduler is alive to execute it.")
    ]


@pytest.fixture
def operator_client(client, django_user_model):
    """A client logged in as staff who can view and change jobs, but not run them."""
    user = django_user_model.objects.create_user(
        username="operator", password="secret", is_staff=True
    )
    user.user_permissions.add(
        *Permission.objects.filter(codename__in=["view_job", "change_job"])
    )
    client.force_login(user)
    return client


def test_run_now_action_requires_the_run_job_permission(operator_client, now):
    job = Job.objects.schedule("echo", cron="0 * * * *")

    changelist = operator_client.get(url("job_changelist"))
    run_action(operator_client, "run_now", job)

    assert "run_now" not in offered_actions(changelist)
    assert {"enable", "disable"} <= set(offered_actions(changelist))
    assert job.runs.count() == 0


def test_enable_action_saves_each_job_so_its_next_run_is_recalculated(
    admin_client, now
):
    job = Job.objects.schedule("echo", cron="0 * * * *", enabled=False)

    with time_machine.travel(at(12, 15), tick=False):
        response = run_action(admin_client, "enable", job)

    job.refresh_from_db()
    assert job.enabled
    assert job.next_run_at == at(13)
    assert messages_of(response) == [("success", "Enabled 1 job.")]


def test_enable_action_reports_a_job_that_does_not_validate(admin_client, now):
    valid = Job.objects.schedule("echo", cron="0 * * * *", enabled=False)
    invalid = make_unregistered(
        Job.objects.schedule("echo", cron="0 * * * *", enabled=False)
    )

    response = run_action(admin_client, "enable", valid, invalid)

    valid.refresh_from_db()
    invalid.refresh_from_db()
    assert valid.enabled
    assert not invalid.enabled
    assert messages_of(response) == [
        (
            "error",
            "Cannot enable gone (0 * * * *): 'gone' is not a registered job type.",
        ),
        ("success", "Enabled 1 job."),
    ]


def test_disable_action_disables_jobs_without_validating_or_rescheduling_them(
    admin_client, now
):
    valid = Job.objects.schedule("echo", cron="0 * * * *")
    invalid = make_unregistered(Job.objects.schedule("echo", cron="0 * * * *"))

    with time_machine.travel(at(12, 15), tick=False):
        response = run_action(admin_client, "disable", valid, invalid)

    assert list(Job.objects.values_list("enabled", "next_run_at")) == [
        (False, at(10)),
        (False, at(10)),
    ]
    assert messages_of(response) == [("success", "Disabled 2 jobs.")]


def job_type_options(response):
    field = response.context["adminform"].form.fields["job_type"]
    return [(value, str(label)) for value, label in field.choices]


def test_job_type_choices_are_the_registered_handlers_when_the_form_is_built(
    admin_client,
):
    archive = {"handler": "tests.handlers.echo", "label": "Archive"}

    with override_settings(CRON_TOOLS={"HANDLERS": {**HANDLERS, "archive": archive}}):
        response = admin_client.get(url("job_add"))

    assert job_type_options(response) == [
        ("", "---------"),
        ("archive", "Archive"),
        ("countdown", "Count down"),
        ("echo", "echo"),
        ("window", "Window"),
    ]


def test_change_form_shows_an_unregistered_job_type_as_such(admin_client, now):
    job = make_unregistered(Job.objects.schedule("echo", cron="0 * * * *"))

    response = admin_client.get(url("job_change", job.pk))

    assert job_type_options(response)[-1] == ("gone", "gone (not registered)")
    assert response.context["adminform"].form["job_type"].value() == "gone"
    assert '<option value="gone" selected>gone (not registered)</option>' in (
        response.content.decode()
    )


def test_change_form_edits_kwargs_as_indented_json_in_a_monospace_textarea(
    admin_client, now
):
    job = Job.objects.schedule(
        "echo", cron="0 * * * *", kwargs={"days": 3, "tags": ["a"]}
    )

    response = admin_client.get(url("job_change", job.pk))

    kwargs = response.context["adminform"].form["kwargs"]
    assert kwargs.value() == '{\n  "days": 3,\n  "tags": [\n    "a"\n  ]\n}'
    assert re.search(r"<textarea [^>]*font-family: monospace", str(kwargs))


def hidden_inline_data(response):
    """What the change form ``response`` posts back for its inlines.

    That is each formset's management form and the hidden fields of its forms.
    """
    data = {}
    for inline in response.context["inline_admin_formsets"]:
        formset = inline.formset
        for form in [formset.management_form, *formset.forms]:
            for field in form.hidden_fields():
                if field.value() is not None:
                    data[field.html_name] = field.value()
    return data


def post_job_form(client, form_url, data):
    """Post ``data`` to the job form at ``form_url``, with what its inlines post."""
    return client.post(form_url, {**hidden_inline_data(client.get(form_url)), **data})


def post_change_form(client, job, **changes):
    """Post the change form of the recurring ``job`` back, with ``changes``."""
    data = {
        "name": job.name,
        "job_type": job.job_type,
        "kwargs": json.dumps(job.kwargs),
        "cron_expression": job.cron_expression,
        "run_at_0": "",
        "run_at_1": "",
        "max_retries": job.max_retries,
        "retry_delay": job.retry_delay,
        "tag": job.tag,
        **({"enabled": "on"} if job.enabled else {}),
        **({"allow_overlap": "on"} if job.allow_overlap else {}),
        **changes,
    }
    return post_job_form(client, url("job_change", job.pk), data)


def test_change_form_saves_a_valid_edit(admin_client, now):
    job = Job.objects.schedule("countdown", cron="0 * * * *", kwargs={"days": 3})

    response = post_change_form(
        admin_client, job, cron_expression="30 * * * *", kwargs='{"days": 5}'
    )

    assert response.status_code == 302
    job.refresh_from_db()
    assert (job.cron_expression, job.kwargs) == ("30 * * * *", {"days": 5})


@pytest.mark.parametrize(
    "changes, errors",
    [
        pytest.param(
            {"cron_expression": "61 * * * *"},
            {"cron_expression": ["'61 * * * *' is not a valid cron expression."]},
            id="cron expression",
        ),
        pytest.param(
            {"job_type": "echo", "cron_expression": "0 * * * *", "kwargs": "[]"},
            {"kwargs": ["The kwargs must be a JSON object."]},
            id="kwargs shape",
        ),
        pytest.param(
            {"kwargs": '{"days": -1}'},
            {"kwargs": ["days must not be negative"]},
            id="validate_kwargs",
        ),
        pytest.param(
            {"run_at_0": "2026-01-02", "run_at_1": "08:00"},
            {"__all__": ["Set exactly one of cron expression and run at."]},
            id="schedule",
        ),
    ],
)
def test_change_form_shows_validation_errors_on_their_fields(
    admin_client, now, changes, errors
):
    job = Job.objects.schedule("countdown", cron="0 * * * *", kwargs={"days": 3})

    response = post_change_form(admin_client, job, **changes)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors == errors


def test_change_form_reports_an_unregistered_job_type_on_its_field(admin_client, now):
    job = make_unregistered(Job.objects.schedule("echo", cron="0 * * * *"))

    response = post_change_form(admin_client, job)

    assert response.context["adminform"].form.errors == {
        "job_type": ["'gone' is not a registered job type."]
    }


def post_add_form(client, **fields):
    """Post the add form of a valid recurring job of countdown, with ``fields``."""
    data = {
        "name": "",
        "job_type": "countdown",
        "kwargs": '{"days": 3}',
        "tag": "",
        "cron_expression": "0 * * * *",
        "run_at_0": "",
        "run_at_1": "",
        "enabled": "on",
        "max_retries": 0,
        "retry_delay": 60,
        **fields,
    }
    return post_job_form(client, url("job_add"), data)


@pytest.mark.parametrize(
    "fields, errors",
    [
        pytest.param(
            {"kwargs": '{"days": 3'},
            {"kwargs": ["Enter a valid JSON."]},
            id="kwargs",
        ),
        pytest.param(
            {"cron_expression": "", "run_at_0": "2026-13-45", "run_at_1": "08:00"},
            {"run_at": ["Enter a valid date."]},
            id="run at",
        ),
        pytest.param(
            {"job_type": ""},
            {"job_type": ["This field is required."]},
            id="job type",
        ),
        pytest.param(
            {"cron_expression": "*" * 101},
            {
                "cron_expression": [
                    "Ensure this value has at most 100 characters (it has 101)."
                ]
            },
            id="cron expression",
        ),
    ],
)
def test_field_that_fails_on_the_add_form_shows_only_its_own_error(
    admin_client, fields, errors
):
    response = post_add_form(admin_client, **fields)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors == errors


@pytest.mark.parametrize(
    "changes, errors",
    [
        pytest.param(
            {"kwargs": '{"days": 3'},
            {
                "job_type": ["'gone' is not a registered job type."],
                "kwargs": ["Enter a valid JSON."],
            },
            id="job type with kwargs failed",
        ),
        pytest.param(
            # A registered job type, so that the kwargs check runs, and fails.
            {
                "cron_expression": "",
                "run_at_0": "2026-13-45",
                "run_at_1": "08:00",
                "job_type": "countdown",
                "kwargs": "{}",
            },
            {
                "run_at": ["Enter a valid date."],
                "kwargs": [
                    (
                        "The kwargs do not match the handler: "
                        "missing a required argument: 'days'."
                    )
                ],
            },
            id="kwargs with run at failed",
        ),
    ],
)
def test_change_form_still_runs_the_checks_that_do_not_read_a_failed_field(
    admin_client, now, changes, errors
):
    job = make_unregistered(Job.objects.schedule("echo", cron="0 * * * *"))

    response = post_change_form(admin_client, job, **changes)

    assert response.context["adminform"].form.errors == errors


class ReadOnlyJobTypeAdmin(JobAdmin):
    readonly_fields = (*JobAdmin.readonly_fields, "job_type")


def test_change_form_with_a_read_only_job_type_checks_the_kwargs_against_it(
    rf, admin_user, now
):
    job = Job.objects.schedule("countdown", cron="0 * * * *", kwargs={"days": 3})
    request = rf.get("/")
    request.user = admin_user
    form_class = ReadOnlyJobTypeAdmin(Job, admin.site).get_form(request, job)

    form = form_class(
        {
            "kwargs": '{"day": 3}',
            "cron_expression": "0 * * * *",
            "enabled": "on",
            "max_retries": 0,
            "retry_delay": 60,
        },
        instance=job,
    )

    assert "job_type" not in form.fields
    assert form.errors == {
        "kwargs": [
            "The kwargs do not match the handler: missing a required argument: 'days'."
        ]
    }


def readonly_contents(response):
    """The change form's read-only fields, as a dict from label to HTML."""
    return {
        capfirst(str(field.field["label"])): str(field.contents())
        for fieldset in response.context["adminform"]
        for line in fieldset
        for field in line
        if field.is_readonly
    }


def list_items(contents):
    return [html.unescape(item) for item in re.findall(r"<li>(.*?)</li>", contents)]


def test_change_form_shows_the_managed_fields_read_only(admin_client, now):
    job = Job.objects.schedule("echo", cron="0 3 * * *")

    response = admin_client.get(url("job_change", job.pk))

    fields = readonly_contents(response)
    assert {
        label: cell_text(fields[label])
        for label in ["Next run at", "Retry count", "Created at", "Updated at"]
    } == {
        "Next run at": "Jan. 2, 2026, 3 a.m. CET",
        "Retry count": "0",
        "Created at": "Jan. 1, 2026, 9:30 a.m.",
        "Updated at": "Jan. 1, 2026, 9:30 a.m.",
    }


@pytest.mark.parametrize(
    "job_type, kwargs, signature, docstring",
    [
        pytest.param(
            "window",
            {"start": 1, "end": 2},
            "tests.handlers.Window(start, end=0)",
            "A class handler whose validate_kwargs reports an error by field.",
            id="class",
        ),
        pytest.param(
            "countdown",
            {"days": 1},
            "tests.handlers.countdown(days)",
            "",
            id="function",
        ),
    ],
)
def test_change_form_shows_the_handler_signature_and_docstring(
    admin_client, now, job_type, kwargs, signature, docstring
):
    job = Job.objects.schedule(job_type, cron="0 3 * * *", kwargs=kwargs)

    response = admin_client.get(url("job_change", job.pk))

    handler = readonly_contents(response)["Handler"]
    assert re.findall(r"<code>(.*?)</code>", handler) == [signature]
    assert cell_text(handler) == signature + docstring


def test_change_form_says_when_the_handler_is_not_registered(admin_client, now):
    job = make_unregistered(Job.objects.schedule("echo", cron="0 3 * * *"))

    response = admin_client.get(url("job_change", job.pk))

    handler = readonly_contents(response)["Handler"]
    assert cell_text(handler) == "'gone' is not a registered job type."


def test_change_form_lists_the_next_five_occurrences_of_a_recurring_job(
    admin_client, now
):
    job = Job.objects.schedule("echo", cron="0 3 * * *")

    response = admin_client.get(url("job_change", job.pk))

    assert list_items(readonly_contents(response)["Upcoming runs"]) == [
        "Jan. 2, 2026, 3 a.m. CET",
        "Jan. 3, 2026, 3 a.m. CET",
        "Jan. 4, 2026, 3 a.m. CET",
        "Jan. 5, 2026, 3 a.m. CET",
        "Jan. 6, 2026, 3 a.m. CET",
    ]


def test_change_form_shows_run_at_as_the_upcoming_run_of_a_one_shot_job(
    admin_client, now
):
    job = Job.objects.schedule(
        "echo", run_at=datetime(2026, 1, 2, 7, tzinfo=timezone.utc)
    )

    response = admin_client.get(url("job_change", job.pk))

    assert list_items(readonly_contents(response)["Upcoming runs"]) == [
        "Jan. 2, 2026, 8 a.m. CET"
    ]


def create_runs(job, count):
    """Create ``count`` succeeded runs of ``job``, a minute apart, oldest first."""
    runs = []
    for minute in range(count):
        with time_machine.travel(at(10, minute), tick=False):
            runs.append(
                JobRun.objects.create(
                    job=job,
                    job_type=job.job_type,
                    kwargs=job.kwargs,
                    status=JobRun.Status.SUCCEEDED,
                    trigger=JobRun.Trigger.SCHEDULE,
                )
            )
    return runs


def test_change_form_lists_the_ten_most_recent_runs_read_only_with_links(
    admin_client, now
):
    job = Job.objects.schedule("echo", cron="0 * * * *")
    runs = create_runs(job, 12)

    response = admin_client.get(url("job_change", job.pk))

    content = response.content.decode()
    linked = [
        run for run in runs if f'href="{url("jobrun_change", run.pk)}"' in content
    ]
    assert linked == runs[2:]
    assert 'name="runs-0-status"' not in content


def test_change_form_saves_a_job_with_more_runs_than_it_lists(admin_client, now):
    job = Job.objects.schedule("echo", cron="0 * * * *")
    create_runs(job, 12)

    response = post_change_form(admin_client, job, name="renamed")

    assert response.status_code == 302
    job.refresh_from_db()
    assert job.name == "renamed"
    assert job.runs.count() == 12


def create_run(job=None, **fields):
    return JobRun.objects.create(
        job=job,
        **{
            "job_type": job.job_type if job else "echo",
            "kwargs": {},
            "status": JobRun.Status.SUCCEEDED,
            "trigger": JobRun.Trigger.SCHEDULE,
            **fields,
        },
    )


def test_run_changelist_shows_each_run_with_its_job_or_job_type(admin_client, now):
    job = Job.objects.schedule("echo", cron="0 * * * *", name="Nightly")
    failed = create_run(
        job,
        status=JobRun.Status.FAILED,
        trigger=JobRun.Trigger.RETRY,
        attempt=2,
        scheduled_for=at(9),
        started_at=at(9, 1),
        finished_at=datetime(2026, 1, 1, 9, 3, 5, 500000, tzinfo=timezone.utc),
        failure_reason=JobRun.FailureReason.EXCEPTION,
    )
    ad_hoc = create_run(
        job_type="countdown",
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.MANUAL,
        started_at=at(9, 10),
    )

    response = admin_client.get(url("jobrun_changelist"))

    rows = {row["ID"]: row for row in changelist_rows(response)}
    assert rows[str(failed.pk)] == {
        "": "",
        "ID": str(failed.pk),
        "Job": "Nightly",
        "Status": "Failed",
        "Trigger": "Retry",
        "Attempt": "2",
        "Scheduled for": "Jan. 1, 2026, 9 a.m.",
        "Started at": "Jan. 1, 2026, 9:01 a.m.",
        "Duration": "0:02:05.5",
        "Failure reason": "Exception",
    }
    assert rows[str(ad_hoc.pk)] == {
        "": "",
        "ID": str(ad_hoc.pk),
        "Job": "Count down",
        "Status": "Running",
        "Trigger": "Manual",
        "Attempt": "1",
        "Scheduled for": "-",
        "Started at": "Jan. 1, 2026, 9:10 a.m.",
        "Duration": "-",
        "Failure reason": "-",
    }
    assert f'href="{url("job_change", job.pk)}"' in response.content.decode()


@override_settings(ROOT_URLCONF="tests.urls_without_job_admin")
def test_run_changelist_names_the_job_without_a_link_where_job_admin_is_unregistered(
    admin_client, now
):
    job = Job.objects.schedule("echo", cron="0 * * * *", name="Nightly")
    create_run(job)

    response = admin_client.get(
        reverse("without_job_admin:django_cron_tools_jobrun_changelist")
    )

    assert [row["Job"] for row in changelist_rows(response)] == ["Nightly"]


def test_run_changelist_offers_filters_and_a_date_hierarchy(admin_client):
    response = admin_client.get(url("jobrun_changelist"))

    changelist = response.context["cl"]
    assert [str(spec.title) for spec in changelist.filter_specs] == [
        "status",
        "trigger",
        "job type",
        "failure reason",
    ]
    assert changelist.date_hierarchy == "created_at"


@pytest.mark.parametrize(
    "params, errors",
    [
        pytest.param({"status__exact": "failed"}, {"a"}, id="status"),
        pytest.param({"trigger__exact": "manual"}, {"b"}, id="trigger"),
        pytest.param({"job_type": "countdown"}, {"b"}, id="job type"),
        pytest.param({"failure_reason__exact": "timeout"}, {"a"}, id="failure reason"),
        pytest.param(
            {"created_at__year": 2026, "created_at__month": 1, "created_at__day": 2},
            {"b", "c"},
            id="created at",
        ),
    ],
)
def test_run_changelist_filters(admin_client, params, errors):
    with time_machine.travel(at(10), tick=False):
        create_run(
            error="a",
            status=JobRun.Status.FAILED,
            failure_reason=JobRun.FailureReason.TIMEOUT,
        )
    with time_machine.travel(at(10) + timedelta(days=1), tick=False):
        create_run(error="b", job_type="countdown", trigger=JobRun.Trigger.MANUAL)
        create_run(error="c", status=JobRun.Status.SKIPPED)

    response = admin_client.get(url("jobrun_changelist"), params)

    assert {run.error for run in response.context["cl"].result_list} == errors


def test_runs_can_be_viewed_but_not_added_or_changed(admin_client, now):
    run = create_run()

    view = admin_client.get(url("jobrun_change", run.pk))

    assert view.status_code == 200
    assert view.context["subtitle"] == f"Run {run.pk} (echo)"
    assert not view.context["has_change_permission"]
    assert admin_client.post(url("jobrun_change", run.pk), {}).status_code == 403
    assert admin_client.get(url("jobrun_add")).status_code == 403


def test_run_change_page_shows_the_traceback_as_preformatted_text(admin_client, now):
    run = create_run(
        status=JobRun.Status.FAILED,
        failure_reason=JobRun.FailureReason.EXCEPTION,
        error="ValueError: <boom>",
        traceback='Traceback:\n  File "x.py", line 1\nValueError: <boom>',
    )

    response = admin_client.get(url("jobrun_change", run.pk))

    assert readonly_contents(response)["Traceback"] == (
        "<pre>Traceback:\n  File &quot;x.py&quot;, line 1\nValueError: &lt;boom&gt;</pre>"
    )


def test_worker_changelist_shows_whether_each_worker_is_alive(admin_client, now):
    create_worker(last_seen_at=NOW)
    Worker.objects.create(
        hostname="old-host",
        pid=7,
        executor="process",
        started_at=at(8),
        last_seen_at=at(9),
        stopped_at=at(9),
    )
    Worker.objects.create(
        hostname="cron-run-host",
        pid=8,
        executor="sequential",
        is_scheduler=False,
        started_at=NOW,
        last_seen_at=NOW,
    )

    response = admin_client.get(url("worker_changelist"))

    rows = {row["Hostname"]: row for row in changelist_rows(response)}
    assert rows["worker-host"] == {
        "": "",
        "Hostname": "worker-host",
        "PID": "4242",
        "Executor": "thread",
        "Scheduler": "True",
        "Started at": "Jan. 1, 2026, 9:30 a.m.",
        "Last seen at": "Jan. 1, 2026, 9:30 a.m.",
        "Stopped at": "-",
        "Alive": "True",
    }
    assert rows["old-host"]["Alive"] == "False"
    assert (rows["cron-run-host"]["Scheduler"], rows["cron-run-host"]["Alive"]) == (
        "False",
        "True",
    )


def test_workers_can_be_viewed_but_not_added_or_changed(admin_client, now):
    worker = create_worker(last_seen_at=NOW)

    view = admin_client.get(url("worker_change", worker.pk))

    assert view.status_code == 200
    assert view.context["subtitle"] == "worker-host (PID 4242)"
    assert not view.context["has_change_permission"]
    assert admin_client.post(url("worker_change", worker.pk), {}).status_code == 403
    assert admin_client.get(url("worker_add")).status_code == 403
