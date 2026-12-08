"""The hub's client for a site's helper.

Everything the hub does to a site's daemon goes through here: the calls of
muru.admin.v1 that the helper proxies (specification section 4). When
Muru's admin listener replaces the helper, only the address changes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from types import TracebackType
from typing import Self

import grpc
from muruhosting_stubs.muru.admin.v1 import admin_pb2, admin_pb2_grpc

from hub.hosting.models import APP
from hub.tracing import observed

# How long a call that only reads or records may take. Calls that wait for
# a release say how long themselves.

TIMEOUT = 15.0

# How long removing releases may take: environments and sources are
# directories of many files.

PRUNE_TIMEOUT = 120.0

# How long storing a source may take: the archive is sent, then checked
# and unpacked before the daemon answers.

STORE_TIMEOUT = 300.0


# The client's calls that change a site, each with the call of
# muru.admin.v1 it makes through the helper. The audit log names these
# (specification section 5.7); the rest only read.

CHANGES = {
    "apply_config": "muru.admin.v1.Admin/ApplyConfig",
    "store_source": "muru.admin.v1.Admin/StoreSource",
    "deploy": "muru.admin.v1.Admin/Deploy",
    "drain": "muru.admin.v1.Admin/DrainRelease",
    "prune_releases": "muru.admin.v1.Admin/PruneReleases",
    "rollback": "muru.admin.v1.Admin/Rollback",
    "promote": "muru.admin.v1.Admin/PromoteRelease",
    "restart": "muru.admin.v1.Admin/RestartRelease",
    "cancel_restart": "muru.admin.v1.Admin/CancelRestart",
    "set_maintenance": "muru.admin.v1.Admin/SetMaintenance",
    "start_rollout": "muru.admin.v1.Admin/StartRollout",
    "control_rollout": "muru.admin.v1.Admin/{action}Rollout",
    "run_command": "muru.admin.v1.Admin/RunCommand",
    "stop_command_run": "muru.admin.v1.Admin/StopCommandRun",
    "set_env": "muru.admin.v1.Admin/ApplyConfig",
    "set_secret": "muru.admin.v1.Admin/SetSecret",
    "remove_secret": "muru.admin.v1.Admin/RemoveSecret",
    "preview": "muru.admin.v1.Admin/PreviewRelease",
}


def call_name(method: str, arguments: dict[str, object]) -> str | None:
    """Name the call one of the client's methods makes, or None for one that only reads."""

    name = CHANGES.get(method)

    if name is None:
        return None

    return name.format(action=str(arguments.get("action", "")).capitalize())


def site_document(site_dir: str, env: dict[str, str]) -> str:
    """Write the declarative document for a site's application.

    It states the application's data directory, on the site's own directory
    where it outlives the daemon's state (specification section 3.2), and
    the site's own environment variables (section 8.7). It names no
    deployment, so the daemon keeps it as the application's own.
    """

    lines = [f"[app.{APP}]"]

    if site_dir:
        lines.append(f"data_dir = {_toml(site_dir.rstrip('/') + '/data')}")

    if env:
        lines += ["", f"[app.{APP}.env]"]
        lines += [f"{name} = {_toml(value)}" for name, value in sorted(env.items())]

    return "\n".join(lines) + "\n"


def _toml(text: str) -> str:
    """Write text as a TOML basic string."""

    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


class HelperError(Exception):
    """A call to a site's helper that failed, with what the helper or the daemon said."""

    def __init__(self, action: str, error: grpc.RpcError) -> None:
        self.code: grpc.StatusCode = error.code()
        self.details: str = error.details() or ""
        super().__init__(f"{action}: {self.details or self.code.name}")

    @property
    def unreachable(self) -> bool:
        """Say whether the helper, or the daemon behind it, did not answer at all."""

        return self.code in {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED}

    @property
    def unavailable(self) -> bool:
        """Say whether the helper could not be reached, or the connection to it was lost.

        It is narrower than `unreachable`: a call that ran out of time was
        heard, and may yet be carried out.
        """

        return self.code == grpc.StatusCode.UNAVAILABLE


