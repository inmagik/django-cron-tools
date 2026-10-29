import json
import os
from pathlib import Path

import pytest
from django.db import connection


@pytest.fixture
def child_processes(transactional_db, monkeypatch, settings):
    """Let child processes run this checkout's code on the test database.

    Children inherit the environment (SPEC §7.2), which points them at both.
    The test's data is committed, since children cannot see a transaction.

    Children cannot see ``override_settings`` either: set ``CRON_TOOLS`` with
    the function returned, which hands it to them through the environment.
    """
    root = str(Path(__file__).resolve().parent.parent)
    path = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH", root if not path else os.pathsep.join([root, path])
    )
    database = "POSTGRES_DB" if connection.vendor == "postgresql" else "SQLITE_NAME"
    monkeypatch.setenv(database, connection.settings_dict["NAME"])

    def set_cron_tools(cron_tools):
        settings.CRON_TOOLS = cron_tools
        monkeypatch.setenv("TEST_CRON_TOOLS", json.dumps(cron_tools))

    return set_cron_tools
