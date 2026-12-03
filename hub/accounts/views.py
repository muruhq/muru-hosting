"""Signing in and out, a person's own account, and the pages for admins and group leads."""

from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST

from hub.accounts import services
from hub.accounts.entitlements import FIELDS, entitlements_of, overrides_of
from hub.accounts.models import Group, User
from hub.hosting import devices, tokens
from hub.hosting.models import AuditEntry, Site, Token


@method_decorator(login_not_required, name="dispatch")
class SignInView(auth_views.LoginView):
    """The sign-in page, for the way of signing in the hub is set to use."""

    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        """Take a username and password, unless the hub is set to a method it does not have."""

        # Signing in with GitHub is not something this hub can do: say so
        # instead of offering a form that cannot work.

        if settings.HUB_SIGN_IN != settings.SIGN_IN_LOCAL:
            return render(request, "registration/unavailable.html", status=503)

        return super().dispatch(request, *args, **kwargs)


class PasswordView(auth_views.PasswordChangeView):
    """The page on which a person changes their own password."""

    template_name = "accounts/password.html"
    success_url = reverse_lazy("account")

    def form_valid(self, form: PasswordChangeForm) -> HttpResponse:
        """Change the password through the service layer, and keep the person signed in."""

        services.change_password(form)

        # Every session is tied to the password it signed in with, so this
        # one is tied to the new password and the person's others end.

        update_session_auth_hash(self.request, form.user)
        messages.success(self.request, "Your password is changed.")

        return redirect(self.get_success_url())


def _person(request: HttpRequest) -> User:
    """Return the signed-in person."""

    assert isinstance(request.user, User)

    return request.user


def _admin(request: HttpRequest) -> User:
    """Return the signed-in person where they are a platform admin, and refuse anyone else."""

    person = _person(request)

    if not person.is_platform_admin:
        raise PermissionDenied("Only a platform admin sees this page.")

    return person


def _act(request: HttpRequest, action: Callable[[], str]) -> None:
    """Take an action, and leave what came of it for the next page to show.

    An action the person has no right to take is answered 403; one refused
    for what it was given is shown as an error.
    """

    try:
        messages.success(request, action())
    except services.NotPermitted as refused:
        raise PermissionDenied(str(refused)) from None
    except services.ActionRefused as refused:
        messages.error(request, str(refused))


def _account_context(user: User) -> dict[str, Any]:
    """Gather what an account's page shows: what it may have, its groups and its sites."""

    return {
        "entitlements": entitlements_of(user).rows,
        "memberships": list(user.memberships.select_related("group")),
        "owned": list(Site.objects.filter(owner=user).select_related("owner")),
        "named": list(user.site_memberships.select_related("site__owner")),
    }


TOKEN_FORM = {"name": "", "days": "90", "sites": "", "read_only": False}


def _own_account(
    request: HttpRequest, form: dict[str, Any], made: dict[str, Any] | None = None
) -> HttpResponse:
    """Show a person their own account, with their tokens and one just made, shown this once."""

    person = _person(request)

    return render(
        request,
        "accounts/account.html",
        {
            "account": person,
            "tokens": tokens.personal_tokens_of(person),
            "token_form": form,
            "made": made,
        }
        | _account_context(person),
    )


def account(request: HttpRequest) -> HttpResponse:
    """Show a person their own account: what it may have, its groups, its sites and its tokens."""

    return _own_account(request, TOKEN_FORM)


@require_POST
def account_token(request: HttpRequest) -> HttpResponse:
    """Make a personal token for the signed-in person, and show it to them this once."""

    person = _person(request)
    form = {
        "name": request.POST.get("name", ""),
        "days": request.POST.get("days", ""),
        "sites": request.POST.get("sites", ""),
        "read_only": request.POST.get("read_only") == "1",
    }

    try:
        if not str(form["days"]).strip().isdecimal():
            raise services.ActionRefused("Give how many days the token lasts as a whole number.")

        token, secret = tokens.make_personal(
            person,
            str(form["name"]),
            int(str(form["days"])),
            bool(form["read_only"]),
            str(form["sites"]).split(),
        )
    except services.ActionRefused as refused:
        messages.error(request, str(refused))

        return _own_account(request, form)

    # The page is answered here, not after a redirect, since the token is
    # shown once and is kept nowhere to show again.

    return _own_account(request, TOKEN_FORM, {"token": token, "secret": secret})


