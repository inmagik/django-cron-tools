# django-cron-tools

Runs Python callables on cron and one-shot schedules that are stored in a Django project's database.

## Language

**Worker**:
A running process of the library that reports that it is alive, whether it schedules jobs or only executes a single run.
_Avoid_: scheduler, scheduler process (for workers in general)

**Scheduler**:
A worker that claims due jobs and executes their runs. A worker started only to execute one run is not a scheduler.
_Avoid_: worker (when only schedulers are meant), scheduler process

**Admin user**:
A person who manages jobs and reads their runs in the Django admin, without writing code.
_Avoid_: staff user, end user, operator
