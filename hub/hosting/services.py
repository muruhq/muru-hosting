"""The hub's actions on sites.

Pages, management commands and the API, and later the MCP server, all act
through this module, so that who may do what is decided in
one place (specification sections 5.4 and 10.1) and every action is traced
the same way (section 14.2).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import wrapture
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.urls import reverse
from django.utils import timezone
from muru.uploads import Upload
from muruhosting_stubs.muru.admin.v1 import admin_pb2

from hub.accounts.entitlements import entitlements_of
from hub.accounts.models import Group, GroupMembership, User
from hub.hosting import archives, audit, callers, pruning, tasks
from hub.hosting.archives import Archive, archive_directory
from hub.hosting.helper import HelperClient, HelperError
from hub.hosting.models import APP, AuditEntry, Deploy, Site, SiteMembership, Token, site_name
from hub.hosting.pruning import Pruned
from hub.refusals import ActionRefused as ActionRefused
from hub.refusals import NotPermitted as NotPermitted
from hub.refusals import SiteUnreachable as SiteUnreachable
from hub.tracing import observed

Rule = AuditEntry.Rule


# The rules that admit a person to each kind of action (specification section
# 5.4), in the order they are tried: the first that holds is the one an
# audit entry names, so an admin acting on a site of their own is recorded
# as its owner.

OPERATES = (Rule.SITE_OWNER, Rule.SITE_MEMBER, Rule.PLATFORM_ADMIN)
MANAGES = (Rule.SITE_OWNER, Rule.PLATFORM_ADMIN)
ADMINISTERS = (Rule.PLATFORM_ADMIN,)


@observed(label="sites.visible_to")
def sites_visible_to(user: User) -> QuerySet[Site]:
    """List the sites a person may see.

    Those are every site for a platform admin, and otherwise the sites they
    own, those they are named on as a member or a viewer, and those in a
    group they lead. A request that came with a token sees only the sites
    the token reaches.
    """

    sites = Site.objects.select_related("owner", "group")
    token = callers.token()

    if token is not None and token.kind == Token.Kind.DEPLOY:
        return sites.filter(deploy_tokens=token)

    if token is not None and not token.all_sites:
        sites = sites.filter(pk__in=token.sites.values("pk"))

    if user.is_platform_admin:
        return sites

    if not user.is_active:
        return sites.none()

    return sites.filter(
        Q(owner=user)
        | Q(memberships__user=user)
        | Q(group__memberships__user=user, group__memberships__lead=True)
    ).distinct()


def roles_on(user: User, site: Site) -> list[AuditEntry.Rule]:
    """List every way a person stands on a site, the rights of a member first."""

    if not user.is_active:
        return []

    named = SiteMembership.objects.filter(site=site, user=user).first()
    leads = site.group_id is not None and (
        GroupMembership.objects.filter(group_id=site.group_id, user=user, lead=True).exists()
    )

    held = {
        Rule.SITE_OWNER: site.owner_id == user.pk,
        Rule.SITE_MEMBER: named is not None and named.role == SiteMembership.Role.MEMBER,
        Rule.PLATFORM_ADMIN: user.is_platform_admin,
        Rule.GROUP_LEAD: leads,
        Rule.SITE_VIEWER: named is not None and named.role == SiteMembership.Role.VIEWER,
    }

    return [rule for rule, holds in held.items() if holds]


def may_operate(user: User, site: Site) -> bool:
    """Say whether a person may act on a site: deploy to it, roll it back and the rest.

    That is its owner, its members and a platform admin. A viewer and the
    lead of its group see it and may not.
    """

    return any(rule in OPERATES for rule in roles_on(user, site))


def admit_operator(site: Site, actor: User | None) -> AuditEntry.Rule:
    """Find the rule that lets someone act on a site as a member does, or refuse them."""

    return _admit(site, actor, OPERATES)


def may_manage_access(user: User, site: Site) -> bool:
    """Say whether a person may name a site's members and viewers: its owner, or an admin."""

    return any(rule in MANAGES for rule in roles_on(user, site))


def _admit(
    site: Site,
    actor: User | None,
    allowed: tuple[AuditEntry.Rule, ...],
    deploys: bool = False,
) -> AuditEntry.Rule:
    """Find the rule that lets a person take an action on a site, or refuse it.

    A token can only narrow what its holder may do (specification section
    5.9): a deploy token takes the one action that `deploys`, on its own
    site, and a personal token takes none it was made read-only for and none
    on a site it does not reach. With no token and nobody behind it the
    action comes from a management command, run by whoever has the hub's
    own machine.
    """

    token = callers.token()

    if token is not None and token.kind == Token.Kind.DEPLOY:
        if not deploys or not token.covers(site):
            raise NotPermitted("A deploy token deploys to its own site and does nothing else.")

        return Rule.DEPLOY_TOKEN

    if token is not None:
        if actor is None:
            raise NotPermitted("A personal token acts for its person alone.")

        if token.read_only:
            raise NotPermitted("This token only reads.")

        if not token.covers(site):
            raise NotPermitted("This token does not reach that site.")

    if actor is None:
        return Rule.MACHINE

    roles = roles_on(actor, site)

    for rule in allowed:
        if rule in roles:
            return rule

    if allowed == ADMINISTERS:
        raise NotPermitted("Only a platform admin may do that.")

    if allowed == MANAGES:
        raise NotPermitted("Only the site's owner or a platform admin may do that.")

    raise NotPermitted("You may look at this site but not change it.")


def _see(site: Site, viewer: User | None, follows: bool = False) -> None:
    """Refuse someone who may not see a site, for a read of it.

    Every read of a site comes through here, so that no caller has to
    remember to ask first (specification section 5.4.1). A deploy token
    reads what `follows` a deploy and nothing else. With no token and nobody
    asking, the read comes from the hub's own machine.
    """

    token = callers.token()

    if token is not None and token.kind == Token.Kind.DEPLOY:
        if not follows or not token.covers(site):
            raise NotPermitted("A deploy token deploys to its own site and does nothing else.")

        return

    if token is not None and (viewer is None or not token.covers(site)):
        raise NotPermitted("This token does not reach that site.")

    if viewer is not None and not roles_on(viewer, site):
        raise NotPermitted("You may not see this site.")


def find_site(slug: str) -> Site:
    """Find a site by its OWNER/NAME, or refuse with why not."""

    owner, _, name = slug.partition("/")

    try:
        return Site.objects.select_related("owner").get(owner__username=owner, name=name)
    except Site.DoesNotExist:
        raise ActionRefused(f"There is no site {slug}.") from None


