"""One deploy at a time for a site, and a deploy that fails leaving nothing running."""

import time
from datetime import timedelta
from typing import Any

import pytest
import wrapture
from django.db import OperationalError
from django.utils import timezone
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import services, tasks
from hub.hosting.helper import HelperClient, HelperError
from hub.hosting.models import Deploy, Site
from hub.refusals import ActionRefused
from tests.conftest import Unreachable
from tests.test_api_operations import run_of


def deploy_of(site: Site, **fields: Any) -> Deploy:
    """Make a deploy of the site as its upload left it, or as far on as the fields say."""

    return Deploy.objects.create(
        site=site,
        sha256="0" * 64,
        stored_source="sha256:" + "0" * 64,
        **fields,
    )


@pytest.fixture
def failing(site: Site, helper: HelperClient) -> Deploy:
    """Make a deploy whose release r2 is ready and held, and whose command then fails."""

    helper.release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.run_command.returns(7)  # type: ignore[attr-defined]
    helper.command_run.returns(run_of(7, ok=False, message="exited with 1"))  # type: ignore[attr-defined]

    return deploy_of(site, release="r2", state=Deploy.State.RUNNING, before_traffic=["migrate"])


def test_a_deploy_whose_command_fails_stops_the_release_it_started(
    failing: Deploy, tape: Tape
) -> None:
    tasks.run_deploy.call(failing.pk)
    failing.refresh_from_db()

    assert failing.state == Deploy.State.FAILED
    assert failing.message == (
        "migrate failed (run 7): exited with 1; traffic has not moved. Release r2 was stopped."
    )
    tape.where(label="HelperClient.drain").with_args(release="r2").assert_once()
    tape.where(label="HelperClient.promote").assert_never()


def test_a_release_asked_to_be_held_is_left_running_when_its_command_fails(
    failing: Deploy, tape: Tape
) -> None:
    Deploy.objects.filter(pk=failing.pk).update(hold=True)

    tasks.run_deploy.call(failing.pk)
    failing.refresh_from_db()

    assert failing.state == Deploy.State.FAILED
    assert failing.message == "migrate failed (run 7): exited with 1; traffic has not moved."
    tape.where(label="HelperClient.drain").assert_never()


def test_a_release_that_serves_is_never_stopped(
    failing: Deploy, helper: HelperClient, tape: Tape
) -> None:
    helper.release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r2", state="ready", serving=True)
    )

    tasks.run_deploy.call(failing.pk)
    failing.refresh_from_db()

    assert failing.message.endswith("Release r2 was left as it is.")
    tape.where(label="HelperClient.drain").assert_never()


def test_a_release_that_cannot_be_stopped_is_said_to_be_running(
    failing: Deploy, helper: HelperClient
) -> None:
    helper.drain.raises(HelperError("stopping the release", Unreachable()))  # type: ignore[attr-defined]

    tasks.run_deploy.call(failing.pk)
    failing.refresh_from_db()

    assert failing.state == Deploy.State.FAILED
    assert "Release r2 is still running, since it could not be stopped" in failing.message


def test_a_deploy_that_a_newer_one_follows_does_not_run(site: Site, tape: Tape) -> None:
    older = deploy_of(site)
    newer = deploy_of(site)

    tasks.run_deploy.call(older.pk)
    older.refresh_from_db()

    assert older.state == Deploy.State.SUPERSEDED
    assert older.finished_at is not None
    assert f"Deploy {newer.pk} came after it" in older.message
    tape.where(label="HelperClient.deploy").assert_never()

    # The newer one runs, and a later failure of it does not bring the older back.

    tasks.run_deploy.call(newer.pk)
    tasks.run_deploy.call(older.pk)
    newer.refresh_from_db()
    older.refresh_from_db()

    assert newer.state == Deploy.State.SERVING
    assert older.state == Deploy.State.SUPERSEDED


def test_a_deploy_waits_for_the_one_at_work_on_its_site(site: Site, tape: Tape) -> None:
    first = deploy_of(site, release="r2", state=Deploy.State.DEPLOYING)
    second = deploy_of(site)
    waited: list[str] = []

    def sleep(seconds: float) -> None:
        second.refresh_from_db()
        waited.append(second.step)
        Deploy.objects.filter(pk=first.pk).update(state=Deploy.State.SERVING)

    with wrapture.binding(time, attr="sleep").overrides(sleep):
        tasks.run_deploy.call(second.pk)

    second.refresh_from_db()

    assert waited == ["Waiting for the deploy before it"]
    assert (second.state, second.step) == (Deploy.State.SERVING, "")
    tape.where(label="HelperClient.deploy").assert_once()


