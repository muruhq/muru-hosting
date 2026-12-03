"""The tokens that reach the hub's API (specification section 5.9).

A token is made here, shown once to whoever made it and kept as a digest.
A personal token is made by a person for themselves; a deploy token is made
for one site by someone who may deploy to it. Every making and revoking is
an action like any other: checked here, traced and written to the audit
log.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from hub.accounts.models import User
from hub.hosting import audit, callers, services
from hub.hosting.models import AuditEntry, Site, Token
from hub.refusals import ActionRefused, NotPermitted
from hub.tracing import observed

Rule = AuditEntry.Rule

# How each kind of token starts, so that one found where it should not be
# can be told for what it is.

PREFIXES = {Token.Kind.PERSONAL: "mhp_", Token.Kind.DEPLOY: "mhd_"}

# How long a token may last, in days. A personal token always expires; a
# deploy token may be made to last until it is revoked.

MAX_DAYS = 366

# How often a token's last use is written down, at most.

USE_NOTED_EVERY = timedelta(minutes=1)


def digest_of(secret: str) -> str:
    """Return what the hub keeps of a token: its SHA-256.

    A token is 32 random bytes, so a plain digest is enough: there is
    nothing to guess, as there is with a password.
    """

    return hashlib.sha256(secret.encode()).hexdigest()


def _check(name: str, days: int | None, minutes: int | None = None) -> str:
    """Refuse a name or a life a token cannot have, and return the name as it is kept."""

    name = name.strip()

    if not name or len(name) > 80:
        raise ActionRefused("Give the token a name of up to 80 characters, saying what it is for.")

    if days is not None and not 1 <= days <= MAX_DAYS:
        raise ActionRefused(f"A token lasts between 1 and {MAX_DAYS} days.")

    if minutes is not None and not 1 <= minutes <= MAX_DAYS * 24 * 60:
        raise ActionRefused("A token lasts at least a minute.")

    return name


def _make(
    kind: Token.Kind,
    name: str,
    days: int | None,
    minutes: int | None = None,
    **fields: object,
) -> tuple[Token, str]:
    """Make a token and return it with the secret, which is kept nowhere.

    It lasts the days given, or the minutes where those are given instead,
    or with neither until it is revoked.
    """

    name = _check(name, days, minutes)
    lasts: timedelta | None = None

    if minutes is not None:
        lasts = timedelta(minutes=minutes)
    elif days is not None:
        lasts = timedelta(days=days)

    secret = PREFIXES[kind] + secrets.token_urlsafe(32)

    token = Token.objects.create(
        kind=kind,
        name=name,
        prefix=secret[:10],
        digest=digest_of(secret),
        expires_at=timezone.now() + lasts if lasts is not None else None,
        **fields,
    )

    return token, secret


def _no_token() -> None:
    """Refuse a request that came with a token: tokens are made and revoked by people."""

    if callers.token() is not None:
        raise NotPermitted("A token cannot make or revoke tokens.")


def check_personal(user: User, name: str, days: int, sites: list[str] | None = None) -> list[Site]:
    """Refuse a personal token that could not be made, and return the sites it is narrowed to.

    It is what `make_personal` checks, for whoever must know before the
    token is made, as when a person agrees to a token a tool takes later.
    """

    _no_token()

    if not user.is_active:
        raise NotPermitted("A disabled account has no tokens.")

    _check(name, days)
    narrowed: list[Site] = []

    for slug in sites or []:
        owner, _, site_name = slug.partition("/")
        found = (
            services.sites_visible_to(user).filter(owner__username=owner, name=site_name).first()
        )

        if found is None:
            raise ActionRefused(f"There is no site {slug} that you can see.")

        narrowed.append(found)

    return narrowed


@observed(label="tokens.make_personal", capture="none")
def make_personal(
    user: User,
    name: str,
    days: int,
    read_only: bool = False,
    sites: list[str] | None = None,
) -> tuple[Token, str]:
    """Make a personal token for a person, and return it with its secret.

    With `sites`, each given as OWNER/NAME, the token reaches those sites
    alone, and they must be sites the person can see. It never reaches more
    than the person does at the moment it is used.
    """

    narrowed = check_personal(user, name, days, sites)

    token, secret = _make(
        Token.Kind.PERSONAL,
        name,
        days,
        user=user,
        read_only=read_only,
        all_sites=not narrowed,
    )
    token.sites.set(narrowed)

    reach = ", ".join(site.slug for site in narrowed) or "every site"
    audit.record(
        actor=user,
        rule=Rule.SELF,
        action="token-create",
        subject=f"account {user.username}",
        detail=f"{token.name}: {'reads' if read_only else 'reads and changes'} {reach}"[:255],
    )

    return token, secret


@observed(label="tokens.make_deploy", capture="none")
def make_deploy(
    site: Site,
    name: str,
    days: int | None,
    actor: User | None = None,
    minutes: int | None = None,
) -> tuple[Token, str]:
    """Make a deploy token for a site, and return it with its secret.

    Whoever may deploy to the site may make one. It deploys to that site and
    follows the deploy, and does nothing else. With `minutes` it lasts that
    long, for a token made to be used once.
    """

    _no_token()
    rule = services.admit_operator(site, actor)
    token, secret = _make(Token.Kind.DEPLOY, name, days, minutes, user=actor, site=site)

    audit.record(
        actor=actor,
        rule=rule,
        action="token-create",
        subject=site.slug,
        site=site,
        detail=f"deploy token {token.name}",
    )

    return token, secret


@observed(label="tokens.revoke")
def revoke(token: Token, actor: User | None = None) -> str:
    """End a token, which then reaches nothing.

    A person revokes their own, whoever may deploy to a site revokes its
    deploy tokens, and a platform admin revokes any.
    """

    _no_token()

    if token.kind == Token.Kind.DEPLOY and token.site is not None:
        rule = services.admit_operator(token.site, actor)
        subject, site = token.site.slug, token.site
    elif actor is None:
        rule, subject, site = Rule.MACHINE, _owner_of(token), None
    elif token.user_id == actor.pk:
        rule, subject, site = Rule.SELF, _owner_of(token), None
    elif actor.is_platform_admin:
        rule, subject, site = Rule.PLATFORM_ADMIN, _owner_of(token), None
    else:
        raise NotPermitted("Only its own person or a platform admin revokes a personal token.")

    if token.revoked_at is None:
        token.revoked_at = timezone.now()
        token.save(update_fields=["revoked_at"])

    audit.record(
        actor=actor,
        rule=rule,
        action="token-revoke",
        subject=subject,
        site=site,
        detail=f"{token.get_kind_display().lower()} token {token.name}",
    )

    return f"The token {token.name} is revoked."


def _owner_of(token: Token) -> str:
    """Name the account a personal token is of, as an audit entry's subject."""

    return f"account {token.user.username}" if token.user is not None else "a token"


