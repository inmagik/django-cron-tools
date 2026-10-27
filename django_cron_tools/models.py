import inspect
from datetime import datetime
from croniter import croniter
from django.db import models
from django.utils import timezone
from django.conf import settings
from django.utils.module_loading import import_string
from .helpers import get_handler_location


def listize(v):
    if type(v) == list:
        return v
    if v:
        return [v]
    return []

class ValidateOnSaveMixin(object):

    def save(self, force_insert=False, force_update=False, **kwargs):
        if not (force_insert or force_update):
            self.full_clean()
        super(ValidateOnSaveMixin, self).save(force_insert, force_update, **kwargs)


class Job(ValidateOnSaveMixin, models.Model):
    """
    Job model to store cron jobs
    """
    execution_time = models.DateTimeField(null=True, blank=True)
    cron_expression = models.CharField(null=True, blank=True, max_length=100)
    job_type = models.CharField(max_length=100)
    kwargs = models.JSONField(blank=True, default=dict)
    tag = models.CharField(max_length=100, default="", blank=True)
    enabled = models.BooleanField(default=True)

    num_runs = models.IntegerField(default=0)
    max_retries = models.IntegerField(default=0)
    last_run = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)


    def __str__(self):
        to_str = "%s " % (self.job_type,)
        if self.execution_time:
            to_str += "at %s" % (
                timezone.make_naive(self.execution_time).strftime("%d/%m/%Y %H:%M:%S"),
            )
        elif self.cron_expression:
            to_str += "cron %s" % (self.cron_expression,)
        return to_str

    def get_next_time_local(self):
        """
        Get next execution time in local timezone
        """
        if self.execution_time:
            return timezone.make_naive(self.execution_time)
        
        start = timezone.make_naive(timezone.localtime())
        c = croniter(self.cron_expression, start)
        return c.get_next(datetime)

    def validate_kwargs(self):
        
        handler_location = get_handler_location(self.job_type)
        handler = import_string(handler_location)
        if inspect.isclass(handler):
            if getattr(handler, "validate_kwargs", False):
                try:
                    handler.validate_kwargs(self.kwargs)
                except ValidationError as e:
                    raise ValidationError({
                        "kwargs": e,
                    })

    def clean(self):
        self.validate_kwargs()
    


    class Meta:
        constraints = [
            # constraint to ensure that at least one of cron_expression or execution_time is set
            models.CheckConstraint(
                check=models.Q(cron_expression__isnull=False)
                | (models.Q(execution_time__isnull=False)),
                name="cron_expression_or_execution_time",
                #violation_error_message="Job must have a cron_expression or an execution_time",
            ),
            
        ]



#TODO: add jobexecution model to handle job execution history with results ad exceptions