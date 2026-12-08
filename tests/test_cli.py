"""The command line tool, built from `cli/` and run against a hub the test suite serves.

Each test runs the real executable against the hub on a port of this
machine, with the stand-in for a site's helper behind it, so a change to
a view that breaks the tool fails here. Every call the tool makes is also
checked against the description the hub serves of its API (specification
section 15.8).

The hub is served by Django's own server, which cannot stream, so a
deploy is followed by asking. `tests/test_cli_under_muru.py` has the tool
follow a stream.
"""

import json
import os
import re
import shutil
import subprocess
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
import wrapture
from django.core.signals import request_started
from django.http import HttpRequest
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from pytest_django.fixtures import Settings
from pytest_django.live_server_helper import LiveServer

from hub.accounts.models import User
from hub.api import description
from hub.api import views as api_views
from hub.hosting import tokens
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Deploy, Site, Token

ROOT = Path(__file__).resolve().parent.parent
API = "/api/v1"

# The hub answers on a thread of its own, outside what a test's tape
# records, which wrapture warns of. These tests look at what the tool says
# and at what the hub kept.

pytestmark = pytest.mark.filterwarnings("ignore::wrapture.RecordingGapWarning")


def build_tool() -> Path:
    """Build the tool from `cli/` and say where the executable is.

    A machine with no Rust skips the tests that need it, except in CI,
    where its absence is a failure.
    """

    if shutil.which("cargo") is None:
        if os.environ.get("CI"):
            pytest.fail("cargo is needed to build the command line tool")

        pytest.skip("cargo is needed to build the command line tool")

    built = subprocess.run(
        ["cargo", "build", "--quiet", "--manifest-path", str(ROOT / "cli" / "Cargo.toml")],
        capture_output=True,
        text=True,
    )

    if built.returncode != 0:
        pytest.fail(f"the command line tool did not build:\n{built.stderr}")

    return ROOT / "cli" / "target" / "debug" / "muru-hosting"


@pytest.fixture(scope="session")
def executable() -> Path:
    """Build the tool once for the whole run."""

    return build_tool()


@dataclass
class Ran:
    """How one run of the tool ended."""

    status: int
    out: str
    err: str

    @property
    def json(self) -> Any:
        return json.loads(self.out)


@dataclass
class Tool:
    """The tool as one person on one machine has it: its own settings directory and no keychain."""

    executable: Path
    hub: str  # Empty to name none, and leave the tool to find it.
    config: Path
    token: str = ""
    always: list[str] = field(default_factory=list)

    def environment(self) -> dict[str, str]:
        """Say what the tool's environment is: this one, without what would steer it."""

        kept = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("MURU_HOSTING_", "MURUCTL", "MURU_PROJECT"))
        }
        kept |= {"MURU_HOSTING_CONFIG_DIR": str(self.config), "MURU_HOSTING_KEYCHAIN": "0"}

        if self.token:
            kept["MURU_HOSTING_TOKEN"] = self.token

        return kept

    def command(self, *arguments: str) -> list[str]:
        """Write the command line of a run."""

        hub = ["--hub", self.hub] if self.hub else []

        return [str(self.executable), *hub, *self.always, *arguments]

    def run(self, *arguments: str, given: str = "", cwd: Path | None = None) -> Ran:
        """Run the tool to its end."""

        ended = subprocess.run(
            self.command(*arguments),
            input=given,
            capture_output=True,
            text=True,
            env=self.environment(),
            cwd=cwd,
            timeout=120,
        )

        return Ran(ended.returncode, ended.stdout, ended.stderr)


@dataclass(frozen=True)
class Called:
    """One call the hub's API received."""

    method: str
    path: str
    query: frozenset[str]
    keys: frozenset[str] = frozenset()


