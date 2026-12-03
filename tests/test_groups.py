"""Groups: their leads and listed members, and the sites their leads read."""

import pytest
from django.test import Client
from wrapture import Tape

from hub.accounts import services as accounts
from hub.accounts.models import Group, GroupMembership, User
from hub.hosting import services
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Site


@pytest.fixture
def course(db: None) -> Group:
    """Make a group."""

    return Group.objects.create(name="cs101", description="Web programming")


@pytest.fixture
def lead(course: Group) -> User:
    """Make an account that leads the group."""

    account = User.objects.create_user("lena", password="correct horse")
    GroupMembership.objects.create(group=course, user=account, lead=True)

    return account


def test_an_admin_makes_a_group_and_lists_its_members_and_leads(
    client: Client, admin: User, member: User, tape: Tape
) -> None:
    client.force_login(admin)

    made = client.post("/groups/", {"name": "cs101", "description": "Web programming"}, follow=True)

    assert "The group cs101 is made." in made.text
    tape.where(label="groups.create").assert_once()

    client.post("/groups/cs101/members/", {"username": "alice"})
    client.post("/groups/cs101/members/", {"username": "root", "lead": "1"})

    listed = {
        membership.user.username: membership.lead
        for membership in GroupMembership.objects.filter(group__name="cs101")
    }

    assert listed == {"alice": False, "root": True}
    assert AuditEntry.objects.filter(action="group-member-set", subject="group cs101").count() == 2


def test_a_group_needs_a_name_fit_for_an_address_that_no_other_group_has(
    client: Client, admin: User, course: Group
) -> None:
    client.force_login(admin)

    assert "lower case" in client.post("/groups/", {"name": "CS 101"}).text
    assert "already exists" in client.post("/groups/", {"name": "cs101"}).text
    assert Group.objects.count() == 1


def test_listing_an_account_that_does_not_exist_is_refused(
    client: Client, admin: User, course: Group
) -> None:
    client.force_login(admin)

    response = client.post("/groups/cs101/members/", {"username": "nobody"}, follow=True)

    assert "There is no account nobody." in response.text


def test_a_lead_sees_the_group_and_lists_and_removes_its_members(
    client: Client, lead: User, member: User, course: Group
) -> None:
    client.force_login(lead)

    assert 'href="/groups/"' in client.get("/").text
    assert "Web programming" in client.get("/groups/cs101/").text

    added = client.post("/groups/cs101/members/", {"username": "alice"}, follow=True)

    assert "alice is a member of the group cs101." in added.text
    assert AuditEntry.objects.get(action="group-member-set").rule == "group-lead"

    removed = client.post("/groups/cs101/members/alice/remove/", follow=True)

    assert "alice is no longer in the group cs101." in removed.text
    assert not GroupMembership.objects.filter(user=member).exists()


def test_a_lead_names_no_leads_and_changes_nothing_else_of_the_group(
    client: Client, lead: User, member: User, course: Group
) -> None:
    client.force_login(lead)

    assert (
        client.post("/groups/cs101/members/", {"username": "alice", "lead": "1"}).status_code == 403
    )
    assert client.post("/groups/cs101/members/lena/remove/").status_code == 403
    assert client.post("/groups/cs101/entitlements/", {"max_sites": "9"}).status_code == 403
    assert client.post("/groups/cs101/remove/").status_code == 403
    assert client.post("/groups/", {"name": "another"}).status_code == 403

    course.refresh_from_db()

    assert course.max_sites is None
    assert not GroupMembership.objects.filter(user=member).exists()


def test_a_group_is_not_there_for_someone_who_neither_leads_it_nor_is_an_admin(
    client: Client, member: User, course: Group
) -> None:
    GroupMembership.objects.create(group=course, user=member)
    client.force_login(member)

    assert client.get("/groups/").status_code == 403
    assert client.get("/groups/cs101/").status_code == 404
    assert client.post("/groups/cs101/members/", {"username": "alice"}).status_code == 404
    assert 'href="/groups/"' not in client.get("/").text


def test_a_lead_reads_every_site_in_the_group_and_changes_none(
    client: Client, site: Site, helper: HelperClient, lead: User, course: Group, tape: Tape
) -> None:
    client.force_login(lead)

    assert client.get("/sites/alice/blog/").status_code == 404

    services.set_group(site, "cs101")

    assert list(services.sites_visible_to(lead)) == [site]
    assert not services.may_operate(lead, site)

    page = client.get("/sites/alice/blog/")

    assert page.status_code == 200
    assert "Group lead" in page.text
    assert "Roll back" not in page.text
    assert "Nobody has acted" not in page.text
    assert client.post("/sites/alice/blog/roll-back/").status_code == 403
    assert client.get("/sites/alice/blog/access/").status_code == 403
    tape.where(label="HelperClient.rollback").assert_never()


def test_an_admin_sets_what_a_group_gives_its_members(
    client: Client, admin: User, member: User, course: Group
) -> None:
    GroupMembership.objects.create(group=course, user=member)
    client.force_login(admin)

    response = client.post("/groups/cs101/entitlements/", {"max_sites": "2"}, follow=True)

    assert "The entitlements of the group cs101 are set." in response.text

    client.force_login(member)

    assert "The group cs101" in client.get("/account/").text


def test_removing_a_group_leaves_its_sites_and_its_members_accounts(
    client: Client, site: Site, admin: User, member: User, course: Group
) -> None:
    GroupMembership.objects.create(group=course, user=member)
    services.set_group(site, "cs101")
    client.force_login(admin)

    response = client.post("/groups/cs101/remove/", follow=True)

    assert "The group cs101 is removed." in response.text

    site.refresh_from_db()

    assert site.group is None
    assert User.objects.filter(username="alice").exists()
    assert AuditEntry.objects.get(action="group-remove").subject == "group cs101"


def test_the_service_lists_no_member_for_someone_with_no_right_to(
    member: User, course: Group
) -> None:
    with pytest.raises(accounts.NotPermitted):
        accounts.set_member(course, "alice", actor=member)
