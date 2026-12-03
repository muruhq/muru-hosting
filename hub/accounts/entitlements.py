"""What an account may have (specification section 5.3).

An entitlement's value comes from the hub's settings, then from the
account's groups, then from the account itself: each level may leave it to
the one above. Only the number of sites is acted on so far; the others are
kept and shown for the features that will read them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.conf import settings

from hub.accounts.models import EntitlementOverrides, Group, User

NUMBER, SWITCH, TEXT = "number", "switch", "text"


@dataclass(frozen=True)
class Field:
    """One entitlement: the field that holds it, what it is called and what it says."""

    name: str
    label: str
    says: str
    kind: str


FIELDS = (
    Field("max_sites", "Sites", "How many sites the account may own", NUMBER),
    Field(
        "creates_sites",
        "Creates its own sites",
        "Whether the account may create sites itself, up to its number",
        SWITCH,
    ),
    Field("removes_sites", "Removes its own sites", "Whether the owner may remove a site", SWITCH),
    Field("plan", "Plan", "The plan new sites take", TEXT),
    Field(
        "max_domains", "Custom domains", "How many domains of its own each site may have", NUMBER
    ),
    Field("mcp_access", "MCP access", "Whether the account may use the hub's MCP server", SWITCH),
)


@dataclass(frozen=True)
class Entitlement:
    """One entitlement as it stands for an account, and the level that set it."""

    field: Field
    value: int | bool | str
    source: str


@dataclass(frozen=True)
class Entitlements:
    """What an account may have, each value with where it came from."""

    max_sites: int
    creates_sites: bool
    removes_sites: bool
    plan: str
    max_domains: int
    mcp_access: bool
    rows: tuple[Entitlement, ...]


def _set(holder: EntitlementOverrides, field: Field) -> Any:
    """Return what a group or an account says for an entitlement, or None when it leaves it."""

    value = getattr(holder, field.name)

    return None if value in (None, "") else value


def _from_groups(groups: list[Group], field: Field) -> tuple[Any, str] | None:
    """Pick what an account's groups give it: the most generous, with the group that gives it.

    An account in several groups is not held to the meanest of them. A plan
    has no order, so the first group by name that names one decides.
    """

    given = [(_set(group, field), group.name) for group in groups]
    given = [(value, name) for value, name in given if value is not None]

    if not given:
        return None

    if field.kind == TEXT:
        return given[0]

    return max(given, key=lambda pair: pair[0])


def entitlements_of(user: User) -> Entitlements:
    """Resolve what an account may have: the settings, then its groups, then the account."""

    groups = list(Group.objects.filter(memberships__user=user).order_by("name"))
    rows: list[Entitlement] = []

    for field in FIELDS:
        value, source = settings.HUB_ENTITLEMENTS[field.name], "the hub's settings"
        grouped = _from_groups(groups, field)

        if grouped is not None:
            value, source = grouped[0], f"the group {grouped[1]}"

        own = _set(user, field)

        if own is not None:
            value, source = own, "the account"

        rows.append(Entitlement(field, value, source))

    values = {row.field.name: row.value for row in rows}

    return Entitlements(rows=tuple(rows), **values)  # type: ignore[arg-type]


def parse_overrides(given: dict[str, str]) -> dict[str, int | bool | str | None]:
    """Read a form's entitlements, each left empty to take the level above's.

    Raises ValueError, saying which, for a number that is not one.
    """

    parsed: dict[str, int | bool | str | None] = {}

    for field in FIELDS:
        text = given.get(field.name, "").strip()

        if field.kind == TEXT:
            parsed[field.name] = text[:40]
        elif not text:
            parsed[field.name] = None
        elif field.kind == SWITCH:
            parsed[field.name] = text == "on"
        elif text.isdecimal() and int(text) <= 1_000_000:
            parsed[field.name] = int(text)
        else:
            raise ValueError(f"Give {field.label.lower()} as a whole number.")

    return parsed


def overrides_of(holder: EntitlementOverrides) -> list[tuple[Field, Any]]:
    """List each entitlement with what a group or an account itself says, for its form."""

    return [(field, _set(holder, field)) for field in FIELDS]
