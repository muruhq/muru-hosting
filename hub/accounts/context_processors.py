"""What every page is told about the hub and the person looking at it."""

from django.conf import settings
from django.http import HttpRequest

from hub.accounts.models import GroupMembership, User


def hub(request: HttpRequest) -> dict[str, bool]:
    """Tell templates whether the hub has its admin site, and whether the person leads a group."""

    user = getattr(request, "user", None)
    leads = isinstance(user, User) and GroupMembership.objects.filter(user=user, lead=True).exists()

    return {"admin_site": settings.HUB_ADMIN_SITE, "leads_a_group": leads}
