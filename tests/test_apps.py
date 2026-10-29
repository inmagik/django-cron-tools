from django.apps import apps

from django_cron_tools.apps import CronToolsConfig


def test_app_is_installed_as_cron_tools_config():
    assert isinstance(apps.get_app_config("django_cron_tools"), CronToolsConfig)


def test_app_uses_big_auto_field_by_default():
    config = apps.get_app_config("django_cron_tools")

    assert config.default_auto_field == "django.db.models.BigAutoField"