class HelperClient:
    """Calls to one site's helper, each carrying the site's token."""

    def __init__(self, address: str, token: str) -> None:
        self.address = address
        self._metadata = (("authorization", f"Bearer {token}"),)

        # A local site's helper listens on loopback without TLS (specification
        # section 15.3).

        self._channel = grpc.insecure_channel(address)
        self._admin = admin_pb2_grpc.AdminStub(self._channel)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection to the helper."""

        self._channel.close()

    @observed(label="helper.status", category="external", capture="none")
    def status(self) -> admin_pb2.Status:
        """Ask the daemon for its status, which also says that it is up."""

        try:
            status: admin_pb2.Status = self._admin.GetStatus(
                admin_pb2.GetStatusRequest(), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("asking the site's daemon for its status", error) from error

        return status

    @observed(label="helper.apply_config", category="external", capture="none")
    def apply_config(self, document: str) -> admin_pb2.ConfigReport:
        """Apply a declarative document to the daemon, adding to what it has."""

        try:
            report: admin_pb2.ConfigReport = self._admin.ApplyConfig(
                admin_pb2.ApplyConfigRequest(document=document),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("applying the site's configuration", error) from error

        return report

    @observed(label="helper.store_source", category="external", capture="none")
    def store_source(
        self, digest: str, size: int, chunks: Iterable[bytes], packed_from: str = ""
    ) -> admin_pb2.StoredSource:
        """Have the daemon store a source archive, a plain tar file, by its digest.

        `digest` is `sha256:` and the archive's SHA-256, `size` its length,
        and `chunks` its bytes in order. The daemon checks the digest before
        it unpacks anything, and answers with the source it holds, which a
        source it already held is too. `packed_from` says where the archive
        was made, for whoever reads the daemon's list of sources.
        """

        def messages() -> Iterator[admin_pb2.StoreSourceRequest]:
            yield admin_pb2.StoreSourceRequest(
                header=admin_pb2.StoreSourceHeader(
                    app=APP, digest=digest, size=size, packed_from=packed_from
                )
            )

            for chunk in chunks:
                yield admin_pb2.StoreSourceRequest(chunk=chunk)

        try:
            stored: admin_pb2.StoredSource = self._admin.StoreSource(
                messages(), metadata=self._metadata, timeout=STORE_TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("storing the source", error) from error

        return stored

    @observed(label="helper.stored_sources", category="external", capture="none")
    def stored_sources(self) -> admin_pb2.ListStoredSourcesResponse:
        """List the sources the daemon holds for the site, with the largest it takes."""

        try:
            listed: admin_pb2.ListStoredSourcesResponse = self._admin.ListStoredSources(
                admin_pb2.ListStoredSourcesRequest(app=APP),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("listing the site's sources", error) from error

        return listed

    @observed(label="helper.plan_deploy", category="external", capture="none")
    def plan_deploy(
        self,
        stored_source: str,
        env: dict[str, str],
        hold: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> admin_pb2.DeployPlan:
        """Ask the daemon what a deploy of a source would make, changing nothing."""

        try:
            plan: admin_pb2.DeployPlan = self._admin.PlanDeploy(
                self._deploy_request(stored_source, env, hold, metadata),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("planning the deploy", error) from error

        return plan

    @observed(label="helper.deploy", category="external", capture="none")
    def deploy(
        self,
        stored_source: str,
        env: dict[str, str],
        release: str,
        hold: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> admin_pb2.Release:
        """Create a release from a stored source, with the id given, without waiting for it.

        With `hold` the release is started and traffic is left where it is.
        `metadata` is kept with the release: where its code came from, such
        as its `commit` and a `description`.
        """

        request = self._deploy_request(stored_source, env, hold, metadata)
        request.release = release

        try:
            made: admin_pb2.Release = self._admin.Deploy(
                request, metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("deploying the release", error) from error

        return made

    @observed(label="helper.release", category="external", capture="none")
    def release(self, release: str) -> admin_pb2.Release | None:
        """Return a release of the site, or None when the daemon has none by that id."""

        try:
            found: admin_pb2.Release = self._admin.GetRelease(
                admin_pb2.GetReleaseRequest(app=APP, release=release),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            if error.code() == grpc.StatusCode.NOT_FOUND:
                return None

            raise HelperError("reading the release", error) from error

        return found

    @observed(label="helper.wait_release", category="external", capture="none")
    def wait_release(self, release: str, timeout: float) -> admin_pb2.Release:
        """Wait until a release is ready or has failed, and return it as it then is."""

        try:
            settled: admin_pb2.Release = self._admin.WaitRelease(
                admin_pb2.WaitReleaseRequest(
                    app=APP, release=release, timeout_ms=int(timeout * 1000)
                ),
                metadata=self._metadata,
                timeout=timeout + TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("waiting for the release", error) from error

        return settled

    @observed(label="helper.releases", category="external", capture="none")
    def releases(self) -> list[admin_pb2.Release]:
        """List the site's releases, as the daemon has them."""

        try:
            response = self._admin.ListReleases(
                admin_pb2.ListReleasesRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("listing the site's releases", error) from error

        return list(response.releases)

    @observed(label="helper.app", category="external", capture="none")
    def app(self) -> admin_pb2.App | None:
        """Return the site's application as the daemon has it, or None before its first release."""

        try:
            found: admin_pb2.App = self._admin.GetApp(
                admin_pb2.GetAppRequest(name=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            if error.code() == grpc.StatusCode.NOT_FOUND:
                return None

            raise HelperError("reading the site's application", error) from error

        return found

    @observed(label="helper.set_env", category="external", capture="none")
    def set_env(self, site_dir: str, env: dict[str, str]) -> admin_pb2.ConfigReport:
        """State the site's own environment variables, all of them, by applying its document.

        The site's application belongs to the document the hub applies, so
        its settings are changed there and nowhere else: the daemon refuses
        `SetAppSettings` for an application a file declares. Every release
        made after the change takes the variables.
        """

        try:
            report: admin_pb2.ConfigReport = self._admin.ApplyConfig(
                admin_pb2.ApplyConfigRequest(document=site_document(site_dir, env)),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("setting the site's environment", error) from error

        return report

    @observed(label="helper.secrets", category="external", capture="none")
    def secrets(self) -> list[admin_pb2.Secret]:
        """List the site's secrets, each with whether it has a value and never the value."""

        try:
            listed: admin_pb2.ListSecretsResponse = self._admin.ListSecrets(
                admin_pb2.ListSecretsRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("listing the site's secrets", error) from error

        return list(listed.secrets)

    @observed(label="helper.set_secret", category="external", capture="none")
    def set_secret(self, name: str, value: str) -> admin_pb2.Secret:
        """Give one of the site's secrets a value, by the name the site's project gives it."""

        try:
            secret: admin_pb2.Secret = self._admin.SetSecret(
                admin_pb2.SetSecretRequest(
                    named=admin_pb2.NamedSecret(app=APP, secret=name), value=value
                ),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError(f"setting the secret {name}", error) from error

        return secret

    @observed(label="helper.remove_secret", category="external", capture="none")
    def remove_secret(self, name: str) -> admin_pb2.Secret:
        """Remove the value of one of the site's secrets."""

        try:
            secret: admin_pb2.Secret = self._admin.RemoveSecret(
                admin_pb2.RemoveSecretRequest(named=admin_pb2.NamedSecret(app=APP, secret=name)),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError(f"removing the secret {name}", error) from error

        return secret

    @observed(label="helper.preview", category="external", capture="none")
    def preview(
        self, release: str = "", valid_for: int = 0, new_secret: bool = False, name: str = ""
    ) -> admin_pb2.ReleasePreview:
        """Make entry links to a release's preview, and the header that previews it.

        With no release named it is the site's one held release. The links
        last `valid_for` seconds, a minute when 0, and each works once.
        `new_secret` gives the release a new preview secret first, so
        what was given out before previews nothing. The answer is a
        secret: whoever holds it sees the release.
        """

        try:
            preview: admin_pb2.ReleasePreview = self._admin.PreviewRelease(
                admin_pb2.PreviewReleaseRequest(
                    app=APP,
                    release=release,
                    all=not name,
                    name=name,
                    valid_for_ms=valid_for * 1000,
                    new_secret=new_secret,
                ),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("making a preview of the release", error) from error

        return preview

    @observed(label="helper.drain", category="external", capture="none")
    def drain(self, release: str) -> admin_pb2.Release:
        """Take a release out of traffic, let its requests finish and stop it."""

        try:
            drained: admin_pb2.Release = self._admin.DrainRelease(
                admin_pb2.DrainReleaseRequest(app=APP, release=release),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("stopping the release", error) from error

        return drained

    @observed(label="helper.prune_releases", category="external", capture="none")
    def prune_releases(self, keep: int, dry_run: bool = False) -> admin_pb2.RemoveReleasesResponse:
        """Remove the site's releases beyond the newest `keep`, or say which would go."""

        try:
            report: admin_pb2.RemoveReleasesResponse = self._admin.PruneReleases(
                admin_pb2.PruneReleasesRequest(app=APP, keep=keep, dry_run=dry_run),
                metadata=self._metadata,
                timeout=PRUNE_TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("removing old releases", error) from error

        return report

    @observed(label="helper.rollback", category="external", capture="none")
    def rollback(self) -> admin_pb2.Release:
        """Move traffic back to the release that served before, and return it."""

        try:
            restored: admin_pb2.Release = self._admin.Rollback(
                admin_pb2.RollbackRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("rolling back", error) from error

        return restored

    @observed(label="helper.promote", category="external", capture="none")
    def promote(self, release: str) -> admin_pb2.Release:
        """Move traffic to a release now, and return it."""

        try:
            promoted: admin_pb2.Release = self._admin.PromoteRelease(
                admin_pb2.PromoteReleaseRequest(app=APP, release=release),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("promoting the release", error) from error

        return promoted

    @observed(label="helper.restart", category="external", capture="none")
    def restart(self, release: str) -> admin_pb2.RestartReleaseResponse:
        """Restart every worker of a release in turn, and return once they are marked.

        The daemon replaces the workers one at a time so capacity holds, and
        carries on after this call returns; the release's `restart` says how
        far it has got.
        """

        try:
            response: admin_pb2.RestartReleaseResponse = self._admin.RestartRelease(
                admin_pb2.RestartReleaseRequest(app=APP, release=release),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("restarting the workers", error) from error

        return response

    @observed(label="helper.cancel_restart", category="external", capture="none")
    def cancel_restart(self) -> admin_pb2.RestartReleaseResponse:
        """Stop a restart of the serving release, leaving the workers not yet replaced."""

        try:
            response: admin_pb2.RestartReleaseResponse = self._admin.CancelRestart(
                admin_pb2.CancelRestartRequest(app=APP),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("cancelling the restart", error) from error

        return response

    @observed(label="helper.set_maintenance", category="external", capture="none")
    def set_maintenance(self, on: bool) -> admin_pb2.MaintenanceStatus:
        """Turn the site's maintenance page on or off."""

        try:
            status: admin_pb2.MaintenanceStatus = self._admin.SetMaintenance(
                admin_pb2.SetMaintenanceRequest(app=APP, on=on),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("setting maintenance", error) from error

        return status

    @observed(label="helper.events", category="external", capture="none")
    def events(self, newest: int) -> list[admin_pb2.Event]:
        """Return the daemon's most recent events, newest first."""

        try:
            response = self._admin.ListEvents(
                admin_pb2.ListEventsRequest(last=newest), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("listing the site's events", error) from error

        return list(response.events)[::-1]

    @observed(label="helper.log", category="external", capture="none")
    def log(self, lines: int, release: str = "") -> list[str]:
        """Return the last lines of a release's log, oldest first.

        The release is the serving one unless another is named.
        """

        try:
            tail = self._admin.TailLogs(
                admin_pb2.TailLogsRequest(app=APP, release=release, lines=lines),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )

            return [entry.line for entry in tail]
        except grpc.RpcError as error:
            raise HelperError("reading the site's log", error) from error

    @observed(label="helper.rollout", category="external", capture="none")
    def rollout(self) -> admin_pb2.Rollout | None:
        """Return the site's latest rollout, under way or ended, or None when it has had none."""

        try:
            found: admin_pb2.Rollout = self._admin.GetRollout(
                admin_pb2.GetRolloutRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            if error.code() == grpc.StatusCode.NOT_FOUND:
                return None

            raise HelperError("reading the site's rollout", error) from error

        return found

    @observed(label="helper.start_rollout", category="external", capture="none")
    def start_rollout(
        self,
        release: str,
        steps: list[int],
        hold_seconds: int,
        min_requests: int,
        *,
        shared: bool = False,
    ) -> admin_pb2.Rollout:
        """Start a canary of a held release: each step's share of requests, each for the hold.

        With `shared` the two releases share the serving release's workers,
        each sized by its share of the traffic, in place of each running at
        its own size.
        """

        try:
            started: admin_pb2.Rollout = self._admin.StartRollout(
                admin_pb2.StartRolloutRequest(
                    app=APP,
                    release=release,
                    steps=[
                        admin_pb2.RolloutStep(percent=percent, hold_ms=hold_seconds * 1000)
                        for percent in steps
                    ],
                    min_requests=min_requests,
                    capacity="shared" if shared else "",
                ),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
        except grpc.RpcError as error:
            raise HelperError("starting the rollout", error) from error

        return started

    @observed(label="helper.control_rollout", category="external", capture="none")
    def control_rollout(self, action: str) -> admin_pb2.Rollout:
        """Pause, resume, promote or abort the site's rollout, and return it as it then is."""

        calls = {
            "pause": self._admin.PauseRollout,
            "resume": self._admin.ResumeRollout,
            "promote": self._admin.PromoteRollout,
            "abort": self._admin.AbortRollout,
        }

        try:
            rollout: admin_pb2.Rollout = calls[action](
                admin_pb2.RolloutControlRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError(f"asking the rollout to {action}", error) from error

        return rollout

    @observed(label="helper.commands", category="external", capture="none")
    def commands(self) -> list[admin_pb2.CommandInfo]:
        """List the commands the serving release declares."""

        try:
            response = self._admin.ListCommands(
                admin_pb2.ListCommandsRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            if error.code() == grpc.StatusCode.NOT_FOUND:
                return []

            raise HelperError("listing the site's commands", error) from error

        return list(response.commands)

    @observed(label="helper.run_command", category="external", capture="none")
    def run_command(self, name: str, inputs: dict[str, str], release: str = "") -> int:
        """Start a declared command, detached from this call, and return its run's id.

        It runs with the serving release, or with the release named, which
        may be one that is held.
        """

        try:
            output = self._admin.RunCommand(
                admin_pb2.RunCommandRequest(
                    app=APP, release=release, name=name, inputs=inputs, detach=True
                ),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )
            run = next((message.run for message in output if message.run), 0)
        except grpc.RpcError as error:
            raise HelperError(f"running {name}", error) from error

        return run

    @observed(label="helper.command_runs", category="external", capture="none")
    def command_runs(self) -> list[admin_pb2.CommandRunRecord]:
        """List the runs of the site's commands that the daemon keeps, those under way first."""

        try:
            response = self._admin.ListCommandRuns(
                admin_pb2.ListCommandRunsRequest(app=APP), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("listing the site's command runs", error) from error

        return list(response.runs)

    @observed(label="helper.command_run", category="external", capture="none")
    def command_run(self, run: int) -> admin_pb2.CommandRunRecord | None:
        """Return one run of a command, or None when the daemon keeps none by that id."""

        try:
            record: admin_pb2.CommandRunRecord = self._admin.GetCommandRun(
                admin_pb2.GetCommandRunRequest(run=run), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            if error.code() == grpc.StatusCode.NOT_FOUND:
                return None

            raise HelperError("reading the command run", error) from error

        return record

    @observed(label="helper.command_output", category="external", capture="none")
    def command_output(self, run: int, lines: int) -> list[str]:
        """Return the last lines a run of a command has written, oldest first."""

        try:
            tail = self._admin.TailCommandRun(
                admin_pb2.TailCommandRunRequest(run=run, lines=lines),
                metadata=self._metadata,
                timeout=TIMEOUT,
            )

            return [entry.line for entry in tail]
        except grpc.RpcError as error:
            raise HelperError("reading the command's output", error) from error

    @observed(label="helper.stop_command_run", category="external", capture="none")
    def stop_command_run(self, run: int) -> admin_pb2.CommandRunRecord:
        """Stop a run that is under way, as its timeout would."""

        try:
            record: admin_pb2.CommandRunRecord = self._admin.StopCommandRun(
                admin_pb2.StopCommandRunRequest(run=run), metadata=self._metadata, timeout=TIMEOUT
            )
        except grpc.RpcError as error:
            raise HelperError("stopping the command", error) from error

        return record

    def _deploy_request(
        self,
        stored_source: str,
        env: dict[str, str],
        hold: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> admin_pb2.DeployRequest:
        # A release takes its settings from its own source and what the
        # request gives, never from the release before it (specification
        # section 7.1).

        return admin_pb2.DeployRequest(
            app=APP,
            stored_source=stored_source,
            hold=hold,
            env=[admin_pb2.EnvEntry(name=name, value=value) for name, value in sorted(env.items())],
            metadata=metadata or {},
        )
