# django-cron-tools: Specification

- **Status:** Draft
- **Spec version:** 0.1
- **Targets release:** 0.1.0
- **Last updated:** 2026-10-28

django-cron-tools is a reusable Django app that runs Python callables ("handlers") on a schedule. A schedule is either a cron expression or a single point in time. Schedules live in the database and can be edited at runtime through the Django admin or the Python API. Only Django and a cron parser are required. There is no message broker, no Redis and no Celery.

The key words MUST, MUST NOT, SHOULD, SHOULD NOT and MAY are to be interpreted as described in RFC 2119.

---

## 1. Goals and non-goals

### 1.1 Goals

- **Database-defined schedules.** Recurring (cron) and one-shot jobs are stored in the database. They can be edited at runtime and validated against the handler that will run them.
- **Correct timing.** Schedules are evaluated in a configured time zone. Daylight-saving transitions are handled correctly. Occurrences missed while no scheduler was running are run when one starts again.
- **Safe concurrency.** Each occurrence runs once, even with several schedulers. A job does not overlap with itself unless explicitly allowed.
- **Observability.** Every execution is recorded, with status, timing, result and traceback. Scheduler liveness can be checked from outside.
- **Flexible execution.** Runs execute sequentially, in threads or in subprocesses, selected in settings. Hard timeouts are available in subprocess mode.
- **Small dependency footprint.** Required dependencies are Django and `croniter`. Anything else is an optional extra.

### 1.2 Non-goals (v1)

- REST API, frontend or dashboard outside the Django admin.
- Message brokers or task-queue backends (Celery, RQ, `django.tasks`). Handlers MAY enqueue work on such systems themselves.
- Dependencies or chaining between jobs.
- Jobs declared in code and synchronised to the database. Projects can create jobs in data migrations.
- A time zone per job.
- Sub-minute granularity, a seconds field, or non-standard cron extensions (`L`, `W`, `#`, `?`, `@reboot`).
- Exponential backoff. Retries use a fixed delay.
- A misfire grace window. Missed occurrences are always coalesced into one run (§6.4) and never dropped as too late.
- Capturing handler stdout/stderr. Handlers SHOULD use logging.
- Human-readable descriptions of cron expressions.
- Object-level permissions or multi-tenant visibility of jobs.
- Hard timeouts for the `sequential` and `thread` executors.
- Guaranteed MySQL/MariaDB support (§13.2).
- Tooling to migrate data from other scheduling apps.

---

## 2. Terminology

| Term | Meaning |
|---|---|
| **Handler** | A Python callable (function or class) that does the work. It is registered under a key in `CRON_TOOLS["HANDLERS"]`. |
| **Job type** | The registry key of a handler. Stored as `Job.job_type`. |
| **Job** | A database row binding a job type and its kwargs to a schedule. |
| **Recurring job** | A job with a `cron_expression`. |
| **One-shot job** | A job with a `run_at` datetime. |
| **Concluded job** | A one-shot job that has no further runs scheduled: `run_at` is set and `next_run_at` is null. |
| **Occurrence** | A point in time at which a job is due according to its schedule. |
| **Run** | One execution attempt, or one skipped occurrence. Stored as a `JobRun`. |
| **Claim** | The atomic operation by which a scheduler takes responsibility for a due occurrence or a pending run. |
| **Worker** | A running process of the library that reports that it is alive, whether it schedules jobs or only executes a single run: `cron_worker`, `cron_tick` or `cron_run`. Stored as a `Worker`. |
| **Scheduler** | A worker that claims due jobs and executes their runs: `cron_worker` or `cron_tick`. A worker started only to execute one run, that of `cron_run`, is not a scheduler. Stored as a `Worker` with `is_scheduler` true. |
| **Executor** | The strategy used to execute a run: `sequential`, `thread` or `process`. |

---

## 3. Configuration

All settings live in a single dict, `settings.CRON_TOOLS`. Missing keys take their default. Settings MUST be read when they are used, not cached at import time, so that `override_settings` works in tests.

| Key | Type | Default | Description |
|---|---|---|---|
| `HANDLERS` | `dict` | `{}` | Handler registry (§5.1). |
| `EXECUTOR` | `str` | `"thread"` | Default executor: `"sequential"`, `"thread"` or `"process"` (§7.2). |
| `MAX_WORKERS` | `int` | `4` | Maximum concurrent runs per scheduler. Forced to 1 when `EXECUTOR` is `"sequential"`. |
| `POLL_INTERVAL` | seconds | `10` | How often `cron_worker` looks for due work. |
| `HEARTBEAT_INTERVAL` | seconds | `15` | How often a worker updates `Worker.last_seen_at`. |
| `WORKER_TIMEOUT` | seconds | `120` | A worker not seen for this long is considered dead (§7.4). |
| `SHUTDOWN_GRACE` | seconds | `30` | On shutdown, how long to wait for in-flight runs (§7.5). |
| `DEFAULT_TIMEOUT` | seconds or `None` | `None` | Default run timeout. Enforced only by the `process` executor (§7.3). |
| `KILL_GRACE` | seconds | `10` | Delay between SIGTERM and SIGKILL when a child process is stopped. |
| `PROCESS_COMMAND` | `list[str]` | `[sys.executable, "-m", "django", "cron_run"]` | Command prefix used by the `process` executor (§7.2). |
| `TIME_ZONE` | `str` or `None` | `None` | Zone in which cron expressions are evaluated. `None` means `settings.TIME_ZONE`. |
| `RUN_RETENTION_DAYS` | `int` or `None` | `30` | Age after which runs and concluded jobs are deleted (§12). `None` disables retention. |
| `RESULT_MAX_SIZE` | bytes | `65536` | Maximum stored size of a run result (§5.5). |

The library requires `USE_TZ = True`. A system check MUST report an error otherwise (§13.6).

