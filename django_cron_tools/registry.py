"""The handler registry, read from ``CRON_TOOLS["HANDLERS"]`` (SPEC §5.1, §9.4)."""

import logging
from dataclasses import dataclass
from typing import Any

from django.utils.module_loading import import_string

from .conf import cron_settings
from .exceptions import HandlerNotRegistered

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HandlerEntry:
    key: str
    label: Any
    path: str
    executor: str
    timeout: float | None
    extra: dict

    def load(self):
        return import_string(self.path)


def get_entry(job_type):
    try:
        entry = cron_settings.HANDLERS[job_type]
    except KeyError:
        raise HandlerNotRegistered(
            f"Job type {job_type!r} is not registered."
        ) from None
    return _handler_entry(job_type, entry)


def entries():
    return [
        _handler_entry(key, declared)
        for key, declared in cron_settings.HANDLERS.items()
    ]


def import_handlers():
    """Import every registered handler, logging those that fail (SPEC §5.1).

    Schedulers call this at startup, so that a broken handler shows up in the
    logs before its first run fails.
    """
    for entry in entries():
        try:
            entry.load()
        except Exception:  # importing runs arbitrary module code
            logger.warning(
                "Cannot import handler %r of job type %r.",
                entry.path,
                entry.key,
                exc_info=True,
            )


def _handler_entry(key, declared):
    """The HandlerEntry for ``declared``, an entry of ``CRON_TOOLS["HANDLERS"]``."""
    if isinstance(declared, str):
        declared = {"handler": declared}
    return HandlerEntry(
        key=key,
        label=declared.get("label", key),
        path=declared["handler"],
        executor=declared.get("executor", cron_settings.EXECUTOR),
        timeout=declared.get("timeout", cron_settings.DEFAULT_TIMEOUT),
        extra=declared.get("extra", {}),
    )
