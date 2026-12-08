"""Settings for the test suite: the hub's own, as a development run has them."""

import atexit
import os
import shutil
import tempfile

# The suite keeps the hub's files in a directory of its own, removed when
# it ends. Outside Muru the hub falls back to the checkout's data directory,
# which a development run uses: a deploy's job removes the archives there
# that no deploy it knows of has still to send, and the suite's database
# knows none of the development hub's deploys.

os.environ["MURU_DATA_DIR"] = tempfile.mkdtemp(prefix="muru-hosting-tests-")
atexit.register(shutil.rmtree, os.environ["MURU_DATA_DIR"], ignore_errors=True)

os.environ.setdefault("HUB_DEBUG", "1")
os.environ["HUB_SIGN_IN"] = "local"
os.environ["HUB_ADMIN_SITE"] = "1"
os.environ["HUB_DEPLOY_FROM_DISK"] = "1"

# The entitlements are the hub's defaults, whatever the environment says.

for name in [name for name in os.environ if name.startswith("HUB_ENTITLEMENT_")]:
    del os.environ[name]

from hub.settings import *  # noqa: E402, F403

# The hub's settings have read it, and what the suite starts is not given it.

del os.environ["MURU_DATA_DIR"]

# Jobs run where they are queued, so a test sees a job's outcome at once.

TASKS = {"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}}

# Muru's edge receives a source archive sent to the API before the view
# sees it. Neither the test client nor Django's live server has one, so a
# stand-in plays it, outermost.

MIDDLEWARE = ["tests.edge.Edge", *MIDDLEWARE]  # noqa: F405
