"""Source archives: a directory made into the tar file a site's daemon stores.

The hub keeps each archive in its data directory, named for its digest,
until the deploy job has sent it to the site (specification section 8.1).
The daemon takes a plain tar file, so one that came gzipped is sent as the
tar file inside it.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from hub.refusals import ActionRefused

NOT_AN_ARCHIVE = "The source is not a tar archive, gzipped or not."

# How much of an archive is read at a time, and sent to a site in one message.

CHUNK = 256 * 1024

# What is never part of a source: version control, environments and caches.

EXCLUDED = frozenset(
    {".git", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)


@dataclass(frozen=True)
class Archive:
    """A source archive and what names it."""

    data: bytes
    sha256: str
    commit: str = ""


def _tidy(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Leave out what is never part of a source, and whatever would make two archives differ."""

    if any(part in EXCLUDED for part in Path(member.name).parts):
        return None

    member.uid = member.gid = 0
    member.uname = member.gname = ""
    member.mtime = 0

    return member


def archive_directory(directory: Path) -> Archive:
    """Make a directory into a plain tar archive, the same bytes for the same files."""

    buffer = io.BytesIO()

    # Every member carries no time or owner, so that a directory's archive,
    # and the digest that names it, depend on its files alone.

    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(directory.rglob("*")):
            tar.add(path, arcname=str(path.relative_to(directory)), recursive=False, filter=_tidy)

    data = buffer.getvalue()

    return Archive(data=data, sha256=hashlib.sha256(data).hexdigest(), commit=commit_of(directory))


def path_of(store: Path, sha256: str) -> Path:
    """Say where an archive with a digest is kept beneath the hub's store of them."""

    return store / f"{sha256}.source"


def keep(store: Path, archive: Archive) -> Path:
    """Keep an archive made on the hub's own machine in the store, and say where."""

    store.mkdir(parents=True, exist_ok=True)
    path = path_of(store, archive.sha256)
    path.write_bytes(archive.data)

    return path


# How every gzip file starts, and where a tar file says it is one: in its
# first member's header, which both the old and the POSIX form mark with
# `ustar`.

GZIP_MAGIC = b"\x1f\x8b"
TAR_MAGIC = b"ustar"
TAR_MAGIC_AT = 257
HEAD = TAR_MAGIC_AT + len(TAR_MAGIC)


def _is_archive(head: bytes) -> bool:
    return head.startswith(GZIP_MAGIC) or head[TAR_MAGIC_AT:HEAD] == TAR_MAGIC


def receive(store: Path, chunks: Iterable[bytes], sha256: str, limit: int) -> Path:
    """Keep an archive that arrives in pieces, and say where, or refuse it.

    It is a tar file, as `muructl source pack` writes one, or a gzipped tar
    file. It is written to the store as it comes and never held whole in
    memory. One longer than `limit` bytes, one that is neither form, and
    one whose digest is not the one its sender gave, are refused and leave
    nothing behind. An archive the store already holds is not written
    twice.
    """

    store.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    head, looked = b"", False
    descriptor, name = tempfile.mkstemp(dir=store, suffix=".part")
    partial = Path(name)

    try:
        with os.fdopen(descriptor, "wb") as file:
            for chunk in chunks:
                # What it is shows in its first bytes, which may come in
                # more than one piece.

                if not looked:
                    head += chunk[: HEAD - len(head)]
                    looked = len(head) == HEAD

                    if looked and not _is_archive(head):
                        raise ActionRefused(NOT_AN_ARCHIVE)

                size += len(chunk)

                if size > limit:
                    raise ActionRefused(f"The source archive is larger than {limit} bytes.")

                digest.update(chunk)
                file.write(chunk)

        if size == 0:
            raise ActionRefused("No source archive was sent.")

        if not looked and not _is_archive(head):
            raise ActionRefused(NOT_AN_ARCHIVE)

        if digest.hexdigest() != sha256:
            raise ActionRefused(
                "The source archive is not the one described: its SHA-256 is "
                f"{digest.hexdigest()}, not {sha256}."
            )

        path = path_of(store, sha256)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)

    return path


@dataclass(frozen=True)
class Source:
    """A kept archive as the plain tar file a site's daemon stores: its digest and length."""

    path: Path
    digest: str
    size: int
    gzipped: bool

    def chunks(self) -> Iterator[bytes]:
        """Read the tar file in pieces, out of its gzip where it came gzipped."""

        with _opened(self.path, self.gzipped) as file:
            while chunk := file.read(CHUNK):
                yield chunk


def source_of(path: Path, limit: int) -> Source:
    """Read a kept archive as the tar file the daemon stores, or refuse it.

    A gzipped archive is read through its gzip, so its digest and length
    are those of the tar file inside. One whose tar file is longer than
    `limit` bytes, or whose gzip is broken, is refused once that is found.
    """

    with path.open("rb") as file:
        gzipped = file.read(len(GZIP_MAGIC)) == GZIP_MAGIC

    digest, size = hashlib.sha256(), 0

    try:
        with _opened(path, gzipped) as file:
            while chunk := file.read(CHUNK):
                size += len(chunk)

                if size > limit:
                    raise ActionRefused(
                        f"The source is larger than the {limit} bytes the site takes."
                    )

                digest.update(chunk)
    except (OSError, EOFError) as error:
        raise ActionRefused(f"The source archive cannot be read: {error}.") from error

    return Source(path=path, digest=f"sha256:{digest.hexdigest()}", size=size, gzipped=gzipped)


def _opened(path: Path, gzipped: bool) -> io.BufferedIOBase:
    """Open a kept archive for reading, through its gzip where it has one."""

    if gzipped:
        return gzip.open(path, "rb")

    return path.open("rb")


@dataclass(frozen=True)
class GitState:
    """Where a directory's code is in git, as far as git can say."""

    commit: str = ""
    ref: str = ""
    dirty: bool | None = None


def git_state(directory: Path) -> GitState:
    """Say which commit and branch a directory is at and whether it has uncommitted changes.

    A directory that is not the top of a git checkout has nothing to say.
    """

    def git(*arguments: str) -> str | None:
        result = subprocess.run(
            ["git", "-C", str(directory), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )

        return result.stdout.strip() if result.returncode == 0 else None

    top = git("rev-parse", "--show-toplevel")

    if top is None or Path(top).resolve() != directory.resolve():
        return GitState()

    return GitState(
        commit=git("rev-parse", "HEAD") or "",
        ref=git("symbolic-ref", "--short", "-q", "HEAD") or "",
        dirty=git("status", "--porcelain") != "",
    )


def commit_of(directory: Path) -> str:
    """Return the commit a directory is a clean checkout of, or nothing.

    A directory with uncommitted changes, or one that is not the top of a
    git checkout, has no commit to record.
    """

    state = git_state(directory)

    return state.commit if state.dirty is False else ""
