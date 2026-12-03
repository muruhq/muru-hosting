"""The hub's actions on accounts and groups.

The pages for admins and group leads act through this module, as the pages
for sites act through `hub.hosting.services`: who may do what is decided
here (specification sections 5.2 to 5.4 and 5.8), every action is traced,
and each adds an entry to the audit log (section 5.7).
"""

from __future__ import annotations

from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import QuerySet

from hub.accounts.entitlements import parse_overrides
from hub.accounts.models import EntitlementOverrides, Group, GroupMembership, User
from hub.hosting import audit
from hub.hosting.models import AuditEntry
from hub.refusals import ActionRefused as ActionRefused
from hub.refusals import NotPermitted as NotPermitted
from hub.tracing import observed

Rule = AuditEntry.Rule


def _admin(actor: User | None) -> AuditEntry.Rule:
    """Admit a platform admin, or a management command on the hub's own machine."""

    if actor is None:
        return Rule.MACHINE

    if not actor.is_platform_admin:
        raise NotPermitted("Only a platform admin may do that.")

    return Rule.PLATFORM_ADMIN


def leads(user: User, group: Group) -> bool:
    """Say whether an account is one of a group's leads."""

    return (
        user.is_active
        and GroupMembership.objects.filter(group=group, user=user, lead=True).exists()
    )


def _admin_or_lead(actor: User | None, group: Group) -> AuditEntry.Rule:
    """Admit a platform admin or one of a group's leads, who list its members."""

    if actor is not None and not actor.is_platform_admin and leads(actor, group):
        return Rule.GROUP_LEAD

    return _admin(actor)


def _reasons(error: ValidationError) -> str:
    """Write what a validation found wrong as one line."""

    return " ".join(error.messages)


def _find(username: str) -> User:
    """Find an account by its username, or refuse saying there is none."""

    found = User.objects.filter(username=username).first()

    if found is None:
        raise ActionRefused(f"There is no account {username}.")

    return found


def _set_password(user: User, password: str) -> None:
    """Give an account a password, held to the hub's rules for one."""

    try:
        validate_password(password, user)
    except ValidationError as error:
        raise ActionRefused(_reasons(error)) from None

    user.set_password(password)


# Accounts.


@observed(label="accounts.create", capture="none")
def create_account(
    username: str, password: str, platform_admin: bool = False, actor: User | None = None
) -> User:
    """Make an account, which signs in with the password given until its person changes it."""

    rule = _admin(actor)
    user = User(username=username.strip(), is_superuser=platform_admin, is_staff=platform_admin)
    _set_password(user, password)

    try:
        user.full_clean()
    except ValidationError as error:
        raise ActionRefused(_reasons(error)) from None

    user.save()
    audit.record(
        actor=actor,
        rule=rule,
        action="account-create",
        subject=f"account {user.username}",
        detail="platform admin" if platform_admin else "",
    )

    return user


@observed(label="accounts.set_active")
def set_active(user: User, active: bool, actor: User | None = None) -> str:
    """Disable an account, which ends its sessions at once, or enable it again.

    A disabled account keeps its sites and its places in groups and on
    sites, and can use none of them.
    """

    rule = _admin(actor)

    if actor is not None and actor.pk == user.pk:
        raise ActionRefused("You cannot disable the account you are signed in with.")

    user.is_active = active
    user.save(update_fields=["is_active"])

    message = f"{user.username} is {'enabled' if active else 'disabled'}."
    audit.record(
        actor=actor,
        rule=rule,
        action="account-enable" if active else "account-disable",
        subject=f"account {user.username}",
        message=message,
    )

    return message


@observed(label="accounts.set_platform_admin")
def set_platform_admin(user: User, on: bool, actor: User | None = None) -> str:
    """Make an account a platform admin, or an ordinary account again."""

    rule = _admin(actor)

    if actor is not None and actor.pk == user.pk:
        raise ActionRefused("You cannot change the rights of the account you are signed in with.")

    user.is_superuser = user.is_staff = on
    user.save(update_fields=["is_superuser", "is_staff"])

    message = f"{user.username} is {'a platform admin' if on else 'no longer a platform admin'}."
    audit.record(
        actor=actor,
        rule=rule,
        action="account-admin",
        subject=f"account {user.username}",
        detail="on" if on else "off",
        message=message,
    )

    return message


@observed(label="accounts.reset_password", capture="none")
def reset_password(user: User, password: str, actor: User | None = None) -> str:
    """Give an account a new password, for a person who has lost theirs.

    Its sessions end, since each is tied to the password it signed in with.
    """

    rule = _admin(actor)
    _set_password(user, password)
    user.save(update_fields=["password"])

    message = f"{user.username} has a new password."
    audit.record(
        actor=actor,
        rule=rule,
        action="password-reset",
        subject=f"account {user.username}",
        message=message,
    )

    return message