def check_registration(owner: User, name: str) -> None:
    """Refuse a site that could not be registered, before anything is started for it.

    A site is refused when its name is not one a site may have, when its
    owner already has a site of that name, and beyond the number of sites
    the owner may have (specification section 5.3).
    """

    try:
        site_name(name)
    except ValidationError as error:
        raise ActionRefused(
            f"{name} is not a name a site may have. {' '.join(error.messages)}"
        ) from None

    if Site.objects.filter(owner=owner, name=name).exists():
        raise ActionRefused(f"The site {owner.username}/{name} already exists.")

    owned, allowed = Site.objects.filter(owner=owner).count(), entitlements_of(owner).max_sites

    if owned >= allowed:
        raise ActionRefused(
            f"{owner.username} owns {owned} of the {allowed} sites the account may have. "
            "An admin can raise the number on the account's page."
        )


@observed(label="sites.register_local", capture="none")
def register_local_site(
    owner: User, name: str, helper_address: str, token: str, url: str, site_dir: str
) -> Site:
    """Record a site that runs on this machine, and deploy the hello site to it.

    The site's daemon and helper are already running (specification section
    15.3): the hub starts nothing, and deploys the hello site through the
    helper as it does for any new site. It is refused beyond the number of
    sites the owner may have (section 5.3).
    """

    check_registration(owner, name)

    site = Site(
        owner=owner,
        name=name,
        kind=Site.Kind.LOCAL,
        state=Site.State.CREATING,
        state_message="Deploying the hello site.",
        url=url,
        helper_address=helper_address,
        helper_token=token,
        site_dir=site_dir,
    )

    try:
        site.full_clean()
    except ValidationError as error:
        raise ActionRefused(" ".join(error.messages)) from None

    with transaction.atomic():
        site.save()
        deploy = deploy_hello(site)
        _record(site, None, Rule.MACHINE, "create", "", "Deploying the hello site.", deploy=deploy)

    return site


def deploy_hello(site: Site) -> Deploy:
    """Deploy the hello site, telling it which site it is and where its page in the hub is."""

    page = settings.HUB_URL.rstrip("/") + reverse("site", args=[site.owner.username, site.name])

    return start_deploy(
        site,
        archive_directory(settings.HELLO_SITE_DIR),
        description="The hello site",
        env={"HELLO_SITE": site.slug, "HELLO_HUB_URL": page},
        policy=False,
    )


@observed(label="sites.redeploy_hello")
def redeploy_hello(site: Site, actor: User | None = None) -> Deploy:
    """Deploy the hello site to a site again, as a new release."""

    rule = _admit(site, actor, OPERATES)
    deploy = deploy_hello(site)
    _record(site, actor, rule, "deploy", "The hello site", "Queued.", deploy=deploy)

    return deploy


@observed(label="sites.deploy_directory", capture="none")
def deploy_directory(
    site: Site, directory: Path, actor: User | None = None, hold: bool = False
) -> Deploy:
    """Deploy a directory on the hub's machine to a site.

    With `hold` the release is started and traffic is left where it is, for
    a canary or for someone to serve it when they choose.

    A person may ask for this only where the hub is set to allow it, on a
    developer's machine: anywhere else it would hand them every directory
    the hub can read.
    """

    rule = _admit(site, actor, OPERATES)

    if actor is not None and not settings.HUB_DEPLOY_FROM_DISK:
        raise ActionRefused("This hub does not deploy directories of its own machine.")

    if not directory.is_absolute():
        raise ActionRefused("Give the directory as an absolute path.")

    if not directory.is_dir():
        raise ActionRefused(f"{directory} is not a directory.")

    archive = archive_directory(directory)
    state = archives.git_state(directory)
    _check_committed(site, archive.commit, state.dirty)

    deploy = start_deploy(
        site,
        archive,
        description=f"From {directory}",
        hold=hold,
        ref=state.ref,
        dirty=state.dirty,
    )
    queued = "Queued, held." if hold else "Queued."
    _record(
        site,
        actor,
        rule,
        "deploy",
        f"From {directory}",
        f"{queued} {deploy.policy}" if deploy.policy else queued,
        deploy=deploy,
    )

    return deploy


# What a deploy may say of where its code came from.

COMMIT = re.compile(r"^[0-9a-f]{7,64}$")
COMMAND = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
MAX_BEFORE_TRAFFIC = 10
SHA256 = re.compile(r"^[0-9a-f]{64}$")


@observed(label="sites.check_upload", capture="none")
def check_upload(
    site: Site,
    sha256: str,
    actor: User | None = None,
    *,
    commit: str = "",
    ref: str = "",
    dirty: bool | None = None,
    description: str = "",
    hold: bool = False,
    before_traffic: Sequence[str] = (),
    canary: Canary | None = None,
) -> AuditEntry.Rule:
    """Admit whoever would send a source archive, and check what its deploy asks for.

    It runs before any of the archive is read: as Muru's edge asks the hub
    first, so that a refused upload is never sent on, and again with the
    archive. It returns the rule that admitted the sender.
    """

    rule = _admit(site, actor, OPERATES, deploys=True)

    if hold and canary is not None:
        raise ActionRefused("A deploy is held or moves as a canary, not both.")

    if len(before_traffic) > MAX_BEFORE_TRAFFIC or len(set(before_traffic)) != len(before_traffic):
        raise ActionRefused(
            f"Name at most {MAX_BEFORE_TRAFFIC} commands to run before traffic, each once."
        )

    for name in before_traffic:
        if not COMMAND.match(name):
            raise ActionRefused(f"{name[:40]!r} is not the name of a declared command.")

    if not SHA256.match(sha256):
        raise ActionRefused("Give the archive's SHA-256 as 64 hexadecimal digits.")

    if commit and not COMMIT.match(commit):
        raise ActionRefused("Give the commit as its hexadecimal id.")

    if len(ref) > 255 or len(description) > 255:
        raise ActionRefused("A branch and a description are at most 255 characters each.")

    _check_committed(site, commit, dirty)

    return rule


def _check_committed(site: Site, commit: str, dirty: bool | None) -> None:
    """Refuse a deploy that is not of a commit as it stands, where the site's policy asks for one.

    The deploy has to name its commit and say its tree had no uncommitted
    changes, so that every release of the site is a commit someone can look
    up (specification section 8.2.1).
    """

    if not site.committed_only:
        return

    if dirty:
        raise ActionRefused(
            f"{site.slug} takes only deploys of a commit as it stands, and this tree has "
            "uncommitted changes. Commit them, then deploy again."
        )

    if not commit or dirty is None:
        raise ActionRefused(
            f"{site.slug} takes only deploys of a commit as it stands, and this deploy does not "
            "say which commit it is and that its tree has no uncommitted changes."
        )


