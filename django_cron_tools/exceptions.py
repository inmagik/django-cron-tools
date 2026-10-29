from django.core.exceptions import ValidationError


class HandlerNotRegistered(Exception):
    """The job type has no entry in ``CRON_TOOLS["HANDLERS"]``."""


class InvalidKwargs(ValidationError):
    """The kwargs cannot be passed to the handler (SPEC §5.4, checks 5 and 6).

    It is a ValidationError so that saving a job can report it under ``kwargs``.
    """

    def __str__(self):
        return "; ".join(self.messages)
