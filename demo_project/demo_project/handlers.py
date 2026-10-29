import time
import uuid


def hello_world(**kwargs):
    return "Hello, world!"


def count_100_seconds(**kwargs):
    uid = uuid.uuid4()
    for x in range(100):
        time.sleep(1)
        print(x, uid)
