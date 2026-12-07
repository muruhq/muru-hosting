"""A site operated through the hub's API, and a deploy that says how its traffic moves."""

import json
from typing import Any

import pytest
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import live, services, tasks, tokens
from hub.hosting.helper import HelperClient, HelperError
from hub.hosting.models import AuditEntry, Deploy, Site
from tests.conftest import Unreachable
from tests.test_api import bearer, upload
from tests.test_live import Bridge

SITE = "/api/v1/sites/alice/blog"


@pytest.fixture
def token(member: User) -> str:
    """Make a personal token for the site's owner."""

    return tokens.make_personal(member, "laptop", 30)[1]


@pytest.fixture
def reader(member: User) -> str:
    """Make a token for the site's owner that only reads."""

    return tokens.make_personal(member, "reader", 30, read_only=True)[1]


def post(client: Client, secret: str, path: str, given: dict[str, Any] | None = None) -> Any:
    """Take an action on the site through the API, with a JSON body where it has one."""

    return client.post(
        f"{SITE}{path}",
        data=json.dumps(given) if given is not None else "",
        content_type="application/json",
        **bearer(secret),  # type: ignore[arg-type]
    )


def get(client: Client, secret: str, path: str, **extra: Any) -> Any:
    """Read something of the site through the API."""

    return client.get(f"{SITE}{path}", **bearer(secret), **extra)  # type: ignore[arg-type]


def test_releases_are_the_daemons_own_newest_first(
    client: Client, site: Site, helper: HelperClient, token: str
) -> None:
    helper.app.returns(  # type: ignore[attr-defined]
        admin_pb2.App(name="site", current_release="r2", previous_release="r1")
    )
    helper.releases.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.Release(id="r1", state="ready", created_unix_ms=1000),
            admin_pb2.Release(
                id="r2", state="ready", created_unix_ms=2000, metadata={"commit": "abc1234"}
            ),
        ]
    )

    answer = get(client, token, "/releases").json()

    assert (answer["current_release"], answer["previous_release"]) == ("r2", "r1")
    assert [release["id"] for release in answer["releases"]] == ["r2", "r1"]
    assert answer["releases"][0]["metadata"] == {"commit": "abc1234"}


def test_a_site_whose_daemon_does_not_answer_is_a_502(
    client: Client, site: Site, helper: HelperClient, token: str
) -> None:
    helper.status.raises(HelperError("asking the site's daemon", Unreachable()))  # type: ignore[attr-defined]
    helper.events.raises(HelperError("listing the site's events", Unreachable()))  # type: ignore[attr-defined]
    helper.rollback.raises(HelperError("rolling back", Unreachable()))  # type: ignore[attr-defined]

    for answer in (
        get(client, token, "/releases"),
        get(client, token, "/events"),
        post(client, token, "/rollback"),
    ):
        assert answer.status_code == 502
        assert answer.json()["error"]["code"] == "site-unreachable"


def test_traffic_is_moved_through_the_api_and_recorded_as_such(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    helper.rollback.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]
    helper.promote.returns(admin_pb2.Release(id="r3"))  # type: ignore[attr-defined]

    back = post(client, token, "/rollback")
    forward = post(client, token, "/releases/r3/promote")

    assert back.json() == {"message": "Traffic is going back to release r1."}
    assert forward.json() == {"message": "Traffic is going to release r3."}
    tape.where(label="HelperClient.promote").with_args(release="r3").assert_once()

    entry = AuditEntry.objects.get(action="promote")

    assert (entry.via, entry.detail) == (AuditEntry.Via.API, "r3")
    assert entry.token is not None
    assert entry.token.name == "laptop"


def test_a_canary_is_started_and_controlled_through_the_api(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    running = admin_pb2.Rollout(id="1", candidate="r2", baseline="r1", state="running", percent=10)
    helper.start_rollout.returns(running)  # type: ignore[attr-defined]
    helper.control_rollout.returns(running)  # type: ignore[attr-defined]
    helper.rollout.returns(running)  # type: ignore[attr-defined]

    started = post(
        client, token, "/rollout", {"release": "r2", "steps": [10, 50], "hold_seconds": 30}
    )

    assert started.json()["message"].startswith("A canary of release r2 has started")
    tape.where(label="HelperClient.start_rollout").with_args(
        release="r2", steps=[10, 50], hold_seconds=30, min_requests=20
    ).assert_once()

    assert get(client, token, "/rollout").json()["rollout"]["candidate"] == "r2"
    assert post(client, token, "/rollout/pause").json() == {
        "message": "The rollout is paused at 10%."
    }

    refused = post(client, token, "/rollout/explode")

    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "refused")
    assert post(client, token, "/rollout", {"release": "r2", "steps": [50, 10]}).status_code == 400
    assert post(client, token, "/rollout", {"hold_seconds": "soon"}).status_code == 400

    # A canary that shares the serving release's workers.

    shared = post(client, token, "/rollout", {"release": "r2", "capacity": "shared"})

    assert shared.json()["message"].endswith("sharing the workers of r1.")
    tape.where(label="HelperClient.start_rollout").with_args(shared=True).assert_once()
    assert post(client, token, "/rollout", {"release": "r2", "capacity": "x"}).status_code == 400