@observed(label="sites.deploy_upload", capture="none")
def deploy_upload(
    site: Site,
    upload: Upload,
    sha256: str,
    actor: User | None = None,
    *,
    commit: str = "",
    ref: str = "",
    dirty: bool | None = None,
    description: str = "",
    hold: bool = False,
    before_traffic: Sequence[str] = (),
    canary: Canary | None = None,
) -> Deploy:
    """Deploy a source archive that Muru's edge received for the request.

    Whoever sent it is admitted again, and what it asks for checked again,
    before the archive is kept. What it says of itself, its commit, its
    branch and whether its tree was clean, is taken as stated and kept with
    the release (specification section 8.1).

    The release takes traffic once it is ready, unless the deploy asks
    otherwise: with `hold` traffic stays where it is, and with `canary` it
    moves step by step. The declared commands named in `before_traffic` run
    with the release first, and a failure of one leaves traffic where it
    was.
    """

    rule = check_upload(
        site,
        sha256,
        actor,
        commit=commit,
        ref=ref,
        dirty=dirty,
        description=description,
        hold=hold,
        before_traffic=before_traffic,
        canary=canary,
    )

    with wrapture.block("upload:store"):
        archives.keep_upload(_archive_store(), upload, sha256, settings.HUB_MAX_ARCHIVE_BYTES)

    deploy = _queue_deploy(
        site,
        sha256,
        commit=commit,
        ref=ref,
        dirty=dirty,
        description=description or "Uploaded",
        hold=hold,
        before_traffic=list(before_traffic),
        canary=canary,
    )

    asked = [f"after {', '.join(before_traffic)}"] if before_traffic else []
    asked += ["held"] if hold else []
    asked += [f"as a canary at {','.join(map(str, canary.steps))}%"] if canary else []
    asked += ["sharing capacity"] if canary and canary.shared else []
    queued = f"Queued, {', '.join(asked)}." if asked else "Queued."

    _record(
        site,
        actor,
        rule,
        "deploy",
        description or f"Archive {sha256[:12]}",
        f"{queued} {deploy.policy}" if deploy.policy else queued,
        deploy=deploy,
    )

    return deploy


def _archive_store() -> Path:
    """Say where the hub keeps source archives until they have gone to their sites."""

    store: Path = settings.DATA_DIR / "archives"

    return store


def start_deploy(
    site: Site,
    archive: Archive,
    *,
    description: str,
    env: dict[str, str] | None = None,
    hold: bool = False,
    ref: str = "",
    dirty: bool | None = None,
    policy: bool = True,
) -> Deploy:
    """Keep a source archive, record a deploy of it and queue the job that carries it out.

    The site's deploy policy applies unless `policy` is false, as for the
    hello site, which is the hub's own project and not the site's code.
    """

    archives.keep(_archive_store(), archive)

    return _queue_deploy(
        site,
        archive.sha256,
        commit=archive.commit,
        ref=ref,
        dirty=dirty,
        description=description,
        env=env,
        hold=hold,
        policy=policy,
    )


def _queue_deploy(
    site: Site,
    sha256: str,
    *,
    commit: str,
    ref: str,
    dirty: bool | None,
    description: str,
    env: dict[str, str] | None = None,
    hold: bool = False,
    before_traffic: list[str] | None = None,
    canary: Canary | None = None,
    policy: bool = True,
    stored_source: str = "",
) -> Deploy:
    """Record a deploy of an archive the hub holds, and queue the job that carries it out.

    What the deploy asks for is first made as strict as the site's deploy
    policy, where `policy` says it applies. `stored_source` is the digest
    of a source the site's daemon already holds, for a deploy of it again:
    the job then sends nothing, and the hub need not hold the archive.
    """

    needs_approval, changed = False, ""

    if policy:
        canary, needs_approval, changed = _apply_policy(site, hold, canary)

    deploy = Deploy.objects.create(
        site=site,
        archive=archives.path_of(_archive_store(), sha256).name,
        sha256=sha256,
        commit=commit,
        ref=ref,
        dirty=dirty,
        description=description,
        stored_source=stored_source,
        env=env or {},
        hold=hold,
        before_traffic=before_traffic or [],
        canary=asdict(canary) if canary is not None else None,
        policy=changed,
        needs_approval=needs_approval,
        trace_headers=dict(wrapture.trace_headers()),
    )

    # Queue the job once the deploy is committed, so the worker finds it.

    transaction.on_commit(lambda: tasks.run_deploy.enqueue(deploy.pk))

    return deploy


def _apply_policy(site: Site, hold: bool, canary: Canary | None) -> tuple[Canary | None, bool, str]:
    """Make how a deploy moves traffic as strict as its site's policy (specification section 8.2.1).

    It returns the deploy's canary, whether it waits for a member's
    approval, and what the policy changed, said for the deploy's record.
    A deploy that asks for something stricter keeps it: a held release
    already waits for someone to give it traffic.
    """

    if hold or site.traffic_policy == Site.Traffic.ASKED:
        return canary, False, ""

    if site.traffic_policy == Site.Traffic.CANARY:
        if canary is not None:
            return canary, False, ""

        steps = ",".join(map(str, POLICY_CANARY.steps))

        return (
            POLICY_CANARY,
            False,
            f"The site's policy moves traffic as a canary, so it goes as one at {steps}%.",
        )

    return canary, True, "The site's policy moves traffic only once a member approves the deploy."


@observed(label="sites.set_deploy_policy")
def set_deploy_policy(
    site: Site, traffic: str, committed_only: bool, actor: User | None = None
) -> str:
    """Set how the site's deploys may move traffic and whether they must be of a commit.

    The policy applies to deploys queued after it is set. One waiting for
    approval keeps waiting.
    """

    rule = _admit(site, actor, OPERATES)

    if traffic not in Site.Traffic.values:
        raise ActionRefused("Give how traffic moves as asked, canary or approval.")

    site.traffic_policy = Site.Traffic(traffic)
    site.committed_only = committed_only
    site.save(update_fields=["traffic_policy", "committed_only"])

    said = f"Deploys move traffic {site.get_traffic_policy_display().lower()}"
    said += ", and must be of a commit as it stands." if committed_only else "."
    _record(site, actor, rule, "policy", f"{traffic}, committed only: {committed_only}", said)

    return said


@observed(label="sites.approve_deploy")
def approve_deploy(site: Site, deploy_id: int, actor: User | None = None) -> str:
    """Let a deploy that waits for a member's approval go on, and move traffic as it asked.

    Its job is queued again, and takes its turn on the site as any deploy
    does. A deploy token cannot approve, its own deploy or any other.
    """

    rule = _admit(site, actor, OPERATES)

    with transaction.atomic():
        deploy = site.deploys.select_for_update().filter(pk=deploy_id).first()

        if deploy is None:
            raise ActionRefused(f"{site.slug} has no deploy {deploy_id}.")

        if deploy.state != Deploy.State.APPROVAL:
            raise ActionRefused(
                f"Deploy {deploy.pk} is not waiting for approval: "
                f"its state is {deploy.get_state_display().lower()}."
            )

        deploy.state, deploy.step, deploy.message = Deploy.State.QUEUED, "", ""
        deploy.approved_by, deploy.approved_at = actor, timezone.now()
        deploy.finished_at = None
        deploy.save(
            update_fields=[
                "state",
                "step",
                "message",
                "approved_by",
                "approved_at",
                "finished_at",
                "touched_at",
            ]
        )
        transaction.on_commit(lambda: tasks.run_deploy.enqueue(deploy.pk))

    how = "as a canary" if deploy.canary is not None else "at once"
    said = f"Deploy {deploy.pk} is approved: release {deploy.release} takes traffic {how}."
    _record(site, actor, rule, "approve", f"Deploy {deploy.pk}", said, deploy=deploy)

    return said


