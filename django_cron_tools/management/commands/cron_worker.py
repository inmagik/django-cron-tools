import logging
import os
import sys

from django.core.management.base import BaseCommand

from django_cron_tools.worker import run_worker


class Command(BaseCommand):
    """Run the long-running scheduler (SPEC §7.1, §8.1).

    It exits with code 0 once it has shut down on SIGTERM or SIGINT (§7.5).
    """

    help = "Run the scheduler until SIGTERM or SIGINT."

    def handle(self, *args, **options):
        if run_worker():
            return
        # Runs still executing in threads would keep the process alive until
        # they end. They are recorded as interrupted: exit without them.
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
