"""The hub's API (specification section 2.6).

JSON over HTTP beneath `/api/v1/`, with a token in the `Authorization`
header. Each view finds who the token is, marks what follows as having come
through the API with that token, and acts through the service layer as a
page does, so that the role is checked and the audit entry written in the
same place whichever way an action came.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import wraps
from typing import Any

import wrapture
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from google.protobuf.json_format import MessageToDict
from muru import uploads

from hub.accounts.models import User
from hub.api import description, stream
from hub.hosting import callers, devices, live, pruning, services, tokens
from hub.hosting.models import AuditEntry, Deploy, Site, Token

View = Callable[..., HttpResponse]


def refusal(status: int, code: str, message: str) -> JsonResponse:
    """Answer that a request was refused, with a word for a program and a sentence for a person."""

    return JsonResponse({"error": {"code": code, "message": message}}, status=status)


def _bearer(request: HttpRequest) -> str:
    """Return the token a request carries in its Authorization header, or nothing."""

    scheme, _, secret = request.headers.get("Authorization", "").partition(" ")

    return secret.strip() if scheme.lower() == "bearer" else ""


def endpoint(*methods: str, deploy_token: bool = False) -> Callable[[View], View]:
    """Make a view one of the API's: reached with a token, answering in JSON.

    A request with no token that works is answered 401. A deploy token
    reaches only the views that say they take one. What the service layer
    refuses is answered 403 where the caller has no right to it, 502 where
    the site's daemon did not answer, and 400 where what it gave was wrong.
    """

    def wrap(view: View) -> View:
        @csrf_exempt
        @login_not_required
        @wraps(view)
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if request.method not in methods:
                response = refusal(405, "method-not-allowed", f"Use {' or '.join(methods)}.")
                response["Allow"] = ", ".join(methods)

                return response

            with wrapture.block("api:token"):
                token = tokens.authenticate(_bearer(request))

            if token is None:
                response = refusal(
                    401, "unauthenticated", "Give a token that works as a bearer token."
                )
                response["WWW-Authenticate"] = 'Bearer realm="muru-hosting"'

                return response

            if token.kind == Token.Kind.DEPLOY and not deploy_token:
                return refusal(
                    403,
                    "forbidden",
                    "A deploy token deploys to its own site and does nothing else.",
                )

            with callers.acting(callers.Caller(AuditEntry.Via.API, token)):
                try:
                    return view(request, token, *args, **kwargs)
                except Http404 as missing:
                    return refusal(404, "not-found", str(missing))
                except services.NotPermitted as refused:
                    return refusal(403, "forbidden", str(refused))
                except services.SiteUnreachable as refused:
                    return refusal(502, "site-unreachable", str(refused))
                except services.ActionRefused as refused:
                    return refusal(400, "refused", str(refused))

        return wrapped

    return wrap


def _person(token: Token) -> User | None:
    """Return the person a token acts for: its own for a personal token, nobody for a deploy's."""

    return token.user if token.kind == Token.Kind.PERSONAL else None


def _site(token: Token, owner: str, name: str) -> Site:
    """Find a site the token's holder may see, or answer that there is none.

    A site someone may not see is answered as one that does not exist.
    """

    if token.kind == Token.Kind.DEPLOY:
        found = (
            token.site if token.site is not None and token.site.slug == f"{owner}/{name}" else None
        )
    else:
        assert token.user is not None
        found = (
            services.sites_visible_to(token.user).filter(owner__username=owner, name=name).first()
        )

    if found is None:
        raise Http404(f"There is no site {owner}/{name}.")

    return found


def message(given: Any) -> dict[str, Any]:
    """Write one of the daemon's own messages as JSON, with the admin API's field names."""

    described: dict[str, Any] = MessageToDict(given, preserving_proto_field_name=True)

    return described


def _url(request: HttpRequest, name: str, *args: object) -> str:
    """Write the address of one of the hub's own pages or calls, as the caller reached the hub."""

    return request.build_absolute_uri(reverse(name, args=args))


def site_json(request: HttpRequest, site: Site) -> dict[str, Any]:
    """Describe a site as the hub records it."""

    return {
        "site": site.slug,
        "owner": site.owner.username,
        "name": site.name,
        "kind": site.kind,
        "state": site.state,
        "message": site.state_message,
        "group": site.group.name if site.group is not None else None,
        "address": site.url,
        "page": _url(request, "site", site.owner.username, site.name),
        "policy": policy_json(site),
    }


