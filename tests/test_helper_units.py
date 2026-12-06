"""The site helper's parts that need no daemon: the token and the allowlist."""

import pytest
from muruhosting_helper import allowlist, auth
from muruhosting_stubs.muru.admin.v1 import admin_pb2

SERVICE = admin_pb2.DESCRIPTOR.services_by_name["Admin"]


def test_the_token_is_a_bearer_credential() -> None:
    assert auth.authorised([("authorization", "Bearer s3cret")], "s3cret")
    assert auth.authorised([("Authorization", b"bearer s3cret")], "s3cret")
    assert not auth.authorised([("authorization", "Bearer other")], "s3cret")
    assert not auth.authorised([("authorization", "s3cret")], "s3cret")
    assert not auth.authorised([], "s3cret")
    assert not auth.authorised(None, "s3cret")


def test_every_allowed_call_is_one_the_pinned_muru_has() -> None:
    assert allowlist.ALLOWED <= {method.name for method in SERVICE.methods}


@pytest.mark.parametrize(
    "method",
    ["Shutdown", "UpgradeDaemon", "ReloadConfig", "RemoveApp", "DashboardLogin", "ClearCache"],
)
def test_calls_that_reach_past_a_site_are_refused(method: str) -> None:
    assert allowlist.refusal(method, b"") == f"{method} is not a call the hub may make"


def test_a_call_muru_adds_later_is_refused_until_it_is_listed() -> None:
    assert allowlist.refusal("SomethingNew", b"") is not None


def test_a_declared_command_runs_and_one_off_code_does_not() -> None:
    declared = admin_pb2.RunCommandRequest(app="site", name="migrate").SerializeToString()
    one_off = admin_pb2.RunCommandRequest(app="site", argv=["id"]).SerializeToString()
    both = admin_pb2.RunCommandRequest(app="site", name="migrate", argv=["id"]).SerializeToString()

    assert allowlist.refusal("RunCommand", declared) is None
    assert allowlist.refusal("RunCommand", one_off) is not None
    assert allowlist.refusal("RunCommand", both) is not None


def test_debug_looks_but_does_not_restart_or_inspect() -> None:
    def debug(op: str) -> bytes:
        return bytes(admin_pb2.DebugRequest(app="site", op=op).SerializeToString())

    assert allowlist.refusal("Debug", debug("stacks")) is None
    assert allowlist.refusal("Debug", debug("restart")) is not None
    assert allowlist.refusal("Debug", debug("inspect")) is not None
    assert allowlist.refusal("Debug", debug("memory")) is not None


def test_a_source_is_stored_and_listed_through_the_proxy() -> None:
    assert allowlist.refusal("StoreSource", b"") is None
    assert allowlist.refusal("ListStoredSources", b"") is None