---

## 4. Data model

App label: `django_cron_tools`. Primary keys are `BigAutoField` unless stated otherwise.

### 4.1 `Job`

| Field | Type | Notes |
|---|---|---|
| `id` | BigAutoField | |
| `name` | CharField(200), blank | Optional human-readable description. |
| `job_type` | CharField(100) | Registry key (§5.1). |
| `kwargs` | JSONField, default `dict` | MUST be a JSON object. Passed to the handler as keyword arguments. |
| `cron_expression` | CharField(100), null | Set for recurring jobs. |
| `run_at` | DateTimeField, null | Set for one-shot jobs. |
| `enabled` | BooleanField, default `True` | |
| `next_run_at` | DateTimeField, null | Managed by the library (§6). Read-only in the admin. |
| `allow_overlap` | BooleanField, default `False` | §6.7. |
| `max_retries` | PositiveSmallIntegerField, default `0` | §6.6. |
| `retry_delay` | PositiveIntegerField, default `60` | Seconds. §6.6. |
| `retry_count` | PositiveSmallIntegerField, default `0` | Managed. Number of retries already used for the current occurrence. |
| `tag` | CharField(100), blank, indexed | Free label for grouping and filtering. |
| `created_at` | DateTimeField, `auto_now_add` | |
| `updated_at` | DateTimeField, `auto_now` | |

**Constraints and indexes**
- A check constraint MUST enforce that exactly one of `cron_expression` and `run_at` is non-null. An empty `cron_expression` is normalised to `NULL` in `clean_fields()`.
- There MUST be an index on `(enabled, next_run_at)`.

**Permissions:** the default permissions, plus `run_job` ("Can run job manually").

**String representation:** `name` if set. Otherwise the handler label followed by the schedule, for example `Cleanup (0 3 * * *)` or `Send report (at 2026-11-02 08:00)`, with `run_at` shown in the configured time zone.

**Derived properties:** `is_recurring`, `is_one_shot`, `is_concluded`.

### 4.2 `JobRun`

| Field | Type | Notes |
|---|---|---|
| `id` | BigAutoField | |
| `job` | FK → `Job`, null, `on_delete=SET_NULL`, `related_name="runs"` | Null for ad-hoc runs (§8.3), or once the job has been deleted. |
| `job_type` | CharField(100) | Snapshot taken when the run is created. |
| `kwargs` | JSONField | Snapshot taken when the run is created. |
| `status` | CharField, choices | `pending`, `running`, `succeeded`, `failed`, `skipped`. |
| `trigger` | CharField, choices | `schedule`, `retry`, `manual`. |
| `attempt` | PositiveSmallIntegerField, default `1` | 1 for the first attempt of an occurrence. |
| `scheduled_for` | DateTimeField, null | The occurrence this run serves. Null for manual runs. |
| `created_at` | DateTimeField, `auto_now_add` | |
| `started_at` | DateTimeField, null | Set when the handler is invoked. |
| `finished_at` | DateTimeField, null | Set when the run reaches a terminal status. |
| `result` | JSONField, null | §5.5. |
| `failure_reason` | CharField, choices, blank | `exception`, `timeout`, `interrupted`, `abandoned`, `not_registered`, `invalid_kwargs`. |
| `error` | TextField, blank | Short error message. |
| `traceback` | TextField, blank | |
| `worker` | FK → `Worker`, null, `on_delete=SET_NULL` | The scheduler that claimed the run, or the worker of the `cron_run` that started it. |
| `pid` | PositiveIntegerField, null | PID of the process that executed the handler. In `process` mode this is the child's PID. |

**Indexes:** `(status)`, `(job, -created_at)` and `(finished_at)`. Default ordering is `-created_at`.

**Status transitions**

```
pending ──claim──▶ running ──▶ succeeded
   │                  └──────▶ failed
   └──overlap──▶ skipped

(scheduled/retry) claim ──▶ running | skipped
```

Scheduled and retry runs are created directly as `running` (or `skipped`) when the job is claimed. Manual runs start as `pending`. `succeeded`, `failed` and `skipped` are terminal.

### 4.3 `Worker`

| Field | Type | Notes |
|---|---|---|
| `id` | UUIDField, primary key | |
| `hostname` | CharField(255) | |
| `pid` | PositiveIntegerField | |
| `executor` | CharField(20) | Default executor of this worker. |
| `is_scheduler` | BooleanField, default true | Whether this worker is a scheduler (§2). False for the worker of `cron_run`, which claims nothing (§8.3, §8.4). |
| `started_at` | DateTimeField | |
| `last_seen_at` | DateTimeField, indexed | Updated by the heartbeat (§7.4). |
| `stopped_at` | DateTimeField, null | Set on clean shutdown. |

A worker is **alive** if `stopped_at` is null and `last_seen_at >= now - WORKER_TIMEOUT`.

---

## 5. Handlers

### 5.1 Registry

```python
CRON_TOOLS = {
    "HANDLERS": {
        "cleanup": "myapp.jobs.cleanup",
        "sync_provider": {
            "handler": "myapp.jobs.SyncProvider",
            "label": "Sync with remote provider",
            "executor": "process",
            "timeout": 3600,
            "extra": {"category": "sync"},
        },
    },
}
```

**Entry format**
- The registry key is the job type: at most 100 characters.
- An entry is either a dotted import path (string) or a dict with these keys:

| Key | Required | Meaning |
|---|---|---|
| `handler` | yes | Dotted import path of a function or class. |
| `label` | no | Human-readable name. Defaults to the key. Wrap it in `gettext_lazy` to translate it. |
| `executor` | no | Overrides `CRON_TOOLS["EXECUTOR"]` for this handler (§7.2). |
| `timeout` | no | Seconds. Overrides `DEFAULT_TIMEOUT`. Enforced only by the `process` executor. |
| `extra` | no | A dict that the library does not interpret. It holds project-specific metadata and is exposed through the registry API (§9.4). |

