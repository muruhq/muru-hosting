"""Deploy a directory to a site through the hub's API, as its command line tool will.

Specification section 15.2. This is the development path until the tool
exists: it makes a deploy token for the site on the hub's own machine,
archives the directory, uploads the archive to the running hub and follows
the deploy to its end.

Usage: deploy.py OWNER/NAME PATH [--hold] [--canary STEPS] [--before-traffic COMMAND]...

`--hold` starts the release and leaves traffic where it is, and `--canary
10,50` moves it step by step. Each `--before-traffic` names a command the
project declares, run with the new release before it takes any traffic.

The hub is the one at `HUB_URL` (http://127.0.0.1:9080 by default), which
`just dev` runs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hub.hosting import archives  # noqa: E402

HUB = os.environ.get("HUB_URL", "http://127.0.0.1:9080").rstrip("/")
POLL = 0.5


def deploy_token(site: str) -> str:
    """Make a deploy token for the site that lasts minutes, with the hub's management command."""

    result = subprocess.run(
        [sys.executable, str(ROOT / "manage.py"), "deploy_token", site, "--name", "just deploy"],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise SystemExit(result.stderr.strip() or "could not make a deploy token")

    return result.stdout.strip()


def call(method: str, url: str, token: str, body: bytes | None = None) -> dict[str, Any]:
    """Make one call of the API and return its answer, or stop with why it was refused."""

    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Authorization", f"Bearer {token}")

    if body is not None:
        request.add_header("Content-Type", "application/gzip")

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer: dict[str, Any] = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error)["error"]["message"]
        except ValueError, KeyError:
            message = f"the hub answered {error.code}"

        raise SystemExit(message) from None
    except urllib.error.URLError as error:
        raise SystemExit(
            f"the hub at {HUB} did not answer ({error.reason}); `just dev` runs it"
        ) from None

    return answer


def main(arguments: list[str]) -> None:
    """Upload the directory and follow the deploy, exiting 1 if it fails."""

    parser = argparse.ArgumentParser(usage=__doc__)
    parser.add_argument("site")
    parser.add_argument("path")
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--canary", default="")
    parser.add_argument("--before-traffic", action="append", default=[])
    asked = parser.parse_args(arguments)
    hold, given = asked.hold, [asked.site, asked.path]

    site, directory = given[0], Path(given[1]).resolve()

    if not directory.is_dir():
        raise SystemExit(f"{directory} is not a directory")

    token = deploy_token(site)
    archive = archives.archive_directory(directory)
    state = archives.git_state(directory)

    query: dict[str, str | list[str]] = {
        "sha256": archive.sha256,
        "description": f"From {directory}",
        "before_traffic": asked.before_traffic,
    }

    if asked.canary:
        query |= {"strategy": "canary", "steps": asked.canary}

    if state.commit:
        query["commit"] = state.commit

    if state.ref:
        query["ref"] = state.ref

    if state.dirty is not None:
        query["dirty"] = "true" if state.dirty else "false"

    if hold:
        query["hold"] = "true"

    url = f"{HUB}/api/v1/sites/{site}/deploys?{urllib.parse.urlencode(query, doseq=True)}"
    deploy = call("POST", url, token, archive.data)
    print(f"uploaded {len(archive.data)} bytes to {site} as deploy {deploy['id']}")

    # The deploy is followed by asking for it, which works wherever the hub
    # runs; the tool will follow the stream.

    seen = ("", "")

    while True:
        if (deploy["state"], deploy["step"]) != seen:
            seen = (deploy["state"], deploy["step"])
            release = f" (release {deploy['release']})" if deploy["release"] else ""
            step = f": {deploy['step']}" if deploy["step"] else ""
            print(f"{deploy['state']}{release}{step}")

        if deploy["finished"]:
            break

        time.sleep(POLL)
        deploy = call("GET", deploy["url"], token)

    if deploy["state"] == "failed":
        raise SystemExit(f"the deploy failed: {deploy['message']}")


if __name__ == "__main__":
    main(sys.argv[1:])