@observed(label="sites.decline_deploy")
def decline_deploy(site: Site, deploy_id: int, actor: User | None = None) -> str:
    """Turn down a deploy that waits for a member's approval, and stop its release."""

    rule = _admit(site, actor, OPERATES)
    deploy = site.deploys.filter(pk=deploy_id).first()

    if deploy is None:
        raise ActionRefused(f"{site.slug} has no deploy {deploy_id}.")

    # The deploy is turned down before its release is stopped, so that an
    # approval at the same moment finds it no longer waiting.

    who = f" by {actor.username}" if actor is not None else ""
    declined = Deploy.objects.filter(pk=deploy.pk, state=Deploy.State.APPROVAL).update(
        state=Deploy.State.DECLINED, message=f"Turned down{who}.", touched_at=timezone.now()
    )

    if not declined:
        raise ActionRefused(
            f"Deploy {deploy.pk} is not waiting for approval: "
            f"its state is {deploy.get_state_display().lower()}."
        )

    def call(helper: HelperClient) -> str:
        stopped = tasks.stop_held(deploy, helper)
        Deploy.objects.filter(pk=deploy.pk).update(message=f"Turned down{who}. {stopped}")

        return f"Deploy {deploy.pk} is turned down. {stopped}"

    return _operate(site, actor, rule, "decline", f"Deploy {deploy.pk}", call)


@observed(label="sites.forget")
def forget_site(site: Site) -> None:
    """Forget a site that runs on this machine, leaving its daemon as it is.

    Its audit entries are kept, and say which site they were about.
    """

    if site.kind != Site.Kind.LOCAL:
        raise ActionRefused(f"{site.slug} does not run on this machine, so it cannot be forgotten.")

    slug = site.slug
    site.delete()

    # The archives its deploys had still to send are no longer needed.

    tasks.remove_sent_archives()

    audit.record(actor=None, rule=Rule.MACHINE, action="forget", subject=slug)


def _record(
    site: Site,
    actor: User | None,
    rule: AuditEntry.Rule,
    action: str,
    detail: str,
    message: str,
    succeeded: bool = True,
    calls: list[dict[str, object]] | None = None,
    deploy: Deploy | None = None,
) -> None:
    """Add an action on a site to the audit log."""

    audit.record(
        actor=actor,
        rule=rule,
        action=action,
        subject=site.slug,
        site=site,
        detail=detail,
        message=message,
        succeeded=succeeded,
        calls=calls,
        deploy=deploy,
    )


def _refusal(error: HelperError) -> ActionRefused:
    """Turn a failed call to a site's helper into the refusal to raise for it.

    A daemon that did not answer is told apart from one that said no, so
    that whoever asked knows the fault is not in what they gave.
    """

    said = f"{str(error)[:1].upper()}{str(error)[1:]}."

    return SiteUnreachable(said) if error.unreachable else ActionRefused(said)


def _operate(
    site: Site,
    actor: User | None,
    rule: AuditEntry.Rule,
    action: str,
    detail: str,
    call: Callable[[HelperClient], str],
    secret: Container[str] = (),
) -> str:
    """Make one call to a site's daemon for a person, record it, and return what came of it.

    The entry names the rule that admitted the person and the calls made of
    the daemon, with their arguments and without the inputs named as
    secret. A call the daemon refuses, or a daemon that does not answer, is
    recorded as a failure and refused with what it said.
    """

    if not site.helper_address:
        raise ActionRefused("The site has no helper to ask.")

    calls: list[dict[str, object]] = []

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            recorder = audit.Recorder(helper, secret)
            calls = recorder.calls
            message = call(cast("HelperClient", recorder))
    except HelperError as error:
        _record(site, actor, rule, action, detail, str(error), succeeded=False, calls=calls)

        raise _refusal(error) from error

    _record(site, actor, rule, action, detail, message, calls=calls)

    return message


def _no_deploy_under_way(site: Site) -> None:
    """Refuse to change a site's releases by hand while a deploy's job is at work on it.

    The job makes a release and moves traffic itself when it gets there,
    so the two would cross (specification section 8.3).
    """

    deploy = tasks.under_way(site).order_by("pk").last()

    if deploy is not None:
        raise ActionRefused(f"Deploy {deploy.pk} is under way. Wait for it to end.")


@observed(label="sites.roll_back")
def roll_back(site: Site, actor: User | None = None) -> str:
    """Move a site's traffic back to the release that served before."""

    rule = _admit(site, actor, OPERATES)
    _no_deploy_under_way(site)

    def call(helper: HelperClient) -> str:
        return f"Traffic is going back to release {helper.rollback().id}."

    return _operate(site, actor, rule, "roll-back", "", call)


@observed(label="sites.promote")
def promote(site: Site, release: str, actor: User | None = None) -> str:
    """Move a site's traffic to one of its releases."""

    rule = _admit(site, actor, OPERATES)
    _no_deploy_under_way(site)

    def call(helper: HelperClient) -> str:
        return f"Traffic is going to release {helper.promote(release).id}."

    return _operate(site, actor, rule, "promote", release, call)


@observed(label="sites.restart")
def restart(site: Site, actor: User | None = None) -> str:
    """Restart the workers of a site's serving release, one at a time so capacity holds.

    The daemon takes the turns and carries on after the call returns, so the
    request does not wait for the workers; the site's page shows how far
    the restart has got.
    """

    rule = _admit(site, actor, OPERATES)

    def call(helper: HelperClient) -> str:
        app = helper.app()

        if app is None or not app.current_release:
            return "No release is serving, so there is nothing to restart."

        marked = helper.restart(app.current_release)
        plural = "" if len(marked.workers) == 1 else "s"

        return (
            f"Restarting {len(marked.workers)} worker{plural} of release {marked.release}, "
            "one at a time."
        )

    return _operate(site, actor, rule, "restart", "", call)


@observed(label="sites.cancel_restart")
def cancel_restart(site: Site, actor: User | None = None) -> str:
    """Stop a restart of a site's workers, leaving those not yet replaced as they are."""

    rule = _admit(site, actor, OPERATES)

    def call(helper: HelperClient) -> str:
        left = len(helper.cancel_restart().workers)
        were = "1 worker was" if left == 1 else f"{left} workers were"

        return f"The restart is stopped; {were} left as they were."

    return _operate(site, actor, rule, "cancel-restart", "", call)


@observed(label="sites.set_maintenance")
def set_maintenance(site: Site, on: bool, actor: User | None = None) -> str:
    """Turn a site's maintenance page on or off."""

    rule = _admit(site, actor, OPERATES)

    def call(helper: HelperClient) -> str:
        helper.set_maintenance(on)

        return f"The maintenance page is {'on' if on else 'off'}."

    return _operate(site, actor, rule, "maintenance", "on" if on else "off", call)


