"""The hub's API: reached with a token, checked as a page is, and recorded as having come by it."""

import asyncio
import contextlib
import gzip
import hashlib
import io
import json
import tarfile
import tempfile
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

import pytest
import wrapture
from django.conf import settings
from django.test import Client
from django.urls import get_resolver
from muru.uploads import Upload
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from pytest_django.fixtures import Settings
from wrapture import Tape

from hub.accounts.models import User
from hub.api import description, stream
from hub.hosting import archives, services, tokens
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Deploy, Site
from hub.refusals import ActionRefused
from tests.test_live import Bridge

Rule = AuditEntry.Rule

ARCHIVE = gzip.compress(b"a source archive, as far as the hub looks", mtime=0)
SHA256 = hashlib.sha256(ARCHIVE).hexdigest()


@contextlib.contextmanager
def uploaded(body: bytes) -> Iterator[Upload]:
    """Give a body as Muru's edge would, stored as one file with its SHA-256."""

    with tempfile.TemporaryFile() as spool:
        spool.write(body)
        spool.flush()

        yield Upload(
            {
                "fd": spool.fileno(),
                "ref": "1",
                "size": len(body),
                "digests": {"sha256": hashlib.sha256(body).hexdigest()},
            }
        )


def bearer(secret: str) -> dict[str, str]:
    """Write the header a request carries its token in."""

    return {"HTTP_AUTHORIZATION": f"Bearer {secret}"}


@pytest.fixture
def token(member: User) -> str:
    """Make a personal token for the site's owner."""

    return tokens.make_personal(member, "laptop", 30)[1]


@pytest.fixture
def deploy_token(site: Site, member: User) -> str:
    """Make a deploy token for the site."""

    return tokens.make_deploy(site, "ci", None, member)[1]


def upload(client: Client, secret: str, query: str = "", body: bytes = ARCHIVE) -> Any:
    """Send a source archive to the site, as the command line tool does."""

    return client.post(
        f"/api/v1/sites/alice/blog/deploys?sha256={SHA256}{query}",
        data=body,
        content_type="application/gzip",
        **bearer(secret),  # type: ignore[arg-type]
    )


def test_the_api_is_reached_only_with_a_token_that_works(
    client: Client, site: Site, member: User, token: str
) -> None:
    assert client.get("/api/v1/whoami").status_code == 401
    assert client.get("/api/v1/whoami", **bearer("mhp_nothing")).status_code == 401  # type: ignore[arg-type]

    # A signed-in browser is not a token.

    client.force_login(member)
    refused = client.get("/api/v1/whoami")

    assert refused.status_code == 401
    assert refused["WWW-Authenticate"].startswith("Bearer")
    assert refused.json()["error"]["code"] == "unauthenticated"
    assert client.get("/api/v1/whoami", **bearer(token)).status_code == 200  # type: ignore[arg-type]


def test_a_call_says_which_methods_it_takes(client: Client, token: str) -> None:
    refused = client.post("/api/v1/whoami", **bearer(token))  # type: ignore[arg-type]

    assert (refused.status_code, refused["Allow"]) == (405, "GET")


def test_whoami_says_who_a_token_is_and_what_it_reaches(
    client: Client, site: Site, token: str, deploy_token: str
) -> None:
    person = client.get("/api/v1/whoami", **bearer(token)).json()  # type: ignore[arg-type]
    ci = client.get("/api/v1/whoami", **bearer(deploy_token)).json()  # type: ignore[arg-type]

    assert (person["account"], person["token"]["kind"], person["token"]["sites"]) == (
        "alice",
        "personal",
        None,
    )
    assert (ci["account"], ci["token"]["kind"], ci["token"]["sites"]) == (
        None,
        "deploy",
        ["alice/blog"],
    )


