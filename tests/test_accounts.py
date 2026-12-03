"""A person's own account, and the pages on which an admin makes and disables accounts."""

import pytest
from django.test import Client
from wrapture import Tape

from hub.accounts import services
from hub.accounts.models import User
from hub.hosting.models import AuditEntry


def test_a_person_sees_their_own_account(client: Client, member: User) -> None:
    client.force_login(member)

    page = client.get("/account/").text

    assert "Change your password" in page
    assert "The account is in no group." in page
    assert "The hub&#x27;s settings" in page


def test_a_person_changes_their_own_password_and_stays_signed_in(
    client: Client, member: User, tape: Tape
) -> None:
    client.force_login(member)

    response = client.post(
        "/account/password/",
        {
            "old_password": "correct horse",
            "new_password1": "tr0ub4dor & three",
            "new_password2": "tr0ub4dor & three",
        },
        follow=True,
    )

    assert "Your password is changed." in response.text
    assert client.get("/account/").status_code == 200

    member.refresh_from_db()

    assert member.check_password("tr0ub4dor & three")
    tape.where(label="accounts.change_password").assert_once()

    entry = AuditEntry.objects.get(action="password-change")

    assert (entry.actor, entry.rule, entry.subject) == (member, "self", "account alice")


def test_a_password_is_not_changed_without_the_old_one(client: Client, member: User) -> None:
    client.force_login(member)

    response = client.post(
        "/account/password/",
        {
            "old_password": "a guess",
            "new_password1": "tr0ub4dor & three",
            "new_password2": "tr0ub4dor & three",
        },
    )

    assert response.status_code == 200
    assert "old password was entered incorrectly" in response.text

    member.refresh_from_db()

    assert member.check_password("correct horse")


def test_changing_a_password_signs_the_person_out_everywhere_else(
    client: Client, member: User
) -> None:
    elsewhere = Client()
    elsewhere.force_login(member)
    client.force_login(member)

    client.post(
        "/account/password/",
        {
            "old_password": "correct horse",
            "new_password1": "tr0ub4dor & three",
            "new_password2": "tr0ub4dor & three",
        },
    )

    assert elsewhere.get("/account/").status_code == 302


def test_only_a_platform_admin_sees_the_accounts(client: Client, member: User, admin: User) -> None:
    client.force_login(member)

    assert client.get("/accounts/").status_code == 403
    assert client.get("/accounts/root/").status_code == 403
    assert client.post("/accounts/root/active/", {"active": "0"}).status_code == 403
    assert client.get("/audit/").status_code == 403
    assert "Accounts" not in client.get("/").text

    client.force_login(admin)

    page = client.get("/accounts/").text

    assert '<a href="/accounts/alice/">alice</a>' in page
    assert 'href="/accounts/"' in client.get("/").text


def test_an_admin_makes_an_account_that_can_sign_in(
    client: Client, admin: User, tape: Tape
) -> None:
    client.force_login(admin)

    response = client.post(
        "/accounts/", {"username": "bob", "password": "a long pass phrase"}, follow=True
    )

    assert "The account bob is made." in response.text
    tape.where(label="accounts.create").assert_once()

    made = User.objects.get(username="bob")

    assert (made.is_superuser, made.is_staff) == (False, False)
    assert Client().login(username="bob", password="a long pass phrase")

    entry = AuditEntry.objects.get(action="account-create")

    assert (entry.actor, entry.rule, entry.subject) == (admin, "platform-admin", "account bob")
    assert entry.site is None


def test_an_account_is_not_made_with_a_weak_password_or_a_taken_name(
    client: Client, admin: User, member: User
) -> None:
    client.force_login(admin)

    weak = client.post("/accounts/", {"username": "bob", "password": "bob"})
    taken = client.post("/accounts/", {"username": "alice", "password": "a long pass phrase"})

    assert "too short" in weak.text
    assert "already exists" in taken.text
    assert not User.objects.filter(username="bob").exists()


def test_the_service_makes_no_account_for_someone_who_is_not_an_admin(member: User) -> None:
    with pytest.raises(services.NotPermitted):
        services.create_account("bob", "a long pass phrase", actor=member)

    assert not User.objects.filter(username="bob").exists()


def test_disabling_an_account_ends_its_sessions_and_enabling_it_lets_it_back(
    client: Client, admin: User, member: User
) -> None:
    theirs = Client()
    theirs.force_login(member)
    client.force_login(admin)

    response = client.post("/accounts/alice/active/", {"active": "0"}, follow=True)

    assert "alice is disabled." in response.text
    assert theirs.get("/").status_code == 302
    assert not Client().login(username="alice", password="correct horse")
    assert AuditEntry.objects.get(action="account-disable").subject == "account alice"

    client.post("/accounts/alice/active/", {"active": "1"})

    assert Client().login(username="alice", password="correct horse")


def test_an_admin_cannot_disable_or_demote_the_account_they_are_signed_in_with(
    client: Client, admin: User
) -> None:
    client.force_login(admin)

    disabled = client.post("/accounts/root/active/", {"active": "0"}, follow=True)
    demoted = client.post("/accounts/root/platform-admin/", {"on": "0"}, follow=True)

    assert "You cannot disable the account you are signed in with." in disabled.text
    assert "You cannot change the rights" in demoted.text

    admin.refresh_from_db()

    assert admin.is_platform_admin


def test_an_admin_makes_another_account_a_platform_admin(
    client: Client, admin: User, member: User
) -> None:
    client.force_login(admin)

    client.post("/accounts/alice/platform-admin/", {"on": "1"})
    member.refresh_from_db()

    assert member.is_platform_admin

    client.post("/accounts/alice/platform-admin/", {"on": "0"})
    member.refresh_from_db()

    assert not member.is_platform_admin


def test_an_admin_gives_an_account_a_new_password(
    client: Client, admin: User, member: User
) -> None:
    theirs = Client()
    theirs.force_login(member)
    client.force_login(admin)

    response = client.post(
        "/accounts/alice/password/", {"password": "a new pass phrase"}, follow=True
    )

    assert "alice has a new password." in response.text
    assert theirs.get("/").status_code == 302
    assert Client().login(username="alice", password="a new pass phrase")

    # The entry says that it was done and by whom, and never the password.

    entry = AuditEntry.objects.get(action="password-reset")

    assert entry.actor == admin
    assert "pass phrase" not in f"{entry.detail}{entry.message}{entry.calls}"


def test_the_audit_log_lists_what_was_done_to_accounts_and_sites(
    client: Client, admin: User, member: User
) -> None:
    client.force_login(admin)
    client.post("/accounts/alice/active/", {"active": "0"})

    page = client.get("/audit/").text

    assert "account alice" in page
    assert "account-disable" in page
    assert "as platform admin" in page
