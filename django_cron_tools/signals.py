import django.dispatch

job_failed = django.dispatch.Signal()
job_done = django.dispatch.Signal()