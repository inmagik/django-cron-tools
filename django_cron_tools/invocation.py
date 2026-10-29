"""How a handler is called (SPEC §5.2) and which kwargs it accepts (§5.4)."""

import inspect

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .exceptions import InvalidKwargs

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


def check_kwargs(handler, kwargs):
    """Raise InvalidKwargs unless ``kwargs`` can be passed to ``handler``.

    These are checks 5 and 6 of SPEC §5.4: the kwargs bind to the handler's
    signature, then pass the handler's ``validate_kwargs`` hook, if it has one.
    """
    try:
        _kwargs_signature(handler).bind(**kwargs)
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


def _kwargs_signature(handler):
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
