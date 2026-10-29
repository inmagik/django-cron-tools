"""The operator UI in the Django admin (SPEC §11).

Projects can subclass these classes, for example to add inlines for their own
models related to Job, or unregister them.
"""

import inspect
import json
from zoneinfo import ZoneInfo

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import BLANK_CHOICE_DASH, OuterRef, Q, Subquery
from django.forms.fields import InvalidJSONInput
from django.forms.models import BaseInlineFormSet
from django.template.defaultfilters import linebreaks_filter
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _

from . import cron, registry
from .conf import cron_settings
from .exceptions import HandlerNotRegistered
from .invocation import kwargs_signature
from .models import Job, JobRun, Worker, _clean_handler

# How many occurrences the change form of a recurring job shows (SPEC §11.1).
UPCOMING_RUNS = 5

# How many runs the change form of a job lists (SPEC §11.1).
RECENT_RUNS = 10


def job_type_label(job_type):
    """The label of ``job_type``, or ``"<key> (not registered)"``."""
    try:
        return registry.get_entry(job_type).label
    except HandlerNotRegistered:
        return gettext("%(job_type)s (not registered)") % {"job_type": job_type}


def job_type_choices(stored=()):
    """The registered job types sorted by label, then those of ``stored`` that are not.

    Choices are ``(key, label)`` pairs. They are computed on each call, so that
    they follow ``CRON_TOOLS["HANDLERS"]``.
    """
    entries = sorted(
        registry.entries(), key=lambda entry: (str(entry.label).casefold(), entry.key)
    )
    registered = {entry.key for entry in entries}
    unregistered = sorted(set(stored) - registered - {""})
    return [(entry.key, entry.label) for entry in entries] + [
        (key, job_type_label(key)) for key in unregistered
    ]


def run_duration(run):
    """How long ``run`` took, as ``H:MM:SS.s``, or None until it has finished."""
    if run.started_at is None or run.finished_at is None:
        return None
    tenths = round((run.finished_at - run.started_at).total_seconds() * 10)
    seconds, tenth = divmod(tenths, 10)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}:{minute:02}:{second:02}.{tenth}"


def in_cron_zone(value):
    """``value`` as a date and time in the zone cron expressions use (SPEC §6.1)."""
    local = timezone.localtime(value, ZoneInfo(cron_settings.TIME_ZONE))
    return f"{formats.localize(local)} {local.tzname()}"


class JobTypeListFilter(admin.SimpleListFilter):
    title = _("job type")
    parameter_name = "job_type"

    def lookups(self, request, model_admin):
        stored = (
            model_admin.model._default_manager.order_by()
            .values_list("job_type", flat=True)
            .distinct()
        )
        return job_type_choices(stored)

    def queryset(self, request, queryset):
        if self.value() is None:
            return queryset
        return queryset.filter(job_type=self.value())


class JobStateListFilter(admin.SimpleListFilter):
    """Enabled, disabled or concluded. A concluded job is never enabled or disabled."""

    title = _("state")
    parameter_name = "state"

    def lookups(self, request, model_admin):
        return [
            ("enabled", _("Enabled")),
            ("disabled", _("Disabled")),
            ("concluded", _("Concluded")),
        ]

    def queryset(self, request, queryset):
        concluded = Q(run_at__isnull=False, next_run_at__isnull=True)
        if self.value() == "enabled":
            return queryset.filter(enabled=True).exclude(concluded)
        if self.value() == "disabled":
            return queryset.filter(enabled=False).exclude(concluded)
        if self.value() == "concluded":
            return queryset.filter(concluded)
        return queryset


class TagListFilter(admin.SimpleListFilter):
    """The tags in use. Unlike a plain field filter, it offers no empty tag."""

    title = _("tag")
    parameter_name = "tag"

    def lookups(self, request, model_admin):
        tags = (
            model_admin.model._default_manager.exclude(tag="")
            .order_by("tag")
            .values_list("tag", flat=True)
            .distinct()
        )
        return [(tag, tag) for tag in tags]

    def queryset(self, request, queryset):
        if self.value() is None:
            return queryset
        return queryset.filter(tag=self.value())


class IndentedJSONField(forms.JSONField):
    """A JSON form field that shows its value indented, one item per line."""

    def prepare_value(self, value):
        if isinstance(value, InvalidJSONInput):
            return value
        return json.dumps(value, ensure_ascii=False, indent=2, cls=self.encoder)


