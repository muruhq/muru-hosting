"""What a deploy's job leaves behind, and a helper that cannot be reached for a moment."""

import os
import time
from datetime import timedelta
from pathlib import Path

import grpc
import pytest
import wrapture
from django.conf import settings
from django.utils import timezone
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import archives, services, tasks
from hub.hosting.helper import HelperClient, HelperError
from hub.hosting.models import Deploy, Site
from tests.conftest import Unreachable
from tests.test_api_operations import run_of

LONG_AGO = time.time() - 3600


def store() -> Path:
    """Say where the hub keeps its archives."""

    path: Path = settings.DATA_DIR / "archives"

    return path


def kept(name: str, at: float | None = None) -> Path:
    """Keep an archive in the hub's store, as one kept at a time."""

    store().mkdir(parents=True, exist_ok=True)
    path = store() / f"{name}{archives.SUFFIX}"
    path.write_bytes(b"an archive")

    if at is not None:
        os.utime(path, (at, at))

    return path


def unsent(site: Site, archive: Path, **fields: object) -> Deploy:
    """Record a deploy of a site whose archive has still to go to the site."""

    return Deploy.objects.create(
        site=site, sha256=archive.name.removesuffix(archives.SUFFIX), archive=archive.name, **fields
    )


@pytest.fixture
def other(site: Site, django_capture_on_commit_callbacks: object) -> Site:
    """Register a second site, of another owner."""

    owner = User.objects.create_user("bob", password="correct horse")

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        return services.register_local_site(
            owner, "shop", "127.0.0.1:3", "token", "http://127.0.0.1:4/", "/srv/shop"
        )


class Refused(grpc.RpcError):
    """What grpc raises when the daemon answers a call with a refusal."""

    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.FAILED_PRECONDITION

    def details(self) -> str:
        return "the source is not a tar file"


def unavailable(action: str) -> HelperError:
    """Make the failure of a call to a helper that could not be reached."""

    return HelperError(action, Unreachable())


def test_an_archive_goes_once_its_deploy_has_sent_it(
    site: Site, tmp_path: Path, django_capture_on_commit_callbacks: object
) -> None:
    # The hello site's archive went when the site's first deploy ended.

    hello = site.deploys.get()

    assert not (store() / hello.archive).exists()

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        deploy = services.deploy_directory(site, tmp_path)

    deploy.refresh_from_db()

    assert (deploy.state, bool(deploy.stored_source)) == (Deploy.State.SERVING, True)
    assert list(store().glob("*")) == []


def test_an_archive_stays_while_a_deploy_of_any_site_has_still_to_send_it(
    site: Site, other: Site
) -> None:
    shared = kept("a" * 64, LONG_AGO)
    first = unsent(site, shared)
    second = unsent(other, shared)

    # The first deploy's job sends it and ends: the second site's waits.

    tasks.run_deploy.call(first.pk)
    first.refresh_from_db()

    assert first.state == Deploy.State.SERVING
    assert shared.exists()

    tasks.run_deploy.call(second.pk)

    assert not shared.exists()


def test_an_archive_no_deploy_names_goes_after_a_while(site: Site) -> None:
    old = kept("b" * 64, LONG_AGO)
    new = kept("c" * 64)
    other_file = store() / "notes.txt"
    other_file.write_text("not an archive")

    assert tasks.remove_sent_archives() == [old.name]
    assert not old.exists()

    # One just kept may be an upload whose deploy is not recorded yet, and
    # what is not an archive is not the hub's to remove.

    assert new.exists()
    assert other_file.exists()


def test_an_archive_kept_again_since_its_deploy_stays_for_the_next(site: Site) -> None:
    archive = kept("d" * 64)
    ended = unsent(site, archive, stored_source="sha256:" + "0" * 64)

    # The same source was uploaded again after the deploy was recorded.

    later = ended.created_at.timestamp() + 5
    os.utime(archive, (later, later))

    assert tasks.remove_sent_archives(ended) == []
    assert archive.exists()


def test_the_archive_of_a_deploy_that_failed_or_whose_job_died_goes(site: Site) -> None:
    failed = kept("e" * 64, LONG_AGO)
    unsent(site, failed, state=Deploy.State.FAILED, finished_at=timezone.now())

    dead = kept("f" * 64, LONG_AGO)
    died = unsent(site, dead, state=Deploy.State.UPLOADING)
    Deploy.objects.filter(pk=died.pk).update(
        touched_at=timezone.now() - tasks.ABANDONED_AFTER - timedelta(seconds=1)
    )

    queued = kept("9" * 64, LONG_AGO)
    unsent(site, queued)

    assert tasks.remove_sent_archives() == [failed.name, dead.name]
    assert queued.exists()