# How long a preview's links may last, as the daemon has it: a minute
# unless said, and at most an hour.

MAX_PREVIEW_SECONDS = 3600


@dataclass(frozen=True)
class Preview:
    """A way in to one of a site's releases before it takes traffic.

    The links and the header are secrets: whoever holds one sees the
    release. They are given to the person who asked and kept nowhere.
    """

    release: str
    links: list[str]
    header: str
    valid_for: int
    unreachable: str


@observed(label="sites.preview", capture="none")
def preview(
    site: Site,
    release: str = "",
    valid_for: int = 0,
    new_secret: bool = False,
    actor: User | None = None,
) -> Preview:
    """Make links by which a browser sees one of a site's releases, whatever serves.

    The release is the one named, or the site's one held release. Each
    link works once, within a minute or the `valid_for` seconds given, and
    from then on that browser's requests go to the release until it
    closes. `new_secret` ends every link and header given out before. The
    audit log keeps who asked and for which release, never a link.
    """

    rule = _admit(site, actor, OPERATES)

    if not 0 <= valid_for <= MAX_PREVIEW_SECONDS:
        raise ActionRefused(
            f"A preview's links last at most {MAX_PREVIEW_SECONDS} seconds, which is an hour."
        )

    made: list[Preview] = []

    def call(helper: HelperClient) -> str:
        given = helper.preview(release, valid_for, new_secret, urlsplit(site.url).hostname or "")

        made.append(
            Preview(
                release=given.release,
                links=[link.url for link in given.links],
                header=given.header,
                valid_for=given.valid_for_ms // 1000,
                unreachable=given.unreachable,
            )
        )

        return f"A preview of release {given.release} was made."

    _operate(site, actor, rule, "preview", release, call)

    return made[0]


@observed(label="sites.prune_releases")
def prune_releases(
    site: Site, keep: int, actor: User | None = None, dry_run: bool = False
) -> Pruned:
    """Remove a site's releases beyond the newest `keep`, and the sources that leaves unused.

    The daemon never takes the release that serves or the one a rollback
    restores. With `dry_run` nothing is changed or recorded, and the answer
    is what would go. It is the owner's and an admin's to do, since what
    goes cannot be brought back.
    """

    rule = _admit(site, actor, MANAGES)

    if not 0 <= keep <= pruning.MAX_KEEP:
        raise ActionRefused(f"Give how many releases to keep as 0 to {pruning.MAX_KEEP}.")

    if dry_run:
        return _ask(site, actor, lambda helper: pruning.prune(helper, keep, dry_run=True))

    _no_deploy_under_way(site)
    done: list[Pruned] = []

    def call(helper: HelperClient) -> str:
        done.append(pruning.prune(helper, keep))

        return done[0].said

    _operate(site, actor, rule, "prune-releases", f"keep {keep}", call)

    return done[0]


# What a canary's steps may be, and how long each may hold.

MAX_STEPS = 10
MIN_HOLD_SECONDS, MAX_HOLD_SECONDS = 5, 3600

ROLLOUT_ACTIONS = {
    "pause": "The rollout is paused at {percent}%.",
    "resume": "The rollout goes on from {percent}%.",
    "promote": "The rollout is promoted: release {candidate} takes all the traffic.",
    "abort": "The rollout is aborted: release {candidate} is out of traffic.",
}


def parse_steps(text: str) -> list[int]:
    """Read a canary's steps, as percentages that rise, or refuse with why not."""

    try:
        steps = [int(part) for part in text.replace(" ", "").split(",") if part]
    except ValueError:
        raise ActionRefused("Give the steps as percentages, such as 10,50.") from None

    if not steps or len(steps) > MAX_STEPS:
        raise ActionRefused(f"Give between 1 and {MAX_STEPS} steps.")

    if any(not 1 <= step <= 100 for step in steps) or steps != sorted(set(steps)):
        raise ActionRefused("Each step is a percentage from 1 to 100, larger than the one before.")

    return steps


@dataclass(frozen=True)
class Canary:
    """How a canary goes: each step's share of requests, its hold, and the requests it needs.

    With `shared` the candidate and the serving release share the serving
    release's workers, each with its share of the traffic, so that a canary
    needs no more of the site's memory than it uses now (specification
    section 8.4).
    """

    steps: list[int]
    hold_seconds: int
    min_requests: int
    shared: bool = False


# How a canary's releases are sized, in Muru's words.

CAPACITIES = {"own": False, "shared": True}

# The canary a deploy that asks to switch is given, where the site's policy
# moves traffic as a canary: the hub's defaults for one.

POLICY_CANARY = Canary([10, 50], 60, 20)


def canary_of(steps: str, hold_seconds: int, min_requests: int, capacity: str = "own") -> Canary:
    """Read what a canary was asked to be, or refuse with what is wrong with it."""

    shares = parse_steps(steps)

    if capacity not in CAPACITIES:
        raise ActionRefused("Give a canary's capacity as own or shared.")

    if not MIN_HOLD_SECONDS <= hold_seconds <= MAX_HOLD_SECONDS:
        raise ActionRefused(
            f"Each step holds for between {MIN_HOLD_SECONDS} and {MAX_HOLD_SECONDS} seconds."
        )

    if not 1 <= min_requests <= 100_000:
        raise ActionRefused("Give how many requests a step needs before it is judged.")

    return Canary(shares, hold_seconds, min_requests, CAPACITIES[capacity])


@observed(label="sites.start_rollout")
def start_rollout(
    site: Site,
    release: str,
    steps: str,
    hold_seconds: int,
    min_requests: int,
    actor: User | None = None,
    capacity: str = "own",
) -> str:
    """Start a canary: a held release takes a rising share of a site's requests, step by step.

    With `capacity` of `shared` the two releases share the serving one's
    workers rather than each running at its own size.
    """

    rule = _admit(site, actor, OPERATES)
    _no_deploy_under_way(site)
    canary = canary_of(steps, hold_seconds, min_requests, capacity)
    shares = canary.steps

    def call(helper: HelperClient) -> str:
        rollout = helper.start_rollout(
            release, shares, hold_seconds, min_requests, shared=canary.shared
        )
        sharing = f", sharing the workers of {rollout.baseline}" if canary.shared else ""

        return (
            f"A canary of release {rollout.candidate} has started against {rollout.baseline}, "
            f"at {shares[0]}%{sharing}."
        )

    detail = f"{release}: {','.join(map(str, shares))}% for {hold_seconds}s"
    detail += ", sharing capacity" if canary.shared else ""

    return _operate(site, actor, rule, "rollout-start", detail, call)


