"""A description of the hub's API, which the hub serves at the API's root.

It is an OpenAPI document written from the table below, so that a client's
tests can be checked against it (specification section 2.6). A call is
added here in the same change as its view.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

VERSION = "v1"


@dataclass(frozen=True)
class Call:
    """One call of the API."""

    method: str
    path: str
    summary: str
    deploy_token: bool = False
    token: bool = True
    query: dict[str, str] = field(default_factory=dict)
    body: tuple[str, ...] = ()
    takes: dict[str, str] = field(default_factory=dict)
    answers: dict[int, str] = field(default_factory=dict)


SITE = "/sites/{owner}/{name}"

CALLS = (
    Call(
        "POST",
        "/device",
        "Ask for a tool to be signed in: the codes, and the page where a person answers",
        token=False,
        takes={"client": "What the tool is, for the person who answers to read"},
    ),
    Call(
        "POST",
        "/device/token",
        "The token, once a person has agreed",
        token=False,
        takes={"device_code": "The device code the tool was given (required)"},
        answers={
            200: "The token, shown this once, and whose it is",
            400: "No token yet: authorization_pending, access_denied or expired_token",
        },
    ),
    Call("GET", "/whoami", "Who the token is and what it reaches", deploy_token=True),
    Call("GET", "/sites", "The sites the token's person may see"),
    Call("GET", SITE, "One site: the hub's record and what its daemon says of it now"),
    Call("GET", f"{SITE}/deploys", "The site's newest deploys"),
    Call(
        "POST",
        f"{SITE}/deploys",
        "Deploy the source archive in the request's body, which may be sent compressed "
        "with a Content-Encoding of gzip, zstd or br",
        deploy_token=True,
        query={
            "sha256": "The archive's SHA-256, as 64 hexadecimal digits (required)",
            "commit": "The commit the source is at",
            "ref": "The branch or tag the source is at",
            "dirty": "Whether the source had uncommitted changes, true or false",
            "description": "What the deploy is, in a few words",
            "hold": "Start the release and leave traffic where it is, true or false",
            "strategy": "How traffic moves once the release is ready: switch (the default), "
            "hold or canary",
            "before_traffic": "A declared command to run with the release before it takes "
            "traffic; give it once for each command, in order",
            "steps": "A canary's steps, as rising percentages such as 10,50",
            "step_hold": "How long each step of a canary holds, in seconds",
            "min_requests": "The requests a step of a canary needs before it is judged",
            "capacity": "How a canary's releases are sized: own (the default), each at its own "
            "size, or shared, the two sharing the serving release's workers",
        },
        body=("application/x-tar", "application/gzip"),
        answers={
            202: "The deploy, queued, with what the site's deploy policy changed of it",
            413: "The archive is larger than the hub takes",
            415: "The body has a Content-Encoding other than gzip, zstd or br",
        },
    ),
    Call("GET", f"{SITE}/deploys/{{deploy}}", "How far one deploy has got", deploy_token=True),
    Call(
        "GET",
        f"{SITE}/deploys/{{deploy}}/log",
        "The last lines of the log of the release the deploy made, oldest first, "
        "which say why a release did not start",
        deploy_token=True,
        query={"lines": "How many lines, 50 unless said"},
    ),
    Call(
        "GET",
        f"{SITE}/deploys/{{deploy}}/stream",
        "The deploy's steps as Server-Sent Events, until it has finished",
        deploy_token=True,
        answers={200: "A stream of deploy and finished events", 501: "This hub cannot stream"},
    ),
    Call(
        "POST",
        f"{SITE}/deploys/{{deploy}}/approve",
        "Let a deploy that waits for a member's approval move traffic as it asked",
    ),
    Call(
        "POST",
        f"{SITE}/deploys/{{deploy}}/decline",
        "Turn down a deploy that waits for a member's approval, and stop its release",
    ),
    Call("GET", f"{SITE}/policy", "The site's deploy policy"),
    Call(
        "POST",
        f"{SITE}/policy",
        "Set the site's deploy policy",
        takes={
            "traffic": "How a deploy may move traffic: asked, as each deploy asks; canary, a "
            "deploy that asks to switch goes as a canary; approval, a release waits held "
            "until a member approves its deploy",
            "committed_only": "true to refuse a deploy that does not come from a commit with "
            "no uncommitted changes",
        },
    ),
    Call(
        "POST",
        f"{SITE}/redeploy",
        "Deploy the source of the serving release again, as a new release that takes the "
        "site's settings as they now are",
        answers={202: "The deploy, queued"},
    ),
    Call(
        "GET",
        f"{SITE}/settings",
        "The site's own environment variables, its secrets with whether each has a value and "
        "never the value, and the Muru the site runs",
    ),
    Call(
        "POST",
        f"{SITE}/env",
        "Set some of the site's own environment variables and remove others",
        takes={
            "set": "The variables to set, an object of names and values",
            "unset": "The variables to remove, a list of names",
        },
    ),
    Call(
        "POST",
        f"{SITE}/secrets/{{secret}}",
        "Give one of the site's secrets a value, which is never shown again",
        takes={"value": "The secret's value, as text (required)"},
    ),
    Call(
        "POST",
        f"{SITE}/secrets/{{secret}}/remove",
        "Remove the value of one of the site's secrets",
    ),
    Call("GET", f"{SITE}/releases", "The site's releases, newest first, as the daemon gives them"),
    Call(
        "POST",
        f"{SITE}/releases/{{release}}/promote",
        "Move the site's traffic to one of its releases",
    ),
    Call(
        "POST",
        f"{SITE}/preview",
        "Make links that show one of the site's releases to a browser, whatever serves; "
        "the links and the header are secrets",
        takes={
            "release": "The release, such as r7; the site's one held release unless said",
            "valid_for": "How many seconds the links last, 60 unless said and at most 3600",
            "new_secret": "true to end every link and header given out before",
        },
    ),
    Call("POST", f"{SITE}/rollback", "Move the site's traffic back to the release before"),
    Call("GET", f"{SITE}/rollout", "The site's latest rollout, under way or ended"),
    Call(
        "POST",
        f"{SITE}/rollout",
        "Start a canary of a held release",
        takes={
            "release": "The held release to try (required)",
            "steps": "Its steps, as rising percentages: a list, or text such as 10,50",
            "hold_seconds": "How long each step holds",
            "min_requests": "The requests a step needs before it is judged",
            "capacity": "own (the default): each release at its own size; shared: the two "
            "share the serving release's workers, each by its share of the traffic",
        },
    ),
    Call(
        "POST",
        f"{SITE}/rollout/{{action}}",
        "Pause, resume, promote or abort the site's rollout",
    ),
    Call("POST", f"{SITE}/restart", "Restart the serving release's workers, one at a time"),
    Call("POST", f"{SITE}/restart/cancel", "Stop a restart that is under way"),
    Call(
        "POST",
        f"{SITE}/maintenance",
        "Turn the site's maintenance page on or off",
        takes={"on": "true or false (required)"},
    ),
    Call(
        "POST",
        f"{SITE}/releases/prune",
        "Remove the site's old releases and the sources no release is left from",
        takes={
            "keep": "How many of the newest releases to keep, beside the serving release and "
            "the one a rollback restores; 3 where none is given",
            "dry_run": "true to change nothing and say what would go",
        },
        answers={200: "What was removed, or would be, and the bytes given back"},
    ),
    Call("GET", f"{SITE}/commands", "The commands the serving release declares"),
    Call(
        "POST",
        f"{SITE}/commands/{{command}}/runs",
        "Run a declared command",
        takes={"inputs": "The command's inputs, as an object of names and text values"},
        answers={202: "The run's id, where to ask for it and where to follow it"},
    ),
    Call("GET", f"{SITE}/runs", "The runs of the site's commands that its daemon keeps"),
    Call(
        "GET",
        f"{SITE}/runs/{{run}}",
        "One run of a command, with the last lines it wrote",
        query={"lines": "How many of its last lines to give, 100 unless said"},
    ),
    Call("POST", f"{SITE}/runs/{{run}}/stop", "Stop a run that is under way"),
    Call(
        "GET",
        f"{SITE}/runs/{{run}}/stream",
        "What a run writes as Server-Sent Events, until it ends",
        answers={200: "A stream of log and finished events", 501: "This hub cannot stream"},
    ),
    Call(
        "GET",
        f"{SITE}/logs",
        "The last lines of the serving release's log, oldest first",
        query={"lines": "How many lines, 100 unless said"},
    ),
    Call(
        "GET",
        f"{SITE}/logs/stream",
        "The serving release's log as Server-Sent Events, for as long as it is followed",
        query={"lines": "How many of its last lines to send first, 100 unless said"},
        answers={200: "A stream of log events", 501: "This hub cannot stream"},
    ),
    Call(
        "GET",
        f"{SITE}/events",
        "The daemon's most recent events, oldest first",
        query={"last": "How many events, 30 unless said"},
    ),
    Call(
        "GET",
        f"{SITE}/events/stream",
        "The daemon's events as Server-Sent Events, for as long as they are followed",
        query={"last": "How many of its most recent events to send first, 30 unless said"},
        answers={200: "A stream of event events", 501: "This hub cannot stream"},
    ),
)

REFUSALS = {
    400: "What was given is wrong",
    401: "No token that works was given",
    403: "The token's holder has no right to this",
    404: "There is no such thing, or none the token's holder may see",
    502: "The site's daemon did not answer",
}


def _operation(call: Call) -> dict[str, Any]:
    """Write one call as an OpenAPI operation."""

    names = [part[1:-1] for part in call.path.split("/") if part.startswith("{")]
    parameters: list[dict[str, Any]] = [
        {
            "name": name,
            "in": "path",
            "required": True,
            "schema": {"type": "integer" if name in {"deploy", "run"} else "string"},
        }
        for name in names
    ]
    parameters += [
        {
            "name": name,
            "in": "query",
            "required": "(required)" in says,
            "description": says,
            "schema": {"type": "string"},
        }
        for name, says in call.query.items()
    ]

    answers = call.answers or {200: call.summary}
    responses: dict[str, Any] = {
        str(status): {"description": says} for status, says in (answers | REFUSALS).items()
    }

    operation: dict[str, Any] = {
        "summary": call.summary,
        "parameters": parameters,
        "responses": responses,
        "x-deploy-token": call.deploy_token,
    }

    if not call.token:
        operation["security"] = []

    if call.body:
        operation["requestBody"] = {
            "required": True,
            "content": {
                kind: {"schema": {"type": "string", "format": "binary"}} for kind in call.body
            },
        }

    if call.takes:
        operation["requestBody"] = {
            "required": any("(required)" in says for says in call.takes.values()),
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            name: {"description": says} for name, says in call.takes.items()
                        },
                        "required": [
                            name for name, says in call.takes.items() if "(required)" in says
                        ],
                    }
                }
            },
        }

    return operation


def document(hub_url: str) -> dict[str, Any]:
    """Write the whole description, for a hub that answers at the address given."""

    paths: dict[str, dict[str, Any]] = {}

    for call in CALLS:
        paths.setdefault(call.path, {})[call.method.lower()] = _operation(call)

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "muru-hosting",
            "version": VERSION,
            "description": "The hub's actions over HTTP. A proof of concept: nothing here is "
            "stable. Every call takes a token as a bearer token, but this one and the two "
            "that sign a tool in; a call marked x-deploy-token also takes a site's deploy token.",
        },
        "servers": [{"url": f"{hub_url.rstrip('/')}/api/{VERSION}"}],
        "components": {
            "securitySchemes": {"token": {"type": "http", "scheme": "bearer"}},
            "schemas": {
                "Refusal": {
                    "type": "object",
                    "properties": {
                        "error": {
                            "type": "object",
                            "properties": {
                                "code": {"type": "string"},
                                "message": {"type": "string"},
                            },
                        }
                    },
                }
            },
        },
        "security": [{"token": []}],
        "paths": paths,
    }
