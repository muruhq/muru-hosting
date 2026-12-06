"""A site's old releases removed through the hub, and the sources no release is left from."""

import json
from typing import Any

import pytest
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import pruning, services, tokens
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Deploy, Site, SiteMembership
from hub.refusals import ActionRefused, NotPermitted
from tests.test_api import bearer, upload

# The digests of the sources the daemon holds for the site.

HELLO = "sha256:" + "a" * 64
SHOP_2 = "sha256:" + "b" * 64
SHOP_3 = "sha256:" + "c" * 64


@pytest.fixture
def old_releases(site: Site, helper: HelperClient) -> HelperClient:
    """Give the site four releases from three sources, of which a prune takes the oldest two."""

    helper.releases.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.Release(id="r4", state="ready", serving=True),
            admin_pb2.Release(id="r3", state="stopped"),
            admin_pb2.Release(id="r2", state="stopped"),
            admin_pb2.Release(id="r1", state="stopped"),
        ]
    )
    helper.stored_sources.returns(  # type: ignore[attr-defined]
        admin_pb2.ListStoredSourcesResponse(
            sources=[
                admin_pb2.StoredSource(digest=HELLO, releases=["site@r1"]),
                admin_pb2.StoredSource(digest=SHOP_2, releases=["site@r2", "site@r3"]),
                admin_pb2.StoredSource(digest=SHOP_3, releases=["site@r4"]),
            ],
            max_size=1024 * 1024 * 1024,
        )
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

    # r3 is still there and was made from shop-2, so only hello's source goes
    # with the releases.

    assert pruned.removed == ["r1", "r2"]
    assert pruned.sources == [HELLO]
    assert pruned.kept == {"r4": "serving", "r3": "rollback"}
    assert pruned.said == ("2 releases (r1, r2) with 1 source removed, freeing 19.3MB.")
    tape.where(label="HelperClient.prune_releases").with_args(keep=0, dry_run=False).assert_once()

    entry = AuditEntry.objects.get(action="prune-releases")

    assert (entry.detail, entry.message, entry.succeeded) == ("keep 0", pruned.said, True)
    assert [call["call"].rpartition("/")[2] for call in entry.calls] == ["PruneReleases"]


def test_a_dry_run_says_what_would_go_and_changes_and_records_nothing(
    site: Site, member: User, old_releases: HelperClient, tape: Tape
) -> None:
    pruned = services.prune_releases(site, 0, member, dry_run=True)

    assert (pruned.removed, pruned.sources, pruned.dry_run) == (["r1", "r2"], [HELLO], True)
    assert pruned.said.startswith("2 releases (r1, r2) with 1 source would be removed")
    tape.where(label="HelperClient.prune_releases").with_args(keep=0, dry_run=True).assert_once()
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

    at_work = Deploy.objects.create(site=site, sha256="0" * 64, state=Deploy.State.DEPLOYING)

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

    assert (would["dry_run"], would["removed"], would["sources"]) == (True, ["r1", "r2"], [HELLO])
    assert would["kept"] == {"r4": "serving", "r3": "rollback"}
    assert would["freed"] == 19_300_000

    done = prune({}).json()

    assert (done["dry_run"], done["keep"]) == (False, pruning.KEEP)
    assert prune({"keep": "all"}).status_code == 400

    # The page offers it to the owner, and takes the number to keep.

    client.force_login(member)

    assert "Remove old releases" in client.get("/sites/alice/blog/").text

    answered = client.post("/sites/alice/blog/prune/", {"keep": "1"}, follow=True)

    assert "2 releases (r1, r2) with 1 source removed" in answered.text
    assert AuditEntry.objects.filter(action="prune-releases").count() == 2


def test_a_deploy_leaves_its_sites_releases_and_sources_to_the_daemon(
    client: Client,
    site: Site,
    member: User,
    old_releases: HelperClient,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    secret = tokens.make_personal(member, "laptop", 30)[1]
    old_releases.plan_deploy.returns(admin_pb2.DeployPlan(release="r5"))  # type: ignore[attr-defined]
    old_releases.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r5", state="ready", serving=True)
    )

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, secret).json()

    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.SERVING
    tape.where(label="HelperClient.prune_releases").assert_never()
