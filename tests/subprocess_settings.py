"""Settings for the scheduler processes that tests start."""

from tests.settings import *

CRON_TOOLS = {
    "HANDLERS": {
        "echo": "tests.handlers.echo",
    },
}