def policy_json(site: Site) -> dict[str, Any]:
    """Describe a site's deploy policy."""

    return {"traffic": site.traffic_policy, "committed_only": site.committed_only}


def deploy_json(deploy: Deploy, request: HttpRequest | None = None) -> dict[str, Any]:
    """Describe a deploy: what was asked for and how far its job has got."""

    described: dict[str, Any] = {
        "id": deploy.pk,
        "site": deploy.site.slug,
        "state": deploy.state,
        "finished": deploy.finished_at is not None,
        "release": deploy.release,
        "lowered": deploy.lowered,
        "warnings": deploy.warnings,
        "notes": deploy.notes,
        "message": deploy.message,
        "step": deploy.step,
        "hold": deploy.hold,
        "strategy": deploy.strategy,
        "canary": deploy.canary,
        "before_traffic": deploy.before_traffic,
        "command_runs": deploy.command_runs,
        "policy": deploy.policy,
        "needs_approval": deploy.needs_approval,
        "approved_by": deploy.approved_by.username if deploy.approved_by else None,
        "approved_at": deploy.approved_at.isoformat() if deploy.approved_at else None,
        "sha256": deploy.sha256,
        "commit": deploy.commit,
        "ref": deploy.ref,
        "dirty": deploy.dirty,
        "description": deploy.description,
        "created": deploy.created_at.isoformat(),
        "finished_at": deploy.finished_at.isoformat() if deploy.finished_at else None,
    }

    if request is not None:
        owner, name = deploy.site.owner.username, deploy.site.name
        described["url"] = _url(request, "api-deploy", owner, name, deploy.pk)
        described["stream"] = _url(request, "api-deploy-stream", owner, name, deploy.pk)
        described["log"] = _url(request, "api-deploy-log", owner, name, deploy.pk)

    return described


@csrf_exempt
@login_not_required
def describe(request: HttpRequest) -> HttpResponse:
    """Describe the API, to anyone: its calls, what each takes and what a refusal looks like."""

    return JsonResponse(description.document(settings.HUB_URL))


def _open(view: View) -> View:
    """Make a view one of the API's that takes no token: the calls that sign a tool in."""

    @csrf_exempt
    @login_not_required
    @wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.method != "POST":
            response = refusal(405, "method-not-allowed", "Use POST.")
            response["Allow"] = "POST"

            return response

        try:
            return view(request, *args, **kwargs)
        except services.ActionRefused as refused:
            return refusal(400, "refused", str(refused))

    return wrapped


@_open
def device(request: HttpRequest) -> HttpResponse:
    """Take a tool's request to be signed in, and say where a person answers it.

    The tool shows the user code, sends the person to the page and asks
    `device/token` with the device code until it has an answer.
    """

    grant, device_code = devices.start(str(_given(request).get("client", "")))
    page = _url(request, "device")

    return JsonResponse(
        {
            "device_code": device_code,
            "user_code": grant.user_code,
            "verification_uri": page,
            "verification_uri_complete": f"{page}?code={grant.user_code}",
            "expires_in": int(devices.LIFE.total_seconds()),
            "interval": devices.INTERVAL,
        }
    )


# What a tool is told while it has no token yet, in the words of RFC 8628.

WAITING = {
    "pending": ("authorization_pending", "Nobody has answered yet. Ask again."),
    "denied": ("access_denied", "The sign-in was refused."),
    "expired": ("expired_token", "The sign-in ran out, or was already used. Start again."),
}


@_open
def device_token(request: HttpRequest) -> HttpResponse:
    """Give a tool its token once a person has agreed, and until then say why not."""

    try:
        claim = devices.claim(str(_given(request).get("device_code", "")))
    except services.NotPermitted:
        claim = devices.Claim("denied")

    if claim.token is None:
        code, says = WAITING[claim.state]

        return refusal(400, code, says)

    person = claim.token.user
    assert person is not None

    return JsonResponse(
        {
            "token": claim.secret,
            "account": person.username,
            "name": claim.token.name,
            "expires": claim.token.expires_at.isoformat() if claim.token.expires_at else None,
        }
    )


