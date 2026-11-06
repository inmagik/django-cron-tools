# Admin guide

This guide is for admin users: the people who manage jobs and read their runs in the Django admin, without writing code. django-cron-tools adds three screens to the admin, under *Cron tools*:

- *Cron tools › Jobs*, the jobs and their schedules;
- *Cron tools › Job runs*, a record of each time a job ran;
- *Cron tools › Workers*, the processes that run the jobs.

What you can see and do there depends on the permissions you were given. If a screen or an action of this guide is missing, ask the person who manages the admin's users. Developers will find what to grant in [Giving admin users access](observability.md#giving-admin-users-access).

## Jobs

A job does a piece of work on a schedule. The work is its job type, which your developers provide, and the details of the work, such as how many days of history to keep, are its arguments. A recurring job runs again and again, on a cron expression ([Cron expressions](#cron-expressions)). A one-shot job runs once, at a date and time.

The admin is where you set the schedules and read the outcomes. The work itself is done by the workers ([Workers](#workers)).

*Cron tools › Jobs* lists the jobs:

| Column | Shows |
|---|---|
| *Job* | The job's name or, if it has none, its job type and schedule. |
| *Job type* | What the job does. |
| *Schedule* | The cron expression of a recurring job, or the date and time of a one-shot job. |
| *Next run at* | When the job is next due, in the time zone of cron expressions ([The time zone](#the-time-zone)). It is empty once a one-shot job has run. |
| *Last run* | The status of the job's most recent run ([Statuses](#statuses)). |
| *Last run at* | When that run was recorded. |
| *Enabled* | Whether the job runs on its schedule. |

### Finding jobs

The filters, beside the list under *Filter*, narrow it down:

- *By job type* lists the job types of your project, then the job types that jobs still have but that your project no longer provides, such as *backup (not registered)*. Such a job cannot run: each of its runs fails with *Not registered*.
- *By state* shows the *Enabled* jobs, the *Disabled* jobs, or the *Concluded* ones: one-shot jobs that have run and will not run again. A concluded job counts as neither enabled nor disabled.
- *By tag* lists the tags that jobs have, if any do.

*All* turns a filter off.

The search box above the list, with its *Search* button, finds the jobs whose name, tag or job type contains the text you type. For the job type, it looks at the short code that your developers gave it, such as `prune_admin_log`, which may differ from the name that the admin shows.

### A job's page

Click a job in the list to open its page. Its fields come in groups:

- At the top: *Name*, *Job type*, *Kwargs*, *Handler* and *Tag*. *Kwargs* holds the job's arguments. *Handler* shows the code that does the work, followed by the arguments it takes, in brackets, and by its description.
- *Schedule*: *Cron expression* for a recurring job, or *Run at* for a one-shot job, then *Enabled*, *Next run at*, when the job is next due, and *Upcoming runs*: the next five times that a recurring job is due, or the date and time of a one-shot job. Both show times in the time zone of cron expressions, followed by its abbreviation, such as UTC or CET.
- *Retries and overlap*: *Max retries*, *Retry delay*, *Retry count*, how many times the latest failed run has been retried so far, and *Allow overlap*.
- *History*: *Created at* and *Updated at*. The *History* button at the top of the page lists the changes made to the job in the admin, with who made them.

Below them, *Recent runs* lists the job's ten most recent runs, newest first, with their *Status*, *Trigger*, *Attempt*, *Scheduled for*, *Started at*, *Duration* and *Failure reason* ([Job runs](#job-runs)). *View*, next to each run, opens the run's page.

### Creating and editing a job

*Add job*, at the top of the list, opens the page of a new job. On a job's page, you edit the job. The fields:

- *Name*: optional. A description, which the lists show instead of the job type and schedule.
- *Job type*: what the job does, among the job types of your project.
- *Kwargs*: the job's arguments, as a JSON object. That is a list of names and values between braces, such as `{"days": 90}` or `{"days": 7, "notify": true}`. Each name is in double quotes and followed by a colon and its value. Commas separate the pairs. Text values are in double quotes too, and numbers, `true`, `false` and `null` are not. Write `{}` for a job type that takes no arguments. To learn which arguments a job type takes, choose it and save: *Handler* lists them, even if the save fails.
- *Tag*: optional. A word that groups jobs, for the *By tag* filter and the search.
- *Cron expression* or *Run at*: fill in exactly one of them. A cron expression makes the job recurring. A date and a time in *Run at*, under *Date* and *Time*, make it a one-shot job. The admin reads them in its own time zone, as every date and time you type there: check the result in *Upcoming runs* after saving.
- *Enabled*: clear it to keep the job from running on its schedule, without deleting it.
- *Max retries*: how many times a failed run is tried again. 0, the default, means never. Some failures are never retried ([Failure reasons](#failure-reasons)).
- *Retry delay*: how many seconds after a failure the retry is due.
- *Allow overlap*: whether a run of the job may start while another one is still running. Unless it is ticked, such a run does not start, and is recorded as *Skipped*.

*Handler*, *Next run at*, *Upcoming runs*, *Retry count*, *Created at* and *Updated at* are filled in for you, and cannot be edited.

*Save*, or *Save and continue editing* to stay on the page, checks the job before saving it. If something is wrong, nothing is saved, and the page shows *Please correct the error below.* at the top, followed by what to correct. The checks come in this order, and stop at the first problem:

- Exactly one of *Cron expression* and *Run at* is filled in. If both or neither are, *Set exactly one of cron expression and run at.* appears at the top of the page, under *Please correct the error below.*
- The cron expression is valid. If not, a message such as *'daily' is not a valid cron expression.* appears next to *Cron expression*.
- Your project still provides the job type: a job created earlier may have one that it no longer provides. If not, a message such as *'backup' is not a registered job type.* appears next to *Job type*.
- The job type accepts the arguments. If not, a message appears next to *Kwargs*, such as *The kwargs do not match the handler: missing a required argument: 'days'.* for `{"day": 90}` instead of `{"days": 90}`.

What a change does to the schedule:

- Changing *Cron expression* or *Run at*, or enabling a disabled job, computes *Next run at* again, from the current time. A recurring job does not catch up on the runs it missed while it was disabled. A one-shot job whose *Run at* has passed runs at once.
- Disabling a job keeps its *Next run at*, but the job does not run while it is disabled.
- Other changes, such as new arguments, apply from the next run. A run in progress keeps the arguments it started with.
- A concluded job runs again if you change its *Run at*, or disable and enable it.

*Delete*, at the bottom of a job's page, deletes the job. Its runs stay in *Cron tools › Job runs*.

### Running, enabling and disabling jobs

To act on jobs from the list, tick them, choose an action in the *Action* menu above the list, and click the button next to the menu:

- *Run now* asks for a run of each job now, outside its schedule. A scheduler starts it within seconds, or within a minute in some projects. The run's trigger is *Manual*. *Run now* works on disabled and concluded jobs too, and leaves the schedule alone: the next scheduled run still happens. Like any run, the run is *Skipped* if another run of the job is in progress and the job does not *Allow overlap*. The admin confirms with the number of runs requested, such as *Requested 1 run.* If it shows *Requested 1 run, but no scheduler is alive to execute it.* instead, no scheduler is running now ([Workers](#workers)). The run stays *Pending* until one starts. In projects that start a scheduler every minute, rather than keep one running, that message is normal, and the run starts within the minute. Only admin users with the permission *Can run job manually* are offered *Run now*.
- *Enable* enables each job. It checks the job first, as *Save* does, and computes *Next run at* again if the job was disabled. It confirms with the number of jobs enabled, such as *Enabled 1 job.* A job that fails the check stays as it was, and a message names the job and the problem, such as *Cannot enable Nightly backup: 'backup' is not a registered job type.*
- *Disable* disables each job, and confirms with the number of jobs disabled, such as *Disabled 1 job.* A run in progress still finishes.
- *Delete selected jobs* deletes the jobs, once you confirm. Their runs stay.

## Cron expressions

A cron expression says when a recurring job runs. It has five fields, separated by spaces: the minute, the hour, the day of the month, the month and the day of the week. The job runs at each minute that matches all five, and `*` matches any value:

| Expression | Runs |
|---|---|
| `0 3 * * *` | Every day at 03:00. |
| `30 18 * * *` | Every day at 18:30. |
| `0 * * * *` | Every hour, on the hour. |
| `*/15 * * * *` | Every 15 minutes, at :00, :15, :30 and :45. |
| `0 9 * * mon-fri` | At 09:00, from Monday to Friday. |
| `0 7 * * mon` | Every Monday at 07:00. |
| `0 8,20 * * *` | At 08:00 and at 20:00. |
| `0 9-17/2 * * *` | At 09:00, 11:00, 13:00, 15:00 and 17:00. |
| `30 2 1 * *` | At 02:30 on the first day of each month. |
| `0 0 1 1 *` | At midnight on the first of January. |

Each field holds:

- a number: the minute from 0 to 59, the hour from 0 to 23, the day of the month from 1 to 31, the month from 1 to 12, and the day of the week from 0 to 7, where both 0 and 7 are Sunday;
- or a name, for months, `jan` to `dec`, and for days of the week, `sun` to `sat`;
- or a range, such as `mon-fri` or `9-17`;
- or a step, such as `*/15`, every 15 minutes, or `9-17/2`, every two hours from 9 to 17;
- or a list of those, separated by commas, such as `8,20`.

When both the day of the month and the day of the week are set, a day that matches either one is enough: `0 9 1 * mon` runs on the first of each month and on every Monday.

A few shortcuts are accepted: `@hourly`, `@daily` (or `@midnight`), `@weekly` (on Sundays at midnight), `@monthly` (on the first, at midnight) and `@yearly` (or `@annually`).

Anything else is refused when you save, such as seconds or a sixth field, the special characters `L`, `W`, `#` and `?`, `@reboot`, a range that wraps around, such as `fri-mon` (write `mon,fri-sun`), and an expression that never matches, such as `0 0 30 2 *`, the 30th of February. After saving, check the times in *Upcoming runs*. [Cron expressions](scheduling.md#cron-expressions) has the complete rules.

### The time zone

Every cron expression is read in the same time zone, which your developers chose, by default the one of the site. `0 3 * * *` runs at 03:00 in that zone, wherever you are. *Next run at* and *Upcoming runs* show their times in that zone, followed by its abbreviation.

Where daylight-saving time starts or ends, the clock skips or repeats an hour. When it skips an hour, a time in that hour does not happen that day. When it repeats an hour, a time in that hour runs once, the first time. [Time zones and daylight-saving time](scheduling.md#time-zones-and-daylight-saving-time) has the details.

If no scheduler was running when a recurring job was due, for instance during maintenance, the job runs once when a scheduler starts again, however many times it was due meanwhile.

## Job runs

A run is recorded each time a job runs, or is asked to. *Cron tools › Job runs* lists the runs, newest first, and is read-only:

| Column | Shows |
|---|---|
| *ID* | The run's number. Click it to open the run's page. |
| *Job* | The job, linking to its page. A run with no job shows its job type instead: it was started by a developer, in a terminal, or its job was deleted. |
| *Status* | Where the run stands ([Statuses](#statuses)). |
| *Trigger* | What started the run ([Triggers](#triggers)). |
| *Attempt* | 1 for the first try, 2 for the first retry, and so on. |
| *Scheduled for* | The time the run was due. It is empty for a manual run. |
| *Started at* | When the run started. |
| *Duration* | How long the run took, in hours, minutes and seconds. |
| *Failure reason* | Why the run failed, if it did ([Failure reasons](#failure-reasons)). |

The filters *By status*, *By trigger*, *By job type* and *By failure reason* narrow down the list, and so do the dates above it, by year, month and day.

Runs are deleted after 30 days, unless your developers chose another period.

### Statuses

| Status | Means |
|---|---|
| *Pending* | The run waits for a scheduler to start it. A run asked for with *Run now* is pending until a scheduler takes it. |
| *Running* | The run is in progress. |
| *Succeeded* | The work is done. |
| *Failed* | The work did not complete. *Failure reason* says why. |
| *Skipped* | The run did not start, because another run of the job was still in progress and the job does not *Allow overlap*. *Error* says which run. |

### Triggers

| Trigger | Means |
|---|---|
| *Schedule* | The job's schedule: its cron expression or its *Run at*. |
| *Retry* | A failed run is tried again, as the job's *Max retries* allows. |
| *Manual* | Someone asked for the run with *Run now*, or a developer started it, in a terminal or from the project's code. |

### Failure reasons

| Failure reason | Means |
|---|---|
| *Exception* | The work stopped on an error. *Error* and *Traceback* say which. |
| *Timeout* | The run took longer than its job type allows, and was stopped. |
| *Interrupted* | The scheduler running it was stopped before the run finished, for instance during an update of the site. |
| *Abandoned* | The worker running it stopped reporting that it is alive, for instance because it crashed or its server was shut down. |
| *Not registered* | The job's job type is no longer provided by your project. |
| *Invalid kwargs* | The job's arguments no longer suit its job type. |

If the job has retries, a failed run is tried again after *Retry delay*, unless its reason is *Not registered* or *Invalid kwargs*: those need the job corrected, with another job type or other arguments. Manual runs are never retried. An *Interrupted* or *Abandoned* run may have done some of its work before it stopped.

### A run's page

A run's page shows its *Job* and *Job type*, the *Kwargs* it ran with, when it was *Created at*, *Started at* and *Finished at*, its *Duration*, and the *Worker* and the *PID*, the process number, that ran it. Also:

- *Scheduled for*: the time the run was due. A run that started late, because no scheduler was running, shows the first time it was due.
- *Result*: what the work reported when it succeeded, if anything.
- *Error*: a line that says what went wrong.
- *Traceback*: where the error happened in the code, for your developers. To report a failed run, give them its *ID*, or copy the whole traceback.

## Workers

A worker is a running process of the library that reports that it is alive. *Cron tools › Workers* lists the workers, newest first, and is read-only:

| Column | Shows |
|---|---|
| *Hostname* | The server that the worker runs on. |
| *PID* | The worker's process number on that server. |
| *Executor* | How it executes runs, unless a job type asks for another way: `sequential`, one at a time, `thread`, several at once, or `process`, each in a process of its own. |
| *Scheduler* | Whether the worker is a scheduler. |
| *Started at* | When it started. |
| *Last seen at* | When it last reported that it is alive. |
| *Stopped at* | When it stopped, if it stopped normally. |
| *Alive* | Whether it is alive. |

### Schedulers

The workers whose *Scheduler* is ticked are schedulers: they find the jobs that are due and the runs asked for with *Run now*, and execute them. Jobs run only while a scheduler is alive. Several schedulers can be alive at once, on one server or on several, and each run still happens once. Some projects start a scheduler every minute for a single round, rather than keep one running: there, a new worker appears each minute and stops after its round, and that is normal.

The other workers were started by a developer, in a terminal, to execute a single run. They execute only that run.

### What alive means

Every 15 seconds, each worker reports that it is alive, which updates its *Last seen at*. A worker is *Alive* if it has not stopped and was last seen in the last two minutes. Your developers can change both durations.

A worker that is not alive, with no *Stopped at*, ended abruptly: it crashed, or was killed. Its runs in progress then fail as *Abandoned*.

If no scheduler is alive, no job runs: tell your developers. Workers that have not been seen for a day are deleted.
