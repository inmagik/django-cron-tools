from datetime import datetime, timezone


class Opaque:
    def __repr__(self):
        return "<Opaque>"


def echo(**kwargs):
    return kwargs


def nothing():
    return None


def fixed_datetime():
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


def opaque():
    return Opaque()


def text(length):
    return "x" * length


def not_a_number():
    return float("nan")


def fail(message):
    raise ValueError(message)


class Unrepresentable:
    def __repr__(self):
        raise RuntimeError("no repr")


def unrepresentable():
    return Unrepresentable()
