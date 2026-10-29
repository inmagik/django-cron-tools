import io
import logging
import os
import threading
from datetime import datetime, timezone

import pytest
import time_machine
from django.core.management import CommandError, call_command
from django.db import connection, connections, transaction
from django.test import override_settings

from django_cron_tools import signals
from django_cron_tools.models import Job, JobRun, Worker

HANDLERS = {
    "echo": "tests.handlers.echo",
    "fail": "tests.handlers.fail",
    "countdown": "tests.handlers.countdown",
    "missing_module": "tests.no_such_module.handler",
    "tick_meanwhile": "tests.handlers.tick_meanwhile",
    "check_health": "tests.handlers.check_health",
}

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("handlers"),
]


@pytest.fixture
def handlers():
    with override_settings(CRON_TOOLS={"HANDLERS": HANDLERS}):
        yield


def cron_run(*args):
    """Run ``cron_run`` with ``args``; return its exit code and its stdout."""
    stdout = io.StringIO()
    try:
        call_command("cron_run", *args, stdout=stdout)
    except SystemExit as exc:
        code = exc.code
    else:
        code = 0
    return code, stdout.getvalue()


def at(hour, minute=0, second=0):
    return datetime(2026, 1, 1, hour, minute, second, tzinfo=timezone.utc)


def create_job(**fields):
    with time_machine.travel(at(9), tick=False):
        return Job.objects.create(**fields)


def run_in_progress(job):
    """A run of ``job`` that another, live worker has been executing since 9:30."""
    worker = Worker.objects.create(
        hostname="elsewhere",
        pid=4242,
        executor="thread",
        started_at=at(9, 30),
        last_seen_at=at(9, 30),
    )
    return JobRun.objects.create(
        job=job,
        job_type=job.job_type,
        kwargs=job.kwargs,
        status=JobRun.Status.RUNNING,
        trigger=JobRun.Trigger.SCHEDULE,
        scheduled_for=at(9, 30),
        started_at=at(9, 30),
        worker=worker,
    )


@pytest.fixture
def received():
    """Every signal sent, with its arguments."""
    sent = []

    def receiver(signal, sender, **kwargs):
        sent.append({"signal": signal, "sender": sender, **kwargs})

    all_signals = (signals.job_started, signals.job_succeeded, signals.job_failed)
    for signal in all_signals:
        signal.connect(receiver)
    yield sent
    for signal in all_signals:
        signal.disconnect(receiver)


# Ad-hoc runs: cron_run <job_type> [--kwargs '<json>']


def test_ad_hoc_run_executes_the_handler_and_records_a_manual_run_without_a_job():
    code, output = cron_run("echo", "--kwargs", '{"days": 30}')

    run = JobRun.objects.get()
    assert code == 0
    assert output == f'Run {run.pk} succeeded.\n{{\n  "days": 30\n}}\n'
    assert run.job is None
    assert run.job_type == "echo"
    assert run.kwargs == {"days": 30}
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result == {"days": 30}
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.attempt == 1
    assert run.scheduled_for is None
    assert run.pid == os.getpid()
    assert run.started_at is not None
    assert run.finished_at is not None


def test_ad_hoc_run_kwargs_default_to_an_empty_object():
    code, output = cron_run("echo")

    run = JobRun.objects.get()
    assert code == 0
    assert output == f"Run {run.pk} succeeded.\n{{}}\n"
    assert run.kwargs == {}


def test_ad_hoc_run_that_fails_exits_with_1_and_prints_the_error_and_traceback():
    code, output = cron_run("fail", "--kwargs", '{"message": "boom"}')

    run = JobRun.objects.get()
    assert code == 1
    assert run.status == JobRun.Status.FAILED
    assert run.failure_reason == JobRun.FailureReason.EXCEPTION
    assert output == (
        f"Run {run.pk} failed (exception): ValueError: boom\n{run.traceback}"
    )
    assert run.traceback.startswith("Traceback (most recent call last):")
    assert run.traceback.endswith("ValueError: boom\n")


