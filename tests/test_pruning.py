"""A site's old releases removed through the hub, and the sources no release is left from."""

import json
from typing import Any

import pytest
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from muruhosting_stubs.muruhosting.site.v1 import sources_pb2
from pytest_django.fixtures import Settings
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import pruning, services, tokens
from hub.hosting.helper import HelperClient, HelperError
from hub.hosting.models import AuditEntry, Deploy, Site, SiteMembership
from hub.refusals import ActionRefused, NotPermitted
from tests.conftest import Unreachable
from tests.test_api import bearer, upload


@pytest.fixture
def old_releases(site: Site, helper: HelperClient) -> HelperClient:
    """Give the site four releases from three sources, of which a prune takes the oldest two."""

    def release(number: int, source: str, **more: Any) -> admin_pb2.Release:
        fields = {"state": "stopped"} | more

        return admin_pb2.Release(id=f"r{number}", source=f"/srv/site/sources/{source}", **fields)

    helper.releases.returns(  # type: ignore[attr-defined]
        [
            release(4, "shop-3", state="ready", serving=True),
            release(3, "shop-2"),
            release(2, "shop-2"),
            release(1, "hello"),
        ]
    )
    helper.sources.returns(  # type: ignore[attr-defined]
        [
            sources_pb2.Source(name=name, path=f"/srv/site/sources/{name}")
            for name in ("hello", "shop-2", "shop-3")
        ]
    )
    helper.prune_releases.returns(  # type: ignore[attr-defined]
        admin_pb2.RemoveReleasesResponse(
            removed=[
                admin_pb2.RemovedRelease(id="r1", state="stopped", disk_bytes=5_100_000),
                admin_pb2.RemovedRelease(id="r2", state="stopped", disk_bytes=14_200_000),
            ],
            kept=[
                admin_pb2.KeptRelease(id="r4", state="ready", why="serving"),
                admin_pb2.KeptRelease(id="r3", state="stopped", why="rollback"),
            ],
            freed=19_300_000,
        )
    )

    return helper


def test_old_releases_go_and_the_sources_only_they_were_made_from(
    site: Site, member: User, old_releases: HelperClient, tape: Tape
) -> None:
    pruned = services.prune_releases(site, 0, member)

    # r3 is still there and was made from shop-2, so only hello's source goes.

    assert pruned.removed == ["r1", "r2"]
    assert pruned.sources == ["hello"]
    assert pruned.kept == {"r4": "serving", "r3": "rollback"}
    assert pruned.said == ("2 releases (r1, r2) and 1 unused source removed, freeing 19.3MB.")
    tape.where(label="HelperClient.prune_releases").with_args(keep=0, dry_run=False).assert_once()
    tape.where(label="HelperClient.remove_source").with_args(name="hello").assert_once()

    entry = AuditEntry.objects.get(action="prune-releases")

    assert (entry.detail, entry.message, entry.succeeded) == ("keep 0", pruned.said, True)
    assert [call["call"].rpartition("/")[2] for call in entry.calls] == [
        "PruneReleases",
        "RemoveSource",
    ]


def test_a_dry_run_says_what_would_go_and_changes_and_records_nothing(
    site: Site, member: User, old_releases: HelperClient, tape: Tape
) -> None:
    pruned = services.prune_releases(site, 0, member, dry_run=True)

    assert (pruned.removed, pruned.sources, pruned.dry_run) == (["r1", "r2"], ["hello"], True)
    assert pruned.said.startswith("2 releases (r1, r2) and 1 unused source would be removed")
    tape.where(label="HelperClient.prune_releases").with_args(keep=0, dry_run=True).assert_once()
    tape.where(label="HelperClient.remove_source").assert_never()
    assert not AuditEntry.objects.filter(action="prune-releases").exists()


def test_a_release_that_could_not_be_removed_keeps_its_source(
    site: Site, member: User, old_releases: HelperClient
) -> None:
    old_releases.prune_releases.returns(  # type: ignore[attr-defined]
        admin_pb2.RemoveReleasesResponse(
            removed=[
                admin_pb2.RemovedRelease(id="r1", error="its environment is in use"),
                admin_pb2.RemovedRelease(id="r2"),
            ]
        )
    )

    pruned = services.prune_releases(site, 0, member)

    assert (pruned.removed, pruned.sources) == (["r2"], [])
    assert pruned.left == {"r1": "its environment is in use"}
    assert "Not all of it went: r1: its environment is in use." in pruned.said


