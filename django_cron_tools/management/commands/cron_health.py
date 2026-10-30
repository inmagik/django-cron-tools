import sys
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.translation import gettext

from django_cron_tools import cron
from django_cron_tools.conf import cron_settings
from django_cron_tools.models import Worker


class Command(BaseCommand):
    """Check that a scheduler is alive, for health checks (SPEC §8.4).

    The exit code is 0 if some scheduler was seen within ``--max-age``
    seconds, WORKER_TIMEOUT by default. A scheduler that has stopped counts
    too, so that the check works when the scheduler is ``cron_tick``; the
    worker of ``cron_run`` does not, as it is not a scheduler. Otherwise a
    one-line diagnostic is printed and the exit code is 1.
    """

    help = "Exit with 0 if a scheduler was seen recently, otherwise with 1."

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-age",
            type=int,
            metavar="SECONDS",
            help="How recently a scheduler must have been seen. Defaults to "
            "WORKER_TIMEOUT.",
        )

    def handle(self, *args, **options):
        max_age = options["max_age"]
        if max_age is None:
            max_age = cron_settings.WORKER_TIMEOUT
        seen_since = timezone.now() - timedelta(seconds=max_age)
        schedulers = Worker.objects.schedulers()
        if schedulers.filter(last_seen_at__gte=seen_since).exists():
            return
        diagnostic = gettext("No scheduler seen in the last %(max_age)s seconds.") % {
            "max_age": max_age
        }
        last_seen = schedulers.order_by("-last_seen_at").first()
        self.stdout.write(
            f"{diagnostic} {_describe_last_seen(last_seen)}", self.style.ERROR
        )
        sys.exit(1)


def _describe_last_seen(scheduler):
    if scheduler is None:
        return gettext("No scheduler has ever been seen.")
    last_seen_at = cron.localtime(scheduler.last_seen_at)
    return gettext(
        "The last one seen, on %(hostname)s (PID %(pid)s), was seen at "
        "%(last_seen_at)s (%(zone)s)."
    ) % {
        "hostname": scheduler.hostname,
        "pid": scheduler.pid,
        "last_seen_at": last_seen_at.strftime("%Y-%m-%d %H:%M:%S"),
        "zone": cron_settings.TIME_ZONE,
    }
