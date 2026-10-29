# Running the scheduler

Jobs run only while a scheduler process is running. There are two:

- **`cron_worker`**, a long-running process, which looks for work every `POLL_INTERVAL` seconds.
- **`cron_tick`**, which does a single pass and exits, for system cron or a Kubernetes CronJob.

Both run the same code, and can run side by side, in any number, on one host or on several: each occurrence of a job still runs once. Each process registers itself as a *worker*, which the admin lists under *Cron tools › Workers*.

The examples on this page build on the [quickstart](../README.md#quickstart).

## `cron_worker` or `cron_tick`

`python manage.py cron_worker` runs until it gets SIGTERM or SIGINT (Ctrl-C). It imports every registered handler at startup, logging a warning for each one that cannot be imported, then, every `POLL_INTERVAL` seconds:

1. fails as `abandoned` the runs of workers that stopped sending heartbeats ([Worker liveness](#worker-liveness));
2. claims pending manual runs, then due jobs, while it has free capacity (`MAX_WORKERS`), and hands each run to its executor;
3. deletes old runs once an hour ([Retention](observability.md#run-history-and-retention)).

`python manage.py cron_tick` does one pass: it fails abandoned runs, then claims and executes the manual runs requested before it started and the jobs due then, until none remain, waits for all of them to finish, runs retention and exits. Run it every minute. Its exit code does not reflect the outcome of the runs: check them in the admin or with [signals](observability.md#signals).

Prefer `cron_worker` where a long-running process is possible:

| | `cron_worker` | `cron_tick` every minute |
|---|---|---|
| Delay before a due job or manual run starts | Up to `POLL_INTERVAL` (10 seconds). | Up to a minute. |
| Shutdown | Graceful: runs in progress can finish ([Shutdown](#shutdown)). | None: a killed tick's runs are failed as `abandoned` later. |
| Cost | One process, always running. | A Django startup every minute. Each tick lasts as long as its longest run, so ticks can overlap, which is safe. |

## Databases

The scheduler uses your project's default database, the one your web server uses.

| Database | Support |
|---|---|
| PostgreSQL | Supported, and tested. |
| SQLite | Supported, and tested. With the `thread` or `process` executor, concurrent writes may fail with "database is locked": use `"EXECUTOR": "sequential"`. |
| MySQL, MariaDB | Expected to work, since claiming relies only on conditional updates and row locks, but neither tested nor guaranteed. |

On SQLite:

```python
# settings.py
CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": "myapp.jobs.prune_admin_log",
    },
    "EXECUTOR": "sequential",
}
```

A worker holds up to `MAX_WORKERS + 2` database connections: one for claiming, one for its heartbeat, and one for each run executing in its threads. With the `process` executor, each child process opens its own as well.

## Executors

Each run executes with the executor of its handler entry, or with `CRON_TOOLS["EXECUTOR"]` ([Executors and timeouts](handlers.md#executors-and-timeouts)):

- `sequential` runs execute in the worker's main thread, one at a time.
- `thread` runs, the default, execute in a pool of `MAX_WORKERS` threads.
- `process` runs execute in child processes, and can be stopped at a timeout.

A worker executes at most `MAX_WORKERS` runs at a time, whatever their executors.

### The process executor

For a `process` run, the worker starts `PROCESS_COMMAND` followed by `--run <run id>`. The child inherits the worker's environment, working directory, standard output and standard error. It has a session of its own, so a Ctrl-C in a terminal reaches only the worker, which then stops its children itself.

The default command, `python -m django cron_run`, finds your settings through `DJANGO_SETTINGS_MODULE`, which `manage.py` sets, and imports them from the working directory. That works when the worker is started from your project's directory. Otherwise, start the children through `manage.py` too:

```python
# settings.py
import sys

CRON_TOOLS = {
    "HANDLERS": {
        "prune_admin_log": {
            "handler": "myapp.jobs.prune_admin_log",
            "executor": "process",
            "timeout": 600,
        },
    },
    "PROCESS_COMMAND": [sys.executable, str(BASE_DIR / "manage.py"), "cron_run"],
}
```

## Shutdown

On SIGTERM or SIGINT, `cron_worker`:

1. stops claiming work;
2. waits up to `SHUTDOWN_GRACE` seconds (30) for its runs in progress to finish;
3. sends SIGTERM to the child processes of `process` runs still executing, and SIGKILL to those still alive `KILL_GRACE` seconds (10) later;
4. fails the runs that are still in progress, with reason `interrupted`; the job's [retries](scheduling.md#retries) apply;
5. exits with code 0.

A `sequential` run executes in the worker's main thread, which cannot stop it: one in progress when the signal arrives finishes first, however long it takes, and the shutdown goes on from there. A `thread` run cannot be stopped either: one still executing when the grace period ends is recorded as `interrupted`, and ends when the process exits.

**Give the worker more than `SHUTDOWN_GRACE + KILL_GRACE` seconds to stop** before your process manager kills it: more than 40 seconds with the defaults, plus the duration of your longest `sequential` run if you use that executor. A worker killed earlier cannot record its runs as `interrupted`. They stay `running` until another scheduler process finds them abandoned, `WORKER_TIMEOUT` seconds after the worker's last heartbeat.

## Worker liveness

Each scheduler process records a heartbeat in its worker row every `HEARTBEAT_INTERVAL` seconds (15), from a thread of its own, so that long runs do not delay it. A worker that has not sent one for `WORKER_TIMEOUT` seconds (120) is considered dead. Every pass of every scheduler process looks for runs in progress whose worker is dead or stopped, and fails them with reason `abandoned`. The job's retries apply.

Liveness compares timestamps written by different hosts, so keep their clocks synchronised. If a worker cannot reach the database for longer than `WORKER_TIMEOUT`, other workers may take its runs for abandoned. When such a run then ends, the first outcome recorded stands, and the later one is dropped with a warning in the logs.

`cron_health` tells whether some scheduler process has sent a heartbeat recently, for health checks and monitoring ([cron_health](observability.md#checking-the-scheduler-cron_health)).

## docker-compose

Run the scheduler as a service of its own, with the same image and environment as your web service. No system cron, environment dump or wrapper script is needed:

```yaml
services:
  scheduler:
    image: myproject:latest
    command: python manage.py cron_worker
    env_file: .env
    healthcheck:
      test: ["CMD", "python", "manage.py", "cron_health"]
      interval: 60s
      timeout: 30s
      retries: 3
    stop_grace_period: 45s  # more than SHUTDOWN_GRACE + KILL_GRACE
```

- `docker compose stop` sends SIGTERM, then SIGKILL after `stop_grace_period`, which must exceed `SHUTDOWN_GRACE + KILL_GRACE` ([Shutdown](#shutdown)). Docker's default is 10 seconds.
- SIGTERM must reach the worker. If your image's entrypoint is a shell script, it must start the command with `exec "$@"`.
- More than one scheduler container is safe.

## Kubernetes

Prefer a Deployment running `cron_worker`, with `cron_health` as its liveness probe:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: scheduler
spec:
  replicas: 2
  selector:
    matchLabels:
      app: scheduler
  template:
    metadata:
      labels:
        app: scheduler
    spec:
      terminationGracePeriodSeconds: 60  # more than SHUTDOWN_GRACE + KILL_GRACE
      containers:
        - name: scheduler
          image: myproject:latest
          command: ["python", "manage.py", "cron_worker"]
          envFrom:
            - secretRef:
                name: myproject-env
          livenessProbe:
            exec:
              command: ["python", "manage.py", "cron_health"]
            periodSeconds: 60
            timeoutSeconds: 30
            failureThreshold: 3
```

- More than one replica is safe, and keeps jobs running while a pod restarts.
- `terminationGracePeriodSeconds` must exceed `SHUTDOWN_GRACE + KILL_GRACE` ([Shutdown](#shutdown)). Kubernetes' default is 30 seconds.
- `cron_health` succeeds if *any* scheduler process sent a heartbeat recently, not necessarily the one in this pod: it checks the scheduler as a whole.

The alternative is a CronJob that runs `cron_tick` every minute. Allow concurrent jobs: overlapping ticks are safe.

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: cron-tick
spec:
  schedule: "* * * * *"
  concurrencyPolicy: Allow
  jobTemplate:
    spec:
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: cron-tick
              image: myproject:latest
              command: ["python", "manage.py", "cron_tick"]
              envFrom:
                - secretRef:
                    name: myproject-env
```

## System cron

Where a long-running process is not possible, run `cron_tick` every minute from the crontab of the user that runs your project:

```crontab
DJANGO_SETTINGS_MODULE=myproject.settings
* * * * * cd /srv/app && /srv/venv/bin/python manage.py cron_tick >> /var/log/cron_tools.log 2>&1
```

Cron starts commands with an almost empty environment. Set the variables your settings need at the top of the crontab, as above, or in a wrapper script that loads them. Prefer `cron_worker`, under systemd or another process manager, where you can.

To monitor a scheduler made of ticks, give `cron_health` a maximum age longer than the interval between ticks, plus your longest run:

```console
$ python manage.py cron_health --max-age 180
```