def test_a_deploy_whose_job_died_does_not_hold_its_site(site: Site) -> None:
    dead = deploy_of(site, release="r2", state=Deploy.State.RUNNING)
    Deploy.objects.filter(pk=dead.pk).update(
        touched_at=timezone.now() - tasks.ABANDONED_AFTER - timedelta(seconds=1)
    )
    following = deploy_of(site)

    tasks.run_deploy.call(following.pk)
    dead.refresh_from_db()
    following.refresh_from_db()

    assert following.state == Deploy.State.SERVING
    assert (dead.state, dead.message) == (
        Deploy.State.FAILED,
        "Its job stopped before the deploy ended.",
    )


def test_traffic_is_not_moved_by_hand_while_a_deploy_is_at_work(
    site: Site, member: User, helper: HelperClient, tape: Tape
) -> None:
    helper.rollback.returns(admin_pb2.Release(id="r1"))  # type: ignore[attr-defined]
    at_work = deploy_of(site, release="r2", state=Deploy.State.RUNNING)

    refused = f"Deploy {at_work.pk} is under way"

    with pytest.raises(ActionRefused, match=refused):
        services.roll_back(site, member)

    with pytest.raises(ActionRefused, match=refused):
        services.promote(site, "r1", member)

    with pytest.raises(ActionRefused, match=refused):
        services.start_rollout(site, "r1", "10,50", 60, 20, member)

    tape.where(label="HelperClient.rollback").assert_never()
    tape.where(label="HelperClient.promote").assert_never()

    # Once it has ended, traffic is a person's to move again.

    Deploy.objects.filter(pk=at_work.pk).update(state=Deploy.State.SERVING)

    assert "release" in services.roll_back(site, member)


def test_an_error_the_job_does_not_expect_ends_the_deploy_as_failed(
    site: Site, helper: HelperClient
) -> None:
    Site.objects.filter(pk=site.pk).update(state=Site.State.CREATING)
    deploy = deploy_of(site)
    helper.status.raises(RuntimeError("something the job never saw coming"))  # type: ignore[attr-defined]

    # The task still fails, for its own record and the worker's log.

    with pytest.raises(RuntimeError):
        tasks.run_deploy.call(deploy.pk)

    deploy.refresh_from_db()
    site.refresh_from_db()

    assert (deploy.state, deploy.step) == (Deploy.State.FAILED, "")
    assert deploy.finished_at is not None
    assert "unexpected error (RuntimeError)" in deploy.message
    assert "never saw coming" not in deploy.message
    assert (site.state, site.state_message) == (Site.State.FAILED, deploy.message)


def test_a_job_that_cannot_read_its_deploy_still_ends_it(site: Site) -> None:
    deploy = deploy_of(site)

    # As with a worker whose code is older than the database: the job fails
    # before it has the deploy, which an update of a few fields still ends.

    def stale(deploy_id: int) -> None:
        raise OperationalError("no such column: hosting_deploy.source_name")

    with (
        wrapture.binding(tasks, attr="_run_deploy").overrides(stale),
        pytest.raises(OperationalError),
    ):
        tasks.run_deploy.call(deploy.pk)

    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.FAILED
    assert "unexpected error (OperationalError)" in deploy.message

    # A deploy that had already ended is left as it ended.

    Deploy.objects.filter(pk=deploy.pk).update(
        state=Deploy.State.SERVING, message="", finished_at=timezone.now()
    )

    with (
        wrapture.binding(tasks, attr="_run_deploy").overrides(stale),
        pytest.raises(OperationalError),
    ):
        tasks.run_deploy.call(deploy.pk)

    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.SERVING


def test_a_deploy_that_starts_ends_the_older_ones_still_queued(site: Site) -> None:
    stuck = deploy_of(site)
    newer = deploy_of(site)

    # The older deploy's job never ran. The newer one's ends it as it would
    # have ended itself.

    tasks.run_deploy.call(newer.pk)
    stuck.refresh_from_db()
    newer.refresh_from_db()

    assert newer.state == Deploy.State.SERVING
    assert stuck.state == Deploy.State.SUPERSEDED
    assert stuck.finished_at is not None
    assert f"Deploy {newer.pk} came after it" in stuck.message
