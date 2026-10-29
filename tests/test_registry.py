from dataclasses import FrozenInstanceError

import pytest
from django.test import override_settings
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy

from django_cron_tools import registry
from django_cron_tools.exceptions import HandlerNotRegistered
from tests import handlers


@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_string_entry_takes_every_default():
    entry = registry.get_entry("echo")

    assert entry == registry.HandlerEntry(
        key="echo",
        label="echo",
        path="tests.handlers.echo",
        executor="thread",
        timeout=None,
        extra={},
    )


def test_dict_entry_overrides_the_defaults():
    with override_settings(
        CRON_TOOLS={
            "HANDLERS": {
                "sync": {
                    "handler": "tests.handlers.echo",
                    "label": gettext_lazy("Sync with remote provider"),
                    "executor": "process",
                    "timeout": 3600,
                    "extra": {"category": "sync"},
                }
            }
        }
    ):
        entry = registry.get_entry("sync")

    assert entry.key == "sync"
    assert entry.label == "Sync with remote provider"
    assert isinstance(entry.label, Promise)
    assert entry.path == "tests.handlers.echo"
    assert entry.executor == "process"
    assert entry.timeout == 3600
    assert entry.extra == {"category": "sync"}


@override_settings(
    CRON_TOOLS={
        "HANDLERS": {"echo": {"handler": "tests.handlers.echo"}},
        "EXECUTOR": "sequential",
        "DEFAULT_TIMEOUT": 60,
    }
)
def test_entry_without_executor_or_timeout_takes_the_global_ones():
    entry = registry.get_entry("echo")

    assert entry.executor == "sequential"
    assert entry.timeout == 60


@override_settings(
    CRON_TOOLS={
        "HANDLERS": {"echo": {"handler": "tests.handlers.echo", "timeout": None}},
        "DEFAULT_TIMEOUT": 60,
    }
)
def test_entry_can_declare_no_timeout_over_a_default_one():
    assert registry.get_entry("echo").timeout is None


@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_unknown_job_type_is_not_registered():
    with pytest.raises(HandlerNotRegistered, match="'missing'"):
        registry.get_entry("missing")


@override_settings(
    CRON_TOOLS={
        "HANDLERS": {
            "echo": "tests.handlers.echo",
            "nothing": {"handler": "tests.handlers.nothing", "label": "Nothing"},
        }
    }
)
def test_entries_lists_every_registered_handler():
    assert [(entry.key, entry.label) for entry in registry.entries()] == [
        ("echo", "echo"),
        ("nothing", "Nothing"),
    ]


@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_load_imports_the_handler():
    assert registry.get_entry("echo").load() is handlers.echo


@override_settings(CRON_TOOLS={"HANDLERS": {"echo": "tests.handlers.echo"}})
def test_entry_is_frozen():
    entry = registry.get_entry("echo")

    with pytest.raises(FrozenInstanceError):
        entry.path = "tests.handlers.nothing"
