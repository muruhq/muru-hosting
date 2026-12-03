"""Accounts and groups in the Django admin site, where the hub has it turned on."""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from hub.accounts.models import Group, GroupMembership, User

admin.site.register(User, UserAdmin)


class GroupMembershipInline(admin.TabularInline[GroupMembership, Group]):
    """A group's members, listed with the group."""

    model = GroupMembership
    extra = 0


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin[Group]):
    """Groups as an admin lists and edits them."""

    list_display = ("name", "description", "created_at")
    search_fields = ("name",)
    inlines = (GroupMembershipInline,)
