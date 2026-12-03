"""Who sees a site and who may act on it: its owner, its members and viewers, and admins."""

import pytest
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import Group, User
from hub.hosting import services
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Site, SiteMembership

Rule = AuditEntry.Rule


@pytest.fixture
def bob(db: None) -> User:
    """Make a second ordinary account, named on nothing."""

    return User.objects.create_user("bob", password="correct horse")


def test_a_site_is_seen_by_the_accounts_named_on_it(site: Site, bob: User, viewer: User) -> None:
    assert list(services.sites_visible_to(bob)) == []
    assert list(services.sites_visible_to(viewer)) == [site]

    services.set_access(site, "bob", "member")

    assert list(services.sites_visible_to(bob)) == [site]


def test_each_way_of_standing_on_a_site_says_what_may_be_done(
    site: Site, member: User, admin: User, bob: User, viewer: User
) -> None:
    services.set_access(site, "bob", "member")

    assert services.roles_on(member, site) == [Rule.SITE_OWNER]
    assert services.roles_on(bob, site) == [Rule.SITE_MEMBER]
    assert services.roles_on(viewer, site) == [Rule.SITE_VIEWER]
    assert services.roles_on(admin, site) == [Rule.PLATFORM_ADMIN]

    assert [services.may_operate(who, site) for who in (member, bob, viewer, admin)] == [
        True,
        True,
        False,
        True,
    ]
    assert [services.may_manage_access(who, site) for who in (member, bob, viewer, admin)] == [
        True,
        False,
        False,
        True,
    ]


def test_a_disabled_account_stands_on_nothing(site: Site, member: User) -> None:
    member.is_active = False
    member.save()

    assert services.roles_on(member, site) == []
    assert list(services.sites_visible_to(member)) == []


def test_a_member_acts_on_the_site_and_the_entry_says_by_what_right(
    client: Client, site: Site, helper: HelperClient, bob: User, tape: Tape
) -> None:
    helper.rollback.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]
    services.set_access(site, "bob", "member")
    client.force_login(bob)

    response = client.post("/sites/alice/blog/roll-back/", follow=True)

    assert "Traffic is going back to release r1." in response.text
    assert "as site member" in response.text

    entry = AuditEntry.objects.get(action="roll-back")

    assert (entry.actor, entry.rule) == (bob, Rule.SITE_MEMBER)


def test_a_viewer_reads_the_site_and_is_offered_no_action(
    client: Client, site: Site, helper: HelperClient, viewer: User
) -> None:
    helper.app.returns(  # type: ignore[attr-defined]
        admin_pb2.App(name="site", current_release="r2", previous_release="r1")
    )
    client.force_login(viewer)

    page = client.get("/sites/alice/blog/").text

    assert "Site viewer" in page
    assert "Roll back" not in page
    assert "Deploy the hello site again" not in page
    assert "Who is on the site" not in page
    assert client.get("/sites/alice/blog/live/").status_code == 200


def test_the_service_refuses_an_action_whatever_page_asked(
    site: Site, helper: HelperClient, viewer: User, bob: User, tape: Tape
) -> None:
    for action in (
        lambda who: services.roll_back(site, who),
        lambda who: services.promote(site, "r1", who),
        lambda who: services.restart(site, who),
        lambda who: services.cancel_restart(site, who),
        lambda who: services.set_maintenance(site, True, who),
        lambda who: services.start_rollout(site, "r2", "10", 60, 20, who),
        lambda who: services.control_rollout(site, "abort", who),
        lambda who: services.run_command(site, "migrate", {}, who),
        lambda who: services.stop_command_run(site, 7, who),
        lambda who: services.redeploy_hello(site, who),
        lambda who: services.set_access(site, "bob", "member", who),
        lambda who: services.set_group(site, "", who),
    ):
        for who in (viewer, bob):
            with pytest.raises(services.NotPermitted):
                action(who)

    assert not AuditEntry.objects.exclude(action="create").exists()
    tape.where(label="HelperClient.rollback").assert_never()
    tape.where(label="HelperClient.run_command").assert_never()