@pytest.mark.parametrize(
    "args, error",
    [
        pytest.param(
            ["nope"],
            "job_type: 'nope' is not a registered job type.",
            id="job type not registered",
        ),
        pytest.param(
            ["missing_module"],
            "job_type: The handler 'tests.no_such_module.handler' cannot be "
            "imported: ModuleNotFoundError: No module named 'tests.no_such_module'.",
            id="handler not importable",
        ),
        pytest.param(
            ["countdown", "--kwargs", "{days: 1}"],
            "kwargs: The kwargs are not valid JSON: Expecting property name "
            "enclosed in double quotes: line 1 column 2 (char 1).",
            id="kwargs not JSON",
        ),
        pytest.param(
            ["countdown", "--kwargs", "[1]"],
            "kwargs: The kwargs must be a JSON object.",
            id="kwargs not an object",
        ),
        pytest.param(
            ["countdown", "--kwargs", '{"days": 1, "context": 2}'],
            "kwargs: 'context' is reserved and cannot be a key of the kwargs.",
            id="context in kwargs",
        ),
        pytest.param(
            ["countdown"],
            "kwargs: The kwargs do not match the handler: "
            "missing a required argument: 'days'.",
            id="missing argument",
        ),
        pytest.param(
            ["countdown", "--kwargs", '{"days": 1, "hours": 2}'],
            "kwargs: The kwargs do not match the handler: "
            "got an unexpected keyword argument 'hours'.",
            id="unknown argument",
        ),
        pytest.param(
            ["countdown", "--kwargs", '{"days": -1}'],
            "kwargs: days must not be negative",
            id="validate_kwargs",
        ),
    ],
)
def test_ad_hoc_run_that_fails_validation_prints_the_error_and_records_no_run(
    args, error, received
):
    code, output = cron_run(*args)

    assert code == 1
    assert output == f"{error}\n"
    assert not JobRun.objects.exists()
    assert received == []


def test_ad_hoc_run_sends_the_signals_of_any_run_with_no_job(received):
    cron_run("echo", "--kwargs", '{"days": 30}')
    cron_run("fail", "--kwargs", '{"message": "boom"}')

    succeeded, failed = JobRun.objects.order_by("pk")
    [exception] = [sent.pop("exception") for sent in received if "exception" in sent]
    assert received == [
        {
            "signal": signals.job_started,
            "sender": JobRun,
            "job": None,
            "run": succeeded,
        },
        {
            "signal": signals.job_succeeded,
            "sender": JobRun,
            "job": None,
            "run": succeeded,
            "result": {"days": 30},
        },
        {"signal": signals.job_started, "sender": JobRun, "job": None, "run": failed},
        {"signal": signals.job_failed, "sender": JobRun, "job": None, "run": failed},
    ]
    assert isinstance(exception, ValueError)
    assert str(exception) == "boom"


# Runs of a job: cron_run --job <id>


def test_job_run_executes_the_job_handler_with_its_kwargs_and_leaves_its_schedule():
    job = create_job(job_type="echo", cron_expression="0 12 * * *", kwargs={"days": 30})
    Job.objects.filter(pk=job.pk).update(retry_count=1)

    with time_machine.travel(at(10), tick=False):
        code, output = cron_run("--job", str(job.pk))

    run = JobRun.objects.get()
    assert code == 0
    assert output == f'Run {run.pk} succeeded.\n{{\n  "days": 30\n}}\n'
    assert run.job == job
    assert run.job_type == "echo"
    assert run.kwargs == {"days": 30}
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.attempt == 1
    assert run.scheduled_for is None
    assert run.pid == os.getpid()
    job.refresh_from_db()
    assert job.next_run_at == at(12)
    assert job.retry_count == 1


