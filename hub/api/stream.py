"""A deploy's steps streamed to whoever follows it (specification section 2.6).

A view checks the token, then hands the request to `deploy_stream` on the
worker's event loop (Muru's handoff), so following a deploy holds no WSGI
thread. The stream is Server-Sent Events:

- `deploy`, with the deploy as the API describes it, first as it stands
  and then each time its state, its step, its release or its message
  changes;

- `finished`, with the deploy as it ended, after which the stream closes.

A deploy's early steps are the hub's own and make no event at the site, so
the stream reads the hub's record of the deploy, not the daemon's events.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from hub.hosting.models import Deploy

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

# How often the deploy's record is read, and how often a comment is sent on
# a quiet stream so that the edge and any proxy see the response is alive.

POLL = 0.5
HEARTBEAT = 15.0


def sse(event: str, data: str = "") -> bytes:
    """Write one Server-Sent Event."""

    lines = "".join(f"data: {line}\n" for line in data.split("\n"))

    return f"event: {event}\n{lines}\n".encode()


async def _read(deploy: int) -> Deploy | None:
    """Read a deploy's record afresh, with the site its description names."""

    return await (
        Deploy.objects.select_related("site__owner", "approved_by").filter(pk=deploy).afirst()
    )


async def deploy_stream(scope: Scope, receive: Receive, send: Send) -> None:
    """Send a deploy's steps until it has finished or whoever follows it has gone."""

    from hub.api.views import deploy_json

    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/event-stream; charset=utf-8"),
                (b"cache-control", b"no-cache"),
            ],
        }
    )

    async def body(chunk: bytes, more: bool = True) -> None:
        await send({"type": "http.response.body", "body": chunk, "more_body": more})

    async def follow() -> None:
        seen: tuple[str, str, str, str] | None = None
        quiet = 0.0

        while True:
            deploy = await _read(scope["state"]["deploy"])

            if deploy is None:
                await body(sse("finished", "{}"), more=False)

                return

            now = (deploy.state, deploy.step, deploy.release, deploy.message)

            if now != seen:
                seen, quiet = now, 0.0
                await body(sse("deploy", json.dumps(deploy_json(deploy))))

            if deploy.finished_at is not None:
                await body(sse("finished", json.dumps(deploy_json(deploy))), more=False)

                return

            await asyncio.sleep(POLL)
            quiet += POLL

            if quiet >= HEARTBEAT:
                quiet = 0.0
                await body(b": still here\n\n")

    stream = asyncio.create_task(follow())
    gone = asyncio.create_task(_disconnected(receive))
    await asyncio.wait({stream, gone}, return_when=asyncio.FIRST_COMPLETED)

    for task in (stream, gone):
        task.cancel()

        with contextlib.suppress(asyncio.CancelledError, OSError):
            await task


async def _disconnected(receive: Receive) -> None:
    """Return once whoever follows the deploy has gone away."""

    while True:
        message = await receive()

        if message["type"] == "http.disconnect":
            return
