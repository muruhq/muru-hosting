"""The helper's entry point: what Muru calls to register its gRPC services."""

from __future__ import annotations

from typing import Any

from muruhosting_helper import settings as helper_settings
from muruhosting_helper.proxy import AdminProxy


def register(server: Any) -> None:
    """Register the admin API's proxy on Muru's gRPC server.

    A release's code reaches the daemon through the proxied `StoreSource`,
    so the proxy is the helper's only service. There is no health service
    here: Muru's edge answers `grpc.health.v1` for a release itself, and a
    release cannot add to its answer (muruhq/muru#864; #34 here). The hub
    asks the proxied `GetStatus` instead, which answers only while the
    admin socket does.
    """

    settings = helper_settings.load()
    server.add_generic_rpc_handlers((AdminProxy(settings).handlers(),))
