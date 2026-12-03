"""What an account may have: from the hub's settings, then its groups, then the account."""

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from hub.accounts import services as accounts
from hub.accounts.entitlements import entitlements_of
from hub.accounts.models import Group, GroupMembership, User
from hub.hosting import services
from hub.hosting.helper import HelperClient
from hub.hosting.models import AuditEntry, Site


def _source(user: User, name: str) -> tuple[object, str]:
    """Find one entitlement of an account: its value, and the level that set it."""

    row = next(row for row in entitlements_of(user).rows if row.field.name == name)

    return row.value, row.source


def test_an_account_has_the_hubs_defaults_until_something_says_otherwise(member: User) -> None:
    has = entitlements_of(member)

    assert (has.max_sites, has.creates_sites, has.removes_sites) == (1, False, False)
    assert (has.plan, has.max_domains, has.mcp_access) == ("", 0, False)
    assert _source(member, "max_sites") == (1, "the hub's settings")


def test_the_defaults_are_the_hubs_settings(member: User, settings: Settings) -> None:
    settings.HUB_ENTITLEMENTS = settings.HUB_ENTITLEMENTS | {"max_sites": 4}

    assert entitlements_of(member).max_sites == 4


def test_a_group_overrides_the_settings_and_the_account_overrides_the_group(member: User) -> None:
    course = Group.objects.create(name="cs101", max_sites=2, plan="small", mcp_access=True)
    GroupMembership.objects.create(group=course, user=member)

    assert _source(member, "max_sites") == (2, "the group cs101")
    assert _source(member, "plan") == ("small", "the group cs101")
    assert _source(member, "max_domains") == (0, "the hub's settings")

    member.max_sites = 5
    member.mcp_access = False
    member.save()

    assert _source(member, "max_sites") == (5, "the account")
    assert _source(member, "mcp_access") == (False, "the account")
    assert _source(member, "plan") == ("small", "the group cs101")


def test_an_account_in_several_groups_has_the_most_any_of_them_gives(member: User) -> None:
    for name, sites, creates in [("cs101", 2, None), ("staff", 6, True), ("tutors", None, False)]:
        group = Group.objects.create(name=name, max_sites=sites, creates_sites=creates)
        GroupMembership.objects.create(group=group, user=member)

    assert _source(member, "max_sites") == (6, "the group staff")
    assert _source(member, "creates_sites") == (True, "the group staff")


def test_an_admin_sets_an_accounts_entitlements_on_its_page(
    client: Client, admin: User, member: User
) -> None:
    client.force_login(admin)

    response = client.post(
        "/accounts/alice/entitlements/",
        {
            "max_sites": "3",
            "creates_sites": "on",
            "removes_sites": "",
            "plan": "",
            "mcp_access": "off",
        },
        follow=True,
    )

    assert "The entitlements of alice are set." in response.text

    member.refresh_from_db()

    assert (member.max_sites, member.creates_sites, member.removes_sites) == (3, True, None)
    assert (member.max_domains, member.mcp_access) == (None, False)

    entry = AuditEntry.objects.get(action="entitlements-set")

    assert entry.subject == "account alice"
    assert entry.detail == "max_sites=3, creates_sites=True, mcp_access=False"


def test_an_entitlement_that_is_not_a_number_is_refused(
    client: Client, admin: User, member: User
) -> None:
    client.force_login(admin)

    response = client.post("/accounts/alice/entitlements/", {"max_sites": "lots"}, follow=True)

    assert "Give sites as a whole number." in response.text

    member.refresh_from_db()

    assert member.max_sites is None


def test_only_an_admin_sets_entitlements(member: User) -> None:
    with pytest.raises(accounts.NotPermitted):
        accounts.set_account_entitlements(member, {"max_sites": "9"}, member)


def test_a_site_is_refused_beyond_the_number_its_owner_may_have(
    site: Site, member: User, helper: HelperClient
) -> None:
    with pytest.raises(services.ActionRefused, match="alice owns 1 of the 1 sites"):
        services.register_local_site(
            member, "shop", "127.0.0.1:1", "t", "http://127.0.0.1:3/", "/srv/shop"
        )

    # An admin raises the number, and the site is then made.

    accounts.set_account_entitlements(member, {"max_sites": "2"})
    services.register_local_site(
        member, "shop", "127.0.0.1:1", "t", "http://127.0.0.1:3/", "/srv/shop"
    )

    assert Site.objects.filter(owner=member).count() == 2


def test_lowering_the_number_keeps_the_sites_an_account_has_and_refuses_new_ones(
    site: Site, member: User, helper: HelperClient
) -> None:
    accounts.set_account_entitlements(member, {"max_sites": "0"})

    assert Site.objects.filter(owner=member).count() == 1

    with pytest.raises(services.ActionRefused, match="owns 1 of the 0 sites"):
        services.register_local_site(
            member, "shop", "127.0.0.1:1", "t", "http://127.0.0.1:3/", "/srv/shop"
        )