- Any other key is a configuration error, reported by a system check (§13.6).

**Loading**
- Handlers are imported lazily, the first time they are needed.
- `cron_worker` and `cron_tick` MUST try to import all registered handlers at startup and log an error for each one that fails. They MUST NOT exit because of an import failure. A run whose handler cannot be imported fails with `failure_reason=exception` and the import traceback.

### 5.2 Invocation contract

- **Function handler.** It is called as `handler(**kwargs)`. If its signature declares a parameter named `context` that can be passed by keyword, it is called as `handler(context=ctx, **kwargs)`.
- **Class handler,** detected with `inspect.isclass`. It is instantiated as `cls(ctx)` and the instance is then called as `instance(**kwargs)`.
- `context` is a reserved name. It MUST NOT appear as a key of `Job.kwargs` (§5.4).

### 5.3 `RunContext`

`RunContext` is an immutable dataclass passed to handlers.

| Attribute | Type | Meaning |
|---|---|---|
| `job` | `Job \| None` | Null for ad-hoc runs. |
| `run` | `JobRun` | |
| `job_type` | `str` | |
| `kwargs` | `dict` | Copy of the run's kwargs. |
| `scheduled_for` | `datetime \| None` | |
| `attempt` | `int` | |
| `trigger` | `str` | |
| `logger` | `logging.LoggerAdapter` | Adds `job_id`, `job_type` and `run_id` to every record. |

### 5.4 Validation

`Job.save()` MUST always call `full_clean()`, including saves that come from `Job.objects.create()`. `Job.clean_fields()` performs these checks, in order, after validating each field. Each one raises `ValidationError` attached to the field shown. A check is skipped if a field it reads failed its own validation, so that each field shows only its own error. That includes a field that failed on the admin's job form (§11.1), whose value never reaches the job: the form names those fields to `Job.skipping_checks_of()`. A field merely left off a form is still checked, with the value the job holds. Checks 1 and 2 read the fields shown, check 3 reads `job_type`, and checks 4 to 6 read `job_type` and `kwargs`.

1. **Schedule** (`cron_expression` / `run_at`, non-field error): exactly one of the two is set.
2. **Cron syntax** (`cron_expression`): the expression is valid (§6.2).
3. **Job type** (`job_type`): the job type is registered and its handler can be imported.
4. **kwargs shape** (`kwargs`): `kwargs` is a dict and contains no `context` key.
5. **Signature binding** (`kwargs`): `inspect.signature(target).bind(**kwargs)` succeeds.
   - `target` is the function, or the class's `__call__` without `self`. The `context` parameter is excluded.
   - This catches missing required arguments, and unknown keys unless the target accepts `**kwargs`.
6. **Domain hook** (`kwargs`): if the handler defines `validate_kwargs(kwargs)`, it is called. Classes define it as a `staticmethod` or `classmethod`; functions as a function attribute. It MAY raise `ValidationError`, which is re-raised under the `kwargs` field.

Validation imports the handler module in the process that saves the job.

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL bypass validation. The documentation MUST say so. To cover these cases, checks 3, 5 and 6 are repeated before each execution (§5.5).

### 5.5 Results and failures

**Before invoking the handler**, the executing process checks:
- that the job type is registered. If not, the run fails with `not_registered`.
- checks 5 and 6 of §5.4. If either fails, the run fails with `invalid_kwargs`.

**Return value**
- `None` is stored as null.
- Otherwise the value is serialised with `DjangoJSONEncoder`. If it serialises and the result fits in `RESULT_MAX_SIZE` bytes, it is stored as JSON.
- Otherwise `repr(value)`, truncated to `RESULT_MAX_SIZE` characters, is stored as a JSON string.

**Exceptions:** if the handler raises an `Exception`, the run gets `status=failed`, `failure_reason=exception`, `error=f"{type(exc).__name__}: {exc}"` and the formatted traceback.

**Failure reasons**

| `failure_reason` | Cause | Retried (§6.6) |
|---|---|---|
| `exception` | The handler raised, or a `process` child exited without recording an outcome (`error` reports the exit code). | yes |
| `timeout` | The `process` executor killed the child after the timeout. | yes |
| `interrupted` | `cron_worker` shut down before the run completed. | yes |
| `abandoned` | The worker running it stopped heartbeating. | yes |
| `not_registered` | The job type is missing from the registry. | no |
| `invalid_kwargs` | Signature binding or `validate_kwargs` failed at run time. | no |

---

## 6. Scheduling semantics

### 6.1 Time zone

Cron expressions are evaluated as wall-clock times in `CRON_TOOLS["TIME_ZONE"]`, falling back to `settings.TIME_ZONE`. All stored datetimes are timezone-aware.

### 6.2 Cron expressions

All parsing and computation goes through `django_cron_tools.cron`, which wraps `croniter`. No other module may import `croniter` directly.

**Supported syntax**
- Five fields: minute, hour, day of month, month, day of week.
- In each field: numbers, `*`, ranges (`a-b`), steps (`*/n`, `a-b/n`), lists (`a,b`), and English month and weekday names.
- Aliases: `@yearly`, `@annually`, `@monthly`, `@weekly`, `@daily`, `@midnight`, `@hourly`.

Anything else MUST be rejected as invalid. That includes six- and seven-field expressions, `L`, `W`, `#`, `?` and `@reboot`.

**Daylight-saving transitions.** The wrapper MUST compute occurrences in local wall-clock time and guarantee the following, covered by tests:
- **Gap, spring forward.** Wall-clock times that do not exist produce no occurrence. For example, `30 2 * * *` in `Europe/Rome` does not fire on 2026-03-29.
- **Overlap, fall back.** A repeated wall-clock time fires once, during its first instance. For example, `30 2 * * *` fires on 2026-10-25 at 02:30 CEST (00:30 UTC) and not at 02:30 CET.
- **Consequence for frequent jobs.** An expression such as `*/15 * * * *` gets no occurrences during the second pass of the repeated hour.