@observed(label="sites.control_rollout")
def control_rollout(site: Site, action: str, actor: User | None = None) -> str:
    """Pause, resume, promote or abort a site's rollout."""

    rule = _admit(site, actor, OPERATES)

    if action not in ROLLOUT_ACTIONS:
        raise ActionRefused(f"A rollout cannot be asked to {action}.")

    def call(helper: HelperClient) -> str:
        rollout = helper.control_rollout(action)

        return ROLLOUT_ACTIONS[action].format(percent=rollout.percent, candidate=rollout.candidate)

    return _operate(site, actor, rule, f"rollout-{action}", "", call)


@observed(label="sites.run_command", capture="none")
def run_command(site: Site, name: str, inputs: dict[str, str], actor: User | None = None) -> int:
    """Run one of the commands a site's serving release declares, and return the run's id.

    Only a declared command is run, with its declared inputs alone. The
    audit entry names the inputs given and shows the values of those that
    are not secret.
    """

    rule = _admit(site, actor, OPERATES)
    ran = 0

    def call(helper: HelperClient) -> str:
        nonlocal ran

        declared = {command.name: command for command in helper.commands()}

        if name not in declared:
            raise ActionRefused(f"The serving release declares no command {name}.")

        known = {item.name: item for item in declared[name].inputs}
        unknown = sorted(set(inputs) - set(known))

        if unknown:
            raise ActionRefused(f"{name} takes no input {unknown[0]}.")

        missing = [
            item.name for item in known.values() if item.required and not inputs.get(item.name)
        ]

        if missing:
            raise ActionRefused(f"{name} needs a value for {missing[0]}.")

        # An input left empty takes the command's own default.

        given = {key: value for key, value in inputs.items() if value}
        ran = helper.run_command(name, given)

        return f"Started as run {ran}."

    secret = _secret_inputs(site, name)
    shown = ", ".join(
        f"{key}={'***' if key in secret else value}"
        for key, value in sorted(inputs.items())
        if value
    )

    _operate(site, actor, rule, "command-run", f"{name} {shown}".strip(), call, secret)

    return ran


def _secret_inputs(site: Site, name: str) -> set[str]:
    """Name the inputs of a command whose values are never shown or recorded.

    When the daemon cannot say, every input is treated as secret.
    """

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            commands = helper.commands()
    except HelperError:
        return _Everything()

    return {
        item.name
        for command in commands
        if command.name == name
        for item in command.inputs
        if item.secret
    }


class _Everything(set[str]):
    """A set that every name is in."""

    def __contains__(self, name: object) -> bool:
        return True


@observed(label="sites.stop_command_run")
def stop_command_run(site: Site, run: int, actor: User | None = None) -> str:
    """Stop a run of a site's command that is under way."""

    rule = _admit(site, actor, OPERATES)

    def call(helper: HelperClient) -> str:
        record = helper.command_run(run)

        if record is None or record.app != APP:
            raise ActionRefused(f"The site has no run {run}.")

        helper.stop_command_run(run)

        return f"Run {run} of {record.name} is being stopped."

    return _operate(site, actor, rule, "command-stop", str(run), call)


@dataclass(frozen=True)
class CommandRun:
    """One run of a site's command, with the end of what it wrote."""

    record: admin_pb2.CommandRunRecord
    output: list[str]


# How much of a run's output its page is loaded with.

RUN_LINES_SHOWN = 500


@observed(label="sites.command_run")
def command_run(
    site: Site, run: int, viewer: User | None, lines: int = RUN_LINES_SHOWN
) -> CommandRun | None:
    """Find a run of one of a site's commands for someone who may see the site.

    The answer is None when the site has no such run, and has the last
    `lines` the run wrote.
    """

    _see(site, viewer)

    if not site.helper_address:
        return None

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            record = helper.command_run(run)

            # A run's id is the daemon's, so make sure it is this site's
            # application's before showing it.

            if record is None or record.app != APP:
                return None

            return CommandRun(record=record, output=helper.command_output(run, lines))
    except HelperError as error:
        raise _refusal(error) from error


@dataclass(frozen=True)
class LiveSite:
    """What a site's daemon says of it now, or why it could not be asked."""

    releases: list[admin_pb2.Release]
    muru_version: str = ""
    error: str = ""
    current_release: str = ""
    previous_release: str = ""
    maintenance: bool = False
    events: list[admin_pb2.Event] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    rollout: admin_pb2.Rollout | None = None
    commands: list[admin_pb2.CommandInfo] = field(default_factory=list)
    command_runs: list[admin_pb2.CommandRunRecord] = field(default_factory=list)


# How much of a site's events, log and command runs its page shows.

EVENTS_SHOWN = 30
LOG_LINES_SHOWN = 100
RUNS_SHOWN = 10


@observed(label="sites.live")
def live_site(site: Site, viewer: User | None, feed: bool = True) -> LiveSite:
    """Ask a site's daemon what it holds, for someone who may see the site.

    The answer has its releases, newest first, and with `feed` its events
    and log.
    """

    _see(site, viewer)

    if not site.helper_address:
        return LiveSite(releases=[], error="The site has no helper to ask.")

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            status = helper.status()
            releases = helper.releases()
            app = helper.app()
            serving = app is not None and bool(app.current_release)
            events = helper.events(EVENTS_SHOWN) if feed else []
            log = helper.log(LOG_LINES_SHOWN) if feed and serving else []
            rollout = helper.rollout() if app is not None else None
            commands = helper.commands() if serving else []
            runs = helper.command_runs()[:RUNS_SHOWN] if app is not None else []
    except HelperError as error:
        return LiveSite(releases=[], error=str(error))

    releases.sort(key=lambda release: release.created_unix_ms, reverse=True)

    return LiveSite(
        releases=releases,
        muru_version=status.version,
        current_release=app.current_release if app is not None else "",
        previous_release=app.previous_release if app is not None else "",
        maintenance=app.maintenance if app is not None else False,
        events=events,
        log=log,
        rollout=rollout,
        commands=commands,
        command_runs=runs,
    )


def _ask[Asked](site: Site, viewer: User | None, call: Callable[[HelperClient], Asked]) -> Asked:
    """Ask a site's daemon one thing for someone who may see the site, or refuse with why not."""

    _see(site, viewer)

    if not site.helper_address:
        raise SiteUnreachable("The site has no helper to ask.")

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            return call(helper)
    except HelperError as error:
        raise _refusal(error) from error


# The most of a site's log and events one read gives.

MAX_LOG_LINES = 5000
MAX_EVENTS = 1000


@observed(label="sites.log")
def log_of(site: Site, viewer: User | None, lines: int = LOG_LINES_SHOWN) -> list[str]:
    """Read the last lines of a site's serving release's log, oldest first."""

    def call(helper: HelperClient) -> list[str]:
        app = helper.app()

        if app is None or not app.current_release:
            return []

        return helper.log(max(1, min(lines, MAX_LOG_LINES)))

    return _ask(site, viewer, call)


