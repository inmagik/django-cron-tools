import inspect
import logging
from django.utils.module_loading import import_string
from django.utils import timezone
from django.core.management.base import BaseCommand
from django.db import models
from cronex import CronExpression
from django_cron_tools.models import Job
from django_cron_tools.signals import job_failed, job_done
from django_cron_tools.helpers import get_handler_location

logger = logging.getLogger("cron")


class Command(BaseCommand):
    help = "Tick and execute jobs"

    def handle(self, *args, **options):
        time_tuple = timezone.localtime().timetuple()[:5]
        self.stdout.write("Tick for time: %s" % (time_tuple,))

        # only select jobs with execution_time with num_runs < max_retries and all jobs with cron_expression
        jobs_filter_condition = (
            models.Q(execution_time__isnull=False,last_run=None) 
            | models.Q(execution_time__isnull=False,num_runs__lte=models.F("max_retries")) 
            | models.Q(cron_expression__isnull=False)
        )

        for job in Job.objects.filter(enabled=True).filter(jobs_filter_condition):

            # Should Run job?
            if job.execution_time:
                now = timezone.now()
                if now < job.execution_time:
                    continue
            else:
                try:
                    cron_expr = CronExpression(job.cron_expression)
                except:
                    logger.exception("Bad cron expression %s" % (job.cron_expression,))
                    continue
                if not cron_expr.check_trigger(time_tuple):
                    continue

            logger.info("Running job %s" % (job,))

            # Try to grab the related handler
            try:
                handler_location = get_handler_location(job.job_type)
            except KeyError:
                self.stderr.write("%s not registered" % (job.job_type,))
                continue

            try:
                handler = import_string(handler_location)
            except ImportError:
                logger.exception(
                    "Bad handler %s for job type %s"
                    % (
                        handler_location,
                        job.job_type,
                    )
                )
                continue

            job.num_runs += 1
            job.last_run = timezone.now()   
            job.save()

            try:
                # NOTE: Handling callable class
                # the class has access to the job instance in the __init__ method, and should implement a __call__ method
                if inspect.isclass(handler):
                    callable = handler(job)
                else:
                    callable = handler
                
                result = callable(**job.kwargs)
                
                job_done.send(
                    sender=self.__class__,
                    job=job,
                    result=result,
                )

            except Exception as e:
                job_failed.send(
                    sender=self.__class__,
                    job=job,
                    exception=e,
                )
           
               
