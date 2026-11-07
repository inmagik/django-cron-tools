"""How a handler is called (SPEC §5.2), and whether it accepts a job's kwargs (§5.4)."""

import inspect

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from . import registry
from .exceptions import HandlerNotRegistered, InvalidKwargs

_BY_KEYWORD = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def invoke(handler, context, kwargs):
    """Call ``handler`` with ``kwargs`` and ``context``; return its result.

    A class is built with the context and the instance is called with the
    kwargs. A function gets the context only if it declares a ``context``
    parameter that can be passed by keyword.
    """
    if inspect.isclass(handler):
        return handler(context)(**kwargs)
    if any(map(_is_context, inspect.signature(handler).parameters.values())):
        return handler(context=context, **kwargs)
    return handler(**kwargs)


def validate_job_type_and_kwargs(job_type, kwargs, unchecked=frozenset()):
    """Check that ``kwargs`` can be passed to the handler of ``job_type``.

    These are checks 3 to 6 of SPEC §5.4, in order, which saving a job and
    ``cron_run`` share. The first check that fails raises ValidationError,
    under ``job_type`` or ``kwargs``. The handler is imported.

    The checks that read a field of ``unchecked`` are skipped: check 3 reads
    ``job_type``, and checks 4 to 6 read ``job_type`` and ``kwargs``.
    """
    if "job_type" in unchecked:
        return
    handler = clean_handler(job_type)
    if "kwargs" in unchecked:
        return
    if not isinstance(kwargs, dict):
        raise ValidationError(
            {
                "kwargs": ValidationError(
                    _("The kwargs must be a JSON object."), code="not_a_dict"
                )
            }
        )
    if "context" in kwargs:
        raise ValidationError(
            {
                "kwargs": ValidationError(
                    _("'context' is reserved and cannot be a key of the kwargs."),
                    code="reserved_key",
                )
            }
        )
    try:
        check_kwargs(handler, kwargs)
    except InvalidKwargs as exc:
        raise ValidationError({"kwargs": exc}) from exc


def clean_handler(job_type):
    """Return the handler of ``job_type``, or raise ValidationError on ``job_type``."""
    try:
        entry = registry.get_entry(job_type)
    except HandlerNotRegistered:
        raise ValidationError(
            {
                "job_type": ValidationError(
                    _("%(job_type)r is not a registered job type."),
                    code="not_registered",
                    params={"job_type": job_type},
                )
            }
        ) from None
    try:
        return entry.load()
    except Exception as exc:  # importing runs arbitrary module code
        raise ValidationError(
            {
                "job_type": ValidationError(
                    _("The handler %(path)r cannot be imported: %(error)s."),
                    code="not_importable",
                    params={
                        "path": entry.path,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            }
        ) from exc


def check_kwargs(handler, kwargs):
    """Raise InvalidKwargs unless ``kwargs`` can be passed to ``handler``.

    These are checks 5 and 6 of SPEC §5.4: the kwargs bind to the handler's
    signature, then pass the handler's ``validate_kwargs`` hook, if it has one.
    """
    try:
        kwargs_signature(handler).bind(**kwargs)
    except TypeError as exc:
        raise InvalidKwargs(
            _("The kwargs do not match the handler: %(error)s."),
            code="invalid_kwargs",
            params={"error": exc},
        ) from None
    validate_kwargs = getattr(handler, "validate_kwargs", None)
    if validate_kwargs is not None:
        try:
            validate_kwargs(kwargs)
        except ValidationError as exc:
            # A flat list, so that it can be re-raised under the kwargs field
            # even when the hook reports errors by field.
            raise InvalidKwargs(_error_list(exc)) from exc


def _error_list(exc):
    if hasattr(exc, "error_dict"):
        return [error for errors in exc.error_dict.values() for error in errors]
    return exc.error_list


def kwargs_signature(handler):
    """The signature that the kwargs bind to, without the ``context`` parameter.

    That is the function's signature, or that of the class's ``__call__``
    without ``self``.
    """
    if inspect.isclass(handler):
        signature = inspect.signature(handler.__call__)
        parameters = list(signature.parameters.values())[1:]
    else:
        signature = inspect.signature(handler)
        parameters = signature.parameters.values()
    return signature.replace(
        parameters=[parameter for parameter in parameters if not _is_context(parameter)]
    )


def _is_context(parameter):
    return parameter.name == "context" and parameter.kind in _BY_KEYWORD
