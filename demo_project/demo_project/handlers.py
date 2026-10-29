import time
import uuid


def hello_world(**kwargs):
    """Return a greeting. Any kwargs are accepted and ignored."""
    return "Hello, world!"


def count_100_seconds(**kwargs):
    """Print a counter once a second for 100 seconds: a long run to watch."""
    uid = uuid.uuid4()
    for x in range(100):
        time.sleep(1)
        print(x, uid)
