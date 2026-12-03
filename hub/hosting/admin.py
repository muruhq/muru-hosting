"""Sites in the Django admin site, where the hub has it turned on."""

from django.contrib import admin

from hub.hosting.models import AuditEntry, Deploy, Site, SiteMembership


@admin.register(Site)
class SiteAdmin(admin.ModelAdmin[Site]):
    """Sites as an admin lists and edits them."""

    list_display = ("name", "owner", "group", "kind", "state", "created_at")
    list_filter = ("kind", "state", "group")
    search_fields = ("name", "owner__username")


@admin.register(SiteMembership)
class SiteMembershipAdmin(admin.ModelAdmin[SiteMembership]):
    """The accounts named on sites, as an admin lists them."""

    list_display = ("site", "user", "role", "created_at")
    list_filter = ("role",)


@admin.register(Deploy)
class DeployAdmin(admin.ModelAdmin[Deploy]):
    """Deploys as an admin lists them."""

    list_display = ("site", "release", "state", "description", "created_at")
    list_filter = ("state",)


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin[AuditEntry]):
    """The audit log as an admin reads it."""

    list_display = ("created_at", "subject", "actor", "rule", "action", "detail", "succeeded")
    list_filter = ("action", "succeeded", "via", "rule")
