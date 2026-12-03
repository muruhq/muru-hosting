"""A command line tool signed in through a browser: the device authorisation flow."""

import json
from datetime import timedelta
from typing import Any

from django.test import Client
from django.utils import timezone

from hub.accounts.models import User
from hub.hosting import devices
from hub.hosting.models import AuditEntry, DeviceGrant, Site, Token
from tests.test_api import bearer


def ask(client: Client, path: str, given: dict[str, Any]) -> Any:
    """Make one of the calls a tool makes before it has a token."""

    return client.post(f"/api/v1/{path}", data=json.dumps(given), content_type="application/json")


def test_a_tool_is_signed_in_once_its_person_agrees_in_a_browser(
    client: Client, site: Site, member: User
) -> None:
    tool = Client()
    started = ask(tool, "device", {"client": "muru-hosting on laptop"}).json()

    assert started["verification_uri"] == "http://testserver/device/"
    assert started["verification_uri_complete"].endswith(f"?code={started['user_code']}")
    assert (started["interval"], started["expires_in"]) == (2, 600)

    waiting = ask(tool, "device/token", {"device_code": started["device_code"]})

    assert (waiting.status_code, waiting.json()["error"]["code"]) == (400, "authorization_pending")

    # The page is for someone signed in, and comes back to the code after.

    sent = client.get(f"/device/?code={started['user_code']}")

    assert sent.status_code == 302
    assert "code%3D" in sent["Location"]

    client.force_login(member)
    page = client.get(f"/device/?code={started['user_code']}").text

    assert "muru-hosting on laptop" in page
    assert started["user_code"] in page

    agreed = client.post(
        "/device/",
        {
            "code": started["user_code"],
            "answer": "approve",
            "name": "My laptop",
            "days": "30",
            "sites": "alice/blog",
            "read_only": "1",
        },
    )

    assert "is signed in as alice" in agreed.text
    assert Token.objects.count() == 0

    given = ask(tool, "device/token", {"device_code": started["device_code"]}).json()
    token = Token.objects.get()

    assert given["token"].startswith("mhp_")
    assert (given["account"], given["name"]) == ("alice", "My laptop")
    assert (token.read_only, token.all_sites, [s.slug for s in token.sites.all()]) == (
        True,
        False,
        ["alice/blog"],
    )
    assert tool.get("/api/v1/whoami", **bearer(given["token"])).json()["account"] == "alice"  # type: ignore[arg-type]

    # A device code gives one token.

    again = ask(tool, "device/token", {"device_code": started["device_code"]})

    assert again.json()["error"]["code"] == "expired_token"
    assert Token.objects.count() == 1

    entry = AuditEntry.objects.get(action="sign-in-approve")

    assert entry.actor == member
    assert entry.detail == f"muru-hosting on laptop, with the code {started['user_code']}"


def test_a_refused_sign_in_gives_the_tool_nothing(client: Client, member: User) -> None:
    started = ask(Client(), "device", {}).json()
    client.force_login(member)

    refused = client.post("/device/", {"code": started["user_code"], "answer": "refuse"})

    assert "Refused" in refused.text

    told = ask(Client(), "device/token", {"device_code": started["device_code"]})

    assert told.json()["error"]["code"] == "access_denied"
    assert Token.objects.count() == 0
    assert AuditEntry.objects.filter(action="sign-in-refuse").exists()


def test_a_token_that_could_not_be_made_is_refused_on_the_page(
    client: Client, member: User
) -> None:
    started = ask(Client(), "device", {"client": "tool"}).json()
    client.force_login(member)

    for wrong in ({"days": "0"}, {"days": "soon"}, {"sites": "alice/nowhere"}):
        form = {"code": started["user_code"], "answer": "approve", "name": "tool", "days": "30"}
        page = client.post("/device/", form | wrong)

        assert 'class="error"' in page.text or "messages" in page.text
        assert "Sign it in" in page.text

    assert DeviceGrant.objects.get().approved is None


def test_a_code_that_has_run_out_or_was_never_given_waits_for_nothing(
    client: Client, member: User
) -> None:
    started = ask(Client(), "device", {}).json()
    DeviceGrant.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    client.force_login(member)

    assert "No sign-in is waiting" in client.get(f"/device/?code={started['user_code']}").text
    assert "No sign-in is waiting" in client.get("/device/?code=BCDF-GHJK").text
    assert "The code your terminal shows" in client.get("/device/").text

    told = ask(Client(), "device/token", {"device_code": started["device_code"]})

    assert told.json()["error"]["code"] == "expired_token"
    assert ask(Client(), "device/token", {}).json()["error"]["code"] == "expired_token"

    # The next request forgets those that ran out.

    ask(Client(), "device", {})

    assert DeviceGrant.objects.count() == 1


def test_a_code_is_read_however_it_is_typed() -> None:
    assert devices.tidy_code(" bcdf ghjk ") == "BCDF-GHJK"
    assert devices.tidy_code("bcdfghjk") == "BCDF-GHJK"
    assert devices.tidy_code("") == ""


def test_the_calls_that_sign_in_take_post_alone(client: Client, db: None) -> None:
    refused = client.get("/api/v1/device")

    assert (refused.status_code, refused["Allow"]) == (405, "POST")
