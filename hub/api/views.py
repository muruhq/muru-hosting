"""The hub's API (specification section 2.6).

JSON over HTTP beneath `/api/v1/`, with a token in the `Authorization`
header. Each view finds who the token is, marks what follows as having come
through the API with that token, and acts through the service layer as a
page does, so that the role is checked and the audit entry written in the
same place whichever way an action came.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import wraps
from typing import Any

import wrapture
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from google.protobuf.json_format import MessageToDict

from hub.accounts.models import User
from hub.api import description, stream
from hub.hosting import callers, services, tokens
from hub.hosting.models import AuditEntry, Deploy, Site, Token

View = Callable[..., HttpResponse]

# How much of an upload is read at a time.

CHUNK = 64 * 1024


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
    refuses is answered 403 where the caller has no right to it, and 400
    where what it gave was wrong.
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
    }


def deploy_json(deploy: Deploy, request: HttpRequest | None = None) -> dict[str, Any]:
    """Describe a deploy: what was asked for and how far its job has got."""

    described: dict[str, Any] = {
        "id": deploy.pk,
        "site": deploy.site.slug,
        "state": deploy.state,
        "finished": deploy.finished_at is not None,
        "release": deploy.release,
        "message": deploy.message,
        "hold": deploy.hold,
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

    return described


@csrf_exempt
@login_not_required
def describe(request: HttpRequest) -> HttpResponse:
    """Describe the API, to anyone: its calls, what each takes and what a refusal looks like."""

    return JsonResponse(description.document(settings.HUB_URL))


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
    live = services.live_site(found, _person(token), feed=False)

    def message(given: Any) -> dict[str, Any]:
        described: dict[str, Any] = MessageToDict(given, preserving_proto_field_name=True)

        return described

    return JsonResponse(
        site_json(request, found)
        | {
            "roles": [str(rule) for rule in services.roles_on(token.user, found)]
            if token.user is not None
            else [],
            "live": {
                "error": live.error,
                "muru_version": live.muru_version,
                "current_release": live.current_release,
                "previous_release": live.previous_release,
                "maintenance": live.maintenance,
                "releases": [message(release) for release in live.releases],
                "rollout": message(live.rollout) if live.rollout is not None else None,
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


def _chunks(request: HttpRequest) -> Iterator[bytes]:
    """Read a request's body a piece at a time, so that an upload is never held whole."""

    while chunk := request.read(CHUNK):
        yield chunk


@endpoint("GET", "POST", deploy_token=True)
def deploys(request: HttpRequest, token: Token, owner: str, name: str) -> HttpResponse:
    """List a site's newest deploys, or with POST deploy the source archive in the body.

    The archive is a gzipped tar file, sent as the request's body with its
    SHA-256 and what it says of itself in the query. The answer comes once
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
    # read. One that does not say is cut off at the limit as it arrives.
    # The body is read here, in this thread, because an application under
    # `muructl serve` cannot have the edge receive it (muruhq/muru#1151;
    # #58 here).

    length = request.headers.get("Content-Length", "")

    if length.isdecimal() and int(length) > settings.HUB_MAX_ARCHIVE_BYTES:
        return refusal(
            413,
            "too-large",
            f"The source archive is larger than {settings.HUB_MAX_ARCHIVE_BYTES} bytes.",
        )

    deploy = services.deploy_upload(
        found,
        _chunks(request),
        request.GET.get("sha256", "").strip().lower(),
        _person(token),
        commit=request.GET.get("commit", "").strip().lower(),
        ref=request.GET.get("ref", "").strip(),
        dirty=_flag(request, "dirty"),
        description=request.GET.get("description", "").strip(),
        hold=bool(_flag(request, "hold")),
    )

    response = JsonResponse(deploy_json(deploy, request), status=202)
    response["Location"] = _url(request, "api-deploy", owner, name, deploy.pk)

    return response


@endpoint("GET", deploy_token=True)
def deploy(request: HttpRequest, token: Token, owner: str, name: str, deploy: int) -> HttpResponse:
    """Say how far one deploy has got."""

    found = services.deploy_of(_site(token, owner, name), deploy, _person(token))

    return JsonResponse(deploy_json(found, request))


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
    bridge = request.META.get("muru.wsgi_to_asgi")

    if bridge is None:
        return refusal(501, "cannot-stream", "This hub cannot stream; ask for the deploy instead.")

    bridge.scope["state"]["deploy"] = found.pk

    try:
        bridge.handoff(stream.deploy_stream)
    except RuntimeError:
        return refusal(501, "cannot-stream", "This hub cannot stream; ask for the deploy instead.")

    return HttpResponse()