def test_the_sites_listed_are_those_the_person_sees_and_the_token_reaches(
    client: Client, site: Site, member: User, token: str
) -> None:
    Site.objects.create(owner=member, name="shop")
    Site.objects.create(owner=User.objects.create_user("bob"), name="notes")
    narrowed = tokens.make_personal(member, "blog only", 30, sites=["alice/blog"])[1]

    def listed(secret: str) -> list[str]:
        answer = client.get("/api/v1/sites", **bearer(secret)).json()  # type: ignore[arg-type]

        return [item["site"] for item in answer["sites"]]

    assert listed(token) == ["alice/blog", "alice/shop"]
    assert listed(narrowed) == ["alice/blog"]
    assert client.get("/api/v1/sites/alice/shop", **bearer(narrowed)).status_code == 404  # type: ignore[arg-type]
    assert client.get("/api/v1/sites/bob/notes", **bearer(token)).status_code == 404  # type: ignore[arg-type]


def test_a_site_is_described_with_the_daemons_own_messages(
    client: Client, site: Site, helper: HelperClient, token: str
) -> None:
    helper.releases.returns(  # type: ignore[attr-defined]
        [admin_pb2.Release(id="r1", state="ready", serving=True, metadata={"commit": "abc1234"})]
    )

    answer = client.get("/api/v1/sites/alice/blog", **bearer(token)).json()  # type: ignore[arg-type]

    assert (answer["site"], answer["state"], answer["roles"]) == (
        "alice/blog",
        "ready",
        ["site-owner"],
    )
    assert answer["page"] == "http://testserver/sites/alice/blog/"
    assert answer["live"]["current_release"] == "r1"
    assert answer["live"]["releases"] == [
        {"id": "r1", "state": "ready", "serving": True, "metadata": {"commit": "abc1234"}}
    ]


