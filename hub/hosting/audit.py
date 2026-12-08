"""Writing the hub's audit log (specification section 5.7).

Every action of the service layer ends here, with who took it, the rule
that admitted them, what it was taken on and what came of it. The calls an
action makes to a site's daemon are noted as they are made, with their
arguments and without their secrets.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Container
from typing import Any

from hub.accounts.models import User
from hub.hosting import callers
from hub.hosting.helper import HelperClient, call_name
from hub.hosting.models import AuditEntry, Deploy, Site

REDACTED = "***"


def record(
    *,
    actor: User | None,
    rule: AuditEntry.Rule,
    action: str,
    subject: str,
    site: Site | None = None,
    detail: str = "",
    message: str = "",
    succeeded: bool = True,
    calls: list[dict[str, Any]] | None = None,
    deploy: Deploy | None = None,
) -> AuditEntry:
    """Add an action to the audit log.

    An action that came through the API says so, and with which token.
    Any other with nobody behind it was taken on the hub's own machine, by
    a management command.
    """

    caller = callers.current()

    if caller is not None:
        via = caller.via
    else:
        via = AuditEntry.Via.PAGE if actor is not None else AuditEntry.Via.COMMAND

    return AuditEntry.objects.create(
        site=site,
        subject=subject[:255],
        actor=actor,
        rule=rule,
        via=via,
        token=caller.token if caller is not None else None,
        action=action,
        detail=detail[:255],
        calls=calls or [],
        deploy=deploy,
        message=message,
        succeeded=succeeded,
    )


def add_calls(deploy: Deploy, calls: list[dict[str, Any]]) -> None:
    """Add the calls a deploy's job made to the entry of the action that queued it."""

    if not calls:
        return

    for entry in AuditEntry.objects.filter(deploy=deploy):
        entry.calls = [*entry.calls, *calls]
        entry.save(update_fields=["calls"])


def redact(arguments: dict[str, Any], secret: Container[str] = ()) -> dict[str, Any]:
    """Make a call's arguments fit to keep: no secret, and no file's contents.

    A command's inputs lose the values of those the command declares
    secret. An environment keeps its names alone, since any of its values
    may be a secret, a secret keeps its name and never its value, and a
    source archive is recorded by its size and digest, never its bytes.
    """

    kept: dict[str, Any] = {}

    for name, value in arguments.items():
        if name == "inputs":
            kept[name] = {key: REDACTED if key in secret else given for key, given in value.items()}
        elif name == "env":
            kept[name] = dict.fromkeys(value, REDACTED)
        elif name == "chunks":
            continue
        elif name == "value":
            kept[name] = REDACTED
        elif isinstance(value, bytes):
            kept[name] = f"{len(value)} bytes"
        else:
            kept[name] = value

    return kept


class Recorder:
    """A site's helper as an action calls it, noting each call that changes the site.

    It stands between the action and the client, so what is recorded is what
    was asked of the daemon, whether or not the daemon then did it. Calls
    that only read are passed through and not noted.
    """

    def __init__(self, helper: HelperClient, secret: Container[str] = ()) -> None:
        self._helper = helper
        self._secret = secret
        self.calls: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        method: Callable[..., Any] = getattr(self._helper, name)

        if call_name(name, {}) is None:
            return method

        signature = inspect.signature(getattr(HelperClient, name))

        def noted(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(self._helper, *args, **kwargs)
            bound.apply_defaults()
            arguments = {key: value for key, value in bound.arguments.items() if key != "self"}

            self.calls.append(
                {
                    "call": call_name(name, arguments),
                    "arguments": redact(arguments, self._secret),
                }
            )

            return method(*args, **kwargs)

        return noted
