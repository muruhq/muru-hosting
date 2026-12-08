"""The command line tool against a hub that Muru runs, deploying to a real site.

`tests/test_cli.py` runs the tool against Django's own server and a
stand-in for the site. Here the whole chain is real: the hub and its jobs
worker under `muructl run`, as `just dev` runs them, a Muru daemon with
the site helper beside it, and the tool between them. It is what shows
that a deploy made with the tool serves, and that the tool follows the
hub's streams, which only a hub under Muru can give (specification
section 15.8).

The hub is a process of its own with a database of its own, a file made
for the test, so nothing here reads or writes the test database.
"""

import os
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import grpc
import pytest
from muruhosting_stubs.muru.admin.v1 import admin_pb2, admin_pb2_grpc

from tests.conftest import ROOT, RunningSite, _free_port, _wait_for
from tests.test_cli import Tool, build_tool

# What the hub is given before it starts: an owner, the site that is
# already running, and a token for the owner. It prints the token.

SETUP = """
from hub.accounts.models import User
from hub.hosting import services, tokens

owner = User.objects.create_user("alice", password="correct horse")
services.register_local_site(owner, "blog", {helper!r}, {token!r}, {url!r}, {site_dir!r})
print(tokens.make_personal(owner, "laptop", 1)[1])
"""


def stored_sources(site: RunningSite) -> set[str]:
    """Ask the site's daemon, through its helper, for the digests of the sources it holds."""

    with grpc.insecure_channel(site.helper_address) as channel:
        listed = admin_pb2_grpc.AdminStub(channel).ListStoredSources(
            admin_pb2.ListStoredSourcesRequest(app="site"),
            metadata=[("authorization", f"Bearer {site.token}")],
            timeout=10,
        )

    return {source.digest for source in listed.sources}


@dataclass(frozen=True)
class RunningHub:
    """A hub under `muructl run`, and a token for the owner of its one site."""

    url: str
    token: str


@pytest.fixture(scope="module")
def running_hub(
    running_site: RunningSite, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[RunningHub]:
    """Run the hub and its jobs worker under Muru, with the running site registered."""

    data = tmp_path_factory.mktemp("hub")
    port, dashboard = _free_port(), _free_port()
    url = f"http://127.0.0.1:{port}"

    # The hub's own settings, with a database that is a file in its data
    # directory whatever the test suite itself runs on.

    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in {"DATABASE_URL", "DJANGO_SETTINGS_MODULE"}
        and not name.startswith(("HUB_", "MURU_"))
    }
    environment |= {"HUB_DEBUG": "1", "HUB_URL": url}
    manage = [sys.executable, "manage.py"]
    before = environment | {"MURU_DATA_DIR": str(data)}

    subprocess.run(
        [*manage, "migrate", "--noinput"], cwd=ROOT, env=before, check=True, capture_output=True
    )
    setup = SETUP.format(
        helper=running_site.helper_address,
        token=running_site.token,
        url=running_site.url,
        site_dir=str(running_site.site_dir),
    )
    made = subprocess.run(
        [*manage, "shell", "-c", setup],
        cwd=ROOT,
        env=before,
        check=True,
        capture_output=True,
        text=True,
    )

    # Its ports are free ones, since the run table's are those of `just dev`.

    log = (data / "run.log").open("wb")
    hub = subprocess.Popen(
        [
            "muructl", "run", str(ROOT),
            "--port", str(port),
            "--dashboard", f"127.0.0.1:{dashboard}",
            "--data-dir", str(data),
            "--no-https", "--no-reload", "--no-toolbar", "--no-tracing",
        ],
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
    )  # fmt: skip

    try:
        _wait_for(port, hub, "the hub under muructl run")

        yield RunningHub(url=url, token=made.stdout.strip().splitlines()[-1])
    finally:
        hub.send_signal(signal.SIGINT)

        try:
            hub.wait(timeout=60)
        except subprocess.TimeoutExpired:
            hub.kill()

        log.close()


@pytest.fixture
def tool(running_hub: RunningHub, tmp_path: Path) -> Tool:
    """Give a test the tool, signed in to the running hub as the site's owner."""

    return Tool(
        build_tool(),
        running_hub.url,
        tmp_path / "config",
        token=running_hub.token,
        always=["--site", "alice/blog"],
    )


