# Installation

## Requirements

- Python 3.10 or later and Django 4.2 or later.
- PostgreSQL or SQLite. MySQL and MariaDB are expected to work but are not tested ([Databases](deployment.md#databases)).
- `USE_TZ = True`, the default for new projects.

## Adding the app to your project

```console
$ pip install django-cron-tools
```

Add the app to your settings:

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_cron_tools",
]
```

Then create its tables:

```console
$ python manage.py migrate
```

Next, schedule your first job with the [quickstart](quickstart.md).

## Translations

User-facing strings, such as model and field names, admin labels and messages, are in English and marked for translation. This release ships no translations. Catalogues under `django_cron_tools/locale/<lang>/` are welcome as contributions.
