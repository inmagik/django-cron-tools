# Changelog

All notable changes to django-cron-tools are documented here. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

The first release, 0.1.0, is in preparation.

### Added

- Jobs stored in the database: recurring jobs, on a five-field cron expression, and one-shot jobs, at a date and time. Saving a job checks its schedule, its job type and its arguments.
- A registry of handlers, functions or classes, in `CRON_TOOLS["HANDLERS"]`, with labels, executors, timeouts and argument validation.
- Two schedulers: `cron_worker`, a long-running process, and `cron_tick`, a single pass for system cron or a Kubernetes CronJob. Each occurrence of a job runs once, however many schedulers run.
- The `sequential`, `thread` and `process` executors. The `process` executor enforces timeouts.
- Cron expressions evaluated in one time zone across daylight-saving changes, missed occurrences run once, retries with a fixed delay, and no overlap of a job with itself unless allowed.
- Manual runs, from the admin's *Run now* action or `job.run_now()`, and `cron_run`, which runs a handler in the terminal.
- A record of every run, with its status, trigger, result, error and traceback, and the deletion of old runs, concluded jobs and workers.
- Heartbeats of the workers, the failure of the runs of dead workers as abandoned, and `cron_health`, for health checks.
- The Django admin of jobs, runs and workers.
- Signals, logging, and an optional Sentry integration.
- System checks of the settings and of the handlers.
- This documentation, with a guide for admin users.

[Unreleased]: https://github.com/inmagik/django-cron-tools/commits/main/
