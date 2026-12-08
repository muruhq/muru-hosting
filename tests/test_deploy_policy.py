"""A site's deploy policy: how a deploy may move traffic, approval, and committed code only."""

from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import services, tasks, tokens
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Deploy, Site
from hub.refusals import ActionRefused, NotPermitted
from tests.test_api import upload
from tests.test_api_operations import get, post, run_of

COMMITTED = "&commit=abcdef1234567&dirty=false"


@pytest.fixture
def token(member: User) -> str:
    """Make a personal token for the site's owner."""

    return tokens.make_personal(member, "laptop", 30)[1]


@pytest.fixture
def next_release(site: Site, helper: HelperClient) -> HelperClient:
    """Have the site's daemon make r2 of the next deploy, and start it without traffic."""

    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.promote.returns(admin_pb2.Release(id="r2"))  # type: ignore[attr-defined]

    return helper


def ready(helper: HelperClient) -> None:
    """Have the site's daemon say that r2 is there, ready and held, as a job run again finds it."""

    helper.release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]


def with_policy(site: Site, traffic: str = "asked", committed_only: bool = False) -> None:
    """Set the site's deploy policy as its owner would."""

    services.set_deploy_policy(site, traffic, committed_only, site.owner)


def test_a_switch_is_raised_to_a_canary_where_the_policy_asks_for_one(
    client: Client,
    site: Site,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with_policy(site, "canary")

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token).json()

    assert made["strategy"] == "canary"
    assert made["canary"]["steps"] == [10, 50]
    assert made["policy"] == (
        "The site's policy moves traffic as a canary, so it goes as one at 10,50%."
    )
    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.CANARY
    tape.where(label="HelperClient.start_rollout").with_args(steps=[10, 50]).assert_once()
    tape.where(label="HelperClient.promote").assert_never()

    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert entry.message.endswith("so it goes as one at 10,50%.")


@pytest.mark.parametrize(
    ("query", "strategy", "steps"),
    [("&strategy=hold", "hold", None), ("&strategy=canary&steps=5,25", "canary", [5, 25])],
)
def test_a_deploy_that_asks_for_something_stricter_keeps_it(
    client: Client,
    site: Site,
    next_release: HelperClient,
    token: str,
    query: str,
    strategy: str,
    steps: list[int] | None,
) -> None:
    with_policy(site, "canary")
    made = upload(client, token, query).json()

    assert made["strategy"] == strategy
    assert (made["canary"] or {}).get("steps") == steps
    assert made["policy"] == ""


