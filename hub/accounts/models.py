"""The hub's accounts, and the groups that collect them."""

from django.contrib.auth.models import AbstractUser
from django.core.validators import RegexValidator
from django.db import models

# A group's name is part of its page's address.

group_name = RegexValidator(
    r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$",
    "Use lower case letters, digits and hyphens, starting and ending with a letter or digit.",
)


class EntitlementOverrides(models.Model):
    """What an account may have, where it differs from the level above.

    A field left empty takes its value from the level above: an account's
    from its groups, and a group's from the hub's settings (specification
    section 5.3). `hub.accounts.entitlements` resolves them.
    """

    max_sites = models.PositiveIntegerField(
        null=True, blank=True, help_text="How many sites the account may own."
    )
    creates_sites = models.BooleanField(
        null=True, blank=True, help_text="Whether the account may create sites itself."
    )
    removes_sites = models.BooleanField(
        null=True, blank=True, help_text="Whether the account may remove sites it owns."
    )
    plan = models.CharField(max_length=40, blank=True, help_text="The plan new sites take.")
    max_domains = models.PositiveIntegerField(
        null=True, blank=True, help_text="How many domains of its own each site may have."
    )
    mcp_access = models.BooleanField(
        null=True, blank=True, help_text="Whether the account may use the hub's MCP server."
    )

    class Meta:
        abstract = True


class User(AbstractUser, EntitlementOverrides):
    """A person's account in the hub.

    The hub has a user model of its own from the first migration, so that
    what an account carries (its entitlements) can be added without
    replacing Django's. A superuser is a platform admin.
    """

    @property
    def is_platform_admin(self) -> bool:
        """Say whether the account may do everything in the hub."""

        return self.is_active and self.is_superuser


class Group(EntitlementOverrides):
    """A collection of accounts and of sites: a course, a team, a customer.

    Its members are listed by an admin or by one of its leads, and its leads
    read every site in it (specification sections 5.2 and 5.4). This is not
    Django's permission group, which the hub does not use.
    """

    name = models.CharField(max_length=40, unique=True, validators=[group_name])
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name


class GroupMembership(models.Model):
    """One account's place in a group, as a member or as one of its leads."""

    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    lead = models.BooleanField(default=False, help_text="Whether the account leads the group.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("group__name", "user__username")
        constraints = (models.UniqueConstraint(fields=("group", "user"), name="group_member_once"),)

    def __str__(self) -> str:
        return f"{self.user.username} in {self.group.name}"
