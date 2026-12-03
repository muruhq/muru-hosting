"""Signing a command line tool in through a browser (specification section 16.4).

The device authorisation flow, as RFC 8628 has it. The tool asks to be
signed in and is given two codes: a device code it keeps and asks with, and
a short user code it shows. The person opens the hub's page, signed in as
for any page, confirms the user code and says what the token is to be. The
tool, which has been asking meanwhile, is then given a personal token, made
at that moment and kept nowhere but as its digest.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from hub.accounts.models import User
from hub.hosting import audit, callers, tokens
from hub.hosting.models import AuditEntry, DeviceGrant, Token
from hub.refusals import ActionRefused, NotPermitted
from hub.tracing import observed

Rule = AuditEntry.Rule

# How long a person has to answer, and how often the tool is told to ask.

LIFE = timedelta(minutes=10)
INTERVAL = 2

# What a user code is written in: letters that are not mistaken for each
# other or for digits when read from a terminal and typed into a page.

ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"

# How many requests may wait for an answer at once. Asking needs no token,
# so there has to be an end to how many are kept.

MAX_WAITING = 500


@dataclass(frozen=True)
class Claim:
    """What a tool is told when it asks whether it has been signed in.

    `state` is `pending`, `denied`, `expired` or `approved`, and with the
    last the token and its secret are given, this once.
    """

    state: str
    token: Token | None = None
    secret: str = ""


def _user_code() -> str:
    """Make a user code: eight letters, written in two groups of four."""

    letters = "".join(secrets.choice(ALPHABET) for _ in range(8))

    return f"{letters[:4]}-{letters[4:]}"


def tidy_code(given: str) -> str:
    """Write a user code as it is kept, however it was typed."""

    letters = "".join(character for character in given.upper() if character.isalpha())

    return f"{letters[:4]}-{letters[4:]}" if len(letters) == 8 else letters


@observed(label="devices.start", capture="none")
def start(client: str) -> tuple[DeviceGrant, str]:
    """Take a tool's request to be signed in, and return it with its device code.

    `client` is what the tool says it is, shown to the person who answers.
    Requests nobody answered in time are forgotten here.
    """

    client = " ".join(client.split())[:80] or "A command line tool"
    now = timezone.now()

    DeviceGrant.objects.filter(expires_at__lt=now).delete()

    if DeviceGrant.objects.filter(approved=None).count() >= MAX_WAITING:
        raise ActionRefused("Too many sign-ins are waiting for an answer. Try again in a while.")

    device_code = secrets.token_urlsafe(32)
    grant = DeviceGrant.objects.create(
        digest=tokens.digest_of(device_code),
        user_code=_user_code(),
        client=client,
        expires_at=now + LIFE,
    )

    return grant, device_code


def waiting(user_code: str) -> DeviceGrant | None:
    """Find the request a user code names, while it still waits for an answer."""

    return DeviceGrant.objects.filter(
        user_code=tidy_code(user_code), approved=None, expires_at__gt=timezone.now()
    ).first()


def _answer(user_code: str, user: User) -> DeviceGrant:
    """Find the request a person is answering, or refuse where there is none to answer."""

    if callers.token() is not None:
        raise NotPermitted("A token cannot sign a tool in.")

    grant = waiting(user_code)

    if grant is None:
        raise ActionRefused(
            "That code is not waiting for an answer. It may have run out: start again in the "
            "terminal."
        )

    return grant


@observed(label="devices.approve", capture="none")
def approve(
    user_code: str,
    user: User,
    name: str,
    days: int,
    read_only: bool = False,
    sites: list[str] | None = None,
) -> DeviceGrant:
    """Agree to a tool's request, as the person its token will act for.

    What the token is to be is checked now, so the person is told what is
    wrong with it, and the token is made when the tool next asks.
    """

    grant = _answer(user_code, user)
    tokens.check_personal(user, name, days, sites)

    grant.user, grant.approved = user, True
    grant.name, grant.days, grant.read_only, grant.sites = (
        name.strip(),
        days,
        read_only,
        sites or [],
    )
    grant.save()

    audit.record(
        actor=user,
        rule=Rule.SELF,
        action="sign-in-approve",
        subject=f"account {user.username}",
        detail=f"{grant.client}, with the code {grant.user_code}"[:255],
    )

    return grant


@observed(label="devices.deny", capture="none")
def deny(user_code: str, user: User) -> DeviceGrant:
    """Refuse a tool's request, so that it stops asking."""

    grant = _answer(user_code, user)
    grant.user, grant.approved = user, False
    grant.save()

    audit.record(
        actor=user,
        rule=Rule.SELF,
        action="sign-in-refuse",
        subject=f"account {user.username}",
        detail=f"{grant.client}, with the code {grant.user_code}"[:255],
    )

    return grant


@observed(label="devices.claim", capture="none")
def claim(device_code: str) -> Claim:
    """Answer a tool that asks whether it has been signed in.

    Once a person has agreed, the first time the tool asks it is given its
    token, and the request is then spent: a device code gives one token.
    """

    with transaction.atomic():
        # The row is locked alone, so that two askers at once are given one
        # token between them. Postgres will not lock through the join to a
        # user who may not be there yet, so the user is read after.

        grant = (
            DeviceGrant.objects.select_for_update()
            .filter(digest=tokens.digest_of(device_code))
            .first()
        )

        if grant is None or grant.expires_at <= timezone.now() or grant.token_id is not None:
            return Claim("expired")

        if grant.approved is None:
            return Claim("pending")

        if not grant.approved or grant.user is None:
            return Claim("denied")

        token, secret = tokens.make_personal(
            grant.user, grant.name, grant.days, grant.read_only, grant.sites
        )
        grant.token = token
        grant.save(update_fields=["token"])

    return Claim("approved", token, secret)