def described(call: Called, paths: dict[str, Any]) -> str:
    """Say what the API's description lacks for a call, or nothing where it describes it."""

    for template, operations in paths.items():
        pattern = re.sub(r"\{[^}]+\}", "[^/]+", template)

        if not re.fullmatch(pattern, call.path):
            continue

        operation = operations.get(call.method.lower())

        if operation is None:
            return f"{call.method} is not described for {template}"

        known = {item["name"] for item in operation["parameters"] if item["in"] == "query"}
        body = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
        taken = set(body.get("schema", {}).get("properties", {}))

        if call.query - known:
            return f"{call.method} {template} is not described as taking {call.query - known}"

        if call.keys - taken:
            return f"{call.method} {template} is not described as taking {call.keys - taken}"

        return ""

    return f"{call.path} is not described"


@pytest.fixture(autouse=True)
def calls() -> Iterator[list[Called]]:
    """Note each call the API receives, and check them all against its description."""

    seen: list[Called] = []
    read = api_views._given

    def started(sender: object, environ: dict[str, Any], **more: object) -> None:
        path = environ.get("PATH_INFO", "")

        if path.startswith(API + "/"):
            names = re.findall(r"(?:^|&)([^=&]+)", environ.get("QUERY_STRING", ""))
            seen.append(Called(environ["REQUEST_METHOD"], path[len(API) :], frozenset(names)))

    def given(request: HttpRequest) -> dict[str, Any]:
        body = read(request)
        seen.append(
            Called(request.method or "", request.path[len(API) :], frozenset(), frozenset(body))
        )

        return body

    request_started.connect(started)

    try:
        with wrapture.binding(api_views, attr="_given").overrides(given):
            yield seen
    finally:
        request_started.disconnect(started)

    paths = description.document("http://hub.example")["paths"]
    missing = {lacks for call in seen if (lacks := described(call, paths))}

    assert not missing, f"the tool made calls the API's description does not have: {missing}"


@pytest.fixture
def tool(executable: Path, live_server: LiveServer, tmp_path: Path) -> Tool:
    """Give a test the tool, pointed at the hub this run serves, signed in as nobody."""

    return Tool(executable, live_server.url, tmp_path / "config")


