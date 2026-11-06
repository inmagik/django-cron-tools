"""The documentation's examples work, as written (docs/).

Each page is followed in a project of its own, made with ``startproject``
(tests/doc_project.py). The installation page and the quickstart are followed
in one project. The other pages build on the quickstart, so their projects are
copies of that one. The README is not followed: its links are checked.
"""

import re
import shlex
import sys
from pathlib import Path

import pytest
import yaml

from django_cron_tools.conf import DEFAULTS
from tests.doc_project import (
    ROOT,
    DocProject,
    blocks,
    follow,
    python_wrapper,
    table,
)


def site_pages():
    """The pages of the documentation site: docs/*.md, but the spec."""
    docs = (ROOT / "docs").glob("*.md")
    return {f"docs/{page.name}" for page in docs} - {"docs/SPEC.md"}


def user_pages():
    """The pages of the user documentation: the README and the site's pages."""
    return {"README.md"} | site_pages()


# The pages of the site that have no code to follow.
NOT_FOLLOWED = {"docs/index.md", "docs/admin.md", "docs/changelog.md"}


def test_every_page_is_followed():
    # The pages that this module's tests pass to follow(), by name or constant.
    source = Path(__file__).read_text()
    followed = {
        globals()[constant] if constant else name
        for name, constant in re.findall(
            r'follow\(\w+, (?:"(.+?)"|([A-Z_]+))\)', source
        )
    }
    assert not followed & NOT_FOLLOWED
    assert followed | NOT_FOLLOWED == site_pages()
    for page in NOT_FOLLOWED:
        assert not blocks(page), f"{page} has code to follow."


_LINK = re.compile(r"\]\((?!https?://)([^)#\s]*)(?:#([^)\s]+))?\)")


def test_site_navigation_lists_every_page_once():
    # zensical build --strict lets a page out of the navigation, and takes an
    # entry that names no page for a link.
    tomllib = pytest.importorskip("tomllib")  # Python 3.11
    config = tomllib.loads((ROOT / "zensical.toml").read_text())
    pages = [f"docs/{page}" for page in _nav_pages(config["project"]["nav"])]
    assert sorted(pages) == sorted(site_pages())


def _nav_pages(nav):
    """The pages that ``nav``, a list of Zensical's navigation items, lists."""
    for item in nav:
        if isinstance(item, dict):  # { "Title" = page } or { "Section" = [items] }
            [item] = item.values()
        if isinstance(item, list):
            yield from _nav_pages(item)
        else:
            yield item


_FENCE_LINE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})", re.MULTILINE)


def test_every_code_fence_opens_or_closes_a_block():
    # follow() would skip an indented fence, or one with attributes after its
    # language, which the site renders anyway.
    for page in user_pages():
        fences = set()
        for block in blocks(page):
            fences |= {block.line, block.line + block.code.count("\n") + 1}
        text = (ROOT / page).read_text()
        for match in _FENCE_LINE.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            assert line in fences, f"{page}, line {line}: follow() cannot read it."


def test_links_lead_to_pages_and_headings():
    for page in user_pages():
        for target, path, anchor in _links(page):
            assert path.exists(), f"{page}: no {target}"
            if anchor:
                assert anchor in _anchors(path), f"{page}: no #{anchor} in {target}"


def test_site_pages_link_only_to_site_pages():
    # The site is built from its pages alone: a link to any other file breaks there.
    pages = {(ROOT / page).resolve() for page in site_pages()}
    for page in site_pages():
        for target, path, _ in _links(page):
            assert path in pages, f"{page}: {target} is not a page of the site"


def test_readme_and_home_page_tell_the_same_pitch_and_what_it_is():
    # The README is read on GitHub and PyPI, and the home page on the site.
    assert _pitch_and_what_it_is("README.md") == _pitch_and_what_it_is("docs/index.md")


def _pitch_and_what_it_is(page):
    """The paragraph under the title of ``page``, and its section *What it is*."""
    text = (ROOT / page).read_text()
    what_it_is = text.split("\n## What it is\n")[1].split("\n## ")[0]
    return text.split("\n\n")[1], what_it_is


def _links(page):
    """The relative links of ``page``, as (target, path, anchor) triples.

    The path is the target resolved against the page's directory, or the page
    itself for a link to one of its own headings.
    """
    for target, anchor in _LINK.findall(_prose(ROOT / page)):
        path = (ROOT / page).parent / target if target else ROOT / page
        yield target, path.resolve(), anchor


def _prose(path):
    """The text of ``path`` without its code blocks."""
    return re.sub(r"^```.*?^```$", "", path.read_text(), flags=re.MULTILINE | re.DOTALL)


