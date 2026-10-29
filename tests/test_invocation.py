import pytest
from django.core.exceptions import ValidationError

from django_cron_tools.exceptions import InvalidKwargs
from django_cron_tools.invocation import check_kwargs


def greet(name, greeting="hello"):
    pass


def test_kwargs_that_bind_to_the_function_pass():
    check_kwargs(greet, {"name": "world"})


def test_missing_required_argument_is_invalid():
    with pytest.raises(InvalidKwargs, match="name"):
        check_kwargs(greet, {"greeting": "hi"})


def test_unknown_key_is_invalid():
    with pytest.raises(InvalidKwargs, match="colour"):
        check_kwargs(greet, {"name": "world", "colour": "red"})


def test_unknown_keys_pass_when_the_function_accepts_any_kwargs():
    def anything(**kwargs):
        pass

    check_kwargs(anything, {"colour": "red"})


def test_context_parameter_is_not_expected_in_kwargs():
    def with_context(context, name):
        pass

    check_kwargs(with_context, {"name": "world"})


class Report:
    def __init__(self, context):
        pass

    def __call__(self, report_id):
        pass


def test_kwargs_bind_to_the_call_method_of_a_class():
    check_kwargs(Report, {"report_id": 42})


def test_missing_argument_of_the_call_method_is_invalid():
    with pytest.raises(InvalidKwargs, match="report_id"):
        check_kwargs(Report, {})


def reject_negative_days(kwargs):
    if kwargs["days"] < 0:
        raise ValidationError("days must not be negative", code="negative")


def cleanup(days):
    pass


cleanup.validate_kwargs = reject_negative_days


class StaticCleanup:
    validate_kwargs = staticmethod(reject_negative_days)

    def __init__(self, context):
        pass

    def __call__(self, days):
        pass


class ClassCleanup(StaticCleanup):
    @classmethod
    def validate_kwargs(cls, kwargs):
        reject_negative_days(kwargs)


HOOKED_HANDLERS = [cleanup, StaticCleanup, ClassCleanup]


@pytest.mark.parametrize("handler", HOOKED_HANDLERS)
def test_kwargs_accepted_by_validate_kwargs_pass(handler):
    check_kwargs(handler, {"days": 30})


@pytest.mark.parametrize("handler", HOOKED_HANDLERS)
def test_kwargs_rejected_by_validate_kwargs_are_invalid(handler):
    with pytest.raises(InvalidKwargs) as excinfo:
        check_kwargs(handler, {"days": -1})

    [error] = excinfo.value.error_list
    assert (error.message, error.code) == ("days must not be negative", "negative")


def test_validate_kwargs_is_not_called_when_the_kwargs_do_not_bind():
    with pytest.raises(InvalidKwargs, match="unexpected keyword argument 'weeks'"):
        check_kwargs(cleanup, {"days": -1, "weeks": 2})


def test_rejection_by_field_can_be_reported_under_the_kwargs_field():
    def windowed(start, end):
        pass

    def reject_empty_window(kwargs):
        raise ValidationError({"end": "end must be after start"})

    windowed.validate_kwargs = reject_empty_window

    with pytest.raises(InvalidKwargs) as excinfo:
        check_kwargs(windowed, {"start": 2, "end": 1})

    error = ValidationError({"kwargs": excinfo.value})
    assert error.message_dict == {"kwargs": ["end must be after start"]}