### 6.3 Due jobs and claiming

A job is **due** when `enabled` is true, `next_run_at` is not null, and `next_run_at <= now`.

A scheduler selects due jobs ordered by `next_run_at`, up to its free capacity (§7.2). It claims each one with a conditional update inside a transaction:

```sql
UPDATE job
   SET next_run_at = :new_next_run_at
 WHERE id = :id AND enabled AND next_run_at = :observed_next_run_at
```

- **Outcome.** One affected row means the claim succeeded. Zero rows means another scheduler claimed the occurrence or the job changed in the meantime, and the job is skipped.
- **New value of `next_run_at`.** For a recurring job, the first occurrence strictly after `now`. For a one-shot job, null.
- **The run.** In the same transaction, while the row lock taken by the update is held, the scheduler applies the overlap rule (§6.7). It then creates the `JobRun` with these values:
  - `status`: `running` or `skipped`;
  - `trigger`: `retry` if `retry_count > 0`, otherwise `schedule`;
  - `attempt`: `retry_count + 1`;
  - `scheduled_for`: `:observed_next_run_at`;
  - `job_type` and `kwargs`: snapshots;
  - `worker`: the claiming scheduler.

Any transition that starts a run for a job MUST happen in a transaction that holds a row lock on that job, so that the overlap check is free of races. For scheduled claims the lock comes from the conditional `UPDATE`. For manual runs it comes from `SELECT … FOR UPDATE` (§6.8).

### 6.4 Missed occurrences

If several occurrences passed while no scheduler was running, the claim produces **exactly one** run. Its `scheduled_for` is the oldest missed occurrence, and `next_run_at` jumps to the first occurrence after `now`. Missed occurrences are never dropped for being late.

### 6.5 One-shot lifecycle

- **Creation.** `next_run_at = run_at`. If `run_at` is already in the past, the job is due immediately.
- **Claim.** `next_run_at` becomes null.
- **Outcome.**
  - On success, the job is concluded.
  - On a retriable failure with retries left, `next_run_at = now + retry_delay` (§6.6).
  - Otherwise the job is concluded.
- **Deletion.** The scheduler never deletes a one-shot job. Concluded jobs are deleted only by retention (§12).
- **Disabling** keeps `next_run_at` unchanged (§6.9).

### 6.6 Retries

**Retriable failure.** A run that fails with a retriable reason (§5.5) is handled as follows:
- **Retries left** (`retry_count < max_retries`):
  - `retry_count` is incremented;
  - `next_run_at` is set to `now + retry_delay`. This update is conditional on `next_run_at` still holding the value written by the claim. If a user edited the schedule in the meantime, no retry is scheduled.
  - The next claim of the job produces a run with `trigger=retry` and `attempt = retry_count + 1`.
- **Retries exhausted:**
  - `retry_count` is reset to 0;
  - `next_run_at` is left as written by the claim: the next occurrence for a recurring job, null for a one-shot job.

**Success.** `retry_count` is reset to 0.

**Recurring jobs.** A pending retry replaces any occurrence that falls before it, as coalescing does (§6.4). When the retry is claimed, `next_run_at` moves to the first occurrence after `now`.

**Not retried.** Failures with reason `not_registered` or `invalid_kwargs`, manual runs (§6.8) and skipped runs never trigger retries.

### 6.7 Overlap

When a run is about to start (scheduled, retry or manual), the job has `allow_overlap=False`, and another `JobRun` of the same job has `status=running`:
- The new run is recorded with `status=skipped` and an `error` naming the run still in progress.
- The occurrence is consumed: `next_run_at` advances as claimed, and `retry_count` is unchanged.
- A `WARNING` is logged. No signal is sent.

### 6.8 Manual runs

**Creating one.** `Job.run_now()` creates a `JobRun` with these values:
- `status=pending`
- `trigger=manual`
- `attempt=1`
- `scheduled_for=None`
- `job_type` and `kwargs`: snapshots

It is allowed on disabled and concluded jobs. It does not change `next_run_at` or `retry_count`.

**Claiming it.** Schedulers claim pending runs in `created_at` order, before due jobs, within the same capacity limit. Inside a transaction, the scheduler:
1. locks the job with `SELECT … FOR UPDATE`;
2. applies the overlap rule (§6.7);
3. moves the run from `pending` to `running` with a conditional update on `status='pending'`, which also sets `worker`.

A failed manual run is not retried.

### 6.9 Recalculation when a job changes

`Job.save()` recomputes `next_run_at` and resets `retry_count` to 0 when any of the following holds:
- the job is being created;
- `cron_expression` or `run_at` changed;
- `enabled` changed from false to true.

The new value is computed as follows:
- **Recurring job:** the first occurrence strictly after `now`. The time a job spent disabled is never caught up.
- **One-shot job:** `next_run_at = run_at`. A concluded one-shot job whose `run_at` is edited is therefore rescheduled.

Disabling a job leaves `next_run_at` unchanged. Changes to `job_type`, `kwargs` or other fields do not trigger recalculation. Change detection compares against the values loaded from the database (`Model.from_db`).

---

## 7. Execution

### 7.1 Worker loop (`cron_worker`)

**Startup.** `cron_worker`:
1. creates its `Worker` row;
2. starts the heartbeat thread (§7.4);
3. installs handlers for SIGTERM and SIGINT (§7.5);
4. pre-imports the handlers (§5.1).

**Main loop**, repeated every `POLL_INTERVAL`:
1. mark abandoned runs (§7.4);
2. claim pending manual runs (§6.8), then due jobs (§6.3), up to free capacity, and submit each claimed run to its executor;
3. run retention (§12) if at least an hour has passed since the last time.