@observed(label="sites.events")
def events_of(site: Site, viewer: User | None, newest: int = EVENTS_SHOWN) -> list[admin_pb2.Event]:
    """Read a site's daemon's most recent events, oldest first."""

    return _ask(site, viewer, lambda helper: helper.events(max(1, min(newest, MAX_EVENTS)))[::-1])


@observed(label="sites.commands")
def commands_of(site: Site, viewer: User | None) -> list[admin_pb2.CommandInfo]:
    """List the commands a site's serving release declares."""

    return _ask(site, viewer, lambda helper: helper.commands())


@observed(label="sites.command_runs")
def command_runs_of(site: Site, viewer: User | None) -> list[admin_pb2.CommandRunRecord]:
    """List the runs of a site's commands that its daemon keeps, those under way first."""

    def call(helper: HelperClient) -> list[admin_pb2.CommandRunRecord]:
        return [record for record in helper.command_runs() if record.app == APP]

    return _ask(site, viewer, call)


@observed(label="sites.stream_of", capture="none")
def stream_of(site: Site, viewer: User | None) -> tuple[str, str]:
    """Say where a site's helper is and with what to ask it, for a stream of the site.

    A stream is served on the worker's event loop, apart from the service
    layer, so whoever asks is admitted here before it is handed on.
    """

    _see(site, viewer)

    if not site.helper_address:
        raise SiteUnreachable("The site has no helper to ask.")

    return site.helper_address, site.helper_token


@observed(label="sites.deploys")
def deploys_of(site: Site, viewer: User | None, newest: int = 20) -> list[Deploy]:
    """List a site's newest deploys for someone who may see the site."""

    _see(site, viewer)

    return list(site.deploys.select_related("approved_by")[:newest])


@observed(label="sites.deploy")
def deploy_of(site: Site, deploy: int, viewer: User | None) -> Deploy:
    """Find one of a site's deploys, for someone who may see the site or follow the deploy."""

    _see(site, viewer, follows=True)
    found = site.deploys.filter(pk=deploy).first()

    if found is None:
        raise ActionRefused(f"{site.slug} has no deploy {deploy}.")

    return found


@observed(label="sites.deploy_log")
def deploy_log_of(site: Site, deploy: int, viewer: User | None, lines: int = 50) -> list[str]:
    """Read the last lines of the log of the release a deploy made, oldest first.

    It is for a deploy that failed, to say why its release did not start,
    and is read by whoever may follow the deploy. A deploy that made no
    release has no log.
    """

    found = deploy_of(site, deploy, viewer)

    if not found.release:
        return []

    if not site.helper_address:
        raise SiteUnreachable("The site has no helper to ask.")

    try:
        with HelperClient(site.helper_address, site.helper_token) as helper:
            return helper.log(max(1, min(lines, MAX_LOG_LINES)), found.release)
    except HelperError as error:
        raise _refusal(error) from error


# What a site's own settings may be named (specification section 8.7): a
# variable as a shell names one, and a secret as Muru has a project name
# one, in lower case.

ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
SECRET_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_ENV_VALUE = 32 * 1024
MAX_SECRET_VALUE = 64 * 1024

NEXT_RELEASE = (
    "A release made from now on takes the change; deploy again for the site's workers to have it."
)


@dataclass(frozen=True)
class SiteSecret:
    """One of a site's secrets: its name and whether it has a value, never the value."""

    name: str
    variables: list[str]
    has_value: bool
    set_at: datetime | None


@dataclass(frozen=True)
class SiteSettings:
    """A site's own settings as a release made now would take them."""

    env: dict[str, str]
    secrets: list[SiteSecret]
    muru_version: str


def _admit_settings(site: Site, viewer: User | None) -> None:
    """Refuse someone who may see a site but not act on it a read of its settings.

    A variable's value may be an address or a name others should not have,
    so the settings are read by those who may change them.
    """

    _see(site, viewer)

    if viewer is not None and not may_operate(viewer, site):
        raise NotPermitted("Only the site's owner and members read its settings.")


@observed(label="sites.settings")
def settings_of(site: Site, viewer: User | None) -> SiteSettings:
    """Read a site's own environment variables and secrets, and the Muru it runs.

    The variables are those set on the site, not those its project or the
    hub gives a release. A secret is one the site's releases name or one
    that was given a value, with whether it has one and never the value.
    """

    _admit_settings(site, viewer)

    def call(helper: HelperClient) -> SiteSettings:
        return SiteSettings(
            env=_plain_env(helper.app()),
            secrets=sorted(map(_site_secret, helper.secrets()), key=lambda secret: secret.name),
            muru_version=helper.status().version,
        )

    return _ask(site, viewer, call)


def _plain_env(app: admin_pb2.App | None) -> dict[str, str]:
    """Read the variables set on a site's application, by name, without what names a secret."""

    entries = app.settings.env if app is not None else []
    plain = {
        entry.name: entry.value for entry in entries if not (entry.secret or entry.secret_store)
    }

    return dict(sorted(plain.items()))


def _site_secret(secret: admin_pb2.Secret) -> SiteSecret:
    """Describe one of a site's secrets from the key the daemon keeps it under."""

    uses = [use for use in secret.uses if use.app == APP]
    name = uses[0].secret if uses else secret.key.removeprefix(f"{APP}.")
    variables = sorted({variable for use in uses for variable in use.variables})
    set_at = (
        datetime.fromtimestamp(secret.set_unix_ms / 1000, tz=UTC)
        if secret.HasField("set_unix_ms")
        else None
    )

    return SiteSecret(name=name, variables=variables, has_value=secret.has_value, set_at=set_at)


def _named(names: Sequence[str]) -> str:
    """Write a list of names as a sentence has one."""

    listed = sorted(names)

    return listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"


@observed(label="sites.set_env", capture="none")
def set_env(
    site: Site, env: dict[str, str], unset: Sequence[str] = (), actor: User | None = None
) -> str:
    """Set some of a site's own environment variables and remove others.

    They are kept on the site's application in its daemon, stated in the
    document the hub applies for the site, so every release made after the
    change takes them, beneath what the release is given itself. Changes
    to one site's variables are made one at a time (specification section
    8.7). The audit entry names the variables and never their values.
    """

    rule = _admit(site, actor, OPERATES)

    for name, value in env.items():
        if not ENV_NAME.fullmatch(name):
            raise ActionRefused(
                f"{name or 'An empty name'} is not a variable's name: use letters, digits and "
                "underscores, not starting with a digit."
            )

        if not isinstance(value, str) or "\x00" in value or len(value.encode()) > MAX_ENV_VALUE:
            raise ActionRefused(f"Give {name} a value of text, of at most {MAX_ENV_VALUE} bytes.")

    for name in unset:
        if not ENV_NAME.fullmatch(name):
            raise ActionRefused(f"{name or 'An empty name'} is not a variable's name.")

    both = sorted(set(env) & set(unset))

    if both:
        raise ActionRefused(f"{both[0]} is both set and removed.")

    if not env and not unset:
        raise ActionRefused("Name a variable to set or to remove.")

    def call(helper: HelperClient) -> str:
        # The document states every variable, so those the site has are
        # read first and the change made to them. The site's row is locked
        # from the read to the apply, as a deploy's job locks it to take
        # its turn, so that a second change made at the same moment waits
        # and reads what this one applied, and neither is lost.

        with transaction.atomic():
            Site.objects.select_for_update().get(pk=site.pk)
            stated = {**_plain_env(helper.app()), **env}
            absent = sorted(name for name in unset if name not in stated)

            if absent:
                raise ActionRefused(f"The site has no variable {absent[0]}.")

            kept = {name: value for name, value in stated.items() if name not in unset}
            report = helper.set_env(site.site_dir, kept)

        if report.errors:
            raise ActionRefused("; ".join(report.errors))

        did = [f"Set {_named(list(env))}"] if env else []
        did += [f"{'removed' if env else 'Removed'} {_named(unset)}"] if unset else []

        return f"{', and '.join(did)}. {NEXT_RELEASE}"

    detail = " ".join([*sorted(env), *(f"-{name}" for name in sorted(unset))])

    return _operate(site, actor, rule, "env", detail, call)


