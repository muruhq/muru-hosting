"""Fixtures and markers shared by the hub's tests."""

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import grpc
import pytest
import wrapture
from django.db import connection
from muruhosting_stubs.muru.admin.v1 import admin_pb2

from hub.accounts.models import User
from hub.hosting import services, tasks
from hub.hosting.helper import HelperClient
from hub.hosting.models import Site, SiteMembership

ROOT = Path(__file__).resolve().parent.parent


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip the tests that need Postgres when the suite runs on another database."""

    if connection.vendor == "postgresql":
        return

    skip = pytest.mark.skip(reason="needs Postgres: set DATABASE_URL to one")

    for item in items:
        if "postgres" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def member(db: None) -> User:
    """Make an ordinary account."""

    return User.objects.create_user("alice", password="correct horse")


@pytest.fixture
def admin(db: None) -> User:
    """Make a platform admin."""

    return User.objects.create_superuser("root", password="battery staple")


@pytest.fixture
def viewer(site: Site) -> User:
    """Make an account that is named on the site as a viewer, and may only look."""

    account = User.objects.create_user("vera", password="correct horse")
    SiteMembership.objects.create(site=site, user=account, role=SiteMembership.Role.VIEWER)

    return account


class Unreachable(grpc.RpcError):
    """What grpc raises when nothing answers at the helper's address."""

    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.UNAVAILABLE

    def details(self) -> str:
        return "failed to connect to all addresses"


@pytest.fixture
def helper() -> Iterator[HelperClient]:
    """Stand in for every helper client the hub makes, with a daemon that deploys at once."""

    double = wrapture.mock(HelperClient)
    double.status.returns(admin_pb2.Status(version="0.1.0-test"))
    double.apply_config.returns(admin_pb2.ConfigReport(applied=True))
    stored = admin_pb2.StoredSource(digest="sha256:" + "0" * 64)
    double.stored_sources.returns(
        admin_pb2.ListStoredSourcesResponse(max_size=1024 * 1024 * 1024, sources=[stored])
    )
    double.store_source.returns(stored)
    double.plan_deploy.returns(admin_pb2.DeployPlan(release="r1"))
    double.release.returns(None)
    double.wait_release.returns(admin_pb2.Release(id="r1", state="ready", serving=True))
    double.releases.returns([])
    double.app.returns(admin_pb2.App(name="site", current_release="r1"))
    double.events.returns([])
    double.log.returns([])
    double.rollout.returns(None)
    double.commands.returns([])
    double.command_runs.returns([])
    double.prune_releases.returns(admin_pb2.RemoveReleasesResponse())
    double.secrets.returns([])
    double.set_env.returns(admin_pb2.ConfigReport(applied=True))

    def make(address: str, token: str) -> HelperClient:
        return double  # type: ignore[no-any-return]

    # A call made again after a helper that cannot be reached is not waited for.

    def pause(seconds: float) -> None:
        return None

    with (
        wrapture.binding(tasks, attr="HelperClient").overrides(make),
        wrapture.binding(services, attr="HelperClient").overrides(make),
        wrapture.binding(tasks, attr="_pause").overrides(pause),
    ):
        yield double


@pytest.fixture
def site(member: User, helper: HelperClient, django_capture_on_commit_callbacks: object) -> Site:
    """Register a local site, whose hello deploy has run against the stand-in."""

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        return services.register_local_site(
            member, "blog", "127.0.0.1:1", "token", "http://127.0.0.1:2/", "/srv/site"
        )


@dataclass(frozen=True)
class RunningSite:
    """A real Muru daemon with the site helper beside it, for tests that need both."""

    helper_address: str
    token: str
    url: str
    site_dir: Path


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))

        return int(listener.getsockname()[1])


def _wait_for(port: int, process: subprocess.Popen[bytes] | None, what: str) -> None:
    """Wait until something listens on a loopback port, or fail saying what did not start."""

    deadline = time.monotonic() + 60

    while time.monotonic() < deadline:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return

        if process is not None and process.poll() is not None:
            break

        time.sleep(0.2)

    raise RuntimeError(f"{what} did not start")


@pytest.fixture(scope="session")
def running_site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningSite]:
    """Run a daemon of its own and the helper under `muructl run`, as a local site has them.

    The parts are those of `scripts/local-site.py`: the daemon's state, log
    and configuration in a directory of their own, the run directory short
    enough for a Unix socket's path, the site directory, and the helper
    told the admin socket and its token.
    """

    home = tmp_path_factory.mktemp("site")
    run_dir = Path(tempfile.mkdtemp(prefix="mh-", dir="/tmp"))
    site_dir = home / "site"
    site_dir.mkdir()
    port, helper_port, token = _free_port(), _free_port(), "test-token"

    config = home / "muru.toml"
    config.write_text(
        (ROOT / "deploy" / "site" / "muru.toml")
        .read_text()
        .replace("{listen}", f"127.0.0.1:{port}")
    )
    flags = [
        "--state-dir", str(home / "state"),
        "--run-dir", str(run_dir),
        "--log-dir", str(home / "log"),
        "--config", str(config),
    ]  # fmt: skip

    subprocess.run(["muructl", "daemon", "start", *flags], check=True, capture_output=True)
    status = subprocess.run(
        ["muructl", "daemon", "status", "--json", *flags],
        check=True,
        capture_output=True,
        text=True,
    )

    helper = subprocess.Popen(
        ["muructl", "run", str(ROOT / "helper"), "--port", str(helper_port)],
        env=os.environ
        | {
            "HELPER_ADMIN_SOCKET": json.loads(status.stdout)["socket"],
            "HELPER_TOKEN": token,
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        _wait_for(helper_port, helper, "the site helper")

        yield RunningSite(
            helper_address=f"127.0.0.1:{helper_port}",
            token=token,
            url=f"http://127.0.0.1:{port}/",
            site_dir=site_dir,
        )
    finally:
        helper.terminate()
        helper.wait(timeout=30)
        subprocess.run(
            ["muructl", "daemon", "stop", "--shutdown", *flags],
            check=False,
            capture_output=True,
        )
        shutil.rmtree(run_dir, ignore_errors=True)
