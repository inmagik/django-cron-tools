"""Settings for the schedulers that tests start in processes of their own."""

from tests.settings import *

CRON_TOOLS = {
    "HANDLERS": {
        "echo": "tests.handlers.echo",
    },
}
