"""A site's log and events streamed to its page as they happen.

Specification section 2.1. A view checks who is asking, then hands the
request to `site_stream` on the worker's event loop (Muru's handoff), so a
stream that stays open for as long as the page does holds no WSGI thread.
The stream is Server-Sent Events:

- `log-reset`, then `log` for the lines of the serving release's log, the
  last hundred first. A page is sent the lines that came in a quarter of a
  second as one event, a line of data each, and of more than `LOG_BATCH_LINES`
  of them only the newest, after a `log-skipped` whose data is how many
  were left out. A follower through the API is sent every line, one to an
  event;

- `event` for each of the daemon's events, the last thirty first, as JSON;

- `changed` when an event arrives after those, for the page to ask the hub
  again for the part of it that the event may have changed.

The calls to the helper here are gRPC's asyncio calls, apart from the
client in `helper.py`, which serves the hub's ordinary requests and jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

import grpc
import grpc.aio
from muruhosting_stubs.muru.admin.v1 import admin_pb2, admin_pb2_grpc

from hub.hosting.models import APP

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

LOG_LINES = 100
EVENTS = 30

# How often a comment is sent on a quiet stream, so that the edge, and any
# proxy in front of it, sees the response is alive.

HEARTBEAT = 15.0

# How long a page's log lines are gathered before they are sent as one
# event, and the most lines one event carries: what a busy site writes past
# that is left out and counted, so that a page is sent a sample it can keep
# up with, not the whole log.

LOG_BATCH = 0.25
LOG_BATCH_LINES = 200

# How many events may wait to be sent before a page's log lines are kept
# back, for a browser that is not taking them as fast as they come.

BACKLOG = 20

# The most events sent as one piece of the response's body.

SEND_TOGETHER = 100

# How long to wait before asking again after the log could not be read, as
# it cannot be before a site's first release.

RETRY = 3.0

# The events after which the serving release, and so the log to follow, may
# be another.

SWITCHES = frozenset({"traffic.switched"})


def sse(event: str, data: str = "") -> bytes:
    """Write one Server-Sent Event, whose data may run to several lines."""

    lines = "".join(f"data: {line}\n" for line in data.split("\n"))

    return f"event: {event}\n{lines}\n".encode()


def event_json(event: admin_pb2.Event) -> str:
    """Write one of the daemon's events as the page reads it."""

    return json.dumps(
        {
            "sequence": event.sequence,
            "time": event.time_unix_ms,
            "type": event.type,
            "subject": event.subject,
            "level": event.level,
            "message": event.message,
        }
    )