def test_job_run_that_fails_exits_with_1_and_is_not_retried():
    job = create_job(
        job_type="fail",
        cron_expression="0 12 * * *",
        kwargs={"message": "boom"},
        max_retries=2,
    )

    with time_machine.travel(at(10), tick=False):
        code, output = cron_run("--job", str(job.pk))

    run = job.runs.get()
    assert code == 1
    assert output == (
        f"Run {run.pk} failed (exception): ValueError: boom\n{run.traceback}"
    )
    assert run.status == JobRun.Status.FAILED
    job.refresh_from_db()
    assert job.next_run_at == at(12)
    assert job.retry_count == 0


def test_job_run_of_a_job_type_no_longer_registered_fails_as_any_run_would():
    job = create_job(job_type="echo", cron_expression="0 12 * * *")
    Job.objects.filter(pk=job.pk).update(job_type="gone")

    code, output = cron_run("--job", str(job.pk))

    run = job.runs.get()
    assert code == 1
    assert output == (
        f"Run {run.pk} failed (not_registered): "
        "HandlerNotRegistered: Job type 'gone' is not registered.\n"
    )
    assert run.failure_reason == JobRun.FailureReason.NOT_REGISTERED


def test_job_run_of_a_job_that_does_not_exist_prints_an_error_and_records_no_run():
    code, output = cron_run("--job", "42")

    assert code == 1
    assert output == "Job 42 does not exist.\n"
    assert not JobRun.objects.exists()


def test_disabled_job_can_be_run():
    job = create_job(job_type="echo", cron_expression="0 12 * * *", enabled=False)

    code, _ = cron_run("--job", str(job.pk))

    assert code == 0
    assert job.runs.get().status == JobRun.Status.SUCCEEDED


def test_concluded_job_can_be_run_and_stays_concluded():
    job = create_job(job_type="echo", run_at=at(9))
    Job.objects.filter(pk=job.pk).update(next_run_at=None)

    code, _ = cron_run("--job", str(job.pk))

    job.refresh_from_db()
    assert code == 0
    assert job.runs.get().status == JobRun.Status.SUCCEEDED
    assert job.is_concluded


def test_job_run_is_skipped_while_another_run_of_the_job_is_in_progress(
    caplog, received
):
    job = create_job(job_type="echo", cron_expression="0 12 * * *")
    Job.objects.filter(pk=job.pk).update(retry_count=1)
    in_progress = run_in_progress(job)

    with (
        time_machine.travel(at(10), tick=False),
        caplog.at_level(logging.WARNING, logger="django_cron_tools"),
    ):
        code, output = cron_run("--job", str(job.pk))

    run = job.runs.exclude(pk=in_progress.pk).get()
    assert code == 1
    assert output == (
        f"Run {run.pk} skipped: Run {in_progress.pk} of this job is still running.\n"
    )
    assert run.status == JobRun.Status.SKIPPED
    assert run.trigger == JobRun.Trigger.MANUAL
    assert run.started_at is None
    assert run.finished_at == at(10)
    [warning] = [
        record
        for record in caplog.records
        if record.name.startswith("django_cron_tools")
    ]
    assert warning.levelno == logging.WARNING
    assert warning.run_id == run.pk
    assert received == []
    job.refresh_from_db()
    assert job.next_run_at == at(12)
    assert job.retry_count == 1
    in_progress.refresh_from_db()
    assert in_progress.status == JobRun.Status.RUNNING


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="SQLite has no row locks."
)
@pytest.mark.django_db(transaction=True)
def test_job_run_checks_overlap_under_the_job_row_lock():
    job = create_job(job_type="echo", cron_expression="0 12 * * *")
    outcome = {}

    def cron_run_in_thread():
        try:
            outcome["code"], outcome["output"] = cron_run("--job", str(job.pk))
        finally:
            connections.close_all()

    thread = threading.Thread(target=cron_run_in_thread)
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=job.pk)
        thread.start()
        thread.join(timeout=1)
        assert thread.is_alive(), "cron_run did not wait for the job's row lock"
        # Another worker starts a run of the job while holding the lock.
        in_progress = run_in_progress(job)
    thread.join(timeout=10)

    run = job.runs.exclude(pk=in_progress.pk).get()
    assert run.status == JobRun.Status.SKIPPED
    assert outcome["code"] == 1