DEVICE_FORM = {"name": "", "days": "30", "sites": "", "read_only": False}


def device(request: HttpRequest) -> HttpResponse:
    """Answer a command line tool that asks to be signed in as the signed-in person.

    The page is reached with the code the tool shows. It says what is
    asking, and the person agrees, saying what the tool's token is to be,
    or refuses.
    """

    person = _person(request)
    code = devices.tidy_code(request.POST.get("code") or request.GET.get("code", ""))
    grant = devices.waiting(code) if code else None
    form: dict[str, Any] = DEVICE_FORM | {"name": grant.client if grant is not None else ""}
    answered = ""

    if request.method == "POST" and grant is not None:
        form = {
            "name": request.POST.get("name", ""),
            "days": request.POST.get("days", ""),
            "sites": request.POST.get("sites", ""),
            "read_only": request.POST.get("read_only") == "1",
        }

        try:
            if request.POST.get("answer") == "refuse":
                devices.deny(code, person)
                answered = "refused"
            elif not str(form["days"]).strip().isdecimal():
                raise services.ActionRefused("Give how many days the token lasts as a number.")
            else:
                devices.approve(
                    code,
                    person,
                    str(form["name"]),
                    int(str(form["days"])),
                    bool(form["read_only"]),
                    str(form["sites"]).split(),
                )
                answered = "approved"
        except services.ActionRefused as refused:
            messages.error(request, str(refused))

    return render(
        request,
        "accounts/device.html",
        {"code": code, "grant": grant, "form": form, "answered": answered},
    )


@require_POST
def token_revoke(request: HttpRequest, token: int) -> HttpResponse:
    """Revoke a token, for whoever may.

    That is its own person, whoever may deploy to a site for one of its
    deploy tokens, and a platform admin.

    A token someone has no right to revoke is answered as one that does not
    exist.
    """

    person = _person(request)
    found = Token.objects.select_related("user", "site__owner").filter(pk=token).first()

    if found is None:
        raise Http404("There is no such token.")

    try:
        messages.success(request, tokens.revoke(found, person))
    except services.NotPermitted:
        raise Http404("There is no such token.") from None

    # Back to the page the token was listed on, where that is one of the hub's own.

    back = request.POST.get("next", "")

    return redirect(back if back.startswith("/") and not back.startswith("//") else "account")


def accounts(request: HttpRequest) -> HttpResponse:
    """List every account for a platform admin, and make a new one."""

    admin = _admin(request)
    form = {"username": "", "platform_admin": False}

    if request.method == "POST":
        form = {
            "username": request.POST.get("username", ""),
            "platform_admin": request.POST.get("platform_admin") == "1",
        }

        try:
            made = services.create_account(
                str(form["username"]),
                request.POST.get("password", ""),
                bool(form["platform_admin"]),
                admin,
            )
        except services.ActionRefused as refused:
            messages.error(request, str(refused))
        else:
            messages.success(request, f"The account {made.username} is made.")

            return redirect("account-admin", made.username)

    listed = User.objects.order_by("username").prefetch_related("memberships__group", "sites")

    return render(request, "accounts/accounts.html", {"accounts": listed, "form": form})


def _found_account(request: HttpRequest, username: str) -> tuple[User, User]:
    """Return the platform admin signed in and the account they asked for."""

    admin = _admin(request)
    found = User.objects.filter(username=username).first()

    if found is None:
        raise Http404("There is no such account.")

    return admin, found


def account_admin(request: HttpRequest, username: str) -> HttpResponse:
    """Show an account to a platform admin, with what they may change of it."""

    admin, found = _found_account(request, username)

    return render(
        request,
        "accounts/account_admin.html",
        {
            "account": found,
            "tokens": tokens.personal_tokens_of(found),
            "own": found.pk == admin.pk,
            "overrides": overrides_of(found),
            "level_above": "its groups, and then the hub's settings",
            "entitlements_url": "account-entitlements",
            "holder": found.username,
        }
        | _account_context(found),
    )


@require_POST
def account_active(request: HttpRequest, username: str) -> HttpResponse:
    """Disable an account, or enable it again."""

    admin, found = _found_account(request, username)
    active = request.POST.get("active") == "1"
    _act(request, lambda: services.set_active(found, active, admin))

    return redirect("account-admin", username)


