"""How an action reached the hub, where that is not a page or a management command.

The service layer's actions take the person behind them. What they came
through, the API with one token or another, is kept here for the length of
a request, so that every action finds it without each caller having to
pass it on: the token narrows what its holder may do (specification section
5.9) and the audit entry names it (section 5.7).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from hub.hosting.models import AuditEntry, Token


@dataclass(frozen=True)
class Caller:
    """The way a request came, and the token it came with."""

    via: AuditEntry.Via
    token: Token | None = None


_current: ContextVar[Caller | None] = ContextVar("hub_caller", default=None)


def current() -> Caller | None:
    """Return how the action under way came, or None for a page or a management command."""

    return _current.get()


def token() -> Token | None:
    """Return the token the action under way came with, if it came with one."""

    caller = _current.get()

    return caller.token if caller is not None else None


@contextmanager
def acting(caller: Caller) -> Iterator[None]:
    """Mark everything done within as having come the way given."""

    mark = _current.set(caller)

    try:
        yield
    finally:
        _current.reset(mark)
