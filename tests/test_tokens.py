"""Tokens: made by a person or for a site, shown once, kept as a digest, and revoked."""

from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone

from hub.accounts.models import User
from hub.hosting import callers, services, tokens
from hub.hosting.models import AuditEntry, Site, Token

Rule = AuditEntry.Rule


@pytest.fixture
def bob(db: None) -> User:
    """Make a second ordinary account, named on nothing."""

    return User.objects.create_user("bob", password="correct horse")


def test_a_token_is_kept_as_a_digest_and_found_by_its_secret(member: User) -> None:
    token, secret = tokens.make_personal(member, "laptop", 30)

    assert secret.startswith("mhp_")
    assert secret not in {token.digest, token.prefix}
    assert token.prefix == secret[:10]
    assert tokens.authenticate(secret) == token
    assert tokens.authenticate(secret + "x") is None
    assert tokens.authenticate("") is None


def test_a_token_that_is_revoked_or_past_its_time_reaches_nothing(member: User) -> None:
    token, secret = tokens.make_personal(member, "laptop", 30)
    other, expiring = tokens.make_personal(member, "old", 1)

    tokens.revoke(token, member)
    Token.objects.filter(pk=other.pk).update(expires_at=timezone.now() - timedelta(seconds=1))

    assert tokens.authenticate(secret) is None
    assert tokens.authenticate(expiring) is None
    assert tokens.personal_tokens_of(member) == []


def test_disabling_an_account_ends_its_tokens(member: User) -> None:
    _, secret = tokens.make_personal(member, "laptop", 30)

    member.is_active = False
    member.save()

    assert tokens.authenticate(secret) is None


def test_a_token_needs_a_name_and_a_time_it_ends(member: User) -> None:
    with pytest.raises(services.ActionRefused, match="name"):
        tokens.make_personal(member, " ", 30)

    with pytest.raises(services.ActionRefused, match="between 1 and 366"):
        tokens.make_personal(member, "laptop", 0)


def test_a_personal_token_is_narrowed_only_to_sites_its_person_sees(
    site: Site, member: User, bob: User
) -> None:
    token, _ = tokens.make_personal(member, "blog only", 30, sites=["alice/blog"])

    assert not token.all_sites
    assert list(token.sites.all()) == [site]

    with pytest.raises(services.ActionRefused, match="no site alice/blog that you can see"):
        tokens.make_personal(bob, "not mine", 30, sites=["alice/blog"])


def test_a_narrowed_token_does_not_come_to_reach_everything_when_its_site_goes(
    site: Site, member: User
) -> None:
    token, _ = tokens.make_personal(member, "blog only", 30, sites=["alice/blog"])
    other = Site.objects.create(owner=member, name="shop")

    assert token.covers(site)
    assert not token.covers(other)

    site.delete()

    assert not token.covers(other)


def test_whoever_may_deploy_to_a_site_makes_its_deploy_tokens(
    site: Site, member: User, viewer: User
) -> None:
    token, secret = tokens.make_deploy(site, "ci", None, member)

    assert secret.startswith("mhd_")
    assert (token.site, token.expires_at) == (site, None)
    assert tokens.deploy_tokens_of(site) == [token]

    entry = AuditEntry.objects.filter(action="token-create").get()
    assert (entry.site, entry.actor, entry.rule) == (site, member, Rule.SITE_OWNER)
    assert secret not in entry.detail

    with pytest.raises(services.NotPermitted):
        tokens.make_deploy(site, "mine", None, viewer)


def test_a_token_is_revoked_by_its_person_a_sites_members_or_an_admin(
    site: Site, member: User, admin: User, bob: User
) -> None:
    personal, _ = tokens.make_personal(member, "laptop", 30)
    deploy, _ = tokens.make_deploy(site, "ci", None, member)

    with pytest.raises(services.NotPermitted):
        tokens.revoke(personal, bob)

    with pytest.raises(services.NotPermitted):
        tokens.revoke(deploy, bob)

    tokens.revoke(personal, admin)
    tokens.revoke(deploy, member)

    assert not personal.live
    assert not deploy.live
    assert [entry.rule for entry in AuditEntry.objects.filter(action="token-revoke")] == [
        Rule.SITE_OWNER,
        Rule.PLATFORM_ADMIN,
    ]


