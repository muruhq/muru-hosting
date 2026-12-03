"""Removing a site's old releases, and the sources no release is left from.

A release is the daemon's: its record, environment, bytecode and logs go
with `PruneReleases`, which never takes the release that serves, the one a
rollback restores, or one that is running or in a rollout. Its source is
the helper's, an unpacked directory beneath the site's own, and is removed
once no release the daemon still has was made from it (specification
section 8.6).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hub.hosting.helper import HelperClient

# How many of a site's newest releases a prune keeps where nobody says,
# and the most anyone may ask to keep.

KEEP = 3
MAX_KEEP = 100


@dataclass(frozen=True)
class Pruned:
    """What a prune removed, or would: the releases, the sources, and the bytes given back."""

    keep: int
    dry_run: bool
    removed: list[str] = field(default_factory=list)
    left: dict[str, str] = field(default_factory=dict)
    kept: dict[str, str] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    freed: int = 0

    @property
    def said(self) -> str:
        """Say what happened in a sentence, as a page shows it."""

        would = "would be " if self.dry_run else ""

        if not self.removed and not self.sources:
            return f"Nothing {would}removed: the site has no releases older than those kept."

        releases = (
            f"{len(self.removed)} release{'s' if len(self.removed) != 1 else ''} "
            f"({', '.join(self.removed)})"
            if self.removed
            else "No releases"
        )
        sources = (
            f" and {len(self.sources)} unused source{'s' if len(self.sources) != 1 else ''}"
            if self.sources
            else ""
        )
        said = f"{releases}{sources} {would}removed, freeing {megabytes(self.freed)}."

        if self.left:
            behind = "; ".join(f"{release}: {why}" for release, why in self.left.items())
            said += f" Not all of it went: {behind}."

        return said


def megabytes(size: int) -> str:
    """Write a number of bytes for a person to read."""

    return f"{size / 1_000_000:.1f}MB"


def prune(helper: HelperClient, keep: int, dry_run: bool = False) -> Pruned:
    """Remove a site's releases beyond the newest `keep`, and the sources that leaves unused.

    The daemon decides which releases go. A source goes when no release the
    daemon still has names its directory. With `dry_run` nothing is
    changed, and the answer is what would go.
    """

    report = helper.prune_releases(keep, dry_run)
    gone = {release.id for release in report.removed if not release.error}
    remaining = {release.source for release in helper.releases() if release.id not in gone}
    unused = [source.name for source in helper.sources() if source.path not in remaining]

    if not dry_run:
        for name in unused:
            helper.remove_source(name)

    return Pruned(
        keep=keep,
        dry_run=dry_run,
        removed=sorted(gone, key=_number),
        left={release.id: release.error for release in report.removed if release.error},
        kept={release.id: release.why for release in report.kept},
        sources=unused,
        freed=report.freed,
    )


def _number(release: str) -> tuple[int, str]:
    """Order releases as they were made: r2 before r10."""

    digits = release.lstrip("r")

    return (int(digits) if digits.isdecimal() else 0, release)
