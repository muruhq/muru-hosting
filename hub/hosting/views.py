"""The hub's pages for sites."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from hub.accounts.models import Group, User
from hub.hosting import live, pruning, services, tokens
from hub.hosting.models import Site, SiteMembership

# The states of a release that traffic can be moved to: started and held,
# or kept warm after it stopped serving.

PROMOTABLE = frozenset({"ready", "retained"})


def home(request: HttpRequest) -> HttpResponse:
    """Show the sites the signed-in person may see."""

    assert isinstance(request.user, User)

    return render(request, "hosting/home.html", {"sites": services.sites_visible_to(request.user)})


def _visible_site(request: HttpRequest, owner: str, name: str) -> Site:
    """Find a site the signed-in person may see.

    A site someone may not see is answered as one that does not exist.
    """

    assert isinstance(request.user, User)
    found = services.sites_visible_to(request.user).filter(owner__username=owner, name=name).first()

    if found is None:
        raise Http404("There is no such site.")

    return found


def _time(unix_ms: int) -> datetime:
    return datetime.fromtimestamp(unix_ms / 1000, tz=UTC)


def _site_context(request: HttpRequest, found: Site, feed: bool = True) -> dict[str, Any]:
    """Gather what a site's page shows: the daemon's view of the site and the hub's own records.

    `feed` says whether the log and the events are wanted, which they are
    for the whole page and not for the parts of it that refresh. The whole
    page also has the Deploy form, between those parts.
    """

    assert isinstance(request.user, User)
    live = services.live_site(found, request.user, feed=feed)
    deploys = services.deploys_of(found, request.user)

    # Where a release's code came from is what its deploy recorded with it,
    # whoever made it.

    releases = [
        {
            "id": release.id,
            "state": release.state,
            "serving": release.serving,
            "message": release.message,
            "created": _time(release.created_unix_ms),
            "description": release.metadata.get("description", ""),
            "commit": release.metadata.get("commit", ""),
            "promotable": not release.serving and release.state in PROMOTABLE,
        }
        for release in live.releases
    ]

    serving = next((release for release in live.releases if release.serving), None)
    restart = serving.restart if serving is not None and serving.HasField("restart") else None

    events = [
        {
            "sequence": event.sequence,
            "time": _time(event.time_unix_ms),
            "type": event.type,
            "subject": event.subject,
            "level": event.level,
            "message": event.message,
        }
        for event in live.events
    ]

    runs = [
        {
            "id": run.run,
            "name": run.name,
            "release": run.release,
            "inputs": run.inputs,
            "started": _time(run.started_unix_ms),
            "under_way": run.under_way,
            "ok": run.ok,
            "message": run.message,
        }
        for run in live.command_runs
    ]

    return {
        "site": found,
        "whole_page": feed,
        "live": live,
        "rollout": _rollout_context(live.rollout),
        "runs": runs,
        "releases": releases,
        "deploys": deploys,
        "events": events,
        "log": "\n".join(live.log),
        "audit": list(found.audit_entries.select_related("actor", "token")[:20]),
        "roles": [rule.label for rule in services.roles_on(request.user, found)],
        "may_operate": services.may_operate(request.user, found),
        "may_prune": services.may_manage_access(request.user, found),
        "keep_releases": pruning.KEEP,
        "may_manage_access": services.may_manage_access(request.user, found),
        "deploy_from_disk": settings.HUB_DEPLOY_FROM_DISK,
        "traffic_policies": Site.Traffic.choices,
        "restart": restart,
        "busy": restart is not None or any(deploy.finished_at is None for deploy in deploys),
    }


# The states of a rollout that is still under way, and so can be controlled.

ROLLOUT_UNDER_WAY = frozenset({"running", "paused", "awaiting_approval"})

ROLLOUT_STATES = {
    "running": "Running",
    "paused": "Paused",
    "awaiting_approval": "Waiting for approval",
    "promoted": "Promoted",
    "rolled_back": "Rolled back",
}


def _rollout_context(rollout: Any) -> dict[str, Any] | None:
    """Describe a site's latest rollout as its page shows it."""

    if rollout is None:
        return None

    return {
        "id": rollout.id,
        "candidate": rollout.candidate,
        "baseline": rollout.baseline,
        "state": rollout.state,
        "state_label": ROLLOUT_STATES.get(rollout.state, rollout.state),
        "under_way": rollout.state in ROLLOUT_UNDER_WAY,
        "paused": rollout.state in {"paused", "awaiting_approval"},
        "percent": rollout.percent,
        "step": rollout.step + 1,
        "steps": [step.percent for step in rollout.steps],
        "shared": rollout.capacity == "shared",
        "shared_workers": sum(rollout.totals.values()),
        "message": rollout.message,
        "updated": _time(rollout.updated_unix_ms),
    }


