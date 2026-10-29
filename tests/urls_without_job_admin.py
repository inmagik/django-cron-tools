"""An admin site that shows runs but not jobs, as a project that unregisters JobAdmin."""

from django.contrib import admin
from django.urls import path

from django_cron_tools.admin import JobRunAdmin
from django_cron_tools.models import JobRun

site = admin.AdminSite(name="without_job_admin")
site.register(JobRun, JobRunAdmin)

urlpatterns = [
    path("admin/", site.urls),
]