def test_a_deploy_waits_for_approval_and_moves_traffic_once_a_member_approves(
    client: Client,
    site: Site,
    member: User,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with_policy(site, "approval")
    next_release.run_command.returns(7)  # type: ignore[attr-defined]
    next_release.command_run.returns(run_of(7))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&before_traffic=migrate").json()

    # The release is started held and waits, with nothing run with it yet.

    deploy = Deploy.objects.get(pk=made["id"])

    assert made["needs_approval"] is True
    assert deploy.state == Deploy.State.APPROVAL
    assert deploy.finished_at is not None
    assert deploy.message == (
        "Release r2 is ready and held, and takes traffic once a member approves the deploy."
    )
    tape.where(label="HelperClient.deploy").with_args(hold=True).assert_once()
    tape.where(label="HelperClient.run_command").assert_never()
    tape.where(label="HelperClient.promote").assert_never()

    # Approving it runs its command, then gives it the traffic.

    ready(next_release)

    with django_capture_on_commit_callbacks(execute=True):
        approved = post(client, token, f"/deploys/{deploy.pk}/approve")

    assert approved.status_code == 200
    assert (
        approved.json()["message"]
        == f"Deploy {deploy.pk} is approved: release r2 takes traffic at once."
    )

    deploy.refresh_from_db()
    described = get(client, token, f"/deploys/{deploy.pk}").json()

    assert deploy.state == Deploy.State.SERVING
    assert (described["approved_by"], described["state"]) == ("alice", "serving")
    tape.where(label="HelperClient.deploy").assert_once()
    tape.where(label="HelperClient.run_command").assert_once()
    tape.where(label="HelperClient.promote").with_args(release="r2").assert_once()

    entry = AuditEntry.objects.filter(action="approve").get()

    assert (entry.actor, entry.deploy) == (member, deploy)

    # It is approved once.

    assert post(client, token, f"/deploys/{deploy.pk}/approve").status_code == 400


def test_a_deploy_that_waits_can_be_turned_down_which_stops_its_release(
    client: Client,
    site: Site,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with_policy(site, "approval")

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token).json()

    ready(next_release)
    declined = post(client, token, f"/deploys/{made['id']}/decline")

    assert declined.status_code == 200
    assert (
        declined.json()["message"] == f"Deploy {made['id']} is turned down. Release r2 was stopped."
    )

    deploy = Deploy.objects.get(pk=made["id"])

    assert deploy.state == Deploy.State.DECLINED
    assert deploy.message == "Turned down by alice. Release r2 was stopped."
    tape.where(label="HelperClient.drain").with_args(release="r2").assert_once()
    assert post(client, token, f"/deploys/{made['id']}/approve").status_code == 400


def test_neither_a_deploy_token_nor_a_viewer_approves(
    site: Site, viewer: User, next_release: HelperClient, django_capture_on_commit_callbacks: Any
) -> None:
    with_policy(site, "approval")

    with django_capture_on_commit_callbacks(execute=True):
        deploy = services.deploy_directory(site, settings.HELLO_SITE_DIR, None)

    assert Deploy.objects.get(pk=deploy.pk).state == Deploy.State.APPROVAL

    with pytest.raises(NotPermitted):
        services.approve_deploy(site, deploy.pk, viewer)


def test_a_deploy_token_cannot_approve_its_own_deploy(
    client: Client,
    site: Site,
    member: User,
    next_release: HelperClient,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with_policy(site, "approval")
    secret = tokens.make_deploy(site, "ci", None, member)[1]

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, secret).json()

    assert made["needs_approval"] is True
    assert post(client, secret, f"/deploys/{made['id']}/approve").status_code == 403
    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.APPROVAL


def test_a_newer_deploy_takes_the_place_of_one_that_waits(
    client: Client,
    site: Site,
    next_release: HelperClient,
    token: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with_policy(site, "approval")

    with django_capture_on_commit_callbacks(execute=True):
        waiting = upload(client, token).json()

    with_policy(site, "asked")

    with django_capture_on_commit_callbacks(execute=True):
        newer = upload(client, token).json()

    older = Deploy.objects.get(pk=waiting["id"])

    assert older.state == Deploy.State.SUPERSEDED
    assert older.message == (
        f"Deploy {newer['id']} came after it and took its place before it was approved. "
        "Release r2 was left held, out of traffic."
    )
    assert Deploy.objects.get(pk=newer["id"]).state == Deploy.State.SERVING


@pytest.mark.parametrize(
    ("query", "says"),
    [
        ("&commit=abcdef1234567&dirty=true", "this tree has uncommitted changes"),
        ("&dirty=false", "does not say which commit it is"),
        ("&commit=abcdef1234567", "does not say which commit it is"),
    ],
)
def test_a_site_that_takes_committed_code_alone_refuses_the_rest_before_reading_it(
    client: Client, site: Site, token: str, query: str, says: str
) -> None:
    with_policy(site, committed_only=True)
    refused = upload(client, token, query)

    assert refused.status_code == 400
    assert says in refused.json()["error"]["message"]
    assert site.deploys.count() == 1


def test_a_commit_as_it_stands_is_taken_where_committed_code_alone_is(
    client: Client, site: Site, next_release: HelperClient, token: str
) -> None:
    with_policy(site, committed_only=True)

    assert upload(client, token, COMMITTED).status_code == 202


def test_the_hello_site_is_not_held_to_the_policy(
    site: Site, member: User, next_release: HelperClient, django_capture_on_commit_callbacks: Any
) -> None:
    with_policy(site, "approval", committed_only=True)

    with django_capture_on_commit_callbacks(execute=True):
        deploy = services.redeploy_hello(site, member)

    deploy.refresh_from_db()

    assert (deploy.needs_approval, deploy.policy) == (False, "")
    assert deploy.state == Deploy.State.SERVING


def test_the_policy_is_read_and_set_through_the_api_and_recorded(
    client: Client, site: Site, member: User, token: str
) -> None:
    assert get(client, token, "/policy").json()["policy"] == {
        "traffic": "asked",
        "committed_only": False,
    }

    set_ = post(client, token, "/policy", {"traffic": "approval", "committed_only": True})

    assert set_.status_code == 200
    assert set_.json()["policy"] == {"traffic": "approval", "committed_only": True}
    assert get(client, token, "").json()["policy"]["traffic"] == "approval"

    # What is left out is kept.

    kept = post(client, token, "/policy", {"committed_only": False}).json()["policy"]

    assert kept == {"traffic": "approval", "committed_only": False}

    entry = AuditEntry.objects.filter(action="policy").latest("id")

    assert entry.actor == member
    assert entry.message == "Deploys move traffic only once a member approves."

    assert post(client, token, "/policy", {"traffic": "sometimes"}).status_code == 400
    assert post(client, token, "/policy", {"committed_only": "yes"}).status_code == 400


def test_a_deploy_token_does_not_set_the_policy(client: Client, site: Site, member: User) -> None:
    secret = tokens.make_deploy(site, "ci", None, member)[1]

    assert post(client, secret, "/policy", {"traffic": "asked"}).status_code == 403


def test_the_page_sets_the_policy_and_offers_approval_of_a_deploy_that_waits(
    client: Client,
    site: Site,
    member: User,
    next_release: HelperClient,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    client.force_login(member)
    page = "/sites/alice/blog/"

    client.post(f"{page}policy/", {"traffic": "approval", "committed_only": "1"})
    site.refresh_from_db()

    assert (site.traffic_policy, site.committed_only) == (Site.Traffic.APPROVAL, True)

    # The hub's own tree may have changes, so the directory below is taken
    # whatever its state.

    with_policy(site, "approval")

    with django_capture_on_commit_callbacks(execute=True):
        deploy = services.deploy_directory(site, settings.HELLO_SITE_DIR, None)

    shown = client.get(page).content.decode()

    assert f"{page}deploys/{deploy.pk}/approve/" in shown
    assert "Waiting for a member" in shown

    ready(next_release)

    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{page}deploys/{deploy.pk}/approve/")

    assert Deploy.objects.get(pk=deploy.pk).state == Deploy.State.SERVING
    tape.where(label="HelperClient.promote").assert_once()


def test_an_older_deploy_approved_after_a_newer_one_is_queued_gives_way(
    site: Site, member: User, next_release: HelperClient, django_capture_on_commit_callbacks: Any
) -> None:
    with_policy(site, "approval")

    with django_capture_on_commit_callbacks(execute=True):
        older = services.deploy_directory(site, settings.HELLO_SITE_DIR, None)

    newer = Deploy.objects.create(site=site, sha256="0" * 64)
    services.approve_deploy(site, older.pk, member)
    tasks.run_deploy.call(older.pk)
    older.refresh_from_db()

    assert older.state == Deploy.State.SUPERSEDED
    assert f"Deploy {newer.pk} came after it" in older.message

    with pytest.raises(ActionRefused):
        services.approve_deploy(site, older.pk, member)
