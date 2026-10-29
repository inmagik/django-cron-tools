from django.conf import settings
from django.core.checks import Error, Warning, register

from . import registry
from .conf import Executor, cron_settings
from .models import Job

_ENTRY_KEYS = {"handler", "label", "executor", "timeout", "extra"}


@register()
def check_use_tz(app_configs, **kwargs):
    if settings.USE_TZ:
        return []
    return [
        Error(
            "django_cron_tools requires USE_TZ = True.",
            hint="Set USE_TZ = True in your settings.",
            id="django_cron_tools.E001",
        )
    ]


@register()
def check_executor(app_configs, **kwargs):
    if cron_settings.EXECUTOR in Executor.values:
        return []
    return [
        Error(
            f"CRON_TOOLS['EXECUTOR'] is {cron_settings.EXECUTOR!r}, "
            "which is not an executor.",
            hint=f"Use one of {', '.join(Executor.values)}.",
            id="django_cron_tools.E003",
        )
    ]


@register()
def check_handlers(app_configs, **kwargs):
    return [
        Error(message, hint=hint, id="django_cron_tools.E002")
        for key, entry in cron_settings.HANDLERS.items()
        for message, hint in _entry_problems(key, entry)
    ]


def _entry_problems(key, entry):
    """Yield a ``(message, hint)`` pair for each way ``entry`` is malformed."""
    max_length = Job._meta.get_field("job_type").max_length
    if len(key) > max_length:
        yield (
            f"Job type {key!r} is longer than {max_length} characters.",
            "Use a shorter key in CRON_TOOLS['HANDLERS'].",
        )
    if isinstance(entry, str):
        return
    if not isinstance(entry, dict):
        yield (
            f"Handler entry {key!r} is neither a dotted import path nor a dict.",
            None,
        )
        return
    if "handler" not in entry:
        yield (
            f"Handler entry {key!r} has no 'handler'.",
            "Set 'handler' to the dotted import path of a function or class.",
        )
    if unknown := sorted(map(repr, entry.keys() - _ENTRY_KEYS)):
        yield (
            f"Handler entry {key!r} has unknown keys: {', '.join(unknown)}.",
            f"Allowed keys are {', '.join(sorted(_ENTRY_KEYS))}.",
        )
    if "executor" in entry and entry["executor"] not in Executor.values:
        yield (
            f"Handler entry {key!r} has an invalid executor {entry['executor']!r}.",
            f"Use one of {', '.join(Executor.values)}.",
        )


@register()
def check_timeouts(app_configs, **kwargs):
    return [
        Warning(
            f"Handler entry {entry.key!r} declares a timeout, but its executor "
            f"{entry.executor!r} does not enforce timeouts.",
            hint="Use the 'process' executor for this handler, or drop its timeout.",
            id="django_cron_tools.W001",
        )
        for declared, entry in _well_formed_entries()
        if isinstance(declared, dict)
        and declared.get("timeout") is not None
        and entry.executor != Executor.PROCESS
    ]


@register(deploy=True)
def check_handler_imports(app_configs, **kwargs):
    warnings = []
    for _, entry in _well_formed_entries():
        try:
            entry.load()
        except Exception as exc:  # noqa: BLE001 - importing runs arbitrary module code
            warnings.append(
                Warning(
                    f"Handler {entry.path!r} of job type {entry.key!r} cannot be "
                    f"imported: {type(exc).__name__}: {exc}",
                    id="django_cron_tools.W002",
                )
            )
    return warnings


def _well_formed_entries():
    """Yield each entry that E002 accepts, as declared and as a HandlerEntry."""
    for key, declared in cron_settings.HANDLERS.items():
        if not any(_entry_problems(key, declared)):
            yield declared, registry.get_entry(key)
