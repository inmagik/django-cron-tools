import json
import os
import tempfile

SECRET_KEY = "django-cron-tools-tests"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django_cron_tools",
]

if os.environ.get("DB_BACKEND") == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "django_cron_tools"),
            "USER": os.environ.get("POSTGRES_USER", "postgres"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "postgres"),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            # Child processes started by the tests get the path of the test
            # database through the environment (tests/conftest.py).
            "NAME": os.environ.get("SQLITE_NAME", ":memory:"),
            # A file rather than memory, so that child processes can open it.
            "TEST": {
                "NAME": os.path.join(
                    tempfile.gettempdir(),
                    f"django-cron-tools-tests-{os.getpid()}.sqlite3",
                )
            },
        }
    }

USE_TZ = True
TIME_ZONE = "UTC"

# Child processes cannot see override_settings: the tests hand them CRON_TOOLS
# through the environment (tests/conftest.py).
if "TEST_CRON_TOOLS" in os.environ:
    CRON_TOOLS = json.loads(os.environ["TEST_CRON_TOOLS"])
