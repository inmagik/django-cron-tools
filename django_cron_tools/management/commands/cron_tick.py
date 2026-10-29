from django.core.management.base import BaseCommand

from django_cron_tools import registry
from django_cron_tools.scheduler import run_due_jobs


class Command(BaseCommand):
    help = "Run every job due now, once, then exit."

    def handle(self, *args, **options):
        registry.import_handlers()
        run_due_jobs()