def _anchors(path):
    """The anchors of the headings of ``path``, as links to them must write them.

    GitHub renders the pages in the repository, and Zensical on the site, each
    with its own rule for anchors. This is GitHub's; ``zensical build --strict``
    checks Zensical's. The two agree on headings of words, spaces, backticks and
    punctuation next to a word, which a heading that pages link to must keep to.
    They differ on ` — `, ` - `, ` › `, ` & `, accents, ``_emphasis_`` and a
    heading that repeats another.
    """
    headings = re.findall(r"^#+ (.+)$", _prose(path), flags=re.MULTILINE)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    }


@pytest.fixture(scope="session")
def quickstart_project(tmp_path_factory):
    """A project in which the installation page, then the quickstart, were followed."""
    bin_dir = tmp_path_factory.mktemp("bin")
    python_wrapper(bin_dir)
    path = tmp_path_factory.mktemp("quickstart") / "project"
    project = DocProject.create(path, bin_dir)
    follow(project, "docs/installation.md")
    follow(project, "docs/quickstart.md")
    return project


@pytest.fixture
def project(quickstart_project, tmp_path):
    """A copy of the quickstart's project, for a page that builds on it."""
    return quickstart_project.copy(tmp_path / "project")


def test_quickstart_schedules_and_runs_a_job(quickstart_project):
    output = quickstart_project.shell(
        "from django_cron_tools.models import Job, JobRun\n"
        "job = Job.objects.get()\n"
        "print(job.job_type, job.cron_expression, job.kwargs, job.next_run_at.time())\n"
        "print(*JobRun.objects.values_list('job_type', 'status'))\n"
    )
    assert output.splitlines() == [
        "prune_admin_log 0 3 * * * {'days': 90} 03:00:00",
        "('prune_admin_log', 'succeeded')",
    ]


def test_handlers_page(project):
    follow(project, "docs/handlers.md")
    assert (project.path / "users.csv").read_text().splitlines() == [
        "username,email",
        "alice,alice@example.com",
    ]
    # The process executor ran it in a child of cron_tick's process.
    output = project.shell(
        "from django_cron_tools.models import JobRun\n"
        "run = JobRun.objects.get(job_type='export_users')\n"
        "print(run.pid != run.worker.pid)\n"
    )
    assert output == "True\n"


def test_scheduling_page(project):
    follow(project, "docs/scheduling.md")
    # cron_tick executed the manual run, which left the schedule alone.
    output = project.shell(
        "from django_cron_tools.models import Job\n"
        "job = Job.objects.get(name='Prune the admin log')\n"
        "print(*job.runs.values_list('trigger', 'status'), job.next_run_at.time())\n"
    )
    assert output == "('manual', 'succeeded') 03:00:00\n"


def test_configuration_page_documents_every_setting_with_its_default():
    documented = {
        row["Key"].strip("`"): row["Default"].strip("`")
        for row in table("docs/configuration.md", "Key")
    }
    assert documented.keys() == DEFAULTS.keys()
    for key, default in documented.items():
        assert eval(default, {"sys": sys}) == DEFAULTS[key], key


def test_configuration_page_documents_every_system_check():
    documented = {row["ID"].strip("`") for row in table("docs/configuration.md", "ID")}
    checks = (ROOT / "django_cron_tools" / "checks.py").read_text()
    assert documented == set(re.findall(r"django_cron_tools\.[EW]\d{3}", checks))


def test_configuration_page(project):
    follow(project, "docs/configuration.md")


def test_observability_page(project):
    # The scheduler of the quickstart's project stopped an hour ago.
    project.shell(
        "from datetime import timedelta\n"
        "from django.db.models import F\n"
        "from django_cron_tools.models import Worker\n"
        "Worker.objects.update(last_seen_at=F('last_seen_at') - timedelta(hours=1))\n"
    )
    # Emails are written to files, for this test to read.
    project.add_settings(
        "import django\n"
        "ADMINS = (\n"
        "    ['ops@example.com']\n"
        "    if django.VERSION >= (6, 0)\n"
        "    else [('Ops', 'ops@example.com')]\n"
        ")\n"
        "if 'MAILERS' in globals():  # since Django 6.1\n"
        "    MAILERS = {\n"
        "        'default': {\n"
        "            'BACKEND': 'django.core.mail.backends.filebased.EmailBackend',\n"
        "            'OPTIONS': {'file_path': BASE_DIR / 'mail'},\n"
        "        },\n"
        "    }\n"
        "else:\n"
        "    EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'\n"
        "    EMAIL_FILE_PATH = BASE_DIR / 'mail'\n"
    )
    follow(project, "docs/observability.md")
    # The job_failed receiver emailed the admins.
    [email] = (project.path / "mail").iterdir()
    assert "Run 4 of prune_admin_log failed" in email.read_text()