def test_pruning_is_the_owners_and_not_while_a_deploy_is_at_work(
    site: Site, member: User, old_releases: HelperClient, tape: Tape
) -> None:
    other = User.objects.create_user("bob", password="correct horse")
    SiteMembership.objects.create(site=site, user=other, role=SiteMembership.Role.MEMBER)

    with pytest.raises(NotPermitted):
        services.prune_releases(site, 3, other)

    with pytest.raises(ActionRefused, match="0 to 100"):
        services.prune_releases(site, 101, member)

    at_work = Deploy.objects.create(
        site=site, source_name="upload", sha256="0" * 64, state=Deploy.State.DEPLOYING
    )

    with pytest.raises(ActionRefused, match=f"Deploy {at_work.pk} is under way"):
        services.prune_releases(site, 3, member)

    tape.where(label="HelperClient.prune_releases").assert_never()


def test_nothing_to_remove_is_said_plainly(site: Site, member: User) -> None:
    pruned = services.prune_releases(site, 3, member)

    assert pruned.said == "Nothing removed: the site has no releases older than those kept."


def test_releases_are_pruned_through_the_api_and_from_the_sites_page(
    client: Client, site: Site, member: User, old_releases: HelperClient
) -> None:
    secret = tokens.make_personal(member, "laptop", 30)[1]

    def prune(given: dict[str, Any]) -> Any:
        return client.post(
            "/api/v1/sites/alice/blog/releases/prune",
            data=json.dumps(given),
            content_type="application/json",
            **bearer(secret),  # type: ignore[arg-type]
        )

    would = prune({"keep": 0, "dry_run": True}).json()

    assert (would["dry_run"], would["removed"], would["sources"]) == (True, ["r1", "r2"], ["hello"])
    assert would["kept"] == {"r4": "serving", "r3": "rollback"}
    assert would["freed"] == 19_300_000

    done = prune({}).json()

    assert (done["dry_run"], done["keep"]) == (False, pruning.KEEP)
    assert prune({"keep": "all"}).status_code == 400

    # The page offers it to the owner, and takes the number to keep.

    client.force_login(member)

    assert "Remove old releases" in client.get("/sites/alice/blog/").text

    answered = client.post("/sites/alice/blog/prune/", {"keep": "1"}, follow=True)

    assert "2 releases (r1, r2) and 1 unused source removed" in answered.text
    assert AuditEntry.objects.filter(action="prune-releases").count() == 2


def test_a_deploy_that_serves_prunes_what_the_hub_does_not_keep(
    client: Client,
    site: Site,
    member: User,
    old_releases: HelperClient,
    tape: Tape,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
) -> None:
    secret = tokens.make_personal(member, "laptop", 30)[1]
    old_releases.plan_deploy.returns(admin_pb2.DeployPlan(release="r5"))  # type: ignore[attr-defined]
    old_releases.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r5", state="ready", serving=True)
    )
    settings.HUB_KEEP_RELEASES = 2

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, secret).json()

    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.SERVING
    tape.where(label="HelperClient.prune_releases").with_args(keep=2, dry_run=False).assert_once()
    tape.where(label="HelperClient.remove_source").with_args(name="hello").assert_once()

    # A held release serves nothing yet, so nothing is pruned for it, and a
    # prune that fails does not fail the deploy that asked for it.

    with django_capture_on_commit_callbacks(execute=True):
        upload(client, secret, "&hold=1")

    tape.where(label="HelperClient.prune_releases").assert_once()

    old_releases.prune_releases.raises(  # type: ignore[attr-defined]
        HelperError("removing old releases", Unreachable())
    )

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, secret).json()

    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.SERVING

    settings.HUB_KEEP_RELEASES = 0
    old_releases.prune_releases.returns(admin_pb2.RemoveReleasesResponse())  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        upload(client, secret)

    assert tape.where(label="HelperClient.prune_releases").count == 2
