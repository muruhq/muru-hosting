"""A release previewed before it takes traffic, and the log of a deploy's release."""

import pytest
from django.test import Client
from muruhosting_helper import allowlist
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import services, tokens
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Deploy, Site
from tests.test_api_operations import get, post

LINK = "http://127.0.0.1:2/_muru/preview/8c1f5e0a9b7d4c63f2e1a0b9c8d7e6f5"
HEADER = "r2.3f9c0e7a51b2d4c68e1f0a9b7c5d3e21"


@pytest.fixture
def token(member: User) -> str:
    """Make a personal token for the site's owner."""

    return tokens.make_personal(member, "laptop", 30)[1]


@pytest.fixture
def held(site: Site, helper: HelperClient) -> Site:
    """Give the site a held release that the daemon makes a preview of."""

    helper.preview.returns(  # type: ignore[attr-defined]
        admin_pb2.ReleasePreview(
            links=[admin_pb2.PreviewLink(url=LINK)],
            header=HEADER,
            app="site",
            release="r2",
            valid_for_ms=60_000,
        )
    )

    return site


def test_a_preview_is_given_to_who_asked_and_kept_nowhere(
    client: Client, held: Site, token: str, tape: Tape
) -> None:
    made = post(client, token, "/preview", {"valid_for": 120})

    assert made.status_code == 200
    assert made.headers["Cache-Control"] == "no-store"
    assert made.json() == {
        "release": "r2",
        "links": [LINK],
        "header": HEADER,
        "valid_for": 60,
        "unreachable": "",
    }

    # The release is the daemon's choice unless named, and the links are
    # for the site's own address.

    tape.where(label="HelperClient.preview").with_args(
        release="", valid_for=120, new_secret=False, name="127.0.0.1"
    ).assert_once()

    # The audit log says who asked and of which release, with no way in.

    entry = AuditEntry.objects.get(action="preview")
    kept = f"{entry.detail}{entry.message}{entry.calls}"

    assert entry.message == "A preview of release r2 was made."
    assert entry.calls[0]["call"] == "muru.admin.v1.Admin/PreviewRelease"
    assert LINK not in kept
    assert HEADER.split(".")[1] not in kept


def test_a_preview_names_its_release_and_may_end_those_before(
    client: Client, held: Site, token: str, tape: Tape
) -> None:
    made = post(client, token, "/preview", {"release": "r2", "new_secret": True})

    assert made.status_code == 200
    tape.where(label="HelperClient.preview").with_args(release="r2", new_secret=True).assert_once()
    assert AuditEntry.objects.get(action="preview").detail == "r2"


def test_a_preview_is_refused_for_what_it_cannot_be_given(
    client: Client, held: Site, token: str, tape: Tape
) -> None:
    for given in ({"valid_for": 3601}, {"valid_for": -1}, {"valid_for": "long"}, {"release": 2}):
        assert post(client, token, "/preview", given).status_code == 400, given

    assert post(client, token, "/preview", {"new_secret": "yes"}).status_code == 400
    tape.where(label="HelperClient.preview").assert_never()


def test_a_preview_is_made_only_for_someone_who_may_change_the_site(
    client: Client, held: Site, member: User, viewer: User, tape: Tape
) -> None:
    looking = tokens.make_personal(viewer, "vera", 30)[1]
    read_only = tokens.make_personal(member, "reader", 30, read_only=True)[1]
    deploys = tokens.make_deploy(held, "ci", None, member)[1]

    for secret in (looking, read_only, deploys):
        assert post(client, secret, "/preview").status_code == 403

    tape.where(label="HelperClient.preview").assert_never()


def test_the_helper_passes_a_preview_on() -> None:
    asked = admin_pb2.PreviewReleaseRequest(app="site", release="r2").SerializeToString()

    assert allowlist.refusal("PreviewRelease", asked) is None


def test_the_log_of_a_deploys_release_is_read_by_who_follows_the_deploy(
    client: Client, site: Site, helper: HelperClient, member: User, token: str, tape: Tape
) -> None:
    deploy = site.deploys.get()
    Deploy.objects.filter(pk=deploy.pk).update(release="r7", state=Deploy.State.FAILED)
    helper.log.returns(["Traceback", "RuntimeError: no stock list"])  # type: ignore[attr-defined]
    deploys = tokens.make_deploy(site, "ci", None, member)[1]

    for secret in (token, deploys):
        read = get(client, secret, f"/deploys/{deploy.pk}/log?lines=2")

        assert read.status_code == 200
        assert read.json() == {"lines": ["Traceback", "RuntimeError: no stock list"]}

    assert tape.where(label="HelperClient.log").with_args(lines=2, release="r7").count == 2

    # The deploy is told where its log is read.

    assert (
        get(client, token, f"/deploys/{deploy.pk}")
        .json()["log"]
        .endswith(f"/deploys/{deploy.pk}/log")
    )


def test_a_deploy_that_made_no_release_has_no_log(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    deploy = site.deploys.get()
    Deploy.objects.filter(pk=deploy.pk).update(release="")

    assert get(client, token, f"/deploys/{deploy.pk}/log").json() == {"lines": []}
    tape.where(label="HelperClient.log").assert_never()


def test_a_preview_is_a_service_someone_who_only_looks_is_refused(held: Site, viewer: User) -> None:
    with pytest.raises(services.NotPermitted):
        services.preview(held, "r2", actor=viewer)
