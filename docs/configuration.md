# Configuration

All settings live in one dict, `CRON_TOOLS`, in your Django settings. Every key is optional, and a missing key takes its default. Settings are read when they are used, not when the library is imported, so `override_settings` works in tests.

The library also requires `USE_TZ = True`, the default for new projects.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `HANDLERS` | `{}` | The handler registry: job types and their handlers ([Registering handlers](handlers.md#registering-handlers)). |
| `EXECUTOR` | `"thread"` | The default executor: `"sequential"`, `"thread"` or `"process"`. A handler entry can override it ([Executors](handlers.md#executors-and-timeouts)). |
| `MAX_WORKERS` | `4` | The most runs that one scheduler process executes at a time, whatever their executors. Also the size of its thread pool. It is 1 when `EXECUTOR` is `"sequential"`. |
| `POLL_INTERVAL` | `10` | Seconds between two passes of `cron_worker`. A due job or a manual run waits at most this long for a running worker. |
| `HEARTBEAT_INTERVAL` | `15` | Seconds between two heartbeats of a scheduler process. |
| `WORKER_TIMEOUT` | `120` | Seconds after its last heartbeat when a scheduler process is considered dead: its runs in progress are then failed as `abandoned`. Also the default `--max-age` of `cron_health`. Keep it several times `HEARTBEAT_INTERVAL`. |
| `SHUTDOWN_GRACE` | `30` | Seconds that a stopping `cron_worker` waits for its runs in progress ([Shutdown](deployment.md#shutdown)). |
| `DEFAULT_TIMEOUT` | `None` | Seconds that a run may take, unless its handler entry sets a `timeout`. `None` means no limit. Only the `process` executor enforces it. |
| `KILL_GRACE` | `10` | Seconds between SIGTERM and SIGKILL when a child process of the `process` executor is stopped. |
| `PROCESS_COMMAND` | `[sys.executable, "-m", "django", "cron_run"]` | The command that the `process` executor starts for a run, followed by `--run <run id>`. |
| `TIME_ZONE` | `None` | The zone in which cron expressions are evaluated, such as `"Europe/Rome"`. `None` means your `TIME_ZONE` setting. |
| `RUN_RETENTION_DAYS` | `30` | Days after which runs and concluded one-shot jobs are deleted; retention also deletes workers not seen for a day ([Retention](observability.md#run-history-and-retention)). `None` turns retention off. |
| `RESULT_MAX_SIZE` | `65536` | The most bytes of JSON stored as a run's result. A larger result is stored as its shortened `repr()` ([Results](handlers.md#results)). |

Written out with every default, the quickstart's configuration is:

```python
# settings.py
import sys

CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
    },
    "EXECUTOR": "thread",
    "MAX_WORKERS": 4,
    "POLL_INTERVAL": 10,
    "HEARTBEAT_INTERVAL": 15,
    "WORKER_TIMEOUT": 120,
    "SHUTDOWN_GRACE": 30,
    "DEFAULT_TIMEOUT": None,
    "KILL_GRACE": 10,
    "PROCESS_COMMAND": [sys.executable, "-m", "django", "cron_run"],
    "TIME_ZONE": None,
    "RUN_RETENTION_DAYS": 30,
    "RESULT_MAX_SIZE": 65536,
}
```

Some settings work together:

- A deployment must give a stopping `cron_worker` more than `SHUTDOWN_GRACE + KILL_GRACE` seconds before it kills it ([Shutdown](deployment.md#shutdown)).
- `PROCESS_COMMAND` must start Django with your settings. The default does so when the worker runs in your project's directory, with `DJANGO_SETTINGS_MODULE` set, as `manage.py` sets it ([The process executor](deployment.md#the-process-executor)).
- On SQLite, use `"EXECUTOR": "sequential"` ([Databases](deployment.md#databases)).

## System checks

Django's system checks, which run with most management commands and with `python manage.py check`, report these problems:

| ID | Level | Reported when |
|---|---|---|
| `django_cron_tools.E001` | Error | `USE_TZ` is false. |
| `django_cron_tools.E002` | Error | A `HANDLERS` entry is malformed: it is neither a string nor a dict, it has no `handler` or has an unknown key, its job type is longer than 100 characters, or its `executor` is invalid. |
| `django_cron_tools.E003` | Error | `EXECUTOR` is not `"sequential"`, `"thread"` or `"process"`. |
| `django_cron_tools.W001` | Warning | A handler entry has a `timeout`, but its executor is not `"process"`, so the timeout is not enforced. |
| `django_cron_tools.W002` | Warning | A handler cannot be imported. Reported by `python manage.py check --deploy` only, since it imports every handler. |

With the configuration above, there is nothing to report:

```console
$ python manage.py check
System check identified no issues (0 silenced).
```