Every run is executed by one shared code path, which is also used by `cron_run --run`. It:
1. sets `started_at` and `pid`;
2. sends `job_started`;
3. performs the pre-invocation checks (§5.5);
4. invokes the handler;
5. records the outcome, applies the retry rules (§6.6) and sends `job_succeeded` or `job_failed`.

### 7.2 Executors

The executor for a run is the handler entry's `executor`, if set, otherwise `CRON_TOOLS["EXECUTOR"]`. `MAX_WORKERS` caps the number of concurrent runs per scheduler across all executors.

| Executor | Behaviour |
|---|---|
| `sequential` | The run executes in the scheduler's main thread. The scheduler claims nothing new until it finishes. When this is the global executor, capacity is 1. |
| `thread` | The run executes in a `ThreadPoolExecutor` of size `MAX_WORKERS`. Each run MUST call `django.db.close_old_connections()` before starting and close its DB connection when done. |
| `process` | The scheduler starts the child `PROCESS_COMMAND + ["--run", str(run.id)]`. The child inherits the environment, including `DJANGO_SETTINGS_MODULE`, and its stdout/stderr. It executes the run through the shared code path and records the outcome. The parent supervises the child (§7.3). If the child exits while the run is still `running`, the parent marks it `failed` with `failure_reason=exception` and `error="Child process exited with code N"`. |

`cron_tick` uses the same executors. `cron_run` always executes inline, in the current process (§8.3).

### 7.3 Timeouts

The timeout of a run is the handler entry's `timeout`, otherwise `DEFAULT_TIMEOUT`.

- **`process` executor.** When the timeout expires, the parent sends SIGTERM to the child and, after `KILL_GRACE`, SIGKILL. It then marks the run `failed` with `failure_reason=timeout`.
- **`sequential` and `thread` executors.** Timeouts are not enforced. A system check MUST warn when a handler entry declares `timeout` and resolves to one of these executors.

### 7.4 Heartbeat and abandoned runs

**Heartbeat.** Each worker updates `Worker.last_seen_at` every `HEARTBEAT_INTERVAL`, from a dedicated thread, so that long runs in the main thread do not stop it.

**Abandoned runs.** Schedulers periodically mark as abandoned every run in `running` status whose `worker` matches any of these:
- it is null;
- it has `stopped_at` set;
- its `last_seen_at` is older than `WORKER_TIMEOUT`.

`cron_tick` performs this check on every invocation. An abandoned run is set to `failed` with `failure_reason=abandoned` and `finished_at=now`. The retry rules apply, and the detecting process sends `job_failed`.

### 7.5 Shutdown

On SIGTERM or SIGINT, `cron_worker`:
1. stops claiming new work;
2. waits up to `SHUTDOWN_GRACE` for in-flight runs to finish;
3. sends SIGTERM to any remaining `process` children, then SIGKILL after `KILL_GRACE`;
4. marks its runs that are still `running` as `failed` with `failure_reason=interrupted`; the retry rules apply;
5. sets `Worker.stopped_at` and exits with code 0.

---

## 8. Management commands

### 8.1 `cron_worker`
Runs the long-running scheduler (§7.1). It exits with code 0 after a clean shutdown. Several instances MAY run at the same time, on one host or on several.

### 8.2 `cron_tick`
Does a single pass, for use from system cron or a Kubernetes CronJob. It:
- creates a `Worker` row;
- marks abandoned runs;
- repeatedly claims pending manual runs and jobs due at or before the tick's start time, until none remain;
- executes them with the configured executors and waits for all of them to finish;
- runs retention;
- sets `stopped_at` and exits.

Overlapping `cron_tick` invocations, and `cron_tick` running next to `cron_worker`, are safe.

### 8.3 `cron_run`

| Invocation | Behaviour |
|---|---|
| `cron_run <job_type> [--kwargs '<json>']` | Ad-hoc run. Validates the job type and the kwargs (§5.4, checks 3–6). Executes inline. Records a `JobRun` with `job=None` and `trigger=manual`. |
| `cron_run --job <id>` | Runs the job's handler with the job's kwargs, inline. Records a `JobRun` with `trigger=manual`. Does not touch `next_run_at`. Respects the overlap rule. |
| `cron_run --run <id>` | Internal, used by the `process` executor. Executes an existing `running` run. It is not meant to be invoked by hand. |

Exit code is 0 if the run succeeded and 1 if it failed or was skipped. The result or error is printed to stdout.

### 8.4 `cron_health [--max-age SECONDS]`
Exits with code 0 if some scheduler, a `Worker` with `is_scheduler` true, has `last_seen_at >= now - max_age`. Otherwise it prints a one-line diagnostic and exits with code 1. `--max-age` defaults to `WORKER_TIMEOUT`. A scheduler that has stopped still counts if it was seen recently enough; this is what makes the check work for `cron_tick`. The worker of `cron_run` never counts, as it is not a scheduler. The command is meant for container health checks and external monitoring.

---

## 9. Python API

### 9.1 Scheduling

```python
from django_cron_tools.models import Job

Job.objects.schedule(
    "cleanup",
    cron="0 3 * * *",
    kwargs={"days": 30},
    name="Nightly cleanup",
)

Job.objects.schedule(
    "send_report",
    run_at=timezone.now() + timedelta(hours=2),
    kwargs={"report_id": 42},
    max_retries=3,
)
```

`Job.objects.schedule(job_type, *, cron=None, run_at=None, kwargs=None, **fields) -> Job`:
- Exactly one of `cron` and `run_at` MUST be given.
- `fields` are any other `Job` fields, such as `name`, `tag`, `enabled`, `allow_overlap`, `max_retries` and `retry_delay`.
- The job is saved through `save()`, so it is fully validated.