@endpoint("GET", deploy_token=True)
def whoami(request: HttpRequest, token: Token) -> HttpResponse:
    """Say who a token is and what it reaches."""

    person = _person(token)
    reach: list[str] | None

    if token.kind == Token.Kind.DEPLOY:
        reach = [token.site.slug] if token.site is not None else []
    else:
        reach = None if token.all_sites else [site.slug for site in token.sites.all()]

    return JsonResponse(
        {
            "account": person.username if person is not None else None,
            "platform_admin": person is not None and person.is_platform_admin,
            "token": {
                "kind": token.kind,
                "name": token.name,
                "read_only": token.read_only,
                "sites": reach,
                "expires": token.expires_at.isoformat() if token.expires_at else None,
            },
        }
    )


@endpoint("GET")
def sites(request: HttpRequest, token: Token) -> HttpResponse:
    """List the sites a token's person may see, as far as the token reaches."""

    assert token.user is not None
    seen = services.sites_visible_to(token.user)

    return JsonResponse({"sites": [site_json(request, site) for site in seen]})


@endpoint("GET")
def site(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Describe one site: the hub's record of it and what its daemon says of it now.

    The releases and the rollout are the daemon's own messages, written as
    JSON with the admin API's field names.
    """

    found = _site(token, owner, name)
    now = services.live_site(found, _person(token), feed=False)

    return JsonResponse(
        site_json(request, found)
        | {
            "roles": [str(rule) for rule in services.roles_on(token.user, found)]
            if token.user is not None
            else [],
            "live": {
                "error": now.error,
                "muru_version": now.muru_version,
                "current_release": now.current_release,
                "previous_release": now.previous_release,
                "maintenance": now.maintenance,
                "releases": [message(release) for release in now.releases],
                "rollout": message(now.rollout) if now.rollout is not None else None,
            },
        }
    )


def _flag(request: HttpRequest, name: str) -> bool | None:
    """Read a yes or no from a request's query, or None where it says neither."""

    value = request.GET.get(name, "").strip().lower()

    if value in {"1", "true", "yes"}:
        return True

    if value in {"0", "false", "no"}:
        return False

    if value:
        raise services.ActionRefused(f"Give {name} as true or false.")

    return None


def _number(request: HttpRequest, name: str, default: int) -> int:
    """Read a whole number from a request's query, or the default where it gives none."""

    value = request.GET.get(name, "").strip()

    if not value:
        return default

    if not value.isdecimal():
        raise services.ActionRefused(f"Give {name} as a whole number.")

    return int(value)


def _given(request: HttpRequest) -> dict[str, Any]:
    """Read the JSON object a request carries as its body, or an empty one where it has none."""

    if not request.body:
        return {}

    try:
        given = json.loads(request.body)
    except ValueError:
        raise services.ActionRefused("Give the request's body as JSON.") from None

    if not isinstance(given, dict):
        raise services.ActionRefused("Give the request's body as a JSON object.")

    return given


@endpoint("GET", "POST", deploy_token=True)
def deploys(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """List a site's newest deploys, or with POST deploy the source archive in the body.

    The archive is a tar file, gzipped or not, sent as the request's body with its
    SHA-256 and what it says of itself in the query. Muru's edge receives
    the body, having asked this view first with the request's headers
    alone, and the view keeps the file it stored, which for a body sent
    with a `Content-Encoding` is the decoded one. The answer comes once
    the archive is kept and the deploy is queued, and says where to follow
    it.
    """

    found = _site(token, owner, name)

    if request.method == "GET":
        if token.kind == Token.Kind.DEPLOY:
            raise services.NotPermitted("A deploy token follows its own deploys, one at a time.")

        listed = services.deploys_of(found, _person(token))

        return JsonResponse({"deploys": [deploy_json(deploy, request) for deploy in listed]})

    # An archive that says it is too large is refused before any of it is
    # read. One sent compressed says its compressed length, so the file the
    # edge decoded is held to the limit once it is kept.

    length = request.headers.get("Content-Length", "")

    if length.isdecimal() and int(length) > settings.HUB_MAX_ARCHIVE_BYTES:
        return refusal(
            413,
            "too-large",
            f"The source archive is larger than {settings.HUB_MAX_ARCHIVE_BYTES} bytes.",
        )

    # `hold` alone is the short way to ask for the strategy of that name.

    strategy = request.GET.get("strategy", "").strip() or (
        "hold" if _flag(request, "hold") else "switch"
    )

    if strategy not in {"switch", "hold", "canary"}:
        return refusal(400, "refused", "Give strategy as switch, hold or canary.")

    sha256 = request.GET.get("sha256", "").strip().lower()
    asked: dict[str, Any] = {
        "commit": request.GET.get("commit", "").strip().lower(),
        "ref": request.GET.get("ref", "").strip(),
        "dirty": _flag(request, "dirty"),
        "description": request.GET.get("description", "").strip(),
        "hold": strategy == "hold",
        "before_traffic": [name.strip() for name in request.GET.getlist("before_traffic")],
        "canary": services.canary_of(
            request.GET.get("steps", "10,50"),
            _number(request, "step_hold", 60),
            _number(request, "min_requests", 20),
            request.GET.get("capacity", "").strip() or "own",
        )
        if strategy == "canary"
        else None,
    }

    # The edge asks first, with the headers alone: an answer of 200 lets it
    # read the body, and a refusal is the caller's answer, with nothing of
    # the archive read.

    if uploads.is_precheck(request.META):
        services.check_upload(found, sha256, _person(token), **asked)

        return HttpResponse(status=200)

    received = uploads.files(request.META)

    if len(received) != 1:
        return refusal(
            400,
            "refused",
            "Send the source archive as the request's body, which this hub's edge receives.",
        )

    deploy = services.deploy_upload(found, received[0], sha256, _person(token), **asked)

    response = JsonResponse(deploy_json(deploy, request), status=202)
    response["Location"] = _url(request, "api-deploy", owner, name, deploy.pk)

    return response


@endpoint("GET", deploy_token=True)
def deploy(request: HttpRequest, token: Token, owner: str, name: str, deploy: int) -> HttpResponse:
    """Say how far one deploy has got."""

    found = services.deploy_of(_site(token, owner, name), deploy, _person(token))

    return JsonResponse(deploy_json(found, request))


@endpoint("GET", deploy_token=True)
def deploy_log(
    request: HttpRequest, token: Token, owner: str, name: str, deploy: int
) -> HttpResponse:
    """Read the last lines of the log of the release a deploy made, oldest first."""

    lines = services.deploy_log_of(
        _site(token, owner, name), deploy, _person(token), _number(request, "lines", 50)
    )

    return JsonResponse({"lines": lines})


@endpoint("POST")
def deploy_approve(
    request: HttpRequest, token: Token, owner: str, name: str, deploy: int
) -> HttpResponse:
    """Let a deploy that waits for a member's approval move traffic as it asked."""

    return _said(services.approve_deploy(_site(token, owner, name), deploy, _person(token)))


@endpoint("POST")
def deploy_decline(
    request: HttpRequest, token: Token, owner: str, name: str, deploy: int
) -> HttpResponse:
    """Turn down a deploy that waits for a member's approval, and stop its release."""

    return _said(services.decline_deploy(_site(token, owner, name), deploy, _person(token)))


@endpoint("GET", "POST")
def policy(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Say a site's deploy policy, or with POST set it.

    The policy is set as JSON: `traffic`, one of `asked`, `canary` and
    `approval`, and `committed_only`, true or false. What is left out is
    kept as it was.
    """

    found = _site(token, owner, name)

    if request.method == "POST":
        given = _given(request)
        committed_only = given.get("committed_only", found.committed_only)

        if not isinstance(committed_only, bool):
            raise services.ActionRefused("Give committed_only as true or false.")

        said = services.set_deploy_policy(
            found,
            str(given.get("traffic") or found.traffic_policy),
            committed_only,
            _person(token),
        )
        found.refresh_from_db()

        return JsonResponse({"message": said, "policy": policy_json(found)})

    return JsonResponse({"policy": policy_json(found)})


@endpoint("GET", deploy_token=True)
def deploy_stream(
    request: HttpRequest, token: Token, owner: str, name: str, deploy: int
) -> HttpResponse:
    """Stream a deploy's steps as they happen, until it has finished.

    The request is handed to an ASGI application on the worker's event loop
    (Muru's handoff), as a site's page is. Where the hub cannot do that the
    answer is 501, and the caller asks for the deploy's state instead.
    """

    found = services.deploy_of(_site(token, owner, name), deploy, _person(token))

    return _hand_on(request, stream.deploy_stream, deploy=found.pk)


def _hand_on(request: HttpRequest, application: Any, **state: Any) -> HttpResponse:
    """Hand a request to an ASGI application that streams its answer (Muru's handoff).

    Where the hub cannot do that the answer is 501, and the caller asks for
    what the stream would have sent as a bounded read instead.
    """

    bridge = request.META.get("muru.wsgi_to_asgi")

    if bridge is None:
        return refusal(501, "cannot-stream", "This hub cannot stream; ask without the stream.")

    bridge.scope["state"].update(state)

    try:
        bridge.handoff(application)
    except RuntimeError:
        return refusal(501, "cannot-stream", "This hub cannot stream; ask without the stream.")

    return HttpResponse()


def _said(text: str) -> JsonResponse:
    """Answer an action that was taken with what came of it, as a page would show it."""

    return JsonResponse({"message": text})


def _live(found: Site, token: Token) -> services.LiveSite:
    """Ask a site's daemon what it holds, and answer 502 for a daemon that does not say."""

    now = services.live_site(found, _person(token), feed=False)

    if now.error:
        raise services.SiteUnreachable(now.error)

    return now


@endpoint("GET")
def releases(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """List a site's releases, newest first, as the daemon's own messages."""

    now = _live(_site(token, owner, name), token)

    return JsonResponse(
        {
            "current_release": now.current_release,
            "previous_release": now.previous_release,
            "releases": [message(release) for release in now.releases],
        }
    )


@endpoint("POST")
def rollback(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Move a site's traffic back to the release that served before."""

    return _said(services.roll_back(_site(token, owner, name), _person(token)))


@endpoint("POST")
def promote(
    request: HttpRequest, token: Token, owner: str, name: str, release: str
) -> HttpResponse:
    """Move a site's traffic to one of its releases."""

    return _said(services.promote(_site(token, owner, name), release, _person(token)))


@endpoint("POST")
def preview(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Make links that show one of a site's releases to a browser, whatever serves.

    The answer is a secret, and is not to be kept by anything between the
    hub and whoever asked.
    """

    given = _given(request)
    release = given.get("release", "")

    if not isinstance(release, str):
        raise services.ActionRefused("Give release as text.")

    if not isinstance(given.get("new_secret", False), bool):
        raise services.ActionRefused("Give new_secret as true or false.")

    made = services.preview(
        _site(token, owner, name),
        release,
        _whole(given, "valid_for", 0),
        given.get("new_secret", False),
        _person(token),
    )
    answer = JsonResponse(
        {
            "release": made.release,
            "links": made.links,
            "header": made.header,
            "valid_for": made.valid_for,
            "unreachable": made.unreachable,
        }
    )
    answer.headers["Cache-Control"] = "no-store"

    return answer


@endpoint("GET", "POST")
def rollout(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Say how a site's latest rollout stands, or with POST start a canary of a held release.

    A canary is asked for as JSON: its `release`, its `steps` as rising
    percentages, each step's `hold_seconds`, the `min_requests` a step
    needs before it is judged and its `capacity`, `own` or `shared`.
    """

    found = _site(token, owner, name)

    if request.method == "GET":
        latest = _live(found, token).rollout

        return JsonResponse({"rollout": message(latest) if latest is not None else None})

    given = _given(request)
    steps = given.get("steps", "10,50")

    said = services.start_rollout(
        found,
        str(given.get("release", "")),
        ",".join(map(str, steps)) if isinstance(steps, list) else str(steps),
        _whole(given, "hold_seconds", 60),
        _whole(given, "min_requests", 20),
        _person(token),
        capacity=str(given.get("capacity") or "own"),
    )

    return _said(said)


def _whole(given: dict[str, Any], name: str, default: int) -> int:
    """Read a whole number from a JSON object, or the default where it gives none."""

    value = given.get(name, default)

    if isinstance(value, bool) or not isinstance(value, int):
        raise services.ActionRefused(f"Give {name} as a whole number.")

    return value


@endpoint("POST")
def rollout_control(
    request: HttpRequest, token: Token, owner: str, name: str, action: str
) -> HttpResponse:
    """Pause, resume, promote or abort a site's rollout."""

    return _said(services.control_rollout(_site(token, owner, name), action, _person(token)))


@endpoint("POST")
def restart(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Restart the workers of a site's serving release, one at a time."""

    return _said(services.restart(_site(token, owner, name), _person(token)))


@endpoint("POST")
def restart_cancel(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Stop a restart of a site's workers that is under way."""

    return _said(services.cancel_restart(_site(token, owner, name), _person(token)))


@endpoint("POST")
def maintenance(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Turn a site's maintenance page on or off, as the JSON `on` says."""

    turned = _given(request).get("on")

    if not isinstance(turned, bool):
        raise services.ActionRefused("Give on as true or false.")

    return _said(services.set_maintenance(_site(token, owner, name), turned, _person(token)))


@endpoint("GET")
def site_settings(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Give a site's own settings as a release made now would take them.

    They are the variables set on the site, the secrets its releases name
    or that were given a value, each with whether it has one and never the
    value, and the Muru the site runs.
    """

    found = services.settings_of(_site(token, owner, name), _person(token))

    return JsonResponse(
        {
            "env": found.env,
            "secrets": [
                {
                    "name": secret.name,
                    "variables": secret.variables,
                    "set": secret.has_value,
                    "set_at": secret.set_at.isoformat() if secret.set_at else None,
                }
                for secret in found.secrets
            ],
            "muru": found.muru_version,
        }
    )


@endpoint("POST")
def env(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Set some of a site's own environment variables and remove others.

    The JSON gives `set`, an object of names and values, and `unset`, a
    list of names.
    """

    given = _given(request)
    setting, unset = given.get("set", {}), given.get("unset", [])

    if not isinstance(setting, dict) or not all(
        isinstance(value, str) for value in setting.values()
    ):
        raise services.ActionRefused("Give set as an object of names and their values, as text.")

    if not isinstance(unset, list) or not all(isinstance(item, str) for item in unset):
        raise services.ActionRefused("Give unset as a list of names.")

    return _said(services.set_env(_site(token, owner, name), setting, unset, _person(token)))


@endpoint("POST")
def secret(request: HttpRequest, token: Token, owner: str, name: str, secret: str) -> HttpResponse:
    """Give one of a site's secrets the value in the JSON's `value`, never to be shown again."""

    value = _given(request).get("value")

    if not isinstance(value, str):
        raise services.ActionRefused("Give value as text.")

    return _said(services.set_secret(_site(token, owner, name), secret, value, _person(token)))


@endpoint("POST")
def secret_remove(
    request: HttpRequest, token: Token, owner: str, name: str, secret: str
) -> HttpResponse:
    """Remove the value of one of a site's secrets."""

    return _said(services.remove_secret(_site(token, owner, name), secret, _person(token)))


@endpoint("POST")
def redeploy(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Deploy the source of the serving release again, as a new release.

    It is how a change to the site's own settings reaches its workers. The
    answer is the deploy, queued, and where to follow it, as an upload's is.
    """

    made = services.redeploy(_site(token, owner, name), _person(token))

    response = JsonResponse(deploy_json(made, request), status=202)
    response["Location"] = _url(request, "api-deploy", owner, name, made.pk)

    return response


@endpoint("POST")
def releases_prune(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Remove a site's old releases and unused sources, or with `dry_run` say what would go."""

    given = _given(request)
    dry_run = given.get("dry_run", False)

    if not isinstance(dry_run, bool):
        raise services.ActionRefused("Give dry_run as true or false.")

    pruned = services.prune_releases(
        _site(token, owner, name),
        _whole(given, "keep", pruning.KEEP),
        _person(token),
        dry_run=dry_run,
    )

    return JsonResponse(
        {
            "message": pruned.said,
            "dry_run": pruned.dry_run,
            "keep": pruned.keep,
            "removed": pruned.removed,
            "not_removed": pruned.left,
            "kept": pruned.kept,
            "sources": pruned.sources,
            "freed": pruned.freed,
        }
    )


@endpoint("GET")
def commands(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """List the commands a site's serving release declares, as the daemon's own messages."""

    declared = services.commands_of(_site(token, owner, name), _person(token))

    return JsonResponse({"commands": [message(command) for command in declared]})


def _run_urls(request: HttpRequest, owner: str, name: str, run: int) -> dict[str, str]:
    """Say where a run of a command is asked for and where its output is followed."""

    return {
        "url": _url(request, "api-run", owner, name, run),
        "stream": _url(request, "api-run-stream", owner, name, run),
    }


@endpoint("POST")
def command_runs(
    request: HttpRequest, token: Token, owner: str, name: str, command: str
) -> HttpResponse:
    """Run one of the commands a site's serving release declares.

    Its inputs are given as JSON, by name, under `inputs`. The answer comes
    once the run has started, and says where to follow it.
    """

    inputs = _given(request).get("inputs", {})

    if not isinstance(inputs, dict) or not all(isinstance(value, str) for value in inputs.values()):
        raise services.ActionRefused("Give inputs as an object of names and text values.")

    run = services.run_command(_site(token, owner, name), command, inputs, _person(token))
    response = JsonResponse({"run": run, **_run_urls(request, owner, name, run)}, status=202)
    response["Location"] = _url(request, "api-run", owner, name, run)

    return response


@endpoint("GET")
def runs(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """List the runs of a site's commands that its daemon keeps, those under way first."""

    kept = services.command_runs_of(_site(token, owner, name), _person(token))

    return JsonResponse(
        {"runs": [message(run) | _run_urls(request, owner, name, run.run) for run in kept]}
    )


def _run(token: Token, owner: str, name: str, run: int, lines: int) -> services.CommandRun:
    """Find one run of a site's command, or answer that the site has none by that id."""

    found = services.command_run(_site(token, owner, name), run, _person(token), lines)

    if found is None:
        raise Http404(f"{owner}/{name} has no run {run}.")

    return found


@endpoint("GET")
def run(request: HttpRequest, token: Token, owner: str, name: str, run: int) -> HttpResponse:
    """Say how one run of a command stands, with the last lines it wrote."""

    lines = max(0, min(_number(request, "lines", 100), services.MAX_LOG_LINES))
    found = _run(token, owner, name, run, lines)

    return JsonResponse(
        {
            "run": message(found.record) | _run_urls(request, owner, name, run),
            "output": found.output if lines else [],
        }
    )


@endpoint("POST")
def run_stop(request: HttpRequest, token: Token, owner: str, name: str, run: int) -> HttpResponse:
    """Stop a run of a site's command that is under way."""

    return _said(services.stop_command_run(_site(token, owner, name), run, _person(token)))


@endpoint("GET")
def run_stream(request: HttpRequest, token: Token, owner: str, name: str, run: int) -> HttpResponse:
    """Stream what a run of a command writes, until the run ends.

    The events are `log-reset`, `log` for each line, the last five hundred
    first, and `finished` once the run has ended.
    """

    # The run must be this site's before its output is sent anywhere.

    _run(token, owner, name, run, 0)
    address, secret = services.stream_of(_site(token, owner, name), _person(token))

    return _hand_on(request, live.run_stream, helper_address=address, helper_token=secret, run=run)


@endpoint("GET")
def logs(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Read the last lines of a site's serving release's log, oldest first."""

    lines = services.log_of(
        _site(token, owner, name), _person(token), _number(request, "lines", 100)
    )

    return JsonResponse({"lines": lines})


@endpoint("GET")
def logs_stream(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Stream a site's serving release's log: its last lines, then each line as it is written.

    Each line is a `log` event. When traffic moves to another release, the
    stream goes on with that release's log.
    """

    address, secret = services.stream_of(_site(token, owner, name), _person(token))
    lines = min(_number(request, "lines", 100), services.MAX_LOG_LINES)

    return _hand_on(
        request,
        live.site_stream,
        helper_address=address,
        helper_token=secret,
        feed={"events": False, "page": False, "lines": lines},
    )


def _event(event: Any) -> str:
    """Write one of the daemon's events for a stream, as the admin API gives it."""

    return json.dumps(message(event))


@endpoint("GET")
def events(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Read a site's daemon's most recent events, oldest first, as its own messages."""

    recent = services.events_of(
        _site(token, owner, name), _person(token), _number(request, "last", 30)
    )

    return JsonResponse({"events": [message(event) for event in recent]})


@endpoint("GET")
def events_stream(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """Stream a site's daemon's events: its most recent, then each as it is recorded.

    Each is an `event` event whose data is the daemon's own message as JSON.
    """

    address, secret = services.stream_of(_site(token, owner, name), _person(token))
    last = min(_number(request, "last", 30), services.MAX_EVENTS)

    return _hand_on(
        request,
        live.site_stream,
        helper_address=address,
        helper_token=secret,
        feed={"log": False, "page": False, "last": last, "write_event": _event},
    )
