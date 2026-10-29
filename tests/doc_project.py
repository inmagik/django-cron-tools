"""Following the documentation in a Django project of its own.

The documentation is written for a reader who has a Django project. A
DocProject is such a project, made with ``startproject``, and follow() goes
through a page in it the way its reader would, block by block:

- A ``python`` block whose first line is a ``# <path>`` comment is a file of
  the project, and is written there. A top-level package that does not exist
  yet is made with ``startapp`` first.
- ``# settings.py`` blocks are added to the end of the project's settings.
  The apps they list in INSTALLED_APPS are added to those already installed:
  the blocks write ``# ...`` for those.
- Any other ``python`` block runs in ``manage.py shell``.
- A ``pycon`` block is a shell session: it runs as a doctest.
- A ``console`` block holds ``$ <command>`` lines, each followed by its
  output, when the page shows it. The command must exit with 0, unless the
  block shows ``$ echo $?`` and the code it prints. ``cron_worker`` keeps
  running in the background until the end of the page, then gets SIGTERM and
  must exit with 0. ``pip install`` commands are not run: the package is
  importable already, so only the distribution and extras they name are
  checked.
- Each entry of a ``crontab`` block runs once, with the server paths of the
  examples mapped into the project.
- ``yaml`` blocks are left to the tests, and ``text`` blocks are not run.

Commands run with the ``python`` of these tests, which imports this checkout,
or with the one named by ``DOCS_PYTHON``, such as that of a virtualenv in
which the built package is installed.
"""

import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parent.parent

PROJECT_NAME = "myproject"

# Seconds to wait for a command, or for a worker to start or stop.
TIMEOUT = 60

# The paths of a server in the examples, and what they are in a DocProject.
SERVER_PATHS = {
    "/srv/venv/bin/python": "python",
    "/srv/app": "{project}",
    "/var/log/cron_tools.log": "{project}/cron_tools.log",
}