### 9.2 Manual runs

`Job.run_now() -> JobRun` creates a pending manual run (§6.8).

### 9.3 Scheduler core

`django_cron_tools.scheduler.run_due_jobs(now=None) -> list[JobRun]` performs one pass, the same one `cron_tick` performs (§8.2), and returns the runs it created. `now` defaults to `timezone.now()` and can be injected for tests.

### 9.4 Registry and cron helpers

| Module | API |
|---|---|
| `django_cron_tools.registry` | `get_entry(job_type) -> HandlerEntry` (raises `HandlerNotRegistered`); `entries() -> list[HandlerEntry]`. `HandlerEntry` is a frozen dataclass with `key`, `label`, `path`, `executor`, `timeout`, `extra` and `load()`. |
| `django_cron_tools.cron` | `validate_expression(expr)` (raises `ValidationError`); `next_occurrence(expr, after, tz=None) -> datetime`; `upcoming(expr, count, after=None, tz=None) -> list[datetime]`. |

### 9.5 Exceptions

`django_cron_tools.exceptions` defines:
- `HandlerNotRegistered`
- `InvalidKwargs`
- `RunTimeout`
- `RunInterrupted`
- `RunAbandoned`
- `ChildProcessFailed`

They are used as the `exception` argument of `job_failed` for failures detected by the library.

---

## 10. Signals, logging, Sentry

### 10.1 Signals

All signals live in `django_cron_tools.signals`. The `sender` is the `JobRun` class.

| Signal | Arguments | Sent |
|---|---|---|
| `job_started` | `job`, `run` | In the executing process, right before the handler is invoked. |
| `job_succeeded` | `job`, `run`, `result` | After success has been recorded. |
| `job_failed` | `job`, `run`, `exception` | After failure has been recorded. `exception` is the exception raised by the handler, or a library exception (§9.5) for failures the library detected. |

- `job` is `None` for ad-hoc runs.
- Signals MUST be sent with `send_robust`. Errors in receivers are logged and MUST NOT change the outcome of the run.
- **`process` executor.** `job_started`, `job_succeeded` and handler-raised `job_failed` fire in the child process. Timeout and crash failures fire in the parent. Abandoned and interrupted failures fire in the process that detects them.

### 10.2 Logging

The library logs under the `django_cron_tools` logger hierarchy. Every record about a run carries `extra` fields `job_id`, `job_type` and `run_id`.

| Level | Used for |
|---|---|
| INFO | Run start and end |
| WARNING | Skipped runs and handler import failures at startup |
| ERROR | Run failures, with `exc_info` when an exception is available |

The library MUST NOT configure logging handlers.

### 10.3 Sentry (optional)

`django_cron_tools.contrib.sentry` is enabled by adding it to `INSTALLED_APPS`. It requires the `sentry` extra.
- It MUST execute each run in its own Sentry scope, tagged with `cron.job_type`, `cron.job_id`, `cron.run_id` and `cron.trigger`, and with a `cron_job` context holding the schedule, attempt and kwargs.
- To do this it uses an internal hook that wraps run execution. The core MUST provide that hook.
- Events captured during a run, including the library's own ERROR log records captured by Sentry's logging integration, therefore carry these tags.
- It MUST NOT capture the same failure twice.
- The documentation MUST enable Sentry's logging integration explicitly, with `event_level=logging.ERROR`: `sentry-sdk` 3 does not enable it by default.

---

## 11. Admin

The library registers `JobAdmin`, `JobRunAdmin` and `WorkerAdmin` in `django_cron_tools.admin`. Projects can import these classes to subclass them, for example to add inlines for their own models that relate to `Job` through a `OneToOneField`, or unregister them.

### 11.1 `JobAdmin`

**Changelist**
- **Columns:** string representation, job type label, schedule, `next_run_at` (in the configured time zone), status and time of the last run, `enabled`.
- **Filters:** job type, state (enabled / disabled / concluded), `tag`.
- **Search:** `name`, `job_type`, `tag`.
- **Actions:**
  - *Run now:* requires `run_job`. Calls `run_now()` for each selected job. The message warns if no scheduler is alive.
  - *Enable:* saves each job, so validation and recalculation apply.
  - *Disable:* uses `update(enabled=False)`.

**Change form**
- `job_type` is a select of the registered handlers, sorted by label. The choices MUST be computed when the form is instantiated, not at import time. A value that is not registered is shown as `"<key> (not registered)"`.
- `kwargs` is a monospace textarea, pretty-printed as indented JSON. There is no dependency on third-party widgets.
- Read-only fields:
  - `next_run_at`, `retry_count`, `created_at`, `updated_at`;
  - *handler info*: the handler's signature and docstring;
  - *upcoming runs*: the next 5 occurrences, or `run_at` for a one-shot job.
- An inline shows the 10 most recent runs, read-only, each linking to the run's change page.

### 11.2 `JobRunAdmin`

- Read-only, with no add permission.
- **Columns:** id, job or job type, status, trigger, attempt, `scheduled_for`, `started_at`, duration, `failure_reason`.
- **Filters:** status, trigger, job type, `failure_reason`, plus a date hierarchy on `created_at`.
- The traceback is rendered as preformatted text.

### 11.3 `WorkerAdmin`

- Read-only, with no add or change permission.
- **Columns:** hostname, pid, executor, *scheduler* (`is_scheduler`), `started_at`, `last_seen_at`, `stopped_at`, and an "alive" boolean (§4.3).

---

## 12. Retention

When `RUN_RETENTION_DAYS` is not `None`, `cutoff = now - RUN_RETENTION_DAYS`. Retention runs hourly in `cron_worker` and on every `cron_tick` invocation. It deletes:

