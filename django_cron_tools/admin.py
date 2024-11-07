from django.contrib import admin
from .models import Job
from django import forms
from django_ace import AceWidget
from django.conf import settings


CRON_JOB_HANLDERS = getattr(settings, "CRON_JOB_HANLDERS", {})


JOB_TYPE_CHOICES = [
    ("", "--------"),
]
for k in sorted(list(CRON_JOB_HANLDERS.keys())):
    if type(settings.CRON_JOB_HANLDERS[k]) == str:
        label = k
    else:
        label = CRON_JOB_HANLDERS[k].get("label", k)
    JOB_TYPE_CHOICES.append((k, label))
JOB_TYPE_CHOICES.sort(key=lambda x: x[1])


class JobAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job_type"].widget = forms.Select(choices=JOB_TYPE_CHOICES)

    class Meta:
        model = Job
        widgets = {
            'kwargs': AceWidget(mode='json', theme='monokai', width="100%", height="500px")
        }
        fields = "__all__"


class JobAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'data', "enabled")
    form = JobAdminForm

    def data(self, obj):
        out = ''
        for k in sorted(list(obj.kwargs.keys())):
            v = obj.kwargs[k]
            out += f"{k}: {str(v)} "
        return out


admin.site.register(Job, JobAdmin)

