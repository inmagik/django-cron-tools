import json
import os
import tempfile

SECRET_KEY = "django-cron-tools-tests"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django_cron_tools",
]

# What the admin needs, for the admin tests.
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

ROOT_URLCONF = "tests.urls"

STATIC_URL = "/static/"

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
