"""The helper's settings, from the environment.

A site pod and a site on a laptop give the helper the same things: where
the daemon's admin socket is, and the token the hub presents
(specification sections 3.1 and 15.3). The admin socket
is a setting because the helper runs beside the daemon, not under it: in a
pod it is wherever the helper's container mounts the daemon's run
directory, and on a laptop `muructl daemon status --json`, given the
daemon's location flags, says where it is.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class SettingsError(RuntimeError):
    """The environment does not give the helper what it needs to start."""


@dataclass(frozen=True)
class Settings:
    """What the helper is told about the site it serves."""

    admin_socket: Path
    """The daemon's admin socket."""

    token: str
    """The bearer token every call must carry."""


def _required(name: str) -> str:
    """Read a variable that must be set."""

    value = os.environ.get(name, "").strip()

    if not value:
        raise SettingsError(f"{name} must be set")

    return value


def _token() -> str:
    """Read the token from HELPER_TOKEN, or from the file HELPER_TOKEN_FILE names."""

    token = os.environ.get("HELPER_TOKEN", "").strip()

    if token:
        return token

    path = os.environ.get("HELPER_TOKEN_FILE", "").strip()

    if not path:
        raise SettingsError("HELPER_TOKEN or HELPER_TOKEN_FILE must be set")

    token = Path(path).read_text().strip()

    if not token:
        raise SettingsError(f"{path}, which HELPER_TOKEN_FILE names, is empty")

    return token


def load() -> Settings:
    """Read the helper's settings from the environment, or say what is missing."""

    return Settings(
        admin_socket=Path(_required("HELPER_ADMIN_SOCKET")),
        token=_token(),
    )
