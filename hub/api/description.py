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
    query: dict[str, str] = field(default_factory=dict)
    body: str = ""
    answers: dict[int, str] = field(default_factory=dict)


SITE = "/sites/{owner}/{name}"

CALLS = (
    Call("GET", "/whoami", "Who the token is and what it reaches", deploy_token=True),
    Call("GET", "/sites", "The sites the token's person may see"),
    Call("GET", SITE, "One site: the hub's record and what its daemon says of it now"),
    Call("GET", f"{SITE}/deploys", "The site's newest deploys"),
    Call(
        "POST",
        f"{SITE}/deploys",
        "Deploy the source archive in the request's body",
        deploy_token=True,
        query={
            "sha256": "The archive's SHA-256, as 64 hexadecimal digits (required)",
            "commit": "The commit the source is at",
            "ref": "The branch or tag the source is at",
            "dirty": "Whether the source had uncommitted changes, true or false",
            "description": "What the deploy is, in a few words",
            "hold": "Start the release and leave traffic where it is, true or false",
        },
        body="application/gzip",
        answers={202: "The deploy, queued", 413: "The archive is larger than the hub takes"},
    ),
    Call("GET", f"{SITE}/deploys/{{deploy}}", "How far one deploy has got", deploy_token=True),
    Call(
        "GET",
        f"{SITE}/deploys/{{deploy}}/stream",
        "The deploy's steps as Server-Sent Events, until it has finished",
        deploy_token=True,
        answers={200: "A stream of deploy and finished events", 501: "This hub cannot stream"},
    ),
)

REFUSALS = {
    400: "What was given is wrong",
    401: "No token that works was given",
    403: "The token's holder has no right to this",
    404: "There is no such thing, or none the token's holder may see",
}


def _operation(call: Call) -> dict[str, Any]:
    """Write one call as an OpenAPI operation."""

    names = [part[1:-1] for part in call.path.split("/") if part.startswith("{")]
    parameters: list[dict[str, Any]] = [
        {
            "name": name,
            "in": "path",
            "required": True,
            "schema": {"type": "integer" if name == "deploy" else "string"},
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

    if call.body:
        operation["requestBody"] = {
            "required": True,
            "content": {call.body: {"schema": {"type": "string", "format": "binary"}}},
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
            "stable. Every call but this one takes a token as a bearer token; a call marked "
            "x-deploy-token also takes a site's deploy token.",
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