def test_workers_and_the_maintenance_page_through_the_api(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    helper.restart.returns(  # type: ignore[attr-defined]
        admin_pb2.RestartReleaseResponse(
            release="r1", workers=[admin_pb2.Worker(), admin_pb2.Worker()]
        )
    )
    helper.cancel_restart.returns(admin_pb2.RestartReleaseResponse(workers=[admin_pb2.Worker()]))  # type: ignore[attr-defined]

    assert post(client, token, "/restart").json() == {
        "message": "Restarting 2 workers of release r1, one at a time."
    }
    assert "1 worker was left" in post(client, token, "/restart/cancel").json()["message"]
    assert post(client, token, "/maintenance", {"on": True}).json() == {
        "message": "The maintenance page is on."
    }
    tape.where(label="HelperClient.set_maintenance").with_args(on=True).assert_once()

    for wrong in ({"on": "yes"}, {}, None):
        assert post(client, token, "/maintenance", wrong).status_code == 400

    unreadable = client.post(
        f"{SITE}/maintenance",
        data="on",
        content_type="application/json",
        **bearer(token),  # type: ignore[arg-type]
    )

    assert unreadable.status_code == 400


def test_a_declared_command_is_run_and_its_run_read_through_the_api(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    helper.commands.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.CommandInfo(
                name="migrate",
                description="Apply migrations",
                inputs=[admin_pb2.CommandInputInfo(name="app")],
            )
        ]
    )
    record = admin_pb2.CommandRunRecord(run=7, app="site", name="migrate", ok=True, exit_code=0)
    helper.run_command.returns(7)  # type: ignore[attr-defined]
    helper.command_run.returns(record)  # type: ignore[attr-defined]
    helper.command_runs.returns(  # type: ignore[attr-defined]
        [record, admin_pb2.CommandRunRecord(run=8, app="another")]
    )
    helper.command_output.returns(["Applying shop.0002... OK"])  # type: ignore[attr-defined]

    declared = get(client, token, "/commands").json()["commands"]

    assert [(command["name"], command["description"]) for command in declared] == [
        ("migrate", "Apply migrations")
    ]

    started = post(client, token, "/commands/migrate/runs", {"inputs": {"app": "shop"}})

    assert started.status_code == 202
    assert started.json()["run"] == 7
    assert started.json()["url"].endswith(f"{SITE}/runs/7")
    assert started["Location"] == started.json()["url"]
    tape.where(label="HelperClient.run_command").with_args(
        name="migrate", inputs={"app": "shop"}
    ).assert_once()

    shown = get(client, token, "/runs/7").json()

    assert (shown["run"]["name"], shown["run"]["ok"]) == ("migrate", True)
    assert shown["output"] == ["Applying shop.0002... OK"]
    assert shown["run"]["stream"].endswith(f"{SITE}/runs/7/stream")

    # Only the site's own application's runs are listed.

    assert [run["run"] for run in get(client, token, "/runs").json()["runs"]] == ["7"]
    assert post(client, token, "/runs/7/stop").json() == {
        "message": "Run 7 of migrate is being stopped."
    }

    assert post(client, token, "/commands/shell/runs").status_code == 400
    assert post(client, token, "/commands/migrate/runs", {"inputs": {"app": 3}}).status_code == 400


def test_a_run_that_is_not_the_sites_is_not_found(
    client: Client, site: Site, helper: HelperClient, token: str
) -> None:
    helper.command_run.returns(admin_pb2.CommandRunRecord(run=8, app="another"))  # type: ignore[attr-defined]
    bridge = Bridge()

    assert get(client, token, "/runs/8").status_code == 404
    assert get(client, token, "/runs/8/stream", **{"muru.wsgi_to_asgi": bridge}).status_code == 404
    assert bridge.handed_to is None


def test_the_log_and_the_events_are_read_oldest_first(
    client: Client, site: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    helper.log.returns(["one", "two"])  # type: ignore[attr-defined]
    helper.events.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.Event(sequence=2, type="traffic.switched", subject="site@r1"),
            admin_pb2.Event(sequence=1, type="release.ready", subject="site@r1"),
        ]
    )

    assert get(client, token, "/logs?lines=2").json() == {"lines": ["one", "two"]}
    tape.where(label="HelperClient.log").with_args(lines=2).assert_once()

    events = get(client, token, "/events?last=2").json()["events"]

    assert [(event["sequence"], event["type"]) for event in events] == [
        ("1", "release.ready"),
        ("2", "traffic.switched"),
    ]
    assert get(client, token, "/logs?lines=many").status_code == 400

    # A site with nothing serving has no log to read, which is not an error.

    helper.app.returns(admin_pb2.App(name="site"))  # type: ignore[attr-defined]

    assert get(client, token, "/logs").json() == {"lines": []}