def site(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Show one site: its state, its releases, events and log, and what the hub did to it."""

    found = _visible_site(request, owner, name)

    return render(request, "hosting/site.html", _site_context(request, found))


def site_live(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Return the part of a site's page that changes, for the page to refresh itself with."""

    found = _visible_site(request, owner, name)

    return render(request, "hosting/_site_live.html", _site_context(request, found, feed=False))


def site_stream(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Stream a site's log and events to its page for as long as the page is open.

    The request is handed to an ASGI application on the worker's event loop
    (Muru's handoff), so the stream holds none of the worker's threads.
    Where the hub is not served by Muru, or the handoff is not enabled, the
    answer is 501 and the page shows the log and events it was loaded with.
    """

    found = _visible_site(request, owner, name)
    bridge = request.META.get("muru.wsgi_to_asgi")

    if bridge is None or not found.helper_address:
        return HttpResponse("This hub cannot stream.\n", status=501, content_type="text/plain")

    bridge.scope["state"]["helper_address"] = found.helper_address
    bridge.scope["state"]["helper_token"] = found.helper_token

    try:
        bridge.handoff(live.site_stream)
    except RuntimeError:
        return HttpResponse("This hub cannot stream.\n", status=501, content_type="text/plain")

    return HttpResponse()


def _act(
    request: HttpRequest,
    owner: str,
    name: str,
    action: Callable[[Site, User], str],
    to: str = "site",
) -> HttpResponse:
    """Take an action on a site for the signed-in person, then show the site again.

    What came of it, or why it was refused, is shown at the top of the page.
    The service layer says whether the person may take it: an action they
    have no right to is answered 403.
    """

    found = _visible_site(request, owner, name)
    assert isinstance(request.user, User)

    try:
        messages.success(request, action(found, request.user))
    except services.NotPermitted as refused:
        raise PermissionDenied(str(refused)) from None
    except services.ActionRefused as refused:
        messages.error(request, str(refused))

    return redirect(to, owner, name)


@require_POST
def deploy(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Deploy a directory of the hub's machine, or the hello site again."""

    def action(found: Site, actor: User) -> str:
        if request.POST.get("source") == "hello":
            services.redeploy_hello(found, actor)

            return "Queued a deploy of the hello site."

        path = request.POST.get("path", "").strip()

        if not path:
            raise services.ActionRefused("Give the directory to deploy.")

        hold = request.POST.get("hold") == "1"
        services.deploy_directory(found, Path(path).expanduser(), actor, hold=hold)

        return f"Queued a deploy of {path}{', to be held' if hold else ''}."

    return _act(request, owner, name, action)


@require_POST
def policy(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Set how the site's deploys may move traffic and whether they must be of a commit."""

    traffic = request.POST.get("traffic", "")
    committed_only = request.POST.get("committed_only") == "1"

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_deploy_policy(found, traffic, committed_only, actor),
    )


@require_POST
def approve(request: HttpRequest, owner: str, name: str, deploy: int) -> HttpResponse:
    """Let a deploy that waits for approval move traffic as it asked."""

    return _act(
        request, owner, name, lambda found, actor: services.approve_deploy(found, deploy, actor)
    )


@require_POST
def decline(request: HttpRequest, owner: str, name: str, deploy: int) -> HttpResponse:
    """Turn down a deploy that waits for approval, and stop its release."""

    return _act(
        request, owner, name, lambda found, actor: services.decline_deploy(found, deploy, actor)
    )


@require_POST
def roll_back(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Move traffic back to the release that served before."""

    return _act(request, owner, name, services.roll_back)


@require_POST
def promote(request: HttpRequest, owner: str, name: str, release: str) -> HttpResponse:
    """Move traffic to one release."""

    return _act(request, owner, name, lambda found, actor: services.promote(found, release, actor))


@require_POST
def restart(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Restart the serving release's workers."""

    return _act(request, owner, name, services.restart)


@require_POST
def cancel_restart(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Stop a restart of the serving release's workers that is under way."""

    return _act(request, owner, name, services.cancel_restart)


@require_POST
def maintenance(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Turn the maintenance page on or off."""

    on = request.POST.get("on") == "1"

    return _act(
        request, owner, name, lambda found, actor: services.set_maintenance(found, on, actor)
    )


@require_POST
def prune(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Remove the site's old releases, keeping as many of the newest as the form says."""

    def action(found: Site, actor: User) -> str:
        given = request.POST.get("keep", "").strip()

        if not given.isdecimal():
            raise services.ActionRefused("Give how many releases to keep as a number.")

        return services.prune_releases(found, int(given), actor).said

    return _act(request, owner, name, action)


def _operable_site(request: HttpRequest, owner: str, name: str) -> Site:
    """Find a site the signed-in person may act on, for a page that only they are shown."""

    found = _visible_site(request, owner, name)
    assert isinstance(request.user, User)

    if not services.may_operate(request.user, found):
        raise PermissionDenied("You may look at this site but not change it.")

    return found


def _number(request: HttpRequest, field: str, default: int) -> int:
    """Read a whole number from a form, or refuse saying which field was not one."""

    try:
        return int(request.POST.get(field, "") or default)
    except ValueError:
        raise services.ActionRefused(f"Give {field.replace('_', ' ')} as a whole number.") from None


def canary(request: HttpRequest, owner: str, name: str, release: str) -> HttpResponse:
    """Ask how a canary of a held release should go, and start it."""

    found = _operable_site(request, owner, name)
    assert isinstance(request.user, User)
    form = {"steps": "10,50", "hold": "60", "min_requests": "20", "capacity": "own"}

    if request.method == "POST":
        form = {key: request.POST.get(key, "") for key in form}
        form["capacity"] = form["capacity"] or "own"

        try:
            message = services.start_rollout(
                found,
                release,
                form["steps"],
                _number(request, "hold", 60),
                _number(request, "min_requests", 20),
                request.user,
                capacity=form["capacity"],
            )
        except services.ActionRefused as refused:
            messages.error(request, str(refused))
        else:
            messages.success(request, message)

            return redirect("site", owner, name)

    return render(request, "hosting/canary.html", {"site": found, "release": release, "form": form})


@require_POST
def rollout(request: HttpRequest, owner: str, name: str, action: str) -> HttpResponse:
    """Pause, resume, promote or abort the site's rollout."""

    return _act(
        request, owner, name, lambda found, actor: services.control_rollout(found, action, actor)
    )


def command(request: HttpRequest, owner: str, name: str, command: str) -> HttpResponse:
    """Show a declared command with its inputs, and run it."""

    found = _operable_site(request, owner, name)
    assert isinstance(request.user, User)
    declared = next(
        (
            item
            for item in services.live_site(found, request.user, feed=False).commands
            if item.name == command
        ),
        None,
    )

    if declared is None:
        raise Http404("The serving release declares no such command.")

    if request.method == "POST":
        inputs = {item.name: request.POST.get(f"input-{item.name}", "") for item in declared.inputs}

        try:
            run = services.run_command(found, command, inputs, request.user)
        except services.ActionRefused as refused:
            messages.error(request, str(refused))
        else:
            return redirect("site-run", owner, name, run)

    return render(request, "hosting/command.html", {"site": found, "command": declared})


def run(request: HttpRequest, owner: str, name: str, run: int) -> HttpResponse:
    """Show one run of a site's command: how it stands and what it has written."""

    found = _visible_site(request, owner, name)
    assert isinstance(request.user, User)

    try:
        shown = services.command_run(found, run, request.user)
    except services.ActionRefused as refused:
        messages.error(request, str(refused))
        shown = None

    if shown is None:
        raise Http404("The site has no such run.")

    record = shown.record

    return render(
        request,
        "hosting/run.html",
        {
            "site": found,
            "run": record,
            "started": _time(record.started_unix_ms),
            "output": "\n".join(shown.output),
            "may_operate": services.may_operate(request.user, found),
            "may_prune": services.may_manage_access(request.user, found),
            "keep_releases": pruning.KEEP,
        },
    )


def run_stream(request: HttpRequest, owner: str, name: str, run: int) -> HttpResponse:
    """Stream a run's output to its page until the run ends, as `site_stream` does a site's log."""

    found = _visible_site(request, owner, name)
    assert isinstance(request.user, User)
    bridge = request.META.get("muru.wsgi_to_asgi")

    # The run must be this site's before its output is sent anywhere.

    try:
        shown = services.command_run(found, run, request.user)
    except services.ActionRefused:
        shown = None

    if shown is None:
        raise Http404("The site has no such run.")

    if bridge is None:
        return HttpResponse("This hub cannot stream.\n", status=501, content_type="text/plain")

    bridge.scope["state"]["helper_address"] = found.helper_address
    bridge.scope["state"]["helper_token"] = found.helper_token
    bridge.scope["state"]["run"] = run

    try:
        bridge.handoff(live.run_stream)
    except RuntimeError:
        return HttpResponse("This hub cannot stream.\n", status=501, content_type="text/plain")

    return HttpResponse()


@require_POST
def run_stop(request: HttpRequest, owner: str, name: str, run: int) -> HttpResponse:
    """Stop a run that is under way, then show the run again."""

    found = _operable_site(request, owner, name)
    assert isinstance(request.user, User)

    try:
        messages.success(request, services.stop_command_run(found, run, request.user))
    except services.ActionRefused as refused:
        messages.error(request, str(refused))

    return redirect("site-run", owner, name, run)


def site_tokens(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """List a site's deploy tokens for whoever may deploy to it, and make one.

    A token just made is shown on the page that answers its making, this
    once, since it is kept nowhere to show again.
    """

    found = _operable_site(request, owner, name)
    assert isinstance(request.user, User)
    form, made = {"name": "", "days": ""}, None

    if request.method == "POST":
        form = {"name": request.POST.get("name", ""), "days": request.POST.get("days", "").strip()}

        try:
            if form["days"] and not form["days"].isdecimal():
                raise services.ActionRefused("Give how many days the token lasts as a number.")

            days = int(form["days"]) if form["days"] else None
            token, secret = tokens.make_deploy(found, form["name"], days, request.user)
        except services.ActionRefused as refused:
            messages.error(request, str(refused))
        else:
            form, made = {"name": "", "days": ""}, {"token": token, "secret": secret}

    return render(
        request,
        "hosting/tokens.html",
        {
            "site": found,
            "tokens": tokens.deploy_tokens_of(found),
            "token_form": form,
            "made": made,
        },
    )


def site_settings(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Show a site's own environment variables and secrets to whoever may change them.

    A secret is shown by its name and whether it has a value, never the
    value. A daemon that cannot be asked is said so in place of the lists.
    """

    found = _operable_site(request, owner, name)
    assert isinstance(request.user, User)
    current, error = None, ""

    try:
        current = services.settings_of(found, request.user)
    except services.ActionRefused as refused:
        error = str(refused)

    return render(
        request, "hosting/settings.html", {"site": found, "settings": current, "error": error}
    )


@require_POST
def env_set(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Set one of a site's own environment variables."""

    variable, value = request.POST.get("name", "").strip(), request.POST.get("value", "")

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_env(found, {variable: value}, actor=actor),
        to="site-settings",
    )


@require_POST
def env_remove(request: HttpRequest, owner: str, name: str, variable: str) -> HttpResponse:
    """Remove one of a site's own environment variables."""

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_env(found, {}, [variable], actor),
        to="site-settings",
    )


@require_POST
def secret_set(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Give one of a site's secrets a value."""

    secret, value = request.POST.get("name", "").strip(), request.POST.get("value", "")

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_secret(found, secret, value, actor),
        to="site-settings",
    )


@require_POST
def secret_remove(request: HttpRequest, owner: str, name: str, secret: str) -> HttpResponse:
    """Remove the value of one of a site's secrets."""

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.remove_secret(found, secret, actor),
        to="site-settings",
    )


@require_POST
def redeploy(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Deploy the source of the serving release again, for the site's settings to reach it."""

    def action(found: Site, actor: User) -> str:
        made = services.redeploy(found, actor)

        return f"Queued deploy {made.pk}, of the serving release's source again."

    return _act(request, owner, name, action)


def access(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Show who is on a site to its owner or an admin, who say who its members and viewers are."""

    found = _visible_site(request, owner, name)
    assert isinstance(request.user, User)

    if not services.may_manage_access(request.user, found):
        raise PermissionDenied("Only the site's owner or a platform admin says who is on it.")

    return render(
        request,
        "hosting/access.html",
        {
            "site": found,
            "memberships": list(found.memberships.select_related("user")),
            "roles": SiteMembership.Role.choices,
            "groups": list(Group.objects.all()) if request.user.is_platform_admin else [],
        },
    )


@require_POST
def access_set(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Name an account on a site as a member or a viewer."""

    username, role = request.POST.get("username", ""), request.POST.get("role", "")

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_access(found, username, role, actor),
        to="site-access",
    )


@require_POST
def access_remove(request: HttpRequest, owner: str, name: str, username: str) -> HttpResponse:
    """Take an account off a site."""

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.remove_access(found, username, actor),
        to="site-access",
    )


@require_POST
def access_group(request: HttpRequest, owner: str, name: str) -> HttpResponse:
    """Put a site in a group, or take it out of its group."""

    group = request.POST.get("group", "")

    return _act(
        request,
        owner,
        name,
        lambda found, actor: services.set_group(found, group, actor),
        to="site-access",
    )
