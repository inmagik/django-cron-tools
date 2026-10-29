import pytest

from django_cron_tools import exceptions


@pytest.mark.parametrize(
    "name",
    [
        "HandlerNotRegistered",
        "InvalidKwargs",
        "RunTimeout",
        "RunInterrupted",
        "RunAbandoned",
        "ChildProcessFailed",
    ],
)
def test_library_exceptions_can_be_raised_and_caught_as_exceptions(name):
    exception_class = getattr(exceptions, name)

    with pytest.raises(Exception, match="detected by the library"):
        raise exception_class("detected by the library")