def test_a_deploy_made_with_the_tool_serves_and_its_streams_are_followed(
    tool: Tool, running_hub: RunningHub, running_site: RunningSite, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "static").mkdir()
    (project / "shop.py").write_text(
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [b'deployed by the tool']\n"
    )
    (project / "static" / "mark.txt").write_text("packed by muructl\n")
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n'
        'timeouts = { request_deadline = "1h" }\n\n'
        '[[tool.muru.static]]\npath = "/static/"\ndir = "static"\n\n'
        '[[tool.muru.requests]]\nmatch = { client_class = ["partners"] }\n'
        'timeouts = { request_deadline = "10s" }\n\n'
        '[tool.muru.env]\nREVISION = { template = "${app:revision}" }\n'
    )

    ran = tool.run("-C", str(project), "deploy", "--json", "-m", "The whole chain")

    assert ran.status == 0, ran.err
    assert "check: shop:application loads" in ran.err

    deploy = ran.json

    assert (deploy["state"], deploy["finished"]) == ("serving", True)

    # The project asks for a longer deadline than the site's caps allow, and
    # is served with the cap, which the deploy and the tool say.

    [lowered] = deploy["lowered"]

    assert "request_deadline" in lowered
    assert "lowered to the cap of 300s" in lowered
    assert f"warning: {lowered}" in ran.err

    # It names a client class nothing defines, which the site's daemon warns
    # of alone, the source being said to come from where the serving
    # release's did. It names the revision and comes from no commit, which
    # the daemon notes.

    [warning] = deploy["warnings"]
    [note] = deploy["notes"]

    assert "client class partners" in warning
    assert "the revision is unknown" in note
    assert f"warning: {warning}" in ran.err
    assert f"note: {note}" in ran.err

    # The site serves what was packed on this side.

    with urllib.request.urlopen(running_site.url, timeout=10) as page:
        assert page.read() == b"deployed by the tool"

    with urllib.request.urlopen(running_site.url + "static/mark.txt", timeout=10) as mark:
        assert mark.read() == b"packed by muructl\n"

    # A hub under Muru streams, which is how the tool followed the deploy.

    asked = urllib.request.Request(
        f"{running_hub.url}/api/v1/sites/alice/blog/deploys/{deploy['id']}/stream",
        headers={"Authorization": f"Bearer {running_hub.token}", "Accept": "text/event-stream"},
    )

    with urllib.request.urlopen(asked, timeout=10) as stream:
        assert stream.headers["Content-Type"].startswith("text/event-stream")
        assert b"event: finished" in stream.read()

    # The site's releases and its state come through the same hub.

    listed = tool.run("release", "list")

    assert listed.status == 0, listed.err
    assert deploy["release"] in listed.out

    # Its events are followed until the tool is stopped: a stream with no end.

    following = subprocess.Popen(
        tool.command("events", "--follow", "--json"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=tool.environment(),
    )

    try:
        assert following.stdout is not None
        first = following.stdout.readline()

        assert first.startswith("{"), following.stderr.read() if following.stderr else ""
        assert following.poll() is None
    finally:
        following.kill()
        following.wait(timeout=10)


def test_a_deploy_whose_command_fails_leaves_no_release_running(
    tool: Tool, running_site: RunningSite, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "shop.py").write_text(
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [b'never served']\n"
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n\n'
        "[tool.muru.commands.refuse]\n"
        'description = "Fail, as a migration that cannot be applied would"\n'
        'run = ["python", "-c", "raise SystemExit(3)"]\n'
    )

    with urllib.request.urlopen(running_site.url, timeout=10) as page:
        before = page.read()

    ran = tool.run("-C", str(project), "deploy", "--before-traffic", "refuse", "--json")

    assert ran.status == 4, ran.err

    deploy = ran.json

    assert deploy["state"] == "failed"
    assert "traffic has not moved" in deploy["message"]
    assert f"Release {deploy['release']} was stopped." in deploy["message"]

    # Traffic is where it was, and the daemon no longer runs the release.

    with urllib.request.urlopen(running_site.url, timeout=10) as page:
        assert page.read() == before

    listed = tool.run("release", "list", "--json")

    assert listed.status == 0, listed.err

    made = next(one for one in listed.json["releases"] if one["id"] == deploy["release"])

    assert made["state"] in {"draining", "stopped"}, made


def test_a_release_that_does_not_start_shows_the_end_of_its_log(
    tool: Tool, running_site: RunningSite, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "shop.py").write_text(
        "import sys\n\n"
        "print('the stock list is missing', file=sys.stderr, flush=True)\n\n"
        "raise RuntimeError('no stock list')\n"
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n'
    )

    # Unchecked, as the tool's own check would stop it before the upload.

    ran = tool.run("-C", str(project), "deploy", "--no-check")

    assert ran.status == 4, ran.err
    assert "error: the deploy failed" in ran.err
    assert "the end of release" in ran.err
    assert "no stock list" in ran.err


def test_a_held_release_is_previewed_while_the_site_serves_another(
    tool: Tool, running_site: RunningSite, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "shop.py").write_text(
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [b'the shop as it will be']\n"
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n'
    )

    held = tool.run("-C", str(project), "deploy", "--hold", "--json")

    assert held.status == 0, held.err
    assert held.json["state"] == "held"

    try:
        # The header shows the held release to the request that carries it,
        # and the site serves everyone else as it did.

        said = tool.run("preview", "--header")

        assert said.status == 0, said.err

        name, _, value = said.out.strip().partition(": ")

        assert name == "Muru-Preview"
        assert value.startswith(f"{held.json['release']}.")

        asked = urllib.request.Request(running_site.url, headers={name: value})

        with urllib.request.urlopen(asked, timeout=10) as page:
            assert page.read() == b"the shop as it will be"

        with urllib.request.urlopen(running_site.url, timeout=10) as page:
            assert page.read() != b"the shop as it will be"

        # A link is for the site's own address, and leads into the preview.

        printed = tool.run("preview", held.json["release"], "--print", "--valid-for", "120")

        assert printed.status == 0, printed.err
        assert printed.out.startswith(running_site.url + "_muru/preview/"), printed.out

        # A new secret ends the header given out before.

        again = tool.run("preview", "--header", "--new-secret")

        assert again.status == 0, again.err
        assert again.out.strip() != said.out.strip()

        with urllib.request.urlopen(asked, timeout=10) as page:
            assert page.read() != b"the shop as it will be"
    finally:
        # The held release is stopped, so the tests that follow find the
        # site with none.

        with grpc.insecure_channel(running_site.helper_address) as channel:
            admin_pb2_grpc.AdminStub(channel).DrainRelease(
                admin_pb2.DrainReleaseRequest(app="site", release=held.json["release"]),
                metadata=[("authorization", f"Bearer {running_site.token}")],
                timeout=10,
            )


def test_a_canary_shares_the_serving_releases_workers_on_the_site(
    tool: Tool, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "shop.py").write_text(
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [b'the canary']\n"
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n'
    )

    held = tool.run("-C", str(project), "deploy", "--hold", "--json")

    assert held.status == 0, held.err

    release = held.json["release"]

    # The daemon takes the canary as one that shares the serving release's
    # workers, and says so of the rollout.

    started = tool.run("rollout", "start", release, "--steps", "50", "--capacity", "shared")

    assert started.status == 0, started.err
    assert "sharing the workers of" in started.out

    try:
        shown = tool.run("rollout", "--json")

        assert shown.status == 0, shown.err

        rollout = shown.json["rollout"]

        assert (rollout["candidate"], rollout["capacity"]) == (release, "shared")
    finally:
        assert tool.run("rollout", "abort").status == 0


def test_a_deploy_waits_held_for_approval_then_serves(
    tool: Tool, running_site: RunningSite, tmp_path: Path
) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (project / "shop.py").write_text(
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [b'approved']\n"
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.12"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n'
    )

    assert tool.run("policy", "--traffic", "approval").status == 0

    try:
        waits = tool.run("-C", str(project), "deploy", "--json")

        assert waits.status == 0, waits.err
        assert waits.json["state"] == "approval"

        # The release is ready on the site and has no traffic.

        release = waits.json["release"]
        listed = tool.run("release", "list", "--json").json["releases"]
        held = next(one for one in listed if one["id"] == release)

        assert held["state"] == "ready"
        assert not held.get("serving")

        approved = tool.run("approve", str(waits.json["id"]))

        assert approved.status == 0, approved.err

        # The jobs worker takes the deploy up again and moves the traffic.

        deadline = time.monotonic() + 60

        while time.monotonic() < deadline:
            if tool.run("status", "--json").json["live"]["current_release"] == release:
                break

            time.sleep(0.5)

        assert tool.run("status", "--json").json["live"]["current_release"] == release

        with urllib.request.urlopen(running_site.url, timeout=10) as answer:
            assert answer.read() == b"approved"
    finally:
        assert tool.run("policy", "--traffic", "asked").status == 0


def test_old_releases_and_their_sources_are_removed_with_the_tool(
    tool: Tool, running_site: RunningSite
) -> None:
    # The tests above left releases behind: one stopped by a failed deploy,
    # and those that served before the newest.

    before = {one["id"] for one in tool.run("release", "list", "--json").json["releases"]}
    held = stored_sources(running_site)
    would = tool.run("release", "prune", "--keep", "0", "--dry-run", "--json")

    assert would.status == 0, would.err
    assert would.json["dry_run"] is True
    assert would.json["removed"], would.json
    assert stored_sources(running_site) == held

    pruned = tool.run("release", "prune", "--keep", "0", "--json")

    assert pruned.status == 0, pruned.err
    assert pruned.json["removed"] == would.json["removed"]
    assert pruned.json["sources"] == would.json["sources"]
    assert "serving" in pruned.json["kept"].values()

    # What the daemon holds now is what was said.

    after = {one["id"] for one in tool.run("release", "list", "--json").json["releases"]}

    assert after == before - set(pruned.json["removed"])
    assert stored_sources(running_site) == held - set(pruned.json["sources"])
    assert pruned.json["sources"], "a source of a removed release should have gone"
