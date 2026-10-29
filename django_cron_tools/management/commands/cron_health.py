import sys
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.translation import gettext

from django_cron_tools.conf import cron_settings
from django_cron_tools.models import Worker


class Command(BaseCommand):
    """Check that the scheduler is alive, for health checks (SPEC §8.4).

    The exit code is 0 if some worker was seen within ``--max-age`` seconds,
    WORKER_TIMEOUT by default. A worker that has stopped counts too, so that
    the check works when the scheduler is ``cron_tick``; the worker of
    ``cron_run`` does not, as it schedules nothing. Otherwise a one-line
    diagnostic is printed and the exit code is 1.
    """

    help = "Exit with 0 if a worker was seen recently, otherwise with 1."

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-age",
            type=int,
            metavar="SECONDS",
            help="How recently a worker must have been seen. Defaults to "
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
        diagnostic = gettext("No worker seen in the last %(max_age)s seconds.") % {
            "max_age": max_age
        }
        last_seen = schedulers.order_by("-last_seen_at").first()
        self.stdout.write(
            f"{diagnostic} {_describe_last_seen(last_seen)}", self.style.ERROR
        )
        sys.exit(1)


def _describe_last_seen(worker):
    if worker is None:
        return gettext("No worker has ever been seen.")
    zone = cron_settings.TIME_ZONE
    last_seen_at = worker.last_seen_at.astimezone(ZoneInfo(zone))
    return gettext(
        "The last one seen, on %(hostname)s (PID %(pid)s), was seen at "
        "%(last_seen_at)s (%(zone)s)."
    ) % {
        "hostname": worker.hostname,
        "pid": worker.pid,
        "last_seen_at": last_seen_at.strftime("%Y-%m-%d %H:%M:%S"),
        "zone": zone,
    }
