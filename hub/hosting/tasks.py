"""The hub's jobs (specification section 2.3).

A job mostly calls a site's helper and waits: the slow parts happen in the
site's daemon. Each job records how far it has got on the row it works on,
so that one run again goes on from the last finished step.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import wrapture
from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.tasks import task
from django.utils import timezone

from hub.hosting import archives, audit
from hub.hosting.helper import HelperClient, HelperError, site_document
from hub.hosting.models import Deploy, Site
from hub.refusals import ActionRefused
from hub.tracing import observed

# How long a release gets to build its environment and start.

RELEASE_TIMEOUT = 600.0


# How long a command run before traffic may take, and how often the job
# asks whether it has ended.

COMMAND_TIMEOUT = 1800.0
COMMAND_POLL = 1.0

# One deploy job acts on a site at a time (specification section 8.3). A
# job whose site has another under way asks again this often. A deploy
# that has recorded no step for longer than any step may take is one whose
# job died, and no longer holds the site.

TURN_POLL = 2.0
ABANDONED_AFTER = timedelta(seconds=COMMAND_TIMEOUT + 300)

# A call the helper could not be reached for is made again after each of
# these waits, in seconds, where making it twice does no harm, and fails
# the deploy after the last (specification section 8.3.1).

RETRY_WAITS = (2.0, 5.0, 15.0)

# How long an archive that no deploy names is left in the hub's data
# directory, in seconds: it may be an upload whose deploy is not recorded
# yet (specification section 8.6).

ARCHIVE_GRACE = 300.0

# Where the site's daemon is told each source came from. It is the same for
# every deploy, since the daemon warns of a deploy whose source came from
# somewhere other than the serving release's did, which would be every
# deploy were each one named. A release's metadata says which deploy made
# it.

PACKED_FROM = "the hub"

# How a deploy that worked ends, by how its traffic moves.

ENDS = {
    "switch": Deploy.State.SERVING,
    "hold": Deploy.State.HELD,
    "canary": Deploy.State.CANARY,
}

# The states in which a deploy's job has nothing to do. One waiting for
# approval is queued again when a member approves it.

ENDED = frozenset(
    {
        Deploy.State.FAILED,
        Deploy.State.SUPERSEDED,
        Deploy.State.DECLINED,
        Deploy.State.APPROVAL,
        *ENDS.values(),
    }
)


class DeployFailed(Exception):
    """A deploy that cannot go on, with the reason to record."""


class AwaitingApproval(Exception):
    """A deploy whose release is ready and held, and waits for a member to approve it."""


@task
def run_deploy(deploy_id: int) -> None:
    """Carry out a deploy: store its source at the site, then deploy and wait for the release.

    An error the job does not expect ends the deploy as failed, so that it
    does not show as queued or under way for good, and is raised again for
    the task's own record (specification section 8.3.1).
    """

    try:
        _run_deploy(deploy_id)
    except Exception as error:
        _fail_unexpectedly(deploy_id, error)

        raise


def _fail_unexpectedly(deploy_id: int, error: Exception) -> None:
    """End a deploy that its job could not carry on with, as far as the database allows.

    The row is changed with an update of the fields alone, which works when
    the job's model and the table disagree, as with a worker running code
    older than the database. A deploy that has already ended is left as it
    ended.
    """

    message = (
        f"The deploy's job stopped with an unexpected error ({type(error).__name__}). "
        "The hub's jobs worker logged it."
    )

    # A site being created is settled by its deploy's end, as when a deploy
    # fails as expected.

    with contextlib.suppress(Exception):
        ended = Deploy.objects.filter(pk=deploy_id, finished_at__isnull=True).update(
            state=Deploy.State.FAILED,
            step="",
            message=message,
            finished_at=timezone.now(),
            touched_at=timezone.now(),
        )

        if ended:
            Site.objects.filter(deploys__pk=deploy_id, state=Site.State.CREATING).update(
                state=Site.State.FAILED, state_message=message
            )


def _run_deploy(deploy_id: int) -> None:
    """Carry out a deploy, leaving an unexpected error to the caller."""

    deploy = Deploy.objects.select_related("site", "site__owner").get(pk=deploy_id)
    site = deploy.site

    if deploy.state in ENDED:
        return

    # A job run again holds its turn already. One that starts takes it,
    # waiting for a deploy under way, or finds a newer deploy has its place.

    if deploy.state == Deploy.State.QUEUED and not _take_turn(deploy):
        return

    # The job joins the trace that asked for the deploy, so the request, the
    # job and its calls to the helper read as one.

    with wrapture.block(
        "job:deploy",
        joins=deploy.trace_headers or None,
        data={"site": site.slug, "deploy": deploy.pk},
    ):
        # The calls the job makes that change the site go on the audit
        # entry of the action that queued it (specification section 5.7).

        calls: list[dict[str, Any]] = []

        try:
            with HelperClient(site.helper_address, site.helper_token) as helper:
                recorder = audit.Recorder(helper)
                calls = recorder.calls
                _deploy(deploy, cast("HelperClient", recorder))
        except (DeployFailed, HelperError) as error:
            _finish(deploy, Deploy.State.FAILED, str(error))
        except AwaitingApproval:
            _finish(
                deploy,
                Deploy.State.APPROVAL,
                f"Release {deploy.release} is ready and held, and takes traffic once a member "
                "approves the deploy.",
            )
        else:
            _finish(deploy, ENDS[deploy.strategy], "")
        finally:
            audit.add_calls(deploy, calls)

        # The deploy has ended, so its archive has gone to the site or never
        # will. It is removed with every other the hub has no more use for.

        with wrapture.block("deploy:tidy"):
            remove_sent_archives(deploy)


@observed(label="archives.remove_sent")
def remove_sent_archives(ended: Deploy | None = None) -> list[str]:
    """Remove the archives the hub holds that no deploy has still to send, and name them.

    An archive is needed from its upload until the site's daemon has stored
    it, which the deploy records, and by nothing after: the daemon keeps
    the source for as long as a release made from it, and deploys it again
    from there (specification section 8.6). So an archive stays while a
    deploy of any site that has not ended has still to send it, archives
    being named by digest and shared, and goes otherwise. A deploy whose
    job died sends nothing and keeps none.

    `ended` is a deploy whose job has just ended, whose own archive goes at
    once. Any other is left for a few minutes after it was kept, since its
    deploy may not be recorded yet.
    """

    dead = Deploy.objects.filter(
        state__in=Deploy.UNDER_WAY, touched_at__lt=timezone.now() - ABANDONED_AFTER
    )
    waiting = (
        Deploy.objects.filter(stored_source="", finished_at__isnull=True)
        .exclude(pk__in=dead)
        .values_list("archive", flat=True)
    )
    own = (ended.archive, ended.created_at.timestamp()) if ended is not None else None

    return archives.remove_unneeded(
        settings.DATA_DIR / "archives", set(waiting), time.time() - ARCHIVE_GRACE, own
    )


def _pause(seconds: float) -> None:
    """Wait before a call is made again."""

    time.sleep(seconds)


def _again[Answer](call: Callable[[], Answer]) -> Answer:
    """Make a call of the helper, and make it again while the helper cannot be reached.

    It is for the calls that do no harm made twice: those that only read,
    `StoreSource`, which answers with the source the daemon already holds,
    `PlanDeploy`, which changes nothing, and `Deploy` behind the check
    that its release is not there yet. A call that moves traffic or runs a
    command is never made through it, since Muru has no way to tell a call
    made again from a new one (specification section 11.2). A call the
    daemon answered with a refusal, or that ran out of time, is not made
    again.
    """

    for wait in RETRY_WAITS:
        try:
            return call()
        except HelperError as error:
            if not error.unavailable:
                raise

        _pause(wait)

    return call()


def _passed_by(passed: Deploy, deploy: Deploy) -> str:
    """Say why an older deploy, queued or waiting for approval, gives way to a newer one."""

    if passed.state != Deploy.State.APPROVAL:
        return f"Deploy {deploy.pk} came after it and took its place before it started."

    return (
        f"Deploy {deploy.pk} came after it and took its place before it was approved. "
        f"Release {passed.release} was left held, out of traffic."
    )


def under_way(site: Site) -> QuerySet[Deploy]:
    """Return the deploys whose jobs are at work on a site, without those whose job died."""

    return site.deploys.filter(
        state__in=Deploy.UNDER_WAY, touched_at__gte=timezone.now() - ABANDONED_AFTER
    )


def _take_turn(deploy: Deploy) -> bool:
    """Wait until no other deploy is at work on the site, and say whether this one still runs.

    The site's row is locked while the job looks and takes its turn, so two
    jobs cannot both find the site free. A deploy that a newer one has
    followed does not run: it ends as superseded, and the newer one takes
    the turn when it comes.
    """

    while True:
        with transaction.atomic():
            site = Site.objects.select_for_update().get(pk=deploy.site_id)
            newer = (
                site.deploys.filter(pk__gt=deploy.pk)
                .exclude(
                    state__in=[Deploy.State.FAILED, Deploy.State.SUPERSEDED, Deploy.State.DECLINED]
                )
                .order_by("pk")
                .last()
            )

            if newer is not None:
                _finish(
                    deploy,
                    Deploy.State.SUPERSEDED,
                    f"Deploy {newer.pk} came after it and took its place before it started.",
                )

                return False

            # A deploy whose job died is ended, so that it shows as what it
            # is and holds nothing.

            dead = site.deploys.filter(
                state__in=Deploy.UNDER_WAY, touched_at__lt=timezone.now() - ABANDONED_AFTER
            )

            for abandoned in dead.exclude(pk=deploy.pk):
                _finish(abandoned, Deploy.State.FAILED, "Its job stopped before the deploy ended.")

            if not under_way(site).exclude(pk=deploy.pk).exists():
                _set(deploy, state=Deploy.State.UPLOADING, step="")

                # An older deploy still queued would give way to this one
                # when its job ran. It is ended now, so that one whose job
                # never runs, or failed before it started, does not stay
                # queued for good.

                older = site.deploys.filter(
                    pk__lt=deploy.pk, state__in=[Deploy.State.QUEUED, Deploy.State.APPROVAL]
                )

                for passed in older:
                    _finish(passed, Deploy.State.SUPERSEDED, _passed_by(passed, deploy))

                return True

        _set(deploy, step="Waiting for the deploy before it")
        time.sleep(TURN_POLL)


def _deploy(deploy: Deploy, helper: HelperClient) -> None:
    """Take a deploy through its steps, skipping those an earlier run finished."""

    with wrapture.block("deploy:health"):
        _again(helper.status)

    # A site being created is given its application's settings before its
    # first release: the data directory on the site's own directory, where
    # it outlives the daemon's state (specification section 3.2). An
    # application's table is applied through the admin API; the daemon's own
    # configuration file refuses one.

    site = deploy.site

    if site.state == Site.State.CREATING and site.site_dir:
        with wrapture.block("deploy:configure"):
            report = helper.apply_config(site_config(site))

            if report.errors:
                raise DeployFailed("; ".join(report.errors))

    # The site's daemon stores the source as a plain tar file, by its digest,
    # and keeps it until the last release made from it is removed. Storing
    # the same archive again answers with the source it already holds.

    if not deploy.stored_source:
        with wrapture.block("deploy:store"):
            _set(deploy, state=Deploy.State.UPLOADING)
            limit = _again(helper.stored_sources).max_size

            try:
                source = archives.source_of(settings.DATA_DIR / "archives" / deploy.archive, limit)
            except ActionRefused as refused:
                raise DeployFailed(str(refused)) from refused

            stored = _again(
                lambda: helper.store_source(
                    source.digest, source.size, source.chunks(), packed_from=PACKED_FROM
                )
            )
            _set(deploy, stored_source=stored.digest)

    # The release's id is settled, and recorded, before the release is
    # made, so that a job run again knows which release is its own. So is
    # what the daemon says of the release that does not refuse it: each
    # limit the project asks for a request that the site's caps lower, what
    # it warns of and what it notes (specification section 8.3.1).

    if not deploy.release:
        with wrapture.block("deploy:plan"):
            plan = _again(
                lambda: helper.plan_deploy(
                    deploy.stored_source, deploy.env, deploy.starts_held, release_metadata(deploy)
                )
            )

            if plan.refusals:
                raise DeployFailed("; ".join(plan.refusals))

            _set(
                deploy,
                release=plan.release,
                lowered=list(plan.lowered),
                warnings=list(plan.warnings),
                notes=list(plan.notes),
                state=Deploy.State.DEPLOYING,
            )

    with wrapture.block("deploy:release"):
        _again(lambda: _make_release(deploy, helper))

    with wrapture.block("deploy:wait"):
        release = _again(lambda: helper.wait_release(deploy.release, RELEASE_TIMEOUT))

    if release.state != "ready":
        raise DeployFailed(release.message or f"The release is {release.state}.")

    # A deploy the site's policy holds for approval stops here, its release
    # ready and held, before any command runs with it: a member's approval
    # queues the job again, which finds every step before this one done
    # (specification section 8.2.1).

    if deploy.needs_approval and deploy.approved_at is None:
        raise AwaitingApproval

    # The release is ready and, where the deploy asked for more than a
    # switch, has no traffic yet. The commands it names run with it as it
    # stands, and a failure leaves traffic where it was (specification
    # section 8.3).

    try:
        for name in deploy.before_traffic:
            with wrapture.block("deploy:command", data={"command": name}):
                _run_before_traffic(deploy, helper, name)
    except (DeployFailed, HelperError) as error:
        # The release is ready, has no traffic and now will get none, so it
        # is not left running, unless the deploy asked for it to be held.

        said = str(error).rstrip(".") + "."

        if deploy.hold:
            raise DeployFailed(said) from error

        with wrapture.block("deploy:stop"):
            stopped = stop_held(deploy, helper)

        raise DeployFailed(f"{said} {stopped}") from error

    if deploy.starts_held:
        with wrapture.block("deploy:traffic", data={"strategy": deploy.strategy}):
            _move_traffic(deploy, helper)


def _make_release(deploy: Deploy, helper: HelperClient) -> None:
    """Make a deploy's release, unless the site has it already.

    The release's id was recorded before this, so a job run again, and a
    call made again after the helper could not be reached, finds the
    release an earlier call made and makes no second. The check comes
    first every time.
    """

    if helper.release(deploy.release) is not None:
        return

    helper.deploy(
        deploy.stored_source,
        deploy.env,
        deploy.release,
        deploy.starts_held,
        release_metadata(deploy),
    )


def _run_before_traffic(deploy: Deploy, helper: HelperClient, name: str) -> None:
    """Run one declared command with a deploy's held release, and wait for it to end.

    The run's id is recorded as soon as there is one, so that a job run
    again waits for the same run and does not start another.
    """

    known = next((run for run in deploy.command_runs if run["name"] == name), None)

    if known is not None and known.get("ok"):
        return

    _set(deploy, state=Deploy.State.RUNNING, step=f"Running {name}")

    if known is None:
        try:
            started = helper.run_command(name, {}, deploy.release)
        except HelperError as error:
            raise DeployFailed(f"{error}; traffic has not moved.") from error

        known = {"name": name, "run": started}
        _set(deploy, command_runs=[*deploy.command_runs, known])

    run: int = known["run"]
    deadline = time.monotonic() + COMMAND_TIMEOUT
    record = _again(lambda: helper.command_run(run))

    while record is not None and record.under_way and time.monotonic() < deadline:
        time.sleep(COMMAND_POLL)
        record = _again(lambda: helper.command_run(run))

    if record is None:
        raise DeployFailed(f"The site lost run {known['run']} of {name}; traffic has not moved.")

    if record.under_way:
        raise DeployFailed(
            f"{name} was still running after {int(COMMAND_TIMEOUT)} seconds; traffic has not moved."
        )

    known |= {"ok": record.ok, "exit_code": record.exit_code}
    _set(deploy, command_runs=[*deploy.command_runs])

    if not record.ok:
        said = record.message or f"it exited with {record.exit_code}"

        raise DeployFailed(f"{name} failed (run {known['run']}): {said}; traffic has not moved.")


def stop_held(deploy: Deploy, helper: HelperClient) -> str:
    """Stop the held release of a deploy that ended without traffic, and say what came of it.

    A release that serves is never stopped, whatever the deploy believes
    of it.
    """

    name = deploy.release

    try:
        release = helper.release(name)

        if release is None or release.serving:
            return f"Release {name} was left as it is."

        helper.drain(name)
    except HelperError as error:
        return f"Release {name} is still running, since it could not be stopped: {error}."

    return f"Release {name} was stopped."


def _move_traffic(deploy: Deploy, helper: HelperClient) -> None:
    """Give a held release its traffic, as its deploy asked: all at once, or as a canary."""

    if deploy.hold:
        return

    if deploy.canary is None:
        _set(deploy, step="Moving traffic")
        helper.promote(deploy.release)

        return

    # A job run again finds the canary it started and leaves it be.

    rollout = _again(helper.rollout)

    if rollout is not None and rollout.candidate == deploy.release:
        return

    _set(deploy, step="Starting the canary")
    helper.start_rollout(
        deploy.release,
        deploy.canary["steps"],
        deploy.canary["hold_seconds"],
        deploy.canary["min_requests"],
        shared=deploy.canary.get("shared", False),
    )


def release_metadata(deploy: Deploy) -> dict[str, str]:
    """Say where a deploy's code came from, for the daemon to keep with its release."""

    metadata = {"description": deploy.description, "deploy": str(deploy.pk)}

    if deploy.commit:
        metadata["commit"] = deploy.commit

    if deploy.ref:
        metadata["ref"] = deploy.ref

    if deploy.dirty is not None:
        metadata["dirty"] = "true" if deploy.dirty else "false"

    return {key: value for key, value in metadata.items() if value}


def site_config(site: Site) -> str:
    """Write the declarative document for a new site's application, which has no settings yet."""

    return site_document(site.site_dir, {})


def _set(deploy: Deploy, **fields: Any) -> None:
    """Record how far a deploy has got."""

    for name, value in fields.items():
        setattr(deploy, name, value)

    deploy.save(update_fields=[*fields, "touched_at"])


def _finish(deploy: Deploy, state: Deploy.State, message: str) -> None:
    """Record how a deploy ended, and what that makes of a site still being created."""

    deploy.state = state
    deploy.step = ""
    deploy.message = message
    deploy.finished_at = timezone.now()
    deploy.save(update_fields=["state", "step", "message", "finished_at", "touched_at"])

    # A site being created is settled by the deploy that serves or fails,
    # not by one that leaves traffic alone or never ran.

    site = deploy.site
    settles = state in {Deploy.State.SERVING, Deploy.State.FAILED}

    if site.state != Site.State.CREATING or not settles:
        return

    if state == Deploy.State.SERVING:
        site.state, site.state_message = Site.State.READY, ""
    else:
        site.state, site.state_message = Site.State.FAILED, message

    site.save(update_fields=["state", "state_message"])