def test_a_token_cannot_make_or_revoke_tokens(site: Site, member: User) -> None:
    token, _ = tokens.make_personal(member, "laptop", 30)

    with callers.acting(callers.Caller(AuditEntry.Via.API, token)):
        with pytest.raises(services.NotPermitted):
            tokens.make_personal(member, "another", 30)

        with pytest.raises(services.NotPermitted):
            tokens.make_deploy(site, "ci", None, member)

        with pytest.raises(services.NotPermitted):
            tokens.revoke(token, member)


def test_the_account_page_shows_a_new_token_once(client: Client, member: User) -> None:
    client.force_login(member)

    made = client.post("/account/tokens/", {"name": "laptop", "days": "30", "read_only": "1"})
    token = Token.objects.get()

    assert made.status_code == 200
    assert token.read_only
    assert "Copy it now" in made.content.decode()
    assert token.prefix in made.content.decode()

    again = client.get("/account/").content.decode()

    assert "Copy it now" not in again
    assert "laptop" in again
    assert "Reads every site" in " ".join(again.split())


def test_the_account_page_says_why_a_token_was_not_made(client: Client, member: User) -> None:
    client.force_login(member)

    page = client.post("/account/tokens/", {"name": "laptop", "days": "soon"}).content.decode()

    assert "as a whole number" in page
    assert not Token.objects.exists()


def test_a_token_is_revoked_from_the_page_it_is_listed_on(
    client: Client, member: User, bob: User
) -> None:
    token, _ = tokens.make_personal(member, "laptop", 30)

    client.force_login(bob)
    assert client.post(f"/tokens/{token.pk}/revoke/").status_code == 404

    client.force_login(member)
    response = client.post(f"/tokens/{token.pk}/revoke/", {"next": "/account/"})
    token.refresh_from_db()

    assert response["Location"] == "/account/"
    assert token.revoked_at is not None


def test_an_admin_sees_and_revokes_an_accounts_tokens(
    client: Client, member: User, admin: User
) -> None:
    token, _ = tokens.make_personal(member, "laptop", 30)
    client.force_login(admin)

    assert "laptop" in client.get("/accounts/alice/").content.decode()

    client.post(f"/tokens/{token.pk}/revoke/", {"next": "//elsewhere.example/"})
    token.refresh_from_db()

    assert token.revoked_at is not None


def test_a_sites_deploy_tokens_page_is_for_those_who_may_deploy(
    client: Client, site: Site, member: User, viewer: User
) -> None:
    client.force_login(viewer)
    assert client.get("/sites/alice/blog/tokens/").status_code == 403

    client.force_login(member)
    made = client.post("/sites/alice/blog/tokens/", {"name": "ci", "days": ""}).content.decode()
    token = Token.objects.get()

    assert (token.kind, token.site, token.user) == (Token.Kind.DEPLOY, site, member)
    assert "Copy it now" in made
    assert "Deploys to alice/blog" in made
    assert "Deploy tokens" in client.get("/sites/alice/blog/live/").content.decode()


def test_the_deploy_token_command_prints_a_token_for_the_site(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    call_command("deploy_token", "alice/blog", "--name", "just deploy")
    secret = capsys.readouterr().out.strip()
    token = tokens.authenticate(secret)

    assert token is not None
    assert (token.kind, token.site, token.user) == (Token.Kind.DEPLOY, site, None)
    assert AuditEntry.objects.filter(action="token-create").get().rule == Rule.MACHINE

    with pytest.raises(CommandError, match="no site alice/shop"):
        call_command("deploy_token", "alice/shop")
