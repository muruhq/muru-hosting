"""Generate the gRPC stubs from the pinned Muru release's admin.proto and the helper's own.

The admin API's `.proto` files are written out by the pinned `muructl`
itself (`muructl proto export`), so they are always those of the release
installed. They are kept in the stubs package beside the generated code, so
that an upgrade of Muru shows what changed in the API.

Usage: generate-stubs.py [--no-export]

With --no-export, the stubs are generated from the admin.proto already in
the repository, which must be the pinned release's.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STUBS = ROOT / "packages" / "stubs"
PROTO = STUBS / "proto"
PACKAGE = STUBS / "src" / "muruhosting_stubs"
VERSION_FILE = PACKAGE / "MURU_VERSION"

# The muructl of the development environment, beside its interpreter, which
# is the release pyproject.toml pins.

MURUCTL = Path(sys.executable).parent / "muructl"


def installed_version() -> str:
    """Return the installed muructl's release, as PyPI spells it (0.1.0a39)."""

    from importlib.metadata import version

    return version("muructl")


def export() -> None:
    """Write the installed muructl's admin API `.proto` files into the stubs package."""

    subprocess.run([str(MURUCTL), "proto", "export", str(PROTO)], check=True)
    print(f"exported the admin API's .proto files from {MURUCTL}")


def generate() -> None:
    """Run protoc over every `.proto` file, with the modules beneath muruhosting_stubs."""

    # protoc names a module for its file's path, so the files are copied
    # beneath a directory named for the package: muru/admin/v1/admin.proto
    # becomes muruhosting_stubs.muru.admin.v1.admin_pb2, which cannot meet
    # Muru's own `muru` package.

    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "muruhosting_stubs"
        shutil.copytree(PROTO, tree)
        files = sorted(str(path.relative_to(scratch)) for path in tree.rglob("*.proto"))

        for generated in ("muru", "muruhosting"):
            shutil.rmtree(PACKAGE / generated, ignore_errors=True)

        subprocess.run(
            [
                sys.executable,
                "-m",
                "grpc_tools.protoc",
                f"--proto_path={scratch}",
                f"--python_out={PACKAGE.parent}",
                f"--pyi_out={PACKAGE.parent}",
                f"--grpc_python_out={PACKAGE.parent}",
                *files,
            ],
            check=True,
        )

    print(f"generated stubs for {', '.join(files)}")


def main(arguments: list[str]) -> None:
    """Export the pinned release's admin.proto unless told not to, then generate."""

    version = installed_version()

    if "--no-export" not in arguments:
        export()

    generate()
    VERSION_FILE.write_text(version + "\n")
    print(f"the admin API's stubs are those of muructl {version}")


if __name__ == "__main__":
    main(sys.argv[1:])