class JobAdminForm(forms.ModelForm):
    class Meta:
        model = Job
        fields = "__all__"
        field_classes = {"kwargs": IndentedJSONField}
        widgets = {
            "kwargs": forms.Textarea(
                attrs={
                    "class": "vLargeTextField",
                    "rows": 10,
                    "style": "font-family: monospace",
                }
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "job_type" in self.fields:
            # Built here rather than at import time, so the choices follow the
            # registry. A stored job type that is no longer registered stays
            # selectable, so that the form shows what the job holds.
            field = self.fields["job_type"]
            self.fields["job_type"] = forms.ChoiceField(
                label=field.label,
                help_text=field.help_text,
                choices=[
                    *BLANK_CHOICE_DASH,
                    *job_type_choices([self.instance.job_type]),
                ],
            )


class RecentRunsFormSet(BaseInlineFormSet):
    def get_queryset(self):
        # The formset filters its queryset by job, which a sliced queryset no
        # longer allows: the slice is taken here, after that filter.
        if not hasattr(self, "_recent_runs"):
            self._recent_runs = super().get_queryset()[:RECENT_RUNS]
        return self._recent_runs


class JobRunInline(admin.TabularInline):
    """The most recent runs of a job, read-only, each linking to its page."""

    model = JobRun
    formset = RecentRunsFormSet
    fields = (
        "status",
        "trigger",
        "attempt",
        "scheduled_for",
        "started_at",
        "duration",
        "failure_reason",
    )
    readonly_fields = fields
    ordering = ("-created_at", "-pk")
    show_change_link = True
    extra = 0
    verbose_name_plural = _("recent runs")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description=_("duration"))
    def duration(self, run):
        return run_duration(run)


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    form = JobAdminForm
    inlines = (JobRunInline,)
    list_filter = (JobTypeListFilter, JobStateListFilter, TagListFilter)
    search_fields = ("name", "job_type", "tag")
    actions = ("run_now", "enable", "disable")
    fieldsets = (
        (None, {"fields": ("name", "job_type", "kwargs", "handler_info", "tag")}),
        (
            _("Schedule"),
            {
                "fields": (
                    "cron_expression",
                    "run_at",
                    "enabled",
                    "next_run",
                    "upcoming_runs",
                )
            },
        ),
        (
            _("Retries and overlap"),
            {"fields": ("max_retries", "retry_delay", "retry_count", "allow_overlap")},
        ),
        (_("History"), {"fields": ("created_at", "updated_at")}),
    )
    readonly_fields = (
        "handler_info",
        "next_run",
        "upcoming_runs",
        "retry_count",
        "created_at",
        "updated_at",
    )
    list_display = (
        "__str__",
        "job_type_label",
        "schedule",
        "next_run",
        "last_run_status",
        "last_run_at",
        "enabled",
    )

    def get_queryset(self, request):
        last_run = JobRun.objects.filter(job=OuterRef("pk")).order_by(
            "-created_at", "-pk"
        )
        return (
            super()
            .get_queryset(request)
            .annotate(
                last_run_status=Subquery(last_run.values("status")[:1]),
                last_run_at=Subquery(last_run.values("created_at")[:1]),
            )
        )

    @admin.display(description=_("job type"), ordering="job_type")
    def job_type_label(self, job):
        return job_type_label(job.job_type)

    @admin.display(description=_("schedule"))
    def schedule(self, job):
        if job.is_recurring:
            return job.cron_expression
        if job.is_one_shot:
            return gettext("at %(run_at)s") % {"run_at": in_cron_zone(job.run_at)}
        return None

    @admin.display(description=_("next run at"), ordering="next_run_at")
    def next_run(self, job):
        if job.next_run_at is None:
            return None
        return in_cron_zone(job.next_run_at)

    @admin.display(description=_("last run"), ordering="last_run_status")
    def last_run_status(self, job):
        if job.last_run_status is None:
            return None
        return JobRun.Status(job.last_run_status).label

    @admin.display(description=_("last run at"), ordering="last_run_at")
    def last_run_at(self, job):
        return job.last_run_at

    @admin.display(description=_("handler"))
    def handler_info(self, job):
        """The handler's path and the signature its kwargs bind to, then its docstring."""
        if not job.job_type:
            return None
        try:
            handler = _clean_handler(job.job_type)
        except ValidationError as exc:
            return " ".join(exc.messages)
        path = registry.get_entry(job.job_type).path
        try:
            signature = str(kwargs_signature(handler))
        except (TypeError, ValueError):  # not a callable, or one without a signature
            signature = ""
        docstring = inspect.getdoc(handler)
        return format_html(
            "<p><code>{}{}</code></p>{}",
            path,
            signature,
            linebreaks_filter(docstring, autoescape=True) if docstring else "",
        )

    @admin.display(description=_("upcoming runs"))
    def upcoming_runs(self, job):
        """The next occurrences of a recurring job, or ``run_at`` for a one-shot job."""
        if job.is_recurring:
            try:
                occurrences = cron.upcoming(job.cron_expression, UPCOMING_RUNS)
            except ValidationError:  # an invalid expression, being edited
                return None
        elif job.is_one_shot:
            occurrences = [job.run_at]
        else:
            return None
        return format_html(
            "<ul>{}</ul>",
            format_html_join(
                "", "<li>{}</li>", ((in_cron_zone(when),) for when in occurrences)
            ),
        )

    def has_run_job_permission(self, request):
        return request.user.has_perm(f"{self.opts.app_label}.run_job")

    @admin.action(permissions=["run_job"], description=_("Run now"))
    def run_now(self, request, queryset):
        """Ask a worker to run each job now (SPEC §6.8)."""
        count = 0
        for job in queryset:
            job.run_now()
            count += 1
        if Worker.objects.schedulers().alive().exists():
            message = ngettext(
                "Requested %(count)d run.", "Requested %(count)d runs.", count
            )
            level = messages.SUCCESS
        else:
            message = ngettext(
                "Requested %(count)d run, but no worker is alive to execute it.",
                "Requested %(count)d runs, but no worker is alive to execute them.",
                count,
            )
            level = messages.WARNING
        self.message_user(request, message % {"count": count}, level)

    @admin.action(permissions=["change"], description=_("Enable"))
    def enable(self, request, queryset):
        """Enable each job through save(), so it is validated and rescheduled (SPEC §6.9)."""
        count = 0
        for job in queryset:
            job.enabled = True
            try:
                job.save()
            except ValidationError as exc:
                message = gettext("Cannot enable %(job)s: %(errors)s") % {
                    "job": job,
                    "errors": " ".join(exc.messages),
                }
                self.message_user(request, message, messages.ERROR)
            else:
                count += 1
        if count:
            message = ngettext(
                "Enabled %(count)d job.", "Enabled %(count)d jobs.", count
            )
            self.message_user(request, message % {"count": count}, messages.SUCCESS)

    @admin.action(permissions=["change"], description=_("Disable"))
    def disable(self, request, queryset):
        """Disable the jobs with a single update, which neither validates nor reschedules."""
        count = queryset.update(enabled=False)
        message = ngettext("Disabled %(count)d job.", "Disabled %(count)d jobs.", count)
        self.message_user(request, message % {"count": count}, messages.SUCCESS)


@admin.register(JobRun)
class JobRunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "job_or_job_type",
        "status",
        "trigger",
        "attempt",
        "scheduled_for",
        "started_at",
        "duration",
        "failure_reason",
    )
    list_select_related = ("job",)
    list_filter = ("status", "trigger", JobTypeListFilter, "failure_reason")
    date_hierarchy = "created_at"
    fields = (
        "job",
        "job_type",
        "kwargs",
        "status",
        "trigger",
        "attempt",
        "scheduled_for",
        "created_at",
        "started_at",
        "finished_at",
        "duration",
        "worker",
        "pid",
        "result",
        "failure_reason",
        "error",
        "formatted_traceback",
    )
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description=_("job"), ordering="job_type")
    def job_or_job_type(self, run):
        """The run's job, or the job type of an ad-hoc run or a deleted job.

        The job links to its change page, if this admin site has one.
        """
        if run.job is None:
            return job_type_label(run.job_type)
        if not self.admin_site.is_registered(Job):
            return str(run.job)
        change_url = reverse(
            f"{self.admin_site.name}:django_cron_tools_job_change", args=[run.job_id]
        )
        return format_html('<a href="{}">{}</a>', change_url, run.job)

    @admin.display(description=_("duration"))
    def duration(self, run):
        return run_duration(run)

    @admin.display(description=_("traceback"))
    def formatted_traceback(self, run):
        if not run.traceback:
            return None
        return format_html("<pre>{}</pre>", run.traceback)


@admin.register(Worker)
class WorkerAdmin(admin.ModelAdmin):
    list_display = (
        "hostname",
        "pid",
        "executor",
        "is_scheduler",
        "started_at",
        "last_seen_at",
        "stopped_at",
        "alive",
    )
    ordering = ("-started_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description=_("alive"), boolean=True)
    def alive(self, worker):
        """Not stopped, and seen within WORKER_TIMEOUT (SPEC §4.3)."""
        return worker.is_alive