def test_job_that_allows_overlap_runs_while_another_of_its_runs_is_in_progress():
    job = create_job(job_type="echo", cron_expression="0 12 * * *", allow_overlap=True)
    in_progress = run_in_progress(job)

    code, _ = cron_run("--job", str(job.pk))

    run = job.runs.exclude(pk=in_progress.pk).get()
    assert code == 0
    assert run.status == JobRun.Status.SUCCEEDED


def test_job_run_sends_the_signals_of_any_run(received):
    job = create_job(job_type="echo", cron_expression="0 12 * * *")

    cron_run("--job", str(job.pk))

    run = job.runs.get()
    assert [(sent["signal"], sent["job"], sent["run"]) for sent in received] == [
        (signals.job_started, job, run),
        (signals.job_succeeded, job, run),
    ]


# Internal runs: cron_run --run <id>, the process executor's child (SPEC §7.2)


def test_run_executes_the_running_run_in_this_process(received):
    job = create_job(job_type="echo", cron_expression="0 12 * * *", kwargs={"days": 30})
    run = run_in_progress(job)

    code, output = cron_run("--run", str(run.pk))

    run.refresh_from_db()
    assert code == 0
    assert output == f'Run {run.pk} succeeded.\n{{\n  "days": 30\n}}\n'
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.result == {"days": 30}
    assert run.pid == os.getpid()
    assert [(sent["signal"], sent["job"], sent["run"]) for sent in received] == [
        (signals.job_started, job, run),
        (signals.job_succeeded, job, run),
    ]


@pytest.mark.parametrize(
    "status",
    [
        JobRun.Status.PENDING,
        JobRun.Status.SUCCEEDED,
        JobRun.Status.FAILED,
        JobRun.Status.SKIPPED,
    ],
)
def test_run_that_is_not_running_is_not_executed(status, received):
    job = create_job(job_type="echo", cron_expression="0 12 * * *")
    run = run_in_progress(job)
    JobRun.objects.filter(pk=run.pk).update(status=status)

    code, output = cron_run("--run", str(run.pk))

    assert code == 1
    assert output == f"Run {run.pk} is {status}, not running: it cannot be executed.\n"
    assert JobRun.objects.get(pk=run.pk).started_at == at(9, 30)
    assert received == []


def test_run_that_does_not_exist_prints_an_error():
    code, output = cron_run("--run", "42")

    assert code == 1
    assert output == "Run 42 does not exist.\n"
    assert not JobRun.objects.exists()


# Both forms


@pytest.mark.parametrize("form", ["ad hoc", "job"])
@pytest.mark.parametrize(
    "cron_tools",
    [
        pytest.param(
            {"EXECUTOR": "process", "HANDLERS": {"echo": "tests.handlers.echo"}},
            id="global process",
        ),
        pytest.param(
            {
                "EXECUTOR": "sequential",
                "HANDLERS": {
                    "echo": {"handler": "tests.handlers.echo", "executor": "process"}
                },
            },
            id="handler process",
        ),
        pytest.param(
            {
                "EXECUTOR": "sequential",
                "HANDLERS": {
                    "echo": {"handler": "tests.handlers.echo", "executor": "thread"}
                },
            },
            id="handler thread",
        ),
    ],
)
def test_run_executes_inline_whatever_the_executor(form, cron_tools):
    job = create_job(job_type="echo", cron_expression="0 12 * * *")
    args = ["echo"] if form == "ad hoc" else ["--job", str(job.pk)]
    started_in = []

    def receiver(sender, run, **kwargs):
        started_in.append((os.getpid(), threading.current_thread()))

    signals.job_started.connect(receiver)
    try:
        with override_settings(CRON_TOOLS=cron_tools):
            code, _ = cron_run(*args)
    finally:
        signals.job_started.disconnect(receiver)

    assert code == 0
    assert JobRun.objects.get().pid == os.getpid()
    assert started_in == [(os.getpid(), threading.current_thread())]