@pytest.fixture
def signed_in(tool: Tool, member: User) -> Tool:
    """Sign the tool in as the site's owner, as a workflow does: with a token in its environment."""

    tool.token = tokens.make_personal(member, "laptop", 30)[1]
    tool.always = ["--site", "alice/blog"]

    return tool


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a project to deploy: the hello site, in a directory that is in no checkout."""

    made = tmp_path / "shop"
    shutil.copytree(ROOT / "hello", made, ignore=shutil.ignore_patterns(".venv", "__pycache__"))

    return made


def test_the_calls_the_tool_makes_are_looked_for_in_the_description() -> None:
    paths = description.document("http://hub.example")["paths"]

    def lacks(
        method: str, path: str, query: tuple[str, ...] = (), keys: tuple[str, ...] = ()
    ) -> str:
        return described(Called(method, path, frozenset(query), frozenset(keys)), paths)

    assert lacks("GET", "/sites/alice/blog") == ""
    assert lacks("POST", "/sites/alice/blog/deploys", ("sha256", "strategy")) == ""
    assert lacks("POST", "/sites/alice/blog/maintenance", keys=("on",)) == ""

    assert "not described" in lacks("GET", "/sites/alice/blog/nothing")
    assert "DELETE is not described" in lacks("DELETE", "/sites/alice/blog")
    assert "colour" in lacks("POST", "/sites/alice/blog/deploys", ("sha256", "colour"))
    assert "off" in lacks("POST", "/sites/alice/blog/maintenance", keys=("off",))


def test_a_token_read_from_standard_input_signs_the_tool_in(
    tool: Tool, site: Site, member: User, calls: list[Called]
) -> None:
    secret = tokens.make_personal(member, "laptop", 30)[1]

    assert tool.run("whoami").status == 1

    signed = tool.run("login", "--with-token", given=secret + "\n")

    assert signed.status == 0, signed.err
    assert "as alice" in signed.out
    assert "the credentials file" in signed.out
    assert (tool.config / "credentials.toml").stat().st_mode & 0o777 == 0o600

    # The hub is the one last signed in to, so it need not be named again.

    tool.hub = ""
    who = tool.run("whoami", "--json")

    assert who.status == 0, who.err
    assert who.json["account"] == "alice"

    listed = tool.run("sites")

    assert listed.status == 0, listed.err
    assert "alice/blog" in listed.out

    gone = tool.run("logout")

    assert gone.status == 0, gone.err
    assert "forgotten" in gone.out
    assert tool.run("whoami").status == 1
    assert Called("GET", "/whoami", frozenset()) in calls
    assert Called("GET", "/sites", frozenset()) in calls


def test_the_tool_is_signed_in_through_the_hubs_page(
    tool: Tool, site: Site, member: User, client: Client
) -> None:
    asking = subprocess.Popen(
        tool.command("login", "--no-browser"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=tool.environment(),
    )

    try:
        # The tool shows the code and the page, and waits for an answer.

        assert asking.stderr is not None
        shown = ""

        while "Open " not in shown:
            line = asking.stderr.readline()
            assert line, f"the tool stopped before it showed a code: {shown}"
            shown += line

        found = re.search(r"^\s+([A-Z]{4}-[A-Z]{4})$", shown, re.MULTILINE)
        assert found, shown
        code = found.group(1)

        assert f"/device/?code={code}" in shown

        # Its person agrees on the hub's page, in a browser of their own.

        client.force_login(member)
        agreed = client.post(
            "/device/",
            {"code": code, "answer": "approve", "name": "My laptop", "days": "30", "sites": ""},
        )

        assert agreed.status_code == 200, agreed.text

        out, err = asking.communicate(timeout=30)
    finally:
        asking.kill()

    assert asking.returncode == 0, err
    assert "Signed in" in out
    assert "as alice" in out

    who = tool.run("whoami", "--json")

    assert who.status == 0, who.err
    assert who.json["account"] == "alice"
    assert Token.objects.get(name="My laptop").revoked_at is None


def test_linking_names_the_site_in_the_projects_settings(
    signed_in: Tool, site: Site, project: Path
) -> None:
    signed_in.always = []
    linked = signed_in.run("-C", str(project), "link", "alice/blog", "--json")

    assert linked.status == 0, linked.err
    assert linked.json["checked"] is True
    assert "warning" not in linked.err
    assert 'site = "alice/blog"' in (project / "pyproject.toml").read_text()

    # A name that is not OWNER/NAME is wrong usage, and a site the hub does
    # not show the person is refused; each leaves the file as it was.

    assert signed_in.run("-C", str(project), "link", "blog").status != 0

    missing = signed_in.run("-C", str(project), "link", "alice/shop")

    assert missing.status == 3
    assert "alice/shop was not linked" in missing.err
    assert 'site = "alice/blog"' in (project / "pyproject.toml").read_text()

    # The project now says where it deploys.

    shown = signed_in.run("-C", str(project), "status", "--json")

    assert shown.status == 0, shown.err
    assert shown.json["site"] == "alice/blog"


def test_completion_is_written_for_both_names_wherever_the_tool_runs(
    executable: Path, tmp_path: Path
) -> None:
    # No project, no hub and nobody signed in: completion needs none of them.

    tool = Tool(executable, "", tmp_path / "config")
    elsewhere = tmp_path / "anywhere"
    elsewhere.mkdir()

    scripts = {
        shell: tool.run("completion", shell, cwd=elsewhere) for shell in ("bash", "zsh", "fish")
    }

    for shell, ran in scripts.items():
        assert ran.status == 0, (shell, ran.err)

    assert "complete -c muructl-hosting" in scripts["fish"].out
    assert "complete -c muru-hosting" in scripts["fish"].out

    # The shells take the scripts and complete both names with them. Each is
    # read from a file, being longer than one argument may be on Linux.

    for shell, ran in scripts.items():
        (tmp_path / f"completion.{shell}").write_text(ran.out)

    registered = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; complete -p muru-hosting muructl-hosting',
            "-",
            str(tmp_path / "completion.bash"),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    assert "-F _muru__hosting muru-hosting" in registered
    assert "-F _muructl__hosting muructl-hosting" in registered

    if shutil.which("zsh"):
        compdefs = subprocess.run(
            [
                "zsh",
                "-c",
                'autoload -Uz compinit; compinit -u -d "$2"; source "$1"; '
                "print -- $_comps[muru-hosting] $_comps[muructl-hosting]",
                "-",
                str(tmp_path / "completion.zsh"),
                str(tmp_path / "zcompdump"),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        assert compdefs.split() == ["_muru-hosting", "_muructl-hosting"]

    # An unknown shell is wrong usage.

    assert tool.run("completion", "tcsh", cwd=elsewhere).status == 2


def test_a_site_is_linked_unchecked_where_the_hub_cannot_be_asked(
    signed_in: Tool, site: Site, project: Path, tmp_path: Path
) -> None:
    signed_in.always = []

    # Before signing in: the name is written, and the tool says it was not
    # looked for.

    unsigned = replace(signed_in, token="", config=tmp_path / "nobody")
    linked = unsigned.run("-C", str(project), "link", "alice/shop", "--json")

    assert linked.status == 0, linked.err
    assert linked.json["checked"] is False
    assert "warning: alice/shop was not looked for, since you are not signed in" in linked.err
    assert 'site = "alice/shop"' in (project / "pyproject.toml").read_text()

    # A hub that does not answer, and a token it no longer takes.

    away = replace(signed_in, hub="http://127.0.0.1:9")
    gone = away.run("-C", str(project), "link", "alice/blog")

    assert gone.status == 0, gone.err
    assert "did not answer" in gone.err

    stale = replace(signed_in, token="mhp_nothing").run("-C", str(project), "link", "alice/blog")

    assert stale.status == 0, stale.err
    assert "no longer works" in stale.err
    assert 'site = "alice/blog"' in (project / "pyproject.toml").read_text()


def test_a_deploy_is_checked_packed_uploaded_and_followed_to_its_end(
    signed_in: Tool,
    site: Site,
    project: Path,
    helper: HelperClient,
    settings: Settings,
) -> None:
    lowered = "the release asks for request_deadline 3600s; lowered to the cap of 300s"
    helper.plan_deploy.returns(  # type: ignore[attr-defined]
        admin_pb2.DeployPlan(
            release="r2",
            lowered=[lowered],
            warnings=["client class partners is named by a requests rule, but nothing defines it"],
            notes=["the revision is unknown, so ${app:revision} is empty"],
        )
    )
    helper.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r2", state="ready", serving=True)
    )

    ran = signed_in.run("-C", str(project), "deploy", "-m", "From the tool's tests")

    assert ran.status == 0, ran.err
    assert "check: hello:application loads" in ran.err
    assert "source: 5 files" in ran.err
    assert "Release r2 is serving" in ran.out

    # A limit the site's caps lower is said once, and does not stop the deploy.

    assert ran.err.count(f"warning: {lowered}") == 1

    # So is what the site's daemon warns of and what it notes.

    assert ran.err.count("warning: client class partners is named") == 1
    assert ran.err.count("note: the revision is unknown") == 1

    deploy = Deploy.objects.latest("pk")

    assert (deploy.state, deploy.release, deploy.lowered) == (
        Deploy.State.SERVING,
        "r2",
        [lowered],
    )
    assert (deploy.description, deploy.commit, deploy.ref) == ("From the tool's tests", "", "")

    # What the hub took is the tar file muructl packs, named by its digest,
    # and once it has gone to the site the hub keeps it no longer.

    packed = subprocess.run(
        ["muructl", "source", "pack", str(project), "--json", "-o", str(project.parent / "tar")],
        check=True,
        capture_output=True,
        text=True,
    )

    assert json.loads(packed.stdout)["digest"] == f"sha256:{deploy.sha256}"
    assert not (settings.DATA_DIR / "archives" / deploy.archive).exists()

    with tarfile.open(project.parent / "tar", mode="r:") as tar:
        assert sorted(tar.getnames()) == [
            "hello.py",
            "pyproject.toml",
            "static/hello.css",
            "static/hello.js",
            "uv.lock",
        ]

    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert entry.via == AuditEntry.Via.API
    assert entry.token is not None

    # The same files are the same archive, wherever they are packed.

    again = signed_in.run("-C", str(project), "deploy", "--dry-run", "--json")

    assert again.status == 0, again.err
    assert again.json["sha256"] == deploy.sha256
    assert Deploy.objects.latest("pk") == deploy


def test_a_deploy_that_would_fail_stops_before_anything_is_sent(
    signed_in: Tool, site: Site, project: Path
) -> None:
    before = Deploy.objects.count()

    # A command to run before traffic that the project does not declare.

    unknown = signed_in.run("-C", str(project), "deploy", "--before-traffic", "migrate")

    assert unknown.status == 1
    assert 'no command named "migrate"' in unknown.err

    # An application that does not load.

    (project / "hello.py").write_text("raise RuntimeError('broken on purpose')\n")
    broken = signed_in.run("-C", str(project), "deploy")

    assert broken.status == 1
    assert "broken on purpose" in broken.err
    assert "would not start" in broken.err

    # A directory that is no project.

    (project / "pyproject.toml").unlink()

    assert "is not a project" in signed_in.run("-C", str(project), "deploy").err
    assert Deploy.objects.count() == before


def test_how_a_deploy_ended_is_in_the_tools_exit_status(
    signed_in: Tool, site: Site, project: Path, helper: HelperClient
) -> None:
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]

    held = signed_in.run("-C", str(project), "deploy", "--hold", "--no-check")

    assert held.status == 0, held.err
    assert "check: skipped" in held.err
    assert "Release r2 is started and held" in held.out

    # A release that does not start.

    helper.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r3", state="failed", message="the workers exited")
    )
    failed = signed_in.run("-C", str(project), "deploy", "--no-check", "--json")

    assert failed.status == 4, failed.err
    assert failed.json["state"] == "failed"

    # A token the hub no longer takes, and a hub that is not there.

    Token.objects.update(revoked_at=Deploy.objects.latest("pk").created_at)

    assert signed_in.run("status").status == 3

    signed_in.hub = "http://127.0.0.1:1"

    assert signed_in.run("status").status == 6


def test_a_canary_can_share_the_serving_releases_workers_from_the_tool(
    signed_in: Tool, site: Site, project: Path, helper: HelperClient
) -> None:
    helper.start_rollout.returns(  # type: ignore[attr-defined]
        admin_pb2.Rollout(id="1", candidate="r2", baseline="r1", state="running", percent=10)
    )

    started = signed_in.run("rollout", "start", "r2", "--capacity", "shared")

    assert started.status == 0, started.err
    assert "sharing the workers of r1" in started.out
    assert signed_in.run("rollout", "start", "r2", "--capacity", "most").status == 2

    # A deploy as a canary asks for it with a flag, or from the project's
    # settings, and says so before it uploads.

    planned = signed_in.run(
        "-C", str(project), "deploy", "--canary", "--capacity", "shared", "--dry-run", "--json"
    )

    assert planned.status == 0, planned.err
    assert (planned.json["strategy"], planned.json["capacity"]) == ("canary", "shared")
    assert "traffic: canary, sharing the serving release's workers" in planned.err

    with (project / "pyproject.toml").open("a") as settings:
        settings.write('\n[tool.muru-hosting.deploy]\nstrategy = "canary"\ncapacity = "half"\n')

    refused = signed_in.run("-C", str(project), "deploy", "--dry-run")

    assert refused.status == 1
    assert 'the project\'s canary capacity is "half", not own or shared' in refused.err


def test_the_sites_deploy_policy_is_set_and_a_deploy_approved_from_the_tool(
    signed_in: Tool, site: Site, project: Path, helper: HelperClient
) -> None:
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.promote.returns(admin_pb2.Release(id="r2"))  # type: ignore[attr-defined]

    set_ = signed_in.run("policy", "--traffic", "approval")

    assert set_.status == 0, set_.err
    assert "traffic:        approval" in set_.out
    assert "committed only: no" in set_.out
    assert signed_in.run("policy", "--traffic", "sometimes").status == 2

    # A deploy waits, held, and says how it goes on.

    waits = signed_in.run("-C", str(project), "deploy", "--no-check")
    deploy = Deploy.objects.latest("pk")

    assert waits.status == 0, waits.err
    assert "policy: The site's policy moves traffic only once a member approves" in waits.err
    assert f"`muructl hosting approve {deploy.pk}` gives it traffic" in waits.out
    assert deploy.state == Deploy.State.APPROVAL

    helper.release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    approved = signed_in.run("approve", str(deploy.pk))

    assert approved.status == 0, approved.err
    assert f"Deploy {deploy.pk} is approved" in approved.out

    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.SERVING

    # A site that takes committed code alone refuses a project that is not
    # in a repository, before anything is sent.

    committed = signed_in.run("policy", "--committed-only", "true", "--json")

    assert committed.json["policy"] == {"traffic": "approval", "committed_only": True}

    refused = signed_in.run("-C", str(project), "deploy", "--no-check")

    assert refused.status != 0
    assert "takes only deploys of a commit as it stands" in refused.err
    assert Deploy.objects.latest("pk") == deploy


def test_a_site_is_operated_from_the_tool(
    signed_in: Tool, site: Site, member: User, helper: HelperClient
) -> None:
    helper.releases.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.Release(id="r2", state="ready", serving=True),
            admin_pb2.Release(id="r1", state="ready"),
        ]
    )
    helper.commands.returns(  # type: ignore[attr-defined]
        [admin_pb2.CommandInfo(name="migrate", description="Apply the migrations")]
    )
    helper.log.returns(["a line of the log"])  # type: ignore[attr-defined]
    helper.promote.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]
    helper.rollback.returns(admin_pb2.Release(id="r2"))  # type: ignore[attr-defined]
    helper.restart.returns(  # type: ignore[attr-defined]
        admin_pb2.RestartReleaseResponse(workers=[admin_pb2.Worker()])
    )

    status = signed_in.run("status", "--json")

    assert status.status == 0, status.err
    assert status.json["site"] == "alice/blog"

    listed = signed_in.run("release", "list")

    assert listed.status == 0, listed.err
    assert "r2" in listed.out
    assert "r1" in listed.out

    for arguments in (
        ["promote", "r1"],
        ["rollback"],
        ["maintenance", "on"],
        ["maintenance", "off"],
        ["restart"],
        ["rollout"],
        ["command", "list"],
        ["events"],
    ):
        ran = signed_in.run(*arguments)

        assert ran.status == 0, f"{arguments}: {ran.err}"

    log = signed_in.run("logs", "-n", "5")

    assert log.status == 0, log.err
    assert "a line of the log" in log.out

    # Each action reached the hub's own actions, by its API, as the person.

    done = AuditEntry.objects.filter(via=AuditEntry.Via.API, actor=member)
    actions = set(done.values_list("action", flat=True))

    assert {"promote", "roll-back", "restart"} <= actions, actions


def test_a_sites_variables_and_secrets_are_set_from_the_tool(
    signed_in: Tool, site: Site, project: Path, helper: HelperClient
) -> None:
    helper.app.returns(  # type: ignore[attr-defined]
        admin_pb2.App(
            name="site",
            current_release="r1",
            settings=admin_pb2.AppSettings(
                env=[admin_pb2.EnvEntry(name="DATABASE_URL", value="postgres://db/shop")]
            ),
        )
    )
    unset = admin_pb2.Secret(
        store="site",
        key="site.stripe_key",
        has_value=False,
        uses=[admin_pb2.SecretUse(app="site", secret="stripe_key", variables=["STRIPE_KEY"])],
    )
    helper.secrets.returns([unset])  # type: ignore[attr-defined]

    assert signed_in.run("env").out == "DATABASE_URL=postgres://db/shop\n"

    changed = signed_in.run("env", "set", "MAIL_HOST=smtp.example", "EMPTY=")

    assert changed.status == 0, changed.err
    assert "Set EMPTY and MAIL_HOST." in changed.out

    # The site's document states the variable it had beside the new ones,
    # and the audit log keeps their names alone.

    stated = AuditEntry.objects.get(action="env").calls[0]["arguments"]["env"]

    assert stated == {"DATABASE_URL": "***", "EMPTY": "***", "MAIL_HOST": "***"}
    assert "Removed DATABASE_URL." in signed_in.run("env", "unset", "DATABASE_URL").out
    assert "give a variable as NAME=VALUE" in signed_in.run("env", "set", "MAIL_HOST").err
    assert signed_in.run("env", "set").status == 2

    listed = signed_in.run("secret")

    assert listed.status == 0, listed.err
    assert "stripe_key" in listed.out
    assert "STRIPE_KEY" in listed.out
    assert "not set" in listed.out

    # A project that names a secret the site has no value for is not sent,
    # and a dry run says which the site lacks.

    with (project / "pyproject.toml").open("a") as file:
        file.write('\n[tool.muru.env]\nSTRIPE_KEY = { secret = "stripe_key" }\n')

    before = Deploy.objects.count()
    refused = signed_in.run("-C", str(project), "deploy", "--no-check")

    assert refused.status == 1
    assert "error: the site has no value for the secret stripe_key (STRIPE_KEY)" in refused.err
    assert "`muructl hosting secret set stripe_key`" in refused.err
    assert Deploy.objects.count() == before

    dry = signed_in.run("-C", str(project), "deploy", "--no-check", "--dry-run", "--json")

    assert dry.status == 0, dry.err
    assert dry.json["secrets_lacking"] == ["stripe_key"]

    # The value is read from standard input, and is in nothing the tool says.

    kept = signed_in.run("secret", "set", "stripe_key", given="sk_live_hunter2\n")

    assert kept.status == 0, kept.err
    assert "The secret stripe_key is set." in kept.out
    assert "hunter2" not in kept.out + kept.err
    assert AuditEntry.objects.get(action="secret-set").calls[0]["arguments"] == {
        "name": "stripe_key",
        "value": "***",
    }
    assert "no value was given" in signed_in.run("secret", "set", "stripe_key").err

    # With its value set, the project deploys, and the serving release's
    # source is deployed again for a later change to reach the workers.

    helper.secrets.returns(  # type: ignore[attr-defined]
        [admin_pb2.Secret(store="site", key="site.stripe_key", has_value=True, uses=unset.uses)]
    )
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r2", state="ready", serving=True)
    )

    deployed = signed_in.run("-C", str(project), "deploy", "--no-check")

    assert deployed.status == 0, deployed.err
    assert "Release r2 is serving" in deployed.out

    helper.app.returns(admin_pb2.App(name="site", current_release="r2"))  # type: ignore[attr-defined]
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r3"))  # type: ignore[attr-defined]
    helper.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r3", state="ready", serving=True)
    )

    again = signed_in.run("redeploy")

    assert again.status == 0, again.err
    assert "Release r3 is serving" in again.out
    assert Deploy.objects.latest("pk").description == "Release r2 again"

    removed = signed_in.run("secret", "remove", "stripe_key")

    assert removed.status == 0, removed.err
    assert "The secret stripe_key has no value now." in removed.out