def test_streams_are_handed_on_with_what_each_follows(
    client: Client, site: Site, helper: HelperClient, token: str
) -> None:
    helper.command_run.returns(admin_pb2.CommandRunRecord(run=7, app="site"))  # type: ignore[attr-defined]

    logs, events, run = Bridge(), Bridge(), Bridge()

    assert get(client, token, "/logs/stream?lines=5", **{"muru.wsgi_to_asgi": logs}).status_code
    assert get(client, token, "/events/stream?last=0", **{"muru.wsgi_to_asgi": events}).status_code
    assert get(client, token, "/runs/7/stream", **{"muru.wsgi_to_asgi": run}).status_code == 200

    assert logs.handed_to is live.site_stream
    assert logs.scope["state"]["helper_address"] == "127.0.0.1:1"
    assert logs.scope["state"]["feed"] == {"events": False, "page": False, "lines": 5}
    assert events.handed_to is live.site_stream
    assert events.scope["state"]["feed"]["log"] is False
    assert events.scope["state"]["feed"]["last"] == 0
    assert run.handed_to is live.run_stream
    assert run.scope["state"]["run"] == 7

    # An event is written as the admin API gives it.

    written = events.scope["state"]["feed"]["write_event"](
        admin_pb2.Event(sequence=3, type="release.ready", time_unix_ms=1000)
    )

    assert json.loads(written) == {"sequence": "3", "type": "release.ready", "time_unix_ms": "1000"}
    assert get(client, token, "/logs/stream").status_code == 501


def test_a_token_that_only_reads_takes_no_action(
    client: Client, site: Site, helper: HelperClient, reader: str
) -> None:
    for path in ("/releases", "/rollout", "/commands", "/runs", "/logs", "/events"):
        assert get(client, reader, path).status_code == 200, path

    for path in (
        "/rollback",
        "/releases/r1/promote",
        "/rollout/abort",
        "/restart",
        "/restart/cancel",
        "/commands/migrate/runs",
        "/runs/7/stop",
    ):
        assert post(client, reader, path).status_code == 403, path

    assert post(client, reader, "/maintenance", {"on": True}).status_code == 403
    assert post(client, reader, "/rollout", {"release": "r2"}).status_code == 403


def test_a_viewer_and_a_deploy_token_operate_nothing(
    client: Client, site: Site, helper: HelperClient, member: User, viewer: User
) -> None:
    looking = tokens.make_personal(viewer, "vera", 30)[1]
    deploying = tokens.make_deploy(site, "ci", None, member)[1]

    assert get(client, looking, "/logs").status_code == 200
    assert post(client, looking, "/rollback").status_code == 403

    for path in ("/releases", "/logs", "/events", "/commands", "/runs"):
        assert get(client, deploying, path).status_code == 403, path

    assert post(client, deploying, "/rollback").status_code == 403

    stranger = tokens.make_personal(User.objects.create_user("bob"), "bob", 30)[1]

    assert get(client, stranger, "/logs").status_code == 404


# A deploy that says how its traffic moves.


def run_of(run: int, ok: bool = True, message: str = "") -> admin_pb2.CommandRunRecord:
    """Make the daemon's record of a command's run that has ended."""

    return admin_pb2.CommandRunRecord(
        run=run, app="site", ok=ok, exit_code=0 if ok else 1, message=message
    )


@pytest.fixture
def next_release(site: Site, helper: HelperClient) -> HelperClient:
    """Have the site's daemon make r2 of the next deploy, and start it without traffic."""

    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.promote.returns(admin_pb2.Release(id="r2"))  # type: ignore[attr-defined]

    return helper


