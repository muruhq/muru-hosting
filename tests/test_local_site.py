"""The helper and the hub's deploys against a real Muru daemon, as a local site runs them."""

import itertools
import time
import urllib.request
from pathlib import Path

import grpc
import pytest
from muruhosting_stubs.muru.admin.v1 import admin_pb2, admin_pb2_grpc

from hub.accounts.models import User
from hub.hosting import services
from hub.hosting.models import Deploy, Site
from tests.conftest import RunningSite


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as response:
        return str(response.read().decode())


@pytest.fixture
def admin_api(running_site: RunningSite) -> admin_pb2_grpc.AdminStub:
    """Make a client of the admin API through the helper, without the token."""

    return admin_pb2_grpc.AdminStub(grpc.insecure_channel(running_site.helper_address))


@pytest.fixture
def token(running_site: RunningSite) -> list[tuple[str, str]]:
    """Make the metadata that carries the helper's token."""

    return [("authorization", f"Bearer {running_site.token}")]


def test_a_call_without_the_token_is_refused(admin_api: admin_pb2_grpc.AdminStub) -> None:
    upload = [
        admin_pb2.StoreSourceRequest(
            header=admin_pb2.StoreSourceHeader(app="site", digest="sha256:" + "0" * 64, size=1)
        ),
        admin_pb2.StoreSourceRequest(chunk=b"x"),
    ]

    with pytest.raises(grpc.RpcError) as unary:
        admin_api.GetStatus(admin_pb2.GetStatusRequest(), timeout=10)

    with pytest.raises(grpc.RpcError) as streamed:
        admin_api.StoreSource(iter(upload), timeout=10)

    assert unary.value.code() == grpc.StatusCode.UNAUTHENTICATED
    assert streamed.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_an_allowed_call_reaches_the_daemon_and_its_answer_comes_back_unchanged(
    admin_api: admin_pb2_grpc.AdminStub, token: list[tuple[str, str]]
) -> None:
    status = admin_api.GetStatus(admin_pb2.GetStatusRequest(), metadata=token, timeout=10)

    assert status.kind == "daemon"
    assert status.socket.endswith("admin.sock")


def test_the_daemons_own_refusal_comes_back_with_its_status(
    admin_api: admin_pb2_grpc.AdminStub, token: list[tuple[str, str]]
) -> None:
    with pytest.raises(grpc.RpcError) as missing:
        admin_api.GetApp(admin_pb2.GetAppRequest(name="nowhere"), metadata=token, timeout=10)

    assert missing.value.code() == grpc.StatusCode.NOT_FOUND
    assert "nowhere" in (missing.value.details() or "")


def test_a_call_off_the_allowlist_never_reaches_the_daemon(
    admin_api: admin_pb2_grpc.AdminStub, token: list[tuple[str, str]]
) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        admin_api.Shutdown(admin_pb2.ShutdownRequest(), metadata=token, timeout=10)

    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED

    # The daemon is still there to answer.

    assert admin_api.GetStatus(admin_pb2.GetStatusRequest(), metadata=token, timeout=10).pid


def test_one_off_code_is_refused_on_a_streaming_call(
    admin_api: admin_pb2_grpc.AdminStub, token: list[tuple[str, str]]
) -> None:
    run = admin_pb2.RunCommandRequest(app="site", argv=["id"])

    with pytest.raises(grpc.RpcError) as refused:
        list(admin_api.RunCommand(run, metadata=token, timeout=10))

    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED


def test_a_stream_is_forwarded(
    admin_api: admin_pb2_grpc.AdminStub, token: list[tuple[str, str]]
) -> None:
    events = admin_api.WatchEvents(admin_pb2.WatchEventsRequest(), metadata=token, timeout=10)
    first = next(iter(itertools.islice(events, 1)))
    events.cancel()

    assert first.type == "daemon.started"