@observed(label="sites.set_secret", capture="none")
def set_secret(site: Site, name: str, value: str, actor: User | None = None) -> str:
    """Give one of a site's secrets a value, which is never shown or recorded again.

    The secret is the one the site's project names, as `STRIPE_KEY = {
    secret = "stripe_key" }` does, and the site's daemon keeps the value in
    a store of its own. A release reads it when it starts.
    """

    rule = _admit(site, actor, OPERATES)
    _check_secret_name(name)

    # The ends of lines after a value are not part of it, as Muru has it.

    value = value.rstrip("\r\n") if isinstance(value, str) else ""

    if not value or "\x00" in value or len(value.encode()) > MAX_SECRET_VALUE:
        raise ActionRefused(
            f"Give the secret a value of text, not empty and of at most {MAX_SECRET_VALUE} bytes."
        )

    def call(helper: HelperClient) -> str:
        helper.set_secret(name, value)

        return f"The secret {name} is set. {NEXT_RELEASE}"

    return _operate(site, actor, rule, "secret-set", name, call)


@observed(label="sites.remove_secret")
def remove_secret(site: Site, name: str, actor: User | None = None) -> str:
    """Remove the value of one of a site's secrets.

    The releases that run keep the value they started with. A release that
    names the secret is refused from then on, until it has a value again.
    """

    rule = _admit(site, actor, OPERATES)
    _check_secret_name(name)

    def call(helper: HelperClient) -> str:
        helper.remove_secret(name)

        return (
            f"The secret {name} has no value now. The releases that run keep the one they "
            "started with, and a deploy that names it is refused until it is set again."
        )

    return _operate(site, actor, rule, "secret-remove", name, call)


def _check_secret_name(name: str) -> None:
    """Refuse a name no project could give a secret."""

    if not SECRET_NAME.fullmatch(name):
        raise ActionRefused(
            f"{name or 'An empty name'} is not a secret's name: use lower case letters, digits "
            "and underscores, starting with a letter, as the project names it."
        )


@observed(label="sites.redeploy")
def redeploy(site: Site, actor: User | None = None) -> Deploy:
    """Deploy the source of a site's serving release again, as a new release.

    It is how a change to the site's own settings reaches its workers: a
    release reads its variables and secrets when it starts, so a new one is
    made from the same source, with the usual drain and the release before
    it to roll back to (specification section 8.7). The source is the one
    the site's daemon holds for the serving release, so nothing is sent.
    The site's deploy policy applies to it as to any deploy.
    """

    rule = _admit(site, actor, OPERATES)
    _no_deploy_under_way(site)

    def call(helper: HelperClient) -> tuple[str, set[str]]:
        app = helper.app()
        held = {source.digest for source in helper.stored_sources().sources}

        return (app.current_release if app is not None else "", held)

    release, held = _ask(site, actor, call)
    before = site.deploys.filter(release=release).order_by("-pk").first() if release else None

    if before is None:
        raise ActionRefused(
            "No release the hub deployed is serving, so there is none to deploy again."
        )

    # The site's daemon keeps a source for as long as a release made from
    # it, so the serving release's is there to deploy again, and the hub
    # sends nothing.

    if before.stored_source not in held:
        raise ActionRefused(
            f"The site no longer holds the source of release {release}. Deploy the project again."
        )

    deploy = _queue_deploy(
        site,
        before.sha256,
        commit=before.commit,
        ref=before.ref,
        dirty=before.dirty,
        description=f"Release {release} again",
        env=before.env,
        stored_source=before.stored_source,
    )
    queued = f"Queued. {deploy.policy}" if deploy.policy else "Queued."
    _record(site, actor, rule, "deploy", f"Release {release} again", queued, deploy=deploy)

    return deploy


def _account(username: str) -> User:
    """Find an account by its username, or refuse saying there is none."""

    found = User.objects.filter(username=username).first()

    if found is None:
        raise ActionRefused(f"There is no account {username}.")

    return found


@observed(label="sites.set_access")
def set_access(site: Site, username: str, role: str, actor: User | None = None) -> str:
    """Name an account on a site as a member or a viewer, or change which it is."""

    rule = _admit(site, actor, MANAGES)

    if role not in SiteMembership.Role.values:
        raise ActionRefused("Someone is named on a site as a member or as a viewer.")

    user = _account(username.strip())

    if user.pk == site.owner_id:
        raise ActionRefused(f"{user.username} owns the site, which is more than being named on it.")

    SiteMembership.objects.update_or_create(site=site, user=user, defaults={"role": role})
    message = f"{user.username} is a {role} of {site.slug}."
    _record(site, actor, rule, "access-set", f"{user.username} as {role}", message)

    return message


@observed(label="sites.remove_access")
def remove_access(site: Site, username: str, actor: User | None = None) -> str:
    """Take an account off a site, so that it is neither a member nor a viewer of it."""

    rule = _admit(site, actor, MANAGES)
    removed, _ = SiteMembership.objects.filter(site=site, user__username=username).delete()

    if not removed:
        raise ActionRefused(f"{username} is not named on {site.slug}.")

    message = f"{username} is no longer named on {site.slug}."
    _record(site, actor, rule, "access-remove", username, message)

    return message


@observed(label="sites.set_group")
def set_group(site: Site, group: str, actor: User | None = None) -> str:
    """Put a site in a group, whose leads then read it, or with no name take it out of its group."""

    rule = _admit(site, actor, ADMINISTERS)
    found = Group.objects.filter(name=group).first() if group else None

    if group and found is None:
        raise ActionRefused(f"There is no group {group}.")

    site.group = found
    site.save(update_fields=["group"])

    message = f"{site.slug} is in the group {group}." if group else f"{site.slug} is in no group."
    _record(site, actor, rule, "group-set", group, message)

    return message