_FENCE = re.compile(r"^```([\w-]*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)

_PATH_COMMENT = re.compile(r"# (?P<path>[\w/.]+\.py)\n")

_PROMPT = "$ "

_RUN_DOCTEST = """\
import doctest, sys
with open({path!r}) as file:
    examples = file.read()
test = doctest.DocTestParser().get_doctest(examples, {{}}, {name!r}, {path!r}, 0)
runner = doctest.DocTestRunner(
    verbose=False, optionflags=doctest.ELLIPSIS | doctest.NORMALIZE_WHITESPACE
)
runner.run(test)
sys.exit(1 if runner.failures else 0)
"""

_SETTINGS_BLOCK = """
_installed_apps = INSTALLED_APPS
{code}
INSTALLED_APPS = _installed_apps + [
    app for app in INSTALLED_APPS if app not in _installed_apps
]
"""


class Block(NamedTuple):
    page: str
    line: int
    language: str
    code: str

    def __str__(self):
        return f"{self.page}, line {self.line}"


def blocks(page, language=None):
    """The fenced code blocks of ``page``, a path relative to the repository."""
    text = (ROOT / page).read_text()
    found = [
        Block(page, text.count("\n", 0, match.start()) + 1, match[1], match[2])
        for match in _FENCE.finditer(text)
    ]
    return [block for block in found if language in (None, block.language)]


def table(page, first_header):
    """The rows of the table of ``page`` whose first column is ``first_header``.

    Each row is a dict that maps the headers to the cells.
    """
    lines = (ROOT / page).read_text().splitlines()
    start = next(
        index
        for index, line in enumerate(lines)
        if line.startswith(f"| {first_header} |")
    )
    headers = _cells(lines[start])
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(dict(zip(headers, _cells(line), strict=True)))
    return rows


def _cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


class DocProject:
    """A Django project of the documentation's reader, in ``path``."""

    def __init__(self, path, bin_dir):
        self.path = path
        self.bin_dir = bin_dir
        self.background = []

    @classmethod
    def create(cls, path, bin_dir):
        """Make a project with ``startproject`` in ``path``."""
        path.mkdir(parents=True)
        project = cls(path, bin_dir)
        project.check(["python", "-m", "django", "startproject", PROJECT_NAME, "."])
        return project

    def copy(self, path):
        """A copy of this project, files and database, in ``path``."""
        shutil.copytree(self.path, path)
        return type(self)(path, self.bin_dir)

    @property
    def env(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "DJANGO_SETTINGS_MODULE"
        }
        env["PATH"] = os.pathsep.join([str(self.bin_dir), env.get("PATH", "")])
        # Output in the order it is written, as in a terminal.
        env["PYTHONUNBUFFERED"] = "1"
        if "DOCS_PYTHON" not in os.environ:
            path = env.get("PYTHONPATH")
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), path]))
        return env

    def run(self, command, cwd=None):
        """Run ``command``, a shell command line or a list; return the result.

        stdout and stderr are both in the result's ``stdout``.
        """
        return subprocess.run(
            command,
            check=False,
            shell=isinstance(command, str),
            cwd=cwd or self.path,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=TIMEOUT,
        )

    def check(self, command, cwd=None):
        """Run ``command``, which must exit with 0; return its output."""
        result = self.run(command, cwd)
        if result.returncode != 0:
            pytest.fail(
                f"{command!r} exited with {result.returncode}:\n{result.stdout}"
            )
        return result.stdout

    def shell(self, code):
        """Run ``code`` in ``manage.py shell``; return its output."""
        return self.check(["python", "manage.py", "shell", "-v", "0", "-c", code])

    def start(self, command):
        """Start ``command``, a list, in the background; return its process.

        It must be a scheduler: this returns once its worker has registered.
        """
        log = self.path / f"background-{len(self.background)}.log"
        with open(log, "w") as output:
            process = subprocess.Popen(
                command, cwd=self.path, env=self.env, stdout=output, stderr=output
            )
        process.log = log
        self.background.append(process)
        deadline = time.monotonic() + TIMEOUT
        while not self._worker_registered(process.pid):
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"{command!r} did not start a worker:\n{log.read_text()}")
            time.sleep(0.05)
        return process

    def _worker_registered(self, pid):
        with closing(sqlite3.connect(self.path / "db.sqlite3")) as connection:
            try:
                row = connection.execute(
                    "SELECT 1 FROM django_cron_tools_worker "
                    "WHERE pid = ? AND stopped_at IS NULL",
                    [pid],
                ).fetchone()
            except sqlite3.OperationalError:  # not migrated yet
                return False
        return row is not None

    def stop(self, process, signum=signal.SIGTERM):
        """Send ``signum`` to a background ``process``; return its exit code."""
        process.send_signal(signum)
        try:
            return process.wait(TIMEOUT)
        finally:
            self.background.remove(process)

    def stop_background(self, check=True):
        """Stop the processes still in the background; they must exit with 0."""
        for process in list(self.background):
            code = self.stop(process)
            if check and code != 0:
                output = process.log.read_text()
                pytest.fail(f"{process.args!r} exited with {code}:\n{output}")

    def add_settings(self, code):
        settings = self.path / PROJECT_NAME / "settings.py"
        with open(settings, "a") as file:
            file.write(_SETTINGS_BLOCK.format(code=code))

    def write(self, relative_path, code):
        if relative_path == "settings.py":
            self.add_settings(code)
            return
        path = self.path / relative_path
        package = Path(relative_path).parts[0]
        if len(Path(relative_path).parts) > 1 and not (self.path / package).exists():
            self.check(["python", "manage.py", "startapp", package])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)


def follow(project, page):
    """Do what ``page`` says in ``project``, block by block (see the module)."""
    failed = True
    try:
        for block in blocks(page):
            step = _STEPS.get(block.language)
            if step is None:
                pytest.fail(f"{block}: no way to follow a {block.language!r} block.")
            try:
                step(project, block)
            except pytest.fail.Exception as exc:
                pytest.fail(f"{block}: {exc}")
        failed = False
    finally:
        project.stop_background(check=not failed)