def test_an_uploaded_archive_is_kept_deployed_and_recorded(
    client: Client,
    site: Site,
    helper: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        response = upload(
            client, token, "&commit=ABC1234&ref=main&dirty=true&description=Try+it&hold=1"
        )

    answer = response.json()
    deploy = Deploy.objects.get(pk=answer["id"])

    assert response.status_code == 202
    assert response["Location"] == answer["url"]
    assert answer["url"] == f"http://testserver/api/v1/sites/alice/blog/deploys/{deploy.pk}"
    assert answer["stream"] == answer["url"] + "/stream"
    assert (answer["state"], answer["finished"]) == ("queued", False)

    assert (deploy.state, deploy.release, deploy.hold) == (Deploy.State.HELD, "r2", True)
    assert deploy.stored_source == "sha256:" + "0" * 64

    # The hub kept the archive until its job had sent it to the site.

    assert deploy.archive == f"{SHA256}.source"
    assert not (settings.DATA_DIR / "archives" / deploy.archive).exists()

    # The archive came gzipped, and the daemon takes the tar file inside it.

    plain = gzip.decompress(ARCHIVE)
    tape.where(label="HelperClient.store_source").with_args(
        digest="sha256:" + hashlib.sha256(plain).hexdigest(), size=len(plain)
    ).assert_once()
    tape.where(label="HelperClient.deploy").with_args(
        metadata={
            "description": "Try it",
            "deploy": str(deploy.pk),
            "commit": "abc1234",
            "ref": "main",
            "dirty": "true",
        }
    ).assert_once()

    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert (entry.via, entry.rule, entry.actor) == (
        AuditEntry.Via.API,
        Rule.SITE_OWNER,
        site.owner,
    )
    assert entry.token is not None
    assert entry.token.name == "laptop"


def test_an_archive_that_is_not_what_was_described_is_refused_and_not_kept(
    client: Client, site: Site, token: str, tmp_path: Path, settings: Settings
) -> None:
    settings.DATA_DIR = tmp_path
    other = gzip.compress(b"something else", mtime=0)

    refused = upload(client, token, body=other)

    assert refused.status_code == 400
    assert "not the one described" in refused.json()["error"]["message"]
    assert upload(client, token, body=b"plain text").status_code == 400
    assert upload(client, token, body=b"").status_code == 400
    assert not (tmp_path / "archives").exists()
    assert site.deploys.count() == 1


def test_a_tar_archive_is_taken_gzipped_or_not_however_it_arrives(tmp_path: Path) -> None:
    buffer = io.BytesIO()

    with tarfile.open(fileobj=buffer, mode="w") as tar:
        member = tarfile.TarInfo("app.py")
        member.size = 5
        tar.addfile(member, io.BytesIO(b"app=1"))

    plain = buffer.getvalue()
    store = tmp_path / "archives"

    # As `muructl source pack` writes one, and as the command line tool does.

    with uploaded(plain) as upload:
        kept = archives.keep_upload(store, upload, hashlib.sha256(plain).hexdigest(), 1 << 20)

    assert kept.read_bytes() == plain

    with uploaded(ARCHIVE) as upload:
        assert archives.keep_upload(store, upload, SHA256, 1 << 20).is_file()

    # Text as long as a tar file's first header is still not one, and an
    # archive larger than the hub takes, which the edge would let through
    # when its limit is higher.

    text = b"x" * 2000

    with uploaded(text) as upload, pytest.raises(ActionRefused, match="not a tar archive"):
        archives.keep_upload(store, upload, hashlib.sha256(text).hexdigest(), 1 << 20)

    with uploaded(plain) as upload, pytest.raises(ActionRefused, match="larger than 100 bytes"):
        archives.keep_upload(store, upload, hashlib.sha256(plain).hexdigest(), 100)

    assert sorted(path.name for path in store.iterdir()) == sorted(
        f"{digest}.source" for digest in (hashlib.sha256(plain).hexdigest(), SHA256)
    )


def test_a_kept_archive_goes_to_a_site_as_the_plain_tar_file_inside_it(tmp_path: Path) -> None:
    plain = b"a tar file, as far as the hub looks" * 100
    gzipped = tmp_path / "gzipped.source"
    gzipped.write_bytes(gzip.compress(plain, mtime=0))
    unzipped = tmp_path / "plain.source"
    unzipped.write_bytes(plain)

    for path in (gzipped, unzipped):
        source = archives.source_of(path, len(plain))

        assert (source.digest, source.size) == (
            "sha256:" + hashlib.sha256(plain).hexdigest(),
            len(plain),
        )
        assert b"".join(source.chunks()) == plain

    # What the site would refuse as too large, and a broken gzip, go no further.

    with pytest.raises(ActionRefused, match="larger than the 100 bytes the site takes"):
        archives.source_of(gzipped, 100)

    gzipped.write_bytes(gzip.compress(plain, mtime=0)[:-20])

    with pytest.raises(ActionRefused, match="cannot be read"):
        archives.source_of(gzipped, len(plain))


def test_an_archive_larger_than_the_hub_takes_is_refused(
    client: Client, site: Site, token: str, settings: Settings
) -> None:
    settings.HUB_MAX_ARCHIVE_BYTES = len(ARCHIVE) - 1

    refused = upload(client, token)

    assert refused.status_code == 413
    assert refused.json()["error"]["code"] == "too-large"


def test_what_a_deploy_says_of_itself_is_checked(client: Client, site: Site, token: str) -> None:
    assert upload(client, token, "&commit=not-a-commit").status_code == 400
    assert upload(client, token, "&dirty=perhaps").status_code == 400

    unnamed = client.post(
        "/api/v1/sites/alice/blog/deploys",
        data=ARCHIVE,
        content_type="application/gzip",
        **bearer(token),  # type: ignore[arg-type]
    )

    assert unnamed.status_code == 400
    assert "SHA-256" in unnamed.json()["error"]["message"]


def test_a_caller_the_hub_refuses_is_answered_before_the_archive_is_sent(
    client: Client, site: Site, member: User, token: str
) -> None:
    read_only = tokens.make_personal(member, "reader", 30, read_only=True)[1]

    def asked(secret: str, query: str = "") -> Any:
        return client.post(
            f"/api/v1/sites/alice/blog/deploys?sha256={SHA256}{query}",
            content_type="application/gzip",
            **{"muru.upload_precheck": True, "CONTENT_LENGTH": str(len(ARCHIVE)), **bearer(secret)},  # type: ignore[arg-type]
        )

    # The edge asks with the headers alone, and goes on to read the body
    # only on a 2xx.

    assert asked(token).status_code == 200
    assert asked(read_only).status_code == 403
    assert asked(token, "&commit=not-a-commit").status_code == 400
    assert asked(token, "&strategy=canary&steps=50,10").status_code == 400
    assert asked("mhp_nothing").status_code == 401
    assert site.deploys.count() == 1
    assert not AuditEntry.objects.filter(action="deploy").exists()


def test_an_archive_that_no_edge_received_is_refused(
    client: Client, site: Site, token: str
) -> None:
    # As outside Muru: the body arrives with the request, and no file was
    # stored for it.

    refused = client.post(
        f"/api/v1/sites/alice/blog/deploys?sha256={SHA256}",
        data=ARCHIVE,
        content_type="application/gzip",
        **{"muru.uploads": [], **bearer(token)},  # type: ignore[arg-type]
    )

    assert refused.status_code == 400
    assert "edge receives" in refused.json()["error"]["message"]
    assert site.deploys.count() == 1


def test_a_token_can_only_narrow_what_its_person_may_do(
    client: Client, site: Site, member: User, viewer: User
) -> None:
    read_only = tokens.make_personal(member, "reader", 30, read_only=True)[1]
    looking = tokens.make_personal(viewer, "vera", 30)[1]

    for secret in (read_only, looking):
        refused = upload(client, secret)

        assert refused.status_code == 403
        assert client.get("/api/v1/sites/alice/blog", **bearer(secret)).status_code == 200  # type: ignore[arg-type]

    assert site.deploys.count() == 1


def test_a_deploy_token_deploys_to_its_site_and_follows_the_deploy(
    client: Client,
    site: Site,
    member: User,
    deploy_token: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    Site.objects.create(owner=member, name="shop")

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, deploy_token).json()

    followed = client.get(made["url"], **bearer(deploy_token)).json()  # type: ignore[arg-type]
    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert (followed["state"], followed["finished"]) == ("serving", True)
    assert (entry.via, entry.rule, entry.actor) == (AuditEntry.Via.API, Rule.DEPLOY_TOKEN, None)
    assert entry.token is not None
    assert entry.token.name == "ci"

    client.force_login(member)
    activity = " ".join(client.get("/sites/alice/blog/").content.decode().split())

    assert "A deploy token<br>" in activity
    assert "through the API, with the token ci" in activity

    # It reads nothing else of its site, and nothing at all of another.

    for path in ("/api/v1/sites", "/api/v1/sites/alice/blog", "/api/v1/sites/alice/blog/deploys"):
        assert client.get(path, **bearer(deploy_token)).status_code == 403  # type: ignore[arg-type]

    elsewhere = client.post(
        f"/api/v1/sites/alice/shop/deploys?sha256={SHA256}",
        data=ARCHIVE,
        content_type="application/gzip",
        **bearer(deploy_token),  # type: ignore[arg-type]
    )

    assert elsewhere.status_code == 404


def test_a_deploy_token_takes_no_other_action_whoever_calls_the_service(
    site: Site, member: User
) -> None:
    from hub.hosting import callers

    token, _ = tokens.make_deploy(site, "ci", None, member)

    with callers.acting(callers.Caller(AuditEntry.Via.API, token)):
        with pytest.raises(services.NotPermitted):
            services.roll_back(site, None)

        with pytest.raises(services.NotPermitted):
            services.live_site(site, None)

        assert services.deploy_of(site, site.deploys.get().pk, None) == site.deploys.get()


def test_a_read_of_a_site_refuses_someone_who_may_not_see_it(site: Site, member: User) -> None:
    bob = User.objects.create_user("bob")

    with pytest.raises(services.NotPermitted):
        services.live_site(site, bob)

    with pytest.raises(services.NotPermitted):
        services.command_run(site, 1, bob)

    with pytest.raises(services.NotPermitted):
        services.deploys_of(site, bob)

    assert services.live_site(site, member).current_release == "r1"


def test_a_sites_deploys_are_listed_and_one_is_found(
    client: Client, site: Site, token: str
) -> None:
    hello = site.deploys.get()
    listed = client.get("/api/v1/sites/alice/blog/deploys", **bearer(token)).json()  # type: ignore[arg-type]

    assert [item["id"] for item in listed["deploys"]] == [hello.pk]
    assert listed["deploys"][0]["description"] == "The hello site"
    assert client.get("/api/v1/sites/alice/blog/deploys/0", **bearer(token)).status_code == 400  # type: ignore[arg-type]


def test_the_stream_view_hands_the_request_on_with_the_deploy(
    client: Client, site: Site, token: str
) -> None:
    hello = site.deploys.get()
    path = f"/api/v1/sites/alice/blog/deploys/{hello.pk}/stream"
    bridge = Bridge()

    handed = client.get(path, **bearer(token), **{"muru.wsgi_to_asgi": bridge})  # type: ignore[arg-type]

    assert handed.status_code == 200
    assert bridge.handed_to is stream.deploy_stream
    assert bridge.scope["state"] == {"deploy": hello.pk}
    assert client.get(path, **bearer(token)).status_code == 501  # type: ignore[arg-type]
    assert client.get(path).status_code == 401


def test_the_stream_sends_each_step_of_a_deploy_and_ends_with_it(site: Site) -> None:
    deploy = Deploy.objects.select_related("site__owner").get()
    steps = [
        (Deploy.State.UPLOADING, None),
        (Deploy.State.UPLOADING, None),
        (Deploy.State.DEPLOYING, None),
        (Deploy.State.SERVING, deploy.finished_at),
    ]

    async def read(pk: int) -> Deploy:
        deploy.state, deploy.finished_at = steps.pop(0)

        return deploy

    sent: list[MutableMapping[str, Any]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    async def receive() -> MutableMapping[str, Any]:
        await asyncio.sleep(3600)

        return {"type": "http.disconnect"}

    with (
        wrapture.binding(stream, attr="_read").overrides(read),
        wrapture.binding(stream, attr="POLL").overrides(0.0),
    ):
        asyncio.run(stream.deploy_stream({"state": {"deploy": deploy.pk}}, receive, send))

    events = [message["body"].decode().split("\n", 1) for message in sent[1:]]

    assert sent[0]["status"] == 200
    assert [event for event, _ in events] == [
        "event: deploy",
        "event: deploy",
        "event: deploy",
        "event: finished",
    ]
    assert [json.loads(data.removeprefix("data: "))["state"] for _, data in events] == [
        "uploading",
        "deploying",
        "serving",
        "serving",
    ]
    assert sent[-1]["more_body"] is False


def test_the_description_names_every_call_the_hub_answers(client: Client) -> None:
    served = client.get("/api/v1/").json()

    # Every route beneath /api/v1/ but the description itself, written as
    # the description writes a path.

    routes = {
        "/" + str(pattern.pattern).replace("<str:", "{").replace("<int:", "{").replace(">", "}")
        for pattern in get_resolver("hub.api.urls").url_patterns
        if str(pattern.pattern)
    }

    assert served["openapi"].startswith("3.1")
    assert set(served["paths"]) == routes == {call.path for call in description.CALLS}
    assert served["paths"]["/sites/{owner}/{name}/deploys"]["post"]["x-deploy-token"] is True
    assert served["servers"] == [{"url": "http://127.0.0.1:7080/api/v1"}]