def test_an_admin_acting_on_their_own_site_is_recorded_as_its_owner(
    admin: User, helper: HelperClient, django_capture_on_commit_callbacks: object
) -> None:
    helper.rollback.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        own = services.register_local_site(
            admin, "status", "127.0.0.1:1", "t", "http://127.0.0.1:3/", "/s"
        )

    services.roll_back(own, admin)

    assert AuditEntry.objects.get(action="roll-back").rule == Rule.SITE_OWNER


def test_the_owner_names_members_and_viewers_on_the_sites_access_page(
    client: Client, site: Site, member: User, bob: User, tape: Tape
) -> None:
    client.force_login(member)

    assert "Who is on the site" in client.get("/sites/alice/blog/").text

    named = client.post(
        "/sites/alice/blog/access/set/", {"username": "bob", "role": "viewer"}, follow=True
    )

    assert "bob is a viewer of alice/blog." in named.text
    tape.where(label="sites.set_access").assert_once()

    # Naming the account again changes what it is on the site.

    client.post("/sites/alice/blog/access/set/", {"username": "bob", "role": "member"})

    assert SiteMembership.objects.get(site=site, user=bob).role == "member"

    removed = client.post("/sites/alice/blog/access/bob/remove/", follow=True)

    assert "bob is no longer named on alice/blog." in removed.text
    assert not SiteMembership.objects.exists()

    entries = AuditEntry.objects.filter(action__startswith="access-")

    assert {entry.rule for entry in entries} == {Rule.SITE_OWNER}
    assert [entry.detail for entry in entries.order_by("id")] == [
        "bob as viewer",
        "bob as member",
        "bob",
    ]


def test_naming_the_owner_or_nobody_on_a_site_is_refused(
    client: Client, site: Site, member: User
) -> None:
    client.force_login(member)

    owner = client.post(
        "/sites/alice/blog/access/set/", {"username": "alice", "role": "member"}, follow=True
    )
    nobody = client.post(
        "/sites/alice/blog/access/set/", {"username": "carol", "role": "member"}, follow=True
    )
    role = client.post(
        "/sites/alice/blog/access/set/", {"username": "alice", "role": "owner"}, follow=True
    )

    assert "alice owns the site" in owner.text
    assert "There is no account carol." in nobody.text
    assert "as a member or as a viewer" in role.text
    assert not SiteMembership.objects.exists()


def test_a_member_does_not_say_who_else_is_on_the_site(
    client: Client, site: Site, bob: User
) -> None:
    services.set_access(site, "bob", "member")
    client.force_login(bob)

    assert client.get("/sites/alice/blog/access/").status_code == 403
    assert (
        client.post(
            "/sites/alice/blog/access/set/", {"username": "bob", "role": "viewer"}
        ).status_code
        == 403
    )
    assert client.post("/sites/alice/blog/access/bob/remove/").status_code == 403
    assert SiteMembership.objects.get(user=bob).role == "member"


def test_only_an_admin_puts_a_site_in_a_group(
    client: Client, site: Site, member: User, admin: User
) -> None:
    Group.objects.create(name="cs101")
    client.force_login(member)

    assert "Set the group" not in client.get("/sites/alice/blog/access/").text
    assert client.post("/sites/alice/blog/access/group/", {"group": "cs101"}).status_code == 403

    client.force_login(admin)

    response = client.post("/sites/alice/blog/access/group/", {"group": "cs101"}, follow=True)

    assert "alice/blog is in the group cs101." in response.text

    missing = client.post("/sites/alice/blog/access/group/", {"group": "cs999"}, follow=True)

    assert "There is no group cs999." in missing.text

    site.refresh_from_db()

    assert site.group is not None and site.group.name == "cs101"