def test_recipes_page(project):
    follow(project, "docs/recipes.md")

    # The job admin subclass shows the reminder on the job's page.
    output = project.shell(
        "from django.contrib.auth import get_user_model\n"
        "from django.test import Client\n"
        "from django.test.utils import setup_test_environment\n"
        "from django_cron_tools.models import Job\n"
        "setup_test_environment()\n"
        "client = Client()\n"
        "client.force_login(get_user_model().objects.create_superuser('admin'))\n"
        "job = Job.objects.get(job_type='deliver_reminder')\n"
        "response = client.get(f'/admin/django_cron_tools/job/{job.pk}/change/')\n"
        "content = response.content.decode()\n"
        "print(response.status_code, 'Renew your subscription' in content)\n"
    )
    assert output == "200 True\n"

    # The data migration schedules its job, and unschedules it when reversed.
    jobs = (
        "from django_cron_tools.models import Job\n"
        "print(Job.objects.filter(name='Prune the admin log weekly').count())\n"
    )
    assert project.shell(jobs) == "1\n"
    project.check(["python", "manage.py", "migrate", "myapp", "0001"])
    assert project.shell(jobs) == "0\n"


ADMIN_GUIDE = "docs/admin.md"

# Prints the texts of the admin's screens that the admin guide describes, one
# per line, as a superuser sees them. A second job has a name, a tag, and a job
# type that is no longer registered. The actions come first, so that their
# messages show, then the job's form is saved with each problem it reports.
_RENDER_ADMIN = """\
import re
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import Client
from django.test.utils import setup_test_environment
from django.utils import timezone

from django_cron_tools.models import Job, JobRun, Worker


class Texts(HTMLParser):
    \"\"\"The texts of a page, split at each tag, and the values of its buttons.\"\"\"

    def __init__(self, page):
        super().__init__()
        self.texts = [""]
        self.hidden = False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "submit":
            self.texts.append(attrs["value"])
        self.hidden = tag in ("script", "style")
        self.texts.append("")

    def handle_endtag(self, tag):
        self.hidden = False
        self.texts.append("")

    def handle_data(self, data):
        if not self.hidden:
            self.texts[-1] += data


def shown(page):
    \"\"\"The texts that ``page`` shows, each as a whole.

    That is each text between two tags, without the colon that ends a field's
    label, and each part of a permission, which Django shows as
    ``app | model | name``. A trail of breadcrumbs shows each run of its items
    as ``A › B``, though some versions of Django draw the › with CSS.
    \"\"\"
    texts = set()
    for text in Texts(page).texts:
        text = " ".join(text.split()).removesuffix(":")
        texts |= {text, *text.split(" | ")}
    trail = re.search('class="breadcrumbs">(.*?)</(?:div|ol)>', page, re.DOTALL)
    if trail:
        # Each tag of the trail, and each ›, separates two of its items.
        crumbs = "›".join(Texts(trail[1]).texts).split("›")
        items = [item.strip() for item in crumbs if item.strip()]
        for first in range(len(items)):
            for last in range(first + 2, len(items) + 1):
                texts.add(" › ".join(items[first:last]))
    return texts - {""}


setup_test_environment()
client = Client()
user = get_user_model().objects.create_superuser("admin")
client.force_login(user)
jobs = "/admin/django_cron_tools/job/"


def act(action, *selected):
    data = {"action": action, "_selected_action": [job.pk for job in selected]}
    return client.post(jobs, data, follow=True)


def save(path, **fields):
    data = {
        "name": "",
        "job_type": "prune_admin_log",
        "kwargs": '{"days": 90}',
        "tag": "",
        "cron_expression": "0 3 * * *",
        "run_at_0": "",
        "run_at_1": "",
        "enabled": "on",
        "max_retries": "0",
        "retry_delay": "60",
        "runs-TOTAL_FORMS": "0",
        "runs-INITIAL_FORMS": "0",
        **fields,
    }
    return client.post(path, data)


job = Job.objects.get()
unregistered_job = Job.objects.schedule(
    "prune_admin_log",
    cron="0 4 * * *",
    kwargs={"days": 1},
    name="Nightly backup",
    enabled=False,
    tag="old",
)
Job.objects.filter(pk=unregistered_job.pk).update(job_type="backup")
responses = [
    act("run_now", job),
    act("disable", job),
    act("enable", job, unregistered_job),
]
Worker.objects.schedulers().update(stopped_at=None, last_seen_at=timezone.now())
responses.append(act("run_now", job))
# Each problem that saving a job reports.
responses += [
    save(f"{jobs}add/", cron_expression=""),
    save(f"{jobs}add/", cron_expression="daily"),
    save(f"{jobs}add/", kwargs='{"day": 90}'),
    save(f"{jobs}{unregistered_job.pk}/change/", job_type="backup"),
]
run = JobRun.objects.latest("pk")
for path in [
    "/admin/",
    jobs,
    f"{jobs}{job.pk}/change/",
    f"{jobs}add/",
    "/admin/django_cron_tools/jobrun/",
    f"/admin/django_cron_tools/jobrun/{run.pk}/change/",
    "/admin/django_cron_tools/worker/",
    f"/admin/auth/user/{user.pk}/change/",
]:
    responses.append(client.get(path))
texts = set()
for response in responses:
    assert response.status_code == 200, response
    texts |= shown(response.content.decode())
print(*sorted(texts), sep="\\n")
"""