class SiteFeed:
    """What one open page, or one follower through the API, is sent about one site.

    A page takes the log and the events together, with `log-reset` and
    `changed` to keep itself in step. A follower through the API takes one
    of the two (`log` or `events` alone), without those, and with each
    event written by `write_event`.
    """

    def __init__(
        self,
        address: str,
        token: str,
        *,
        log: bool = True,
        events: bool = True,
        page: bool = True,
        lines: int = LOG_LINES,
        last: int = EVENTS,
        write_event: Callable[[admin_pb2.Event], str] = event_json,
    ) -> None:
        self._address = address
        self._metadata = (("authorization", f"Bearer {token}"),)
        self._wants_log, self._wants_events, self._page = log, events, page
        self._lines, self._last = lines, last
        self._write_event = write_event
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1000)
        self._log: asyncio.Task[None] | None = None
        self._held: deque[str] = deque(maxlen=LOG_BATCH_LINES)
        self._left_out = 0
        self._batch: asyncio.TimerHandle | None = None

    async def run(self, send: Send) -> None:
        """Send the stream until the task is cancelled, which the page going away does."""

        async with grpc.aio.insecure_channel(self._address) as channel:
            stub = admin_pb2_grpc.AdminStub(channel)
            events = asyncio.create_task(self._events(stub))
            self._follow_log(stub)

            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(self._queue.get(), HEARTBEAT)
                    except TimeoutError:
                        chunk = b": still here\n\n"

                    # What else is waiting goes in the same piece of the
                    # body, so a burst is one write and not one for each
                    # event.

                    chunks = [chunk]

                    while len(chunks) < SEND_TOGETHER and not self._queue.empty():
                        chunks.append(self._queue.get_nowait())

                    await send(
                        {"type": "http.response.body", "body": b"".join(chunks), "more_body": True}
                    )
            finally:
                # Each follower is waited for once it is cancelled, so that
                # it has left gRPC's stream before the channel closes. One
                # still inside the stream when the worker's loop ends is
                # logged as a generator that could not be closed.

                if self._batch is not None:
                    self._batch.cancel()

                ending = [task for task in (events, self._log) if task is not None]

                for task in ending:
                    task.cancel()

                await asyncio.gather(*ending, return_exceptions=True)

    def _follow_log(self, stub: admin_pb2_grpc.AdminStub) -> None:
        """Start following the serving release's log, in place of any log followed before."""

        if not self._wants_log:
            return

        if self._log is not None:
            self._log.cancel()

        self._log = asyncio.create_task(self._tail(stub))

    async def _tail(self, stub: admin_pb2_grpc.AdminStub) -> None:
        """Send the serving release's log, from its last lines on, for as long as it can be read."""

        while True:
            # What was held of the log followed before is not sent after
            # the reset.

            if self._page:
                self._held.clear()
                self._left_out = 0
                await self._queue.put(sse("log-reset"))

            tail = stub.TailLogs(
                admin_pb2.TailLogsRequest(app=APP, lines=self._lines, follow=True),
                metadata=self._metadata,
            )

            # A page is sent the log's last lines afresh each time, after a
            # reset. A follower that cannot be reset is sent them once.

            if not self._page:
                self._lines = 0

            # The stream ends when the release does, and fails while the
            # site has no release: either way, ask again in a while.

            with contextlib.suppress(grpc.aio.AioRpcError):
                async for entry in tail:
                    if self._page:
                        self._hold(entry.line)
                    else:
                        await self._queue.put(sse("log", entry.line))

            await asyncio.sleep(RETRY)

    def _hold(self, line: str) -> None:
        """Keep a line of the log for the page's next batch, counting the oldest it displaces."""

        if len(self._held) == LOG_BATCH_LINES:
            self._left_out += 1

        self._held.append(line)

        if self._batch is None:
            self._batch = asyncio.get_running_loop().call_later(LOG_BATCH, self._send_held)

    def _send_held(self) -> None:
        """Send the page the lines held, as one event, after how many were left out before them."""

        self._batch = None

        if not self._held:
            return

        # A browser that is behind is sent nothing more for now. The lines
        # stay held, the newest of them, and the count of the rest grows.

        if self._queue.qsize() >= BACKLOG:
            self._batch = asyncio.get_running_loop().call_later(LOG_BATCH, self._send_held)

            return

        if self._left_out:
            self._queue.put_nowait(sse("log-skipped", str(self._left_out)))

        self._queue.put_nowait(sse("log", "\n".join(self._held)))
        self._held.clear()
        self._left_out = 0

    async def _events(self, stub: admin_pb2_grpc.AdminStub) -> None:
        """Send the daemon's latest events, then each new one as it is recorded.

        Where the watch breaks it is taken up after the last event seen, so
        none is sent twice and none is missed.
        """

        after = 0

        while True:
            try:
                # With no earlier events wanted, the newest is still asked
                # for, to know where the new ones start.

                if not after:
                    listed = await stub.ListEvents(
                        admin_pb2.ListEventsRequest(last=max(self._last, 1)),
                        metadata=self._metadata,
                    )

                    for event in listed.events:
                        after = event.sequence

                        if self._wants_events and self._last:
                            await self._queue.put(sse("event", self._write_event(event)))

                watch = stub.WatchEvents(
                    admin_pb2.WatchEventsRequest(after=after), metadata=self._metadata
                )

                async for event in watch:
                    after = event.sequence

                    if self._wants_events:
                        await self._queue.put(sse("event", self._write_event(event)))

                    if self._page:
                        await self._queue.put(sse("changed"))

                    if event.type in SWITCHES:
                        self._follow_log(stub)
            except grpc.aio.AioRpcError:
                pass

            await asyncio.sleep(RETRY)


async def site_stream(scope: Scope, receive: Receive, send: Send) -> None:
    """Serve a site's stream: the ASGI application a view hands the request to.

    The view puts the site's helper address and token in the scope's state,
    having checked that the person may see the site.
    """

    state = scope["state"]
    feed = SiteFeed(state["helper_address"], state["helper_token"], **state.get("feed", {}))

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

    # The stream runs until the browser goes away, which is the one thing
    # the request still has to say.

    stream = asyncio.create_task(feed.run(send))

    try:
        while not stream.done():
            message = await receive()

            if message["type"] == "http.disconnect":
                break
    finally:
        stream.cancel()

        with contextlib.suppress(asyncio.CancelledError, OSError):
            await stream


async def run_stream(scope: Scope, receive: Receive, send: Send) -> None:
    """Serve the output of one run of a command, and end when the run does.

    The events are `log-reset`, `log` for each line, the last five hundred
    first, and `finished` once the run has ended, after which the response
    is complete and the page stops listening.
    """

    address, token = scope["state"]["helper_address"], scope["state"]["helper_token"]
    metadata = (("authorization", f"Bearer {token}"),)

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
        async with grpc.aio.insecure_channel(address) as channel:
            stub = admin_pb2_grpc.AdminStub(channel)
            await body(sse("log-reset"))
            tail = stub.TailCommandRun(
                admin_pb2.TailCommandRunRequest(run=scope["state"]["run"], lines=500, follow=True),
                metadata=metadata,
            )

            with contextlib.suppress(grpc.aio.AioRpcError):
                async for entry in tail:
                    await body(sse("log", entry.line))

        await body(sse("finished"), more=False)

    # The output is followed until the run ends or the browser goes away,
    # whichever is first.

    stream = asyncio.create_task(follow())
    gone = asyncio.create_task(_disconnected(receive))
    await asyncio.wait({stream, gone}, return_when=asyncio.FIRST_COMPLETED)

    for task in (stream, gone):
        task.cancel()

        with contextlib.suppress(asyncio.CancelledError, OSError):
            await task


async def _disconnected(receive: Receive) -> None:
    """Return once the browser has gone away."""

    while True:
        message = await receive()

        if message["type"] == "http.disconnect":
            return