def _python(project, block):
    if match := _PATH_COMMENT.match(block.code):
        project.write(match["path"], block.code[match.end() :])
    else:
        project.shell(block.code)


def _pycon(project, block):
    path = project.path / f"doctest-{block.line}.txt"
    path.write_text(block.code)
    code = _RUN_DOCTEST.format(path=str(path), name=str(block))
    result = project.run(["python", "manage.py", "shell", "-v", "0", "-c", code])
    if result.returncode != 0:
        pytest.fail(f"The session failed:\n{result.stdout}")


class _Command(NamedTuple):
    command: str
    output: list
    exit_code: int


def _commands(code):
    """The commands of a console block, with their output and exit code."""
    commands = []
    for line in code.splitlines():
        if line.startswith(_PROMPT):
            commands.append(_Command(line[len(_PROMPT) :], [], 0))
        else:
            commands[-1].output.append(line)
    found = []
    for command in commands:
        if command.command == "echo $?":
            found[-1] = found[-1]._replace(exit_code=int(command.output[0]))
        else:
            found.append(command)
    return found


def _console(project, block):
    for command, output, exit_code in _commands(block.code):
        if command.startswith("pip install "):
            _check_requirement(shlex.split(command)[2])
        elif "cron_worker" in command:
            assert not output, "cron_worker runs in the background: show no output."
            project.start(shlex.split(command))
        else:
            result = project.run(command)
            if result.returncode != exit_code:
                pytest.fail(
                    f"{command!r} exited with {result.returncode}, not {exit_code}:"
                    f"\n{result.stdout}"
                )
            if output:
                assert_output(result.stdout, "\n".join(output))


def assert_output(actual, expected):
    """Check ``actual`` against ``expected``, in which ``...`` matches anything."""
    actual = _normalized(actual)
    pattern = re.escape(_normalized(expected)).replace(re.escape("..."), ".*")
    if not re.fullmatch(pattern, actual, re.DOTALL):
        pytest.fail(f"Expected:\n{expected}\nGot:\n{actual}")


def _normalized(text):
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def _check_requirement(requirement):
    """Check that ``requirement`` names this distribution, and extras it has."""
    match = re.fullmatch(r"([\w-]+)(?:\[([\w,]+)\])?", requirement)
    assert match, f"Cannot read the requirement {requirement!r}."
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert f'name = "{match[1]}"' in pyproject, f"No distribution {match[1]!r}."
    extras = pyproject.split("[project.optional-dependencies]")[1].split("\n[")[0]
    for extra in filter(None, (match[2] or "").split(",")):
        assert re.search(rf"^{extra} = ", extras, re.MULTILINE), f"No extra {extra!r}."


def _crontab(project, block):
    environment = []
    for line in block.code.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if re.match(r"\w+=", line):
            environment.append(f"export {line};")
            continue
        fields = line.split(None, 5)
        project.shell(
            "from django_cron_tools import cron; "
            f"cron.validate_expression({' '.join(fields[:5])!r})"
        )
        project.check(" ".join([*environment, server_command(project, fields[5])]))


def server_command(project, command):
    """``command``, with the server paths of the examples mapped into ``project``."""
    for server_path, path in SERVER_PATHS.items():
        command = command.replace(server_path, path.format(project=project.path))
    return command


def _skip(project, block):
    pass


_STEPS = {
    "python": _python,
    "pycon": _pycon,
    "console": _console,
    "crontab": _crontab,
    "yaml": _skip,
    "text": _skip,
}


def python_wrapper(bin_dir):
    """Write a ``python`` command into ``bin_dir`` that runs the docs' Python."""
    executable = os.environ.get("DOCS_PYTHON", sys.executable)
    wrapper = bin_dir / "python"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(executable)} "$@"\n')
    wrapper.chmod(0o755)
