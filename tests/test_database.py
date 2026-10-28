import os

import pytest
from django.db import connection


@pytest.mark.django_db
def test_tests_run_against_the_configured_database():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)

    assert connection.vendor == os.environ.get("DB_BACKEND", "sqlite")
