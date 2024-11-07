from django.conf import settings

def get_handler_location(job_type):
    entry = settings.CRON_JOB_HANLDERS[job_type]
    if isinstance(entry, str):
        return entry
    
    return entry["handler"]


