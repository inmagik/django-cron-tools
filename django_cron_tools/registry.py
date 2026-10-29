from dataclasses import dataclass

from django.utils.module_loading import import_string

from .conf import cron_settings


@dataclass(frozen=True)
class HandlerEntry:
    key: str
    path: str

    def load(self):
        return import_string(self.path)


def get_entry(job_type):
    entry = cron_settings.HANDLERS[job_type]
    if isinstance(entry, str):
        return HandlerEntry(key=job_type, path=entry)
    return HandlerEntry(key=job_type, path=entry["handler"])