1. `JobRun` rows in a terminal status whose `finished_at` is before the cutoff, and `pending` runs whose `created_at` is before the cutoff;
2. concluded one-shot jobs that have no `pending` or `running` runs and whose last run finished before the cutoff (or, if they have no runs, whose `updated_at` is before the cutoff);
3. `Worker` rows whose `last_seen_at` is more than 24 hours old.

Deletions MUST be done in batches (for example 1000 rows) to avoid long locks.

---

## 13. Compatibility and packaging

### 13.1 Versions

Declared requirements are `python_requires >= 3.10` and `Django >= 4.2`. The CI matrix covers the combinations Django supports:

| Django | Python |
|---|---|
| 4.2 | 3.10, 3.11, 3.12 |
| 5.2 | 3.10 – 3.14 |
| 6.0, 6.1 | 3.12 – 3.14 |

Django 4.2 is past end of life but stays supported until known consumers have upgraded. Dropping it is a minor-version change, announced in the changelog.

### 13.2 Databases

| Database | Status |
|---|---|
| PostgreSQL | Supported and tested in CI. |
| SQLite | Supported and tested in CI. With the `thread` or `process` executor, concurrent writes may fail with "database is locked", so the documentation recommends `EXECUTOR="sequential"` on SQLite. |
| MySQL / MariaDB | Expected to work, because the claim relies only on standard conditional updates and row locks. Not tested and not guaranteed. |

### 13.3 Dependencies

- **Required:** `Django>=4.2`, `croniter>=2.0`.
- **Optional extra `sentry`:** `sentry-sdk>=2.0`.

### 13.4 Packaging

| Item | Value |
|---|---|
| Distribution name | `django-cron-tools` |
| Import package | `django_cron_tools` |
| App config | `django_cron_tools.apps.CronToolsConfig` (label `django_cron_tools`, `default_auto_field = BigAutoField`) |
| Packaging | `pyproject.toml` (PEP 621), build backend `hatchling` |
| License | MIT |

Migrations start from a fresh `0001_initial`. The prototype's migrations are discarded.

### 13.5 Internationalisation

User-facing strings (model and field verbose names, choices, admin labels, messages) are written in English and marked with `gettext_lazy` / `gettext`. v1 ships no translations. Catalogues under `locale/<lang>` are welcome as contributions.

### 13.6 System checks

| ID | Level | Condition |
|---|---|---|
| `django_cron_tools.E001` | Error | `USE_TZ` is false. |
| `django_cron_tools.E002` | Error | Malformed `HANDLERS` entry: missing `handler`, unknown key, key longer than 100 characters, or invalid `executor`. |
| `django_cron_tools.E003` | Error | Invalid `EXECUTOR` value. |
| `django_cron_tools.W001` | Warning | A handler declares `timeout` but resolves to a non-`process` executor. |
| `django_cron_tools.W002` | Warning | A handler cannot be imported. Deploy checks only: `check --deploy`. |

---

## 14. Testing strategy

- **Tools:** `pytest` with `pytest-django`, using `demo_project` (or a dedicated test settings module) as the host project. Code that depends on the clock takes an injectable `now`, and commands are tested with `time-machine`.
- **Required coverage:**

| Area | What to test |
|---|---|
| Cron wrapper | Aliases; rejection of unsupported syntax; DST gap and overlap in `Europe/Rome` (2026-03-29, 2026-10-25). |
| Recalculation rules | Every rule in §6.9. |
| Claiming | Concurrent claims from several threads or processes on PostgreSQL, checking that each occurrence produces exactly one run; coalescing of missed occurrences. |
| One-shot jobs and retries | One-shot lifecycle; retries for each failure reason, including the conditional update when the schedule is edited during a run. |
| Overlap and manual runs | Overlap / `skipped`; manual runs, including on disabled and concluded jobs. |
| Validation | Every check in §5.4, including the `objects.create()` path. |
| Executors | `sequential`, `thread` and `process`, including timeout kill and child crash. |
| Worker liveness | Heartbeat; abandoned-run detection; interrupted runs on shutdown. |
| Retention | Each deletion rule in §12. |
| Signals | Arguments and process of origin. |
| Commands | Exit codes and output of all commands. |
| Admin | Smoke tests for the changelist, change form and actions. |

- **CI:** GitHub Actions running the matrix in §13.1 against SQLite and PostgreSQL, plus `ruff` for linting and formatting, and a `docs` job that builds the documentation site with `zensical build --strict`.

---

## 15. Deployment recipes

### 15.1 docker-compose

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
    stop_grace_period: 45s   # > SHUTDOWN_GRACE + KILL_GRACE
```

The scheduler service uses the same image and environment as the web service. No system cron, environment dump or wrapper script is needed. `stop_grace_period` MUST exceed `SHUTDOWN_GRACE + KILL_GRACE`, so that runs are recorded as `interrupted` rather than abandoned.

### 15.2 Kubernetes

- **Preferred:** a `Deployment` running `cron_worker`, with an exec liveness probe on `cron_health` and `terminationGracePeriodSeconds` greater than `SHUTDOWN_GRACE + KILL_GRACE`. More than one replica is safe.
- **Alternative:** a `CronJob` with schedule `* * * * *` running `cron_tick` and `concurrencyPolicy: Allow`. Overlapping ticks are safe because of claiming.

### 15.3 System cron

```
* * * * * cd /srv/app && /srv/venv/bin/python manage.py cron_tick >> /var/log/cron_tools.log 2>&1
```

The crontab or a wrapper must provide the environment that Django needs. Prefer `cron_worker` where a long-running process is possible.

---

## Appendix A: Package layout (informative)

```
django_cron_tools/
  apps.py            # CronToolsConfig, check registration
  conf.py            # access to CRON_TOOLS with defaults
  cron.py            # croniter wrapper (§6.2)
  registry.py        # handler registry (§5.1)
  context.py         # RunContext (§5.3)
  models.py          # Job, JobRun, Worker, managers
  scheduler.py       # claiming, run_due_jobs (§6, §9.3)
  execution.py       # shared run execution and outcome recording (§5.5, §7.1)
  executors.py       # sequential / thread / process (§7.2)
  worker.py          # long-running loop, heartbeat, shutdown (§7)
  retention.py       # §12
  signals.py
  exceptions.py
  checks.py          # §13.6
  admin.py           # §11
  management/commands/cron_worker.py, cron_tick.py, cron_run.py, cron_health.py
  contrib/sentry/    # §10.3
  migrations/0001_initial.py
