"""The stream of a site's log and events, and the view that hands a request to it."""

import asyncio
from collections.abc import AsyncIterator, MutableMapping
from typing import Any

import wrapture
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2, admin_pb2_grpc

from hub.accounts.models import User
from hub.hosting import live
from hub.hosting.models import Site
from tests.conftest import RunningSite


class Bridge:
    """Stand in for what Muru puts in a WSGI environ to hand a request to ASGI."""

    def __init__(self, enabled: bool = True) -> None:
        self.scope: dict[str, Any] = {"state": {}}
        self.handed_to: object = None
        self._enabled = enabled

    def handoff(self, app: object) -> None:
        """Take the application the request goes on as, or refuse as Muru does."""

        if not self._enabled:
            raise RuntimeError("the entrypoint does not enable handing requests to ASGI")

        self.handed_to = app


def test_the_stream_view_hands_the_request_on_with_the_sites_helper(
    client: Client, site: Site, member: User
) -> None:
    bridge = Bridge()
    client.force_login(member)

    response = client.get("/sites/alice/blog/stream/", **{"muru.wsgi_to_asgi": bridge})  # type: ignore[arg-type]

    assert response.status_code == 200
    assert bridge.handed_to is live.site_stream
    assert bridge.scope["state"] == {"helper_address": "127.0.0.1:1", "helper_token": "token"}


def test_the_stream_is_not_handed_on_for_a_site_someone_may_not_see(
    client: Client, site: Site
) -> None:
    bridge = Bridge()
    client.force_login(User.objects.create_user("bob", password="correct horse"))

    response = client.get("/sites/alice/blog/stream/", **{"muru.wsgi_to_asgi": bridge})  # type: ignore[arg-type]

    assert response.status_code == 404
    assert bridge.handed_to is None


def test_a_hub_that_cannot_stream_says_so(client: Client, site: Site, member: User) -> None:
    client.force_login(member)

    assert client.get("/sites/alice/blog/stream/").status_code == 501

    refusing = client.get("/sites/alice/blog/stream/", **{"muru.wsgi_to_asgi": Bridge(False)})  # type: ignore[arg-type]

    assert refusing.status_code == 501


def test_an_event_of_several_lines_is_one_server_sent_event() -> None:
    assert live.sse("log", "one\ntwo") == b"event: log\ndata: one\ndata: two\n\n"
    assert live.sse("changed") == b"event: changed\ndata: \n\n"


def test_an_event_is_written_as_the_page_reads_it() -> None:
    event = admin_pb2.Event(sequence=7, time_unix_ms=1000, type="release.ready", subject="site@r2")

    assert '"sequence": 7' in live.event_json(event)
    assert '"type": "release.ready"' in live.event_json(event)


def test_the_stream_follows_a_real_site_until_the_browser_goes_away(
    running_site: RunningSite,
) -> None:
    sent: list[MutableMapping[str, Any]] = []
    scope = {
        "type": "http",
        "state": {
            "helper_address": running_site.helper_address,
            "helper_token": running_site.token,
        },
    }

    async def follow() -> None:
        gone = asyncio.Event()

        async def receive() -> MutableMapping[str, Any]:
            await gone.wait()

            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            sent.append(message)

            if b"log-reset" in message.get("body", b""):
                gone.set()

        await asyncio.wait_for(live.site_stream(scope, receive, send), timeout=30)

    asyncio.run(follow())

    assert sent[0]["type"] == "http.response.start"
    assert (b"content-type", b"text/event-stream; charset=utf-8") in sent[0]["headers"]
    assert any(b"event: log-reset" in message.get("body", b"") for message in sent)


class BusySite:
    """Stand in for the helper of a site that writes a burst of lines to its log, then nothing."""

    lines = 0

    def __init__(self, channel: object) -> None:
        self.channel = channel

    async def TailLogs(self, request: object, metadata: object) -> AsyncIterator[admin_pb2.LogLine]:
        """Write the burst, then stay open as the log of a release that runs does."""

        for number in range(self.lines):
            yield admin_pb2.LogLine(line=f"line {number}")

        await asyncio.Event().wait()

    async def ListEvents(self, request: object, metadata: object) -> admin_pb2.ListEventsResponse:
        """Answer that the daemon has recorded no events."""

        return admin_pb2.ListEventsResponse()

    async def WatchEvents(
        self, request: object, metadata: object
    ) -> AsyncIterator[admin_pb2.Event]:
        """Stay open without an event."""

        await asyncio.Event().wait()

        yield admin_pb2.Event()


def _sent_by(feed: live.SiteFeed, lines: int) -> list[bytes]:
    """Run a feed against a site that writes so many lines, and return each piece of body sent."""

    sent: list[bytes] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message["body"])

    async def follow() -> None:
        stream = asyncio.create_task(feed.run(send))
        await asyncio.sleep(live.LOG_BATCH * 3)
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)

    BusySite.lines = lines

    with wrapture.binding(admin_pb2_grpc, attr="AdminStub").overrides(BusySite):
        asyncio.run(follow())

    return sent


def _events(sent: list[bytes]) -> list[tuple[str, list[str]]]:
    """Read the Server-Sent Events in what was sent, each as its name and its lines of data."""

    read: list[tuple[str, list[str]]] = []

    for block in b"".join(sent).decode().split("\n\n"):
        if block.startswith("event: "):
            name, *data = block.split("\n")
            read.append((name.removeprefix("event: "), [line[6:] for line in data]))

    return read


def test_a_page_is_sent_the_lines_that_came_together_as_one_event() -> None:
    sent = _sent_by(live.SiteFeed("127.0.0.1:1", "token"), 30)

    assert _events(sent) == [("log-reset", [""]), ("log", [f"line {n}" for n in range(30)])]


def test_a_page_is_sent_a_sample_of_a_busy_log_with_how_much_was_left_out() -> None:
    sent = _sent_by(live.SiteFeed("127.0.0.1:1", "token"), live.LOG_BATCH_LINES + 5000)
    events = _events(sent)
    newest = [f"line {n}" for n in range(5000, live.LOG_BATCH_LINES + 5000)]

    assert events == [("log-reset", [""]), ("log-skipped", ["5000"]), ("log", newest)]

    # The whole burst is a few pieces of the response, not one for each line.

    assert len(sent) <= 3


def test_a_page_that_is_behind_is_sent_no_more_of_the_log_until_it_catches_up() -> None:
    async def behind() -> tuple[int, int]:
        feed = live.SiteFeed("127.0.0.1:1", "token")

        for _ in range(live.BACKLOG):
            feed._queue.put_nowait(live.sse("changed"))

        feed._hold("a line")
        await asyncio.sleep(live.LOG_BATCH * 2)
        waiting = feed._queue.qsize()

        # The browser takes what waited, and the line follows.

        while not feed._queue.empty():
            feed._queue.get_nowait()

        await asyncio.sleep(live.LOG_BATCH * 2)
        assert feed._batch is None

        return waiting, feed._queue.qsize()

    assert asyncio.run(behind()) == (live.BACKLOG, 1)


def test_a_follower_through_the_api_is_sent_every_line_in_few_pieces() -> None:
    sent = _sent_by(live.SiteFeed("127.0.0.1:1", "token", events=False, page=False), 500)

    assert _events(sent) == [("log", [f"line {n}"]) for n in range(500)]
    assert len(sent) <= 500 / live.SEND_TOGETHER + 1