@pytest.mark.django_db(transaction=True)
def test_a_registered_site_gets_the_hello_site_and_then_a_deploy_of_a_directory(
    running_site: RunningSite, member: User, tmp_path: Path
) -> None:
    site = services.register_local_site(
        member,
        "blog",
        running_site.helper_address,
        running_site.token,
        running_site.url,
        str(running_site.site_dir),
    )

    # The job ran where it was queued: the hello site is release r1.

    site.refresh_from_db()
    hello = site.deploys.get()

    assert (site.state, site.state_message) == (Site.State.READY, "")
    assert (hello.state, hello.release, hello.message) == (Deploy.State.SERVING, "r1", "")

    page = fetch(running_site.url)

    assert "alice/blog is up" in page
    assert "<code>r1</code>" in page
    assert "/sites/alice/blog/" in page
    assert "--accent" in fetch(running_site.url + "static/hello.css")
    assert '<canvas id="game"' in page
    assert '<section id="game-section" hidden>' in page
    assert "switchTraffic" in fetch(running_site.url + "static/hello.js")

    # The site's data directory is on the site's own directory.

    assert (running_site.site_dir / "data").is_dir()

    # A project of the owner's own becomes r2, with nothing of the hello site.

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "mine"\nversion = "0"\n\n[tool.muru]\nentrypoint = "mine:application"\n'
    )
    (project / "mine.py").write_text(
        "import os\n\n"
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [f\"mine {os.environ.get('HELLO_SITE')}\".encode()]\n"
    )

    deploy = services.deploy_directory(site, project)
    deploy.refresh_from_db()

    assert (deploy.state, deploy.release, deploy.message) == (Deploy.State.SERVING, "r2", "")
    assert fetch(running_site.url) == "mine None"

    live = services.live_site(site, None)

    assert [(release.id, release.serving) for release in live.releases] == [
        ("r2", True),
        ("r1", False),
    ]
    assert live.error == ""

    # Each release carries where its code came from, as its deploy said.

    assert live.releases[1].metadata["description"] == "The hello site"
    assert live.releases[0].metadata["description"] == f"From {project}"

    # A restart is one call; the daemon replaces the workers in turn and
    # the release keeps serving.

    assert services.restart(site).startswith("Restarting 1 worker of release r2")

    deadline = time.monotonic() + 60

    while time.monotonic() < deadline:
        serving = next(
            release for release in services.live_site(site, None).releases if release.serving
        )

        if not serving.HasField("restart"):
            break

        time.sleep(0.2)

    assert not serving.HasField("restart")
    assert fetch(running_site.url) == "mine None"


@pytest.mark.django_db(transaction=True)
def test_a_sites_own_variables_and_secrets_reach_its_next_release(
    running_site: RunningSite, member: User, tmp_path: Path
) -> None:
    site = services.register_local_site(
        member,
        "shop",
        running_site.helper_address,
        running_site.token,
        running_site.url,
        str(running_site.site_dir),
    )

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0"\n\n'
        '[tool.muru]\nentrypoint = "shop:application"\n\n'
        '[tool.muru.env]\nSTRIPE_KEY = { secret = "stripe_key" }\n'
    )
    (project / "shop.py").write_text(
        "import os\n\n"
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    said = f\"{os.environ.get('GREETING')} {os.environ.get('STRIPE_KEY')}\"\n"
        "    return [said.encode()]\n"
    )

    # A release that names a secret the site has no value for is refused
    # before it is made, naming the secret.

    refused = services.deploy_directory(site, project)
    refused.refresh_from_db()

    assert refused.state == Deploy.State.FAILED
    assert "stripe_key" in refused.message

    # The site's own settings, set through the hub, are on its application.

    services.set_env(site, {"GREETING": "hello"}, actor=member)
    services.set_secret(site, "stripe_key", "sk_test_1\n", member)

    settings = services.settings_of(site, member)

    assert settings.env == {"GREETING": "hello"}
    assert [(secret.name, secret.has_value) for secret in settings.secrets] == [
        ("stripe_key", True)
    ]
    assert settings.secrets[0].set_at is not None
    assert settings.muru_version

    deploy = services.deploy_directory(site, project)
    deploy.refresh_from_db()

    assert (deploy.state, deploy.message) == (Deploy.State.SERVING, "")
    assert fetch(running_site.url) == "hello sk_test_1"

    # A new value reaches the workers with a new release of the same source.

    services.set_secret(site, "stripe_key", "sk_test_2", member)
    services.set_env(site, {"GREETING": "goodbye"}, actor=member)

    assert fetch(running_site.url) == "hello sk_test_1"

    again = services.redeploy(site, member)
    again.refresh_from_db()

    assert (again.state, again.sha256) == (Deploy.State.SERVING, deploy.sha256)
    assert again.release != deploy.release
    assert fetch(running_site.url) == "goodbye sk_test_2"

    # Removed, the variable is gone and the secret is named without a value.

    services.set_env(site, {}, ["GREETING"], member)
    services.remove_secret(site, "stripe_key", member)

    settings = services.settings_of(site, member)

    assert settings.env == {}
    assert [(secret.name, secret.variables, secret.has_value) for secret in settings.secrets] == [
        ("stripe_key", ["STRIPE_KEY"], False)
    ]

    # Nothing the hub recorded holds a value of the secret.

    recorded = [(entry.detail, entry.message, entry.calls) for entry in site.audit_entries.all()]

    assert "sk_test" not in repr(recorded)
    assert "stripe_key" in repr(recorded)