@pytest.mark.parametrize("form", ["ad hoc", "job"])
def test_run_belongs_to_a_worker_so_a_tick_does_not_take_it_for_abandoned(form):
    # Disabled, so that the tick has nothing of its own to run.
    job = create_job(
        job_type="tick_meanwhile", cron_expression="0 12 * * *", enabled=False
    )
    args = ["tick_meanwhile"] if form == "ad hoc" else ["--job", str(job.pk)]

    code, _ = cron_run(*args)

    run = JobRun.objects.get()
    assert code == 0
    assert run.status == JobRun.Status.SUCCEEDED
    assert run.worker.pid == os.getpid()
    assert run.worker.stopped_at is not None


@pytest.mark.parametrize("form", ["ad hoc", "job"])
def test_run_does_not_make_the_scheduler_look_alive(form):
    job = create_job(job_type="check_health", cron_expression="0 12 * * *")
    args = ["check_health"] if form == "ad hoc" else ["--job", str(job.pk)]

    code, _ = cron_run(*args)

    # The exit code of cron_health, while cron_run executed the run.
    assert (code, JobRun.objects.get().result) == (0, 1)


def test_runs_are_logged_as_any_run(caplog):
    job = create_job(job_type="echo", cron_expression="0 12 * * *")

    with caplog.at_level(logging.DEBUG, logger="django_cron_tools"):
        cron_run("fail", "--kwargs", '{"message": "boom"}')
        cron_run("--job", str(job.pk))

    ad_hoc, of_job = JobRun.objects.order_by("pk")
    assert [
        (record.levelno, record.message, record.job_id, record.job_type, record.run_id)
        for record in caplog.records
        if record.name.startswith("django_cron_tools")
    ] == [
        (logging.INFO, f"Run {ad_hoc.pk} of 'fail' started.", None, "fail", ad_hoc.pk),
        (
            logging.ERROR,
            f"Run {ad_hoc.pk} of 'fail' failed (exception): ValueError: boom",
            None,
            "fail",
            ad_hoc.pk,
        ),
        (
            logging.INFO,
            f"Run {of_job.pk} of 'echo' started.",
            job.pk,
            "echo",
            of_job.pk,
        ),
        (
            logging.INFO,
            f"Run {of_job.pk} of 'echo' succeeded.",
            job.pk,
            "echo",
            of_job.pk,
        ),
    ]


@pytest.mark.parametrize(
    "args, error",
    [
        pytest.param(
            [],
            "Error: one of the arguments job_type --job is required",
            id="neither",
        ),
        pytest.param(
            ["echo", "--job", "1"],
            "Error: argument --job: not allowed with argument job_type",
            id="both",
        ),
        pytest.param(
            ["--job", "1", "--kwargs", "{}"],
            "--kwargs cannot be used with --job: the job's kwargs are used.",
            id="kwargs with job",
        ),
        pytest.param(
            ["--run", "1", "--job", "1"],
            "Error: argument --job: not allowed with argument --run",
            id="run with job",
        ),
        pytest.param(
            ["--run", "1", "--kwargs", "{}"],
            "--kwargs cannot be used with --run: the run's kwargs are used.",
            id="kwargs with run",
        ),
    ],
)
def test_misuse_is_a_command_error_that_records_no_run(args, error):
    with pytest.raises(CommandError) as raised:
        cron_run(*args)

    assert str(raised.value) == error
    assert raised.value.returncode == 1
    assert not JobRun.objects.exists()


def test_help_does_not_mention_the_internal_run_form(capsys):
    with pytest.raises(SystemExit):
        call_command("cron_run", "--help")

    help_text = capsys.readouterr().out
    assert "--job" in help_text
    assert "--run" not in help_text