def test_commands_run_with_the_held_release_before_it_takes_traffic(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    next_release.run_command.returns(7)  # type: ignore[attr-defined]
    next_release.command_run.returns(run_of(7))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&before_traffic=migrate&before_traffic=warm").json()

    deploy = Deploy.objects.get(pk=made["id"])

    assert made["before_traffic"] == ["migrate", "warm"]
    assert (deploy.state, deploy.step) == (Deploy.State.SERVING, "")
    assert [(run["name"], run["ok"]) for run in deploy.command_runs] == [
        ("migrate", True),
        ("warm", True),
    ]

    tape.assert_order(
        tape.where(label="HelperClient.deploy").with_args(hold=True),
        tape.where(label="HelperClient.wait_release"),
        tape.where(label="HelperClient.run_command").with_args(name="migrate", release="r2"),
        tape.where(label="HelperClient.run_command").with_args(name="warm", release="r2"),
        tape.where(label="HelperClient.promote").with_args(release="r2"),
    )

    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert entry.message == "Queued, after migrate, warm."
    assert [call["call"].rsplit("/", 1)[1] for call in entry.calls][-3:] == [
        "RunCommand",
        "RunCommand",
        "PromoteRelease",
    ]


def test_a_command_that_fails_leaves_traffic_where_it_was(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    next_release.run_command.returns(7)  # type: ignore[attr-defined]
    next_release.command_run.returns(run_of(7, ok=False, message="exited with 1"))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&before_traffic=migrate&before_traffic=warm").json()

    deploy = Deploy.objects.get(pk=made["id"])

    assert deploy.state == Deploy.State.FAILED
    assert deploy.message.startswith(
        "migrate failed (run 7): exited with 1; traffic has not moved."
    )
    tape.where(label="HelperClient.run_command").assert_once()
    tape.where(label="HelperClient.promote").assert_never()


def test_a_job_run_again_waits_for_the_run_it_started(
    site: Site, next_release: HelperClient, tape: Tape
) -> None:
    deploy = Deploy.objects.create(
        site=site,
        sha256="0" * 64,
        stored_source="sha256:" + "0" * 64,
        release="r2",
        state=Deploy.State.RUNNING,
        before_traffic=["migrate"],
        command_runs=[{"name": "migrate", "run": 7}],
    )
    next_release.release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    next_release.command_run.returns(run_of(7))  # type: ignore[attr-defined]

    tasks.run_deploy.call(deploy.pk)
    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.SERVING
    tape.where(label="HelperClient.run_command").assert_never()
    tape.where(label="HelperClient.command_run").with_args(run=7).assert_any()
    tape.where(label="HelperClient.promote").assert_once()


def test_a_deploy_can_move_its_traffic_as_a_canary(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&strategy=canary&steps=5,25&step_hold=30").json()

    deploy = Deploy.objects.get(pk=made["id"])

    assert (made["strategy"], made["canary"]["steps"]) == ("canary", [5, 25])
    assert made["canary"]["shared"] is False
    assert deploy.state == Deploy.State.CANARY
    assert deploy.finished_at is not None
    tape.where(label="HelperClient.start_rollout").with_args(
        release="r2", steps=[5, 25], hold_seconds=30, min_requests=20, shared=False
    ).assert_once()
    tape.where(label="HelperClient.promote").assert_never()


def test_a_deploy_as_a_canary_can_share_the_serving_releases_workers(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&strategy=canary&capacity=shared").json()

    assert made["canary"]["shared"] is True
    tape.where(label="HelperClient.start_rollout").with_args(shared=True).assert_once()

    entry = AuditEntry.objects.filter(action="deploy").latest("id")

    assert entry.message == "Queued, as a canary at 10,50%, sharing capacity."

    assert upload(client, token, "&strategy=canary&capacity=most").status_code == 400


def test_a_held_deploy_runs_its_commands_and_stays_held(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    next_release.run_command.returns(7)  # type: ignore[attr-defined]
    next_release.command_run.returns(run_of(7))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token, "&strategy=hold&before_traffic=migrate").json()

    assert Deploy.objects.get(pk=made["id"]).state == Deploy.State.HELD
    tape.where(label="HelperClient.run_command").assert_once()
    tape.where(label="HelperClient.promote").assert_never()


@pytest.mark.parametrize(
    "query",
    [
        "&strategy=sideways",
        "&strategy=canary&steps=50,10",
        "&strategy=canary&step_hold=1",
        "&before_traffic=rm%20-rf",
        "&before_traffic=migrate&before_traffic=migrate",
        "&before_traffic=" + "&before_traffic=".join(f"c{n}" for n in range(11)),
    ],
)
def test_a_policy_that_makes_no_sense_is_refused_before_the_archive_is_read(
    client: Client, site: Site, token: str, query: str
) -> None:
    refused = upload(client, token, query)

    assert refused.status_code == 400
    assert site.deploys.count() == 1


def test_a_deploy_that_asks_for_nothing_more_switches_as_before(
    client: Client,
    next_release: HelperClient,
    token: str,
    tape: Tape,
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        made = upload(client, token).json()

    assert (made["strategy"], made["before_traffic"]) == ("switch", [])
    tape.where(label="HelperClient.deploy").with_args(hold=False).assert_once()
    tape.where(label="HelperClient.promote").assert_never()
    assert services.deploy_of(site_of(made), made["id"], None).state == Deploy.State.SERVING


def site_of(made: dict[str, Any]) -> Site:
    """Find the site a deploy the API described belongs to."""

    owner, name = made["site"].split("/")

    return Site.objects.get(owner__username=owner, name=name)