def test_forgetting_a_site_removes_the_archives_only_it_waited_to_send(
    site: Site, other: Site
) -> None:
    own = kept("1" * 64, LONG_AGO)
    shared = kept("2" * 64, LONG_AGO)
    unsent(site, own)
    unsent(site, shared)
    unsent(other, shared)

    services.forget_site(site)

    assert not own.exists()
    assert shared.exists()


def test_a_deploy_whose_archive_the_hub_no_longer_holds_fails_saying_so(site: Site) -> None:
    gone = unsent(site, store() / f"{'3' * 64}{archives.SUFFIX}")

    tasks.run_deploy.call(gone.pk)
    gone.refresh_from_db()

    assert (gone.state, gone.message) == (
        Deploy.State.FAILED,
        "The hub no longer holds the source archive. Deploy the project again.",
    )


def test_a_helper_that_cannot_be_reached_for_a_moment_is_asked_again(
    site: Site, helper: HelperClient, tmp_path: Path, tape: Tape
) -> None:
    helper.status.raises(unavailable("asking the site's daemon for its status"))  # type: ignore[attr-defined]
    waits: list[float] = []

    def pause(seconds: float) -> None:
        waits.append(seconds)

        if len(waits) == 2:
            helper.status.returns(admin_pb2.Status(version="0.1.0-test"))  # type: ignore[attr-defined]

    with wrapture.binding(tasks, attr="_pause").overrides(pause):
        deploy = services.deploy_directory(site, tmp_path)
        tasks.run_deploy.call(deploy.pk)

    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.SERVING
    assert waits == list(tasks.RETRY_WAITS[:2])
    assert tape.where(label="HelperClient.status").count == 3


def test_a_helper_that_stays_out_of_reach_fails_the_deploy_after_the_last_wait(
    site: Site, helper: HelperClient, tmp_path: Path, tape: Tape
) -> None:
    helper.store_source.raises(unavailable("storing the source"))  # type: ignore[attr-defined]

    deploy = services.deploy_directory(site, tmp_path)
    tasks.run_deploy.call(deploy.pk)
    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.FAILED
    assert "storing the source" in deploy.message
    assert tape.where(label="HelperClient.store_source").count == len(tasks.RETRY_WAITS) + 1

    # It was never sent, and its deploy has ended, so the archive goes.

    assert not (store() / deploy.archive).exists()


def test_what_the_daemon_refuses_is_not_asked_again(
    site: Site, helper: HelperClient, tmp_path: Path, tape: Tape
) -> None:
    helper.store_source.raises(HelperError("storing the source", Refused()))  # type: ignore[attr-defined]

    deploy = services.deploy_directory(site, tmp_path)
    tasks.run_deploy.call(deploy.pk)
    deploy.refresh_from_db()

    assert (deploy.state, deploy.message) == (
        Deploy.State.FAILED,
        "storing the source: the source is not a tar file",
    )
    tape.where(label="HelperClient.store_source").assert_once()


def test_a_release_made_by_a_call_that_seemed_lost_is_not_made_twice(
    site: Site, helper: HelperClient, tmp_path: Path, tape: Tape
) -> None:
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(  # type: ignore[attr-defined]
        admin_pb2.Release(id="r2", state="ready", serving=True)
    )
    helper.deploy.raises(unavailable("deploying the release"))  # type: ignore[attr-defined]

    # The connection was lost after the daemon had made the release.

    def pause(seconds: float) -> None:
        helper.release.returns(admin_pb2.Release(id="r2", state="pending"))  # type: ignore[attr-defined]

    with wrapture.binding(tasks, attr="_pause").overrides(pause):
        deploy = services.deploy_directory(site, tmp_path)
        tasks.run_deploy.call(deploy.pk)

    deploy.refresh_from_db()

    assert (deploy.state, deploy.release) == (Deploy.State.SERVING, "r2")
    tape.where(label="HelperClient.deploy").assert_once()
    assert tape.where(label="HelperClient.release").count == 2


def test_a_call_that_moves_traffic_is_never_made_again(
    site: Site, helper: HelperClient, tape: Tape
) -> None:
    helper.release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready"))  # type: ignore[attr-defined]
    helper.run_command.returns(7)  # type: ignore[attr-defined]
    helper.command_run.returns(run_of(7))  # type: ignore[attr-defined]
    helper.promote.raises(unavailable("promoting the release"))  # type: ignore[attr-defined]

    deploy = Deploy.objects.create(
        site=site,
        sha256="0" * 64,
        stored_source="sha256:" + "0" * 64,
        release="r2",
        state=Deploy.State.RUNNING,
        before_traffic=["migrate"],
    )

    tasks.run_deploy.call(deploy.pk)
    deploy.refresh_from_db()

    assert deploy.state == Deploy.State.FAILED
    assert "promoting the release" in deploy.message
    tape.where(label="HelperClient.promote").assert_once()
    tape.where(label="HelperClient.run_command").assert_once()
