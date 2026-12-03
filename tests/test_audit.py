"""What the audit log records of an action: the rule, and the calls made of the site's daemon."""

from pathlib import Path

from django.core.management import call_command
from django.test import Client
from muruhosting_stubs.muru.admin.v1 import admin_pb2

from hub.accounts.models import User
from hub.hosting import audit, services
from hub.hosting.helper import HelperClient, HelperError, call_name
from hub.hosting.models import AuditEntry, Site
from tests.conftest import Unreachable


def test_an_entry_names_the_call_made_of_the_daemon_with_its_arguments(
    site: Site, helper: HelperClient, member: User
) -> None:
    helper.promote.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]

    services.promote(site, "r1", member)

    entry = AuditEntry.objects.get(action="promote")

    assert entry.calls == [
        {"call": "muru.admin.v1.Admin/PromoteRelease", "arguments": {"release": "r1"}}
    ]
    assert entry.calls_made == ["PromoteRelease(release='r1')"]


def test_calls_that_only_read_are_not_in_the_entry(
    site: Site, helper: HelperClient, member: User
) -> None:
    helper.app.returns(admin_pb2.App(name="site", current_release="r2"))  # type: ignore[attr-defined]
    helper.restart.returns(  # type: ignore[attr-defined]
        admin_pb2.RestartReleaseResponse(release="r2", workers=[admin_pb2.Worker(index=0)])
    )

    services.restart(site, member)

    assert AuditEntry.objects.get(action="restart").calls == [
        {"call": "muru.admin.v1.Admin/RestartRelease", "arguments": {"release": "r2"}}
    ]


def test_a_rollouts_calls_are_named_for_what_was_asked(
    site: Site, helper: HelperClient, member: User
) -> None:
    helper.start_rollout.returns(admin_pb2.Rollout(candidate="r2", baseline="r1"))  # type: ignore[attr-defined]
    helper.control_rollout.returns(admin_pb2.Rollout(candidate="r2", percent=10))  # type: ignore[attr-defined]

    services.start_rollout(site, "r2", "10,50", 60, 20, member)
    services.control_rollout(site, "pause", member)

    assert AuditEntry.objects.get(action="rollout-start").calls == [
        {
            "call": "muru.admin.v1.Admin/StartRollout",
            "arguments": {
                "release": "r2",
                "steps": [10, 50],
                "hold_seconds": 60,
                "min_requests": 20,
            },
        }
    ]
    assert AuditEntry.objects.get(action="rollout-pause").calls_made == [
        "PauseRollout(action='pause')"
    ]


def test_a_commands_secret_inputs_are_left_out_of_the_call(
    site: Site, helper: HelperClient, member: User
) -> None:
    helper.commands.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.CommandInfo(
                name="add-user",
                inputs=[
                    admin_pb2.CommandInputInfo(name="username", required=True),
                    admin_pb2.CommandInputInfo(name="password", required=True, secret=True),
                ],
            )
        ]
    )
    helper.run_command.returns(7)  # type: ignore[attr-defined]

    services.run_command(site, "add-user", {"username": "amy", "password": "hunter2"}, member)

    entry = AuditEntry.objects.get(action="command-run")

    assert entry.calls == [
        {
            "call": "muru.admin.v1.Admin/RunCommand",
            "arguments": {
                "name": "add-user",
                "inputs": {"username": "amy", "password": "***"},
                "release": "",
            },
        }
    ]
    assert "hunter2" not in f"{entry.detail}{entry.message}{entry.calls}"


def test_a_call_the_daemon_refuses_is_recorded_with_the_failure(
    site: Site, helper: HelperClient, member: User
) -> None:
    helper.rollback.raises(HelperError("rolling back", Unreachable()))  # type: ignore[attr-defined]

    try:
        services.roll_back(site, member)
    except services.ActionRefused:
        pass

    entry = AuditEntry.objects.get(action="roll-back")

    assert entry.succeeded is False
    assert entry.calls_made == ["Rollback()"]


def test_a_deploys_entry_gains_the_calls_its_job_makes(
    site: Site,
    helper: HelperClient,
    member: User,
    tmp_path: Path,
    django_capture_on_commit_callbacks: object,
) -> None:
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    (tmp_path / "pyproject.toml").write_text("[tool.muru]\n")

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        services.deploy_directory(site, tmp_path, member)

    entry = AuditEntry.objects.get(action="deploy")
    upload, deploy, prune = entry.calls

    assert (entry.rule, entry.deploy) == ("site-owner", site.deploys.first())
    assert upload["call"] == "muruhosting.site.v1.Sources/UploadSource"
    assert upload["arguments"]["archive"].endswith(" bytes")
    assert deploy["call"] == "muru.admin.v1.Admin/Deploy"
    assert deploy["arguments"]["release"] == "r2"
    assert deploy["arguments"]["source_path"] == "/srv/site/sources/hello"
    assert prune["call"] == "muru.admin.v1.Admin/PruneReleases"
    assert prune["arguments"] == {"keep": 5, "dry_run": False}


def test_an_environment_is_recorded_by_its_names_alone() -> None:
    kept = audit.redact({"env": {"TOKEN": "s3cret", "MODE": "live"}, "hold": False})

    assert kept == {"env": {"TOKEN": "***", "MODE": "***"}, "hold": False}


def test_registering_a_site_is_recorded_as_done_on_the_hubs_machine(site: Site) -> None:
    entry = AuditEntry.objects.get(action="create")

    assert (entry.actor, entry.rule, entry.via) == (None, "machine", AuditEntry.Via.COMMAND)
    assert [call["call"].rpartition("/")[2] for call in entry.calls] == [
        "ApplyConfig",
        "UploadSource",
        "Deploy",
        "PruneReleases",
    ]
    assert entry.calls[2]["arguments"]["env"] == {"HELLO_HUB_URL": "***", "HELLO_SITE": "***"}


def test_a_sites_entries_outlive_it_and_say_which_site_they_were_about(site: Site) -> None:
    call_command("forget_site", "alice/blog")

    entries = AuditEntry.objects.order_by("id")

    assert [(entry.action, entry.subject, entry.site) for entry in entries] == [
        ("create", "alice/blog", None),
        ("forget", "alice/blog", None),
    ]


def test_a_sites_page_shows_who_acted_by_what_right_and_the_call(
    client: Client, site: Site, helper: HelperClient, member: User
) -> None:
    helper.promote.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]
    services.promote(site, "r1", member)
    client.force_login(member)

    page = client.get("/sites/alice/blog/").text

    assert "as site owner" in page
    assert "PromoteRelease(release=&#x27;r1&#x27;)" in page
    assert "On the hub's machine" in page


def test_every_method_named_as_changing_a_site_is_one_of_the_clients() -> None:
    from hub.hosting.helper import CHANGES

    assert all(callable(getattr(HelperClient, method)) for method in CHANGES)
    assert call_name("control_rollout", {"action": "abort"}) == "muru.admin.v1.Admin/AbortRollout"
    assert call_name("releases", {}) is None