def authenticate(secret: str) -> Token | None:
    """Find the token a request came with, or None where it reaches nothing.

    A token that is revoked or past its time reaches nothing, and neither
    does a personal token of an account that is disabled, which is how
    disabling an account ends its tokens at once.
    """

    if not secret.startswith(tuple(PREFIXES.values())):
        return None

    token = (
        Token.objects.select_related("user", "site", "site__owner")
        .filter(digest=digest_of(secret))
        .first()
    )

    if token is None or not token.live:
        return None

    if token.kind == Token.Kind.PERSONAL and (token.user is None or not token.user.is_active):
        return None

    if token.kind == Token.Kind.DEPLOY and token.site is None:
        return None

    now = timezone.now()

    if token.last_used_at is None or now - token.last_used_at > USE_NOTED_EVERY:
        token.last_used_at = now
        token.save(update_fields=["last_used_at"])

    return token


def personal_tokens_of(user: User) -> list[Token]:
    """List a person's personal tokens that still work, newest first."""

    return [
        token
        for token in Token.objects.filter(kind=Token.Kind.PERSONAL, user=user).prefetch_related(
            "sites__owner"
        )
        if token.live
    ]


def deploy_tokens_of(site: Site) -> list[Token]:
    """List a site's deploy tokens that still work, newest first."""

    return [
        token
        for token in Token.objects.filter(kind=Token.Kind.DEPLOY, site=site).select_related("user")
        if token.live
    ]