@require_POST
def account_platform_admin(request: HttpRequest, username: str) -> HttpResponse:
    """Make an account a platform admin, or an ordinary account again."""

    admin, found = _found_account(request, username)
    on = request.POST.get("on") == "1"
    _act(request, lambda: services.set_platform_admin(found, on, admin))

    return redirect("account-admin", username)


@require_POST
def account_password(request: HttpRequest, username: str) -> HttpResponse:
    """Give an account a new password."""

    admin, found = _found_account(request, username)
    password = request.POST.get("password", "")
    _act(request, lambda: services.reset_password(found, password, admin))

    return redirect("account-admin", username)


def _entitlements_given(request: HttpRequest) -> dict[str, str]:
    """Read the entitlements a form gives, by the names of their fields."""

    return {field.name: request.POST.get(field.name, "") for field in FIELDS}


@require_POST
def account_entitlements(request: HttpRequest, username: str) -> HttpResponse:
    """Set what an account may have."""

    admin, found = _found_account(request, username)
    given = _entitlements_given(request)
    _act(request, lambda: services.set_account_entitlements(found, given, admin))

    return redirect("account-admin", username)


def groups(request: HttpRequest) -> HttpResponse:
    """List the groups a person may see, and for a platform admin make a new one."""

    person = _person(request)
    listed = services.groups_visible_to(person)

    if not person.is_platform_admin and not listed.exists():
        raise PermissionDenied("Only a platform admin or a group's lead sees groups.")

    form = {"name": "", "description": ""}

    if request.method == "POST":
        form = {key: request.POST.get(key, "") for key in form}

        try:
            made = services.create_group(form["name"], form["description"], person)
        except services.NotPermitted as refused:
            raise PermissionDenied(str(refused)) from None
        except services.ActionRefused as refused:
            messages.error(request, str(refused))
        else:
            messages.success(request, f"The group {made.name} is made.")

            return redirect("group", made.name)

    return render(
        request,
        "accounts/groups.html",
        {"groups": listed.prefetch_related("memberships", "sites"), "form": form},
    )


def _visible_group(request: HttpRequest, name: str) -> tuple[User, Group]:
    """Return the signed-in person and a group they may see.

    A group someone may not see is answered as one that does not exist.
    """

    person = _person(request)
    found = services.groups_visible_to(person).filter(name=name).first()

    if found is None:
        raise Http404("There is no such group.")

    return person, found


def group(request: HttpRequest, name: str) -> HttpResponse:
    """Show a group to an admin or one of its leads: its members, its sites and what it gives."""

    _, found = _visible_group(request, name)

    return render(
        request,
        "accounts/group.html",
        {
            "group": found,
            "memberships": list(found.memberships.select_related("user")),
            "sites": list(Site.objects.filter(group=found).select_related("owner")),
            "overrides": overrides_of(found),
            "level_above": "the hub's settings",
            "entitlements_url": "group-entitlements",
            "holder": found.name,
        },
    )


@require_POST
def group_member(request: HttpRequest, name: str) -> HttpResponse:
    """List an account in a group, as a member or as a lead."""

    person, found = _visible_group(request, name)
    username, lead = request.POST.get("username", ""), request.POST.get("lead") == "1"
    _act(request, lambda: services.set_member(found, username, lead, person))

    return redirect("group", name)


@require_POST
def group_member_remove(request: HttpRequest, name: str, username: str) -> HttpResponse:
    """Take an account out of a group."""

    person, found = _visible_group(request, name)
    _act(request, lambda: services.remove_member(found, username, person))

    return redirect("group", name)


@require_POST
def group_entitlements(request: HttpRequest, name: str) -> HttpResponse:
    """Set what a group's members may have."""

    person, found = _visible_group(request, name)
    given = _entitlements_given(request)
    _act(request, lambda: services.set_group_entitlements(found, given, person))

    return redirect("group", name)


@require_POST
def group_remove(request: HttpRequest, name: str) -> HttpResponse:
    """Remove a group."""

    person, found = _visible_group(request, name)
    _act(request, lambda: services.remove_group(found, person))

    return redirect("groups")


# How many entries a page of the audit log holds.

AUDIT_PAGE = 50


def audit_log(request: HttpRequest) -> HttpResponse:
    """Show the audit log to a platform admin, newest first."""

    _admin(request)
    entries = AuditEntry.objects.select_related("actor", "token")
    page = Paginator(entries, AUDIT_PAGE).get_page(request.GET.get("page"))

    return render(request, "accounts/audit.html", {"page": page})