def test_admin_guide_names_what_the_admin_shows(project):
    shown = set(project.shell(_RENDER_ADMIN).splitlines())
    labels = _italics(ADMIN_GUIDE)
    assert labels
    for label in labels:
        assert label in shown, f"{ADMIN_GUIDE}: the admin shows no *{label}*"


def _italics(page):
    """The texts that ``page`` writes in italics, as ``*text*``, outside code."""
    prose = re.sub(r"`[^`\n]*`", "", _prose(ROOT / page))
    return re.findall(r"(?<![*\w])\*(?![*\s])([^*\n]+?)(?<!\s)\*(?![*\w])", prose)


DEPLOYMENT = "docs/deployment.md"


@pytest.fixture(scope="module")
def deployment_project(quickstart_project, tmp_path_factory):
    """A copy of the quickstart's project, in which the deployment page was followed."""
    project = quickstart_project.copy(tmp_path_factory.mktemp("deployment") / "project")
    follow(project, DEPLOYMENT)
    return project


def deployment_recipes():
    """The YAML documents of the deployment page."""
    return [
        document
        for block in blocks(DEPLOYMENT, "yaml")
        for document in yaml.safe_load_all(block.code)
    ]


def stop_time(project):
    """The seconds a stopping worker of ``project`` may take (SHUTDOWN_GRACE + KILL_GRACE)."""
    return float(
        project.shell(
            "from django_cron_tools.conf import cron_settings\n"
            "print(cron_settings.SHUTDOWN_GRACE + cron_settings.KILL_GRACE)\n"
        )
    )


def test_docker_compose_recipe(deployment_project):
    [compose] = [recipe for recipe in deployment_recipes() if "services" in recipe]
    scheduler = compose["services"]["scheduler"]
    grace = re.fullmatch(r"(\d+)s", scheduler["stop_grace_period"])
    assert int(grace[1]) > stop_time(deployment_project)

    worker = deployment_project.start(shlex.split(scheduler["command"]))
    test = scheduler["healthcheck"]["test"]
    assert test[0] == "CMD"
    deployment_project.check(test[1:])
    assert deployment_project.stop(worker) == 0


def test_kubernetes_recipes(deployment_project):
    recipes = {
        recipe["kind"]: recipe for recipe in deployment_recipes() if "kind" in recipe
    }

    deployment = recipes["Deployment"]["spec"]
    pod = deployment["template"]["spec"]
    assert pod["terminationGracePeriodSeconds"] > stop_time(deployment_project)
    [container] = pod["containers"]
    assert deployment["replicas"] > 1
    workers = [
        deployment_project.start(container["command"])
        for _ in range(deployment["replicas"])
    ]
    deployment_project.check(container["livenessProbe"]["exec"]["command"])
    for worker in workers:
        assert deployment_project.stop(worker) == 0

    cron_job = recipes["CronJob"]["spec"]
    assert cron_job["concurrencyPolicy"] == "Allow"
    deployment_project.shell(
        "from django_cron_tools import cron\n"
        f"cron.validate_expression({cron_job['schedule']!r})\n"
    )
    [container] = cron_job["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    deployment_project.check(container["command"])


def test_process_command_recipe_works_outside_the_project_directory(
    deployment_project, tmp_path
):
    deployment_project.shell(
        "from django.utils import timezone\n"
        "from django_cron_tools.models import Job\n"
        "Job.objects.schedule(\n"
        "    'prune_admin_log', run_at=timezone.now(), kwargs={'days': 90}\n"
        ")\n"
    )
    manage = str(deployment_project.path / "manage.py")
    deployment_project.check(["python", manage, "cron_tick"], cwd=tmp_path)
    output = deployment_project.shell(
        "from django_cron_tools.models import JobRun\n"
        "run = JobRun.objects.latest('pk')\n"
        "print(run.status, run.pid != run.worker.pid)\n"
    )
    assert output == "succeeded True\n"
