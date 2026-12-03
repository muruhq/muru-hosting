"""The hub's settings as the environment gives them."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import muruhosting_stubs
import pytest
from django.conf import settings
from django.db import connection

import hub.settings

ROOT = Path(__file__).resolve().parent.parent


def test_sqlite_is_the_database_without_a_database_url() -> None:
    if connection.vendor != "sqlite":
        pytest.skip("DATABASE_URL names another database")

    assert settings.DATABASES["default"]["OPTIONS"]["transaction_mode"] == "EXCLUSIVE"


@pytest.mark.postgres
@pytest.mark.django_db
def test_postgres_is_the_database_when_database_url_names_one() -> None:
    assert connection.vendor == "postgresql"

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)


def _settings_with(environment: dict[str, str], expression: str) -> str:
    """Load the hub's settings in a process of their own, and print one expression of them."""

    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("HUB_", "DJANGO_", "DATABASE_URL"))
    }
    result = subprocess.run(
        [sys.executable, "-c", f"import hub.settings as s; print({expression})"],
        env=kept | {"HUB_DEBUG": "1"} | environment,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    return result.stdout.strip() or result.stderr.strip().splitlines()[-1]


def test_local_sign_in_is_the_default_with_the_development_settings_off() -> None:
    shown = _settings_with({}, "s.HUB_SIGN_IN, s.HUB_ADMIN_SITE, s.HUB_DEPLOY_FROM_DISK")

    assert shown == "local False False"


def test_deploying_from_disk_and_the_admin_site_are_settings_of_their_own() -> None:
    shown = _settings_with(
        {"HUB_SIGN_IN": "github", "HUB_DEPLOY_FROM_DISK": "1", "HUB_ADMIN_SITE": "1"},
        "s.HUB_SIGN_IN, s.HUB_ADMIN_SITE, s.HUB_DEPLOY_FROM_DISK",
    )

    assert shown == "github True True"


def test_the_entitlements_defaults_come_from_the_environment() -> None:
    assert _settings_with({}, "s.HUB_ENTITLEMENTS['max_sites']") == "1"

    shown = _settings_with(
        {"HUB_ENTITLEMENT_SITES": "3", "HUB_ENTITLEMENT_CREATES_SITES": "on"},
        "s.HUB_ENTITLEMENTS['max_sites'], s.HUB_ENTITLEMENTS['creates_sites']",
    )

    assert shown == "3 True"
    assert "must be a whole number" in _settings_with({"HUB_ENTITLEMENT_SITES": "many"}, "1")


def test_the_just_recipes_turn_the_development_settings_on() -> None:
    recipes = (ROOT / "justfile").read_text()

    assert 'dev := "env HUB_DEBUG=1 HUB_ADMIN_SITE=1 HUB_DEPLOY_FROM_DISK=1"' in recipes


def test_the_jobs_backend_is_the_database() -> None:
    assert hub.settings.TASKS["default"]["BACKEND"] == "django_tasks_db.DatabaseBackend"


def test_the_stubs_are_those_of_the_pinned_muru() -> None:
    project = tomllib.loads((Path(hub.settings.BASE_DIR) / "pyproject.toml").read_text())
    pins = [
        requirement.removeprefix("muructl==")
        for requirement in project["dependency-groups"]["dev"]
        if isinstance(requirement, str) and requirement.startswith("muructl==")
    ]

    assert pins == [muruhosting_stubs.MURU_VERSION], "run `just stubs` after upgrading Muru"


def test_the_admin_proto_is_the_installed_muructls() -> None:
    muructl = Path(sys.executable).parent / "muructl"
    status = subprocess.run(
        [str(muructl), "proto", "status", str(ROOT / "packages" / "stubs" / "proto")],
        capture_output=True,
        text=True,
        check=False,
    )

    assert status.returncode == 0, f"run `just stubs`: {status.stderr}"


def test_each_example_is_a_project_a_site_can_build() -> None:
    examples = sorted(path for path in (ROOT / "examples").iterdir() if path.is_dir())

    assert [path.name for path in examples] == ["fastapi-ticker", "flask-guestbook"]

    for example in examples:
        settings = tomllib.loads((example / "pyproject.toml").read_text())["tool"]["muru"]

        assert settings["entrypoint"]
        assert settings["commands"]
        assert (example / "uv.lock").is_file()