@observed(label="accounts.change_password", capture="none")
def change_password(form: PasswordChangeForm) -> None:
    """Change a person's own password, from a form that has checked the old one and the new."""

    user = form.save()
    assert isinstance(user, User)
    audit.record(
        actor=user, rule=Rule.SELF, action="password-change", subject=f"account {user.username}"
    )


def _set_entitlements(
    holder: EntitlementOverrides, given: dict[str, str], actor: User | None, subject: str
) -> None:
    """Record what an account or a group says for each entitlement, and that it was set."""

    rule = _admin(actor)

    try:
        overrides = parse_overrides(given)
    except ValueError as error:
        raise ActionRefused(str(error)) from None

    for name, value in overrides.items():
        setattr(holder, name, value)

    holder.save(update_fields=list(overrides))

    said = ", ".join(
        f"{name}={value}" for name, value in overrides.items() if value not in (None, "")
    )
    audit.record(
        actor=actor,
        rule=rule,
        action="entitlements-set",
        subject=subject,
        detail=said or "all left to the level above",
    )


@observed(label="accounts.set_entitlements")
def set_account_entitlements(user: User, given: dict[str, str], actor: User | None = None) -> str:
    """Set what an account may have where it differs from its groups and the hub's settings.

    An entitlement given as empty is left to the level above. Lowering the
    number of sites below what the account owns keeps its sites and refuses
    new ones.
    """

    _set_entitlements(user, given, actor, f"account {user.username}")

    return f"The entitlements of {user.username} are set."


# Groups.


@observed(label="groups.visible_to")
def groups_visible_to(user: User) -> QuerySet[Group]:
    """List the groups a person may see: every group for a platform admin, else those they lead."""

    if user.is_platform_admin:
        return Group.objects.all()

    if not user.is_active:
        return Group.objects.none()

    return Group.objects.filter(memberships__user=user, memberships__lead=True)


@observed(label="groups.create")
def create_group(name: str, description: str = "", actor: User | None = None) -> Group:
    """Make a group, with no members and no sites."""

    rule = _admin(actor)
    group = Group(name=name.strip(), description=description.strip())

    try:
        group.full_clean()
    except ValidationError as error:
        raise ActionRefused(_reasons(error)) from None

    group.save()
    audit.record(actor=actor, rule=rule, action="group-create", subject=f"group {group.name}")

    return group


@observed(label="groups.remove")
def remove_group(group: Group, actor: User | None = None) -> str:
    """Remove a group. Its sites and its members' accounts stay, in no group for it."""

    rule = _admin(actor)
    name = group.name
    group.delete()

    message = f"The group {name} is removed."
    audit.record(
        actor=actor, rule=rule, action="group-remove", subject=f"group {name}", message=message
    )

    return message


@observed(label="groups.set_entitlements")
def set_group_entitlements(group: Group, given: dict[str, str], actor: User | None = None) -> str:
    """Set what a group's members may have where it differs from the hub's settings."""

    _set_entitlements(group, given, actor, f"group {group.name}")

    return f"The entitlements of the group {group.name} are set."


@observed(label="groups.set_member")
def set_member(group: Group, username: str, lead: bool = False, actor: User | None = None) -> str:
    """List an account as a member of a group, or as one of its leads.

    A lead lists and removes members. Only a platform admin names a lead,
    or changes whether a member is one.
    """

    rule = _admin_or_lead(actor, group)
    user = _find(username.strip())
    existing = GroupMembership.objects.filter(group=group, user=user).first()

    if rule == Rule.GROUP_LEAD and (lead or (existing is not None and existing.lead)):
        raise NotPermitted("Only a platform admin names a group's leads.")

    GroupMembership.objects.update_or_create(group=group, user=user, defaults={"lead": lead})

    message = f"{user.username} is {'a lead' if lead else 'a member'} of the group {group.name}."
    audit.record(
        actor=actor,
        rule=rule,
        action="group-member-set",
        subject=f"group {group.name}",
        detail=f"{user.username} as {'lead' if lead else 'member'}",
        message=message,
    )

    return message


@observed(label="groups.remove_member")
def remove_member(group: Group, username: str, actor: User | None = None) -> str:
    """Take an account out of a group. A lead removes members, and an admin anyone."""

    rule = _admin_or_lead(actor, group)
    existing = GroupMembership.objects.filter(group=group, user__username=username).first()

    if existing is None:
        raise ActionRefused(f"{username} is not in the group {group.name}.")

    if rule == Rule.GROUP_LEAD and existing.lead:
        raise NotPermitted("Only a platform admin removes a group's leads.")

    existing.delete()

    message = f"{username} is no longer in the group {group.name}."
    audit.record(
        actor=actor,
        rule=rule,
        action="group-member-remove",
        subject=f"group {group.name}",
        detail=username,
        message=message,
    )

    return message