```

---

## Appendix B: Decision log

These decisions were taken while designing v1. Their rationale draws on several in-house implementations of the same pattern that this library replaces.

| # | Decision | Rationale |
|---|---|---|
| D1 | Open source (MIT), published on PyPI; code and docs in English. | Reuse across projects and outside the company. |
| D2 | The spec lives in `docs/SPEC.md` and is versioned with the code. | Keeps the spec and the implementation in step. |
| D3 | Python ≥ 3.10, Django ≥ 4.2, `pyproject.toml`, CI matrix (§13.1). | Covers the Django versions still in use by consumers. |
| D4 | No infrastructure beyond the database: Django and `croniter` are the only required dependencies. | The library's reason to exist next to Celery beat and django-q. |
| D5 | Clean break from the prototype: fresh migrations, renamed settings and fields. | The prototype was not in production use. |
| D6 | v1 covers the common denominator of existing implementations and adds extension points. Single-project features stay out. | Keeps the core small. Project-specific needs go through `extra`, `OneToOneField` models and admin subclassing. |
| D7 | Distribution `django-cron-tools`, app label `django_cron_tools`, settings in `CRON_TOOLS`. | A distinct label avoids migration-history collisions with pre-existing in-house apps labelled `cron_tools` and lets both coexist during a migration. |
| D8 | `croniter` only, behind an internal wrapper; 5 fields; minute granularity. | `cronex` has been unmaintained since 2018. Using two parsers led to disagreements. |
| D9 | Persisted `next_run_at`, atomic claim by conditional update, coalescing of missed occurrences. | Matching the current minute lost runs during downtime, broke on DST and allowed double execution. |
| D10 | One core, two commands: `cron_worker` (long-running) and `cron_tick` (single pass). | Replaces fragile system-cron-in-container setups and environment-dump scripts. |
| D11 | Handler registry as a dict in settings, imported lazily. | Matches existing usage, is explicit and avoids importing handlers at startup. |
| D12 | `JobRun` history with automatic retention. | Execution history was missing, or scattered across domain models and log files that were never rotated. |
| D13 | Domain objects are referenced through kwargs; richer relations use a project model with `OneToOneField(Job)`. No swappable model, no GenericFK. | Avoids the cost of a swappable model while still allowing strong relations. |
| D14 | Jobs declared in code are out of v1; data migrations are the documented approach. | Keeps v1 small. Can be added later. |
| D15 | Cron is evaluated in `TIME_ZONE`, which can be overridden in `CRON_TOOLS`. No per-job time zone. | Matches every known consumer. |
| D16 | Three executors (`sequential`, `thread`, `process`), default `thread`, configurable globally with per-handler overrides. | Execution characteristics belong to handler code, not to individual rows. |
| D17 | No overlap by default; `allow_overlap` per job; skipped occurrences are recorded. | Long runs previously overlapped silently. |
| D18 | `Worker` model with heartbeat, abandoned-run detection and `cron_health`. | A missing scheduler previously went unnoticed. |
| D19 | One-shot jobs are never deleted before running. Retries use `max_retries` and a fixed `retry_delay`. No backoff. | Delete-before-run either lost failed jobs or retried them forever. |
| D20 | Function and class handlers; `RunContext` injected through a `context` parameter or the constructor. | Supports existing class-based handlers while giving all handlers access to run metadata. |
| D21 | `save()` always validates: registered type, valid cron, signature binding, optional `validate_kwargs` hook. | Previous validation was skipped on `objects.create()`, and unknown types raised errors that were not `ValidationError`. |
| D22 | `Job.objects.schedule()` and `Job.run_now()`. Manual runs are executed by schedulers, never inside the caller. | Programmatic one-shot jobs are common. Web requests must not run jobs. |
| D23 | `job_started`, `job_succeeded` and `job_failed` signals with a uniform signature; structured logging; optional Sentry contrib. | Failure signals and Sentry scopes had been copied around with different signatures. |
| D24 | `cron_run` CLI. `JobRun` keeps snapshots of `job_type` and kwargs. `job` FK is nullable with `SET_NULL`. | Replaces one management command per handler. History survives job edits and deletions. |
| D25 | `cron_run` always executes inline. | It is a debugging tool. |
| D26 | The `process` executor uses a subprocess (`python -m django cron_run --run`). Timeouts apply only to it. Graceful shutdown follows §7.5. | Gives real isolation and killable runs, and behaves the same on every OS. |
| D27 | Admin scope as in §11; dependency on `django-ace` dropped. | A useful UI for admin users with no extra dependencies. |
| D28 | PostgreSQL and SQLite are tested; MySQL is best effort. | Matches known consumers. |
| D29 | Django 4.2 stays supported until consumers upgrade. | Two known consumers still run 4.2. |
| D30 | Field set and recalculation rules as in §4 and §6.9. | Counters such as `num_runs` and `last_run` are derived from `JobRun`. |
| D31 | The spec does not reference internal projects; there is no migration guide in the repository. | The repository is public. Migration notes are too project-specific. |
| D32 | Strings are translatable; no translation ships with v1. | A single language would be arbitrary, and catalogues nobody on the team can review go stale as strings change. Marked strings keep adding languages cheap. |
