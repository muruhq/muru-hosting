"""The hub's settings, all taken from the environment.

Specification sections 2 (the hub), 5.8 (local accounts) and 15.2 (the hub
on a laptop). Every setting that differs between a laptop and a deployment
is an environment variable, so one settings module serves both.
"""

import os
from pathlib import Path
from typing import Any

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _flag(name: str) -> bool:
    """Read an environment variable as a switch, off unless it says otherwise."""

    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _number(name: str, default: int) -> int:
    """Read an environment variable as a whole number that is not negative."""

    value = os.environ.get(name, "").strip()

    if not value:
        return default

    if not value.isdecimal():
        raise ImproperlyConfigured(f"{name} must be a whole number, not {value!r}.")

    return int(value)


def _data_dir() -> Path:
    """Find the directory for the hub's own files, and make sure it exists.

    Muru gives every application `MURU_DATA_DIR`. A command run outside Muru,
    such as the test suite, falls back to an ignored directory of the checkout.
    """

    path = Path(os.environ.get("MURU_DATA_DIR") or BASE_DIR / ".muru-hosting" / "hub")
    path.mkdir(parents=True, exist_ok=True)

    return path


DEBUG = _flag("HUB_DEBUG")

# The secret key comes from outside the code. A development run has a fixed
# one, so that sessions survive a reload.

SECRET_KEY = os.environ.get("HUB_SECRET_KEY", "")

if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("HUB_SECRET_KEY must be set unless HUB_DEBUG is on.")

    SECRET_KEY = "development-only-not-a-secret"

# By default the names a development run answers to: `.localhost` takes in
# `muru-hosting.localhost`, where Muru shows and opens a run, and every
# other name beneath `localhost`, which all name this machine.

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("HUB_ALLOWED_HOSTS", "localhost,.localhost,127.0.0.1").split(",")
    if host.strip()
]

# How people sign in: `local`, for accounts of the hub's own held by Django's
# authentication, or `github`, a method the hub does not have (sections 5.1
# and 5.8).

SIGN_IN_GITHUB = "github"
SIGN_IN_LOCAL = "local"

HUB_SIGN_IN = os.environ.get("HUB_SIGN_IN", SIGN_IN_LOCAL)

if HUB_SIGN_IN not in {SIGN_IN_GITHUB, SIGN_IN_LOCAL}:
    raise ImproperlyConfigured(
        f"HUB_SIGN_IN must be {SIGN_IN_LOCAL!r} or {SIGN_IN_GITHUB!r}, not {HUB_SIGN_IN!r}."
    )

# The Django admin site is a setting of its own, off unless asked for: the
# hub's own pages make accounts and groups (section 5.8).

HUB_ADMIN_SITE = _flag("HUB_ADMIN_SITE")

# A page may deploy a directory of the hub's own machine only on a
# developer's machine, whatever the sign-in method: anywhere else it would
# hand a member every directory the hub can read (section 15.3).

HUB_DEPLOY_FROM_DISK = _flag("HUB_DEPLOY_FROM_DISK")

# The largest source archive the hub takes through its API (section 2.6).

HUB_MAX_ARCHIVE_BYTES = _number("HUB_MAX_ARCHIVE_BYTES", 100 * 1024 * 1024)

# How many of a site's newest releases are kept, beside the one that
# serves and the one a rollback restores, when a deploy that serves prunes
# the rest (section 8.6). 0 leaves every release until someone prunes.

HUB_KEEP_RELEASES = _number("HUB_KEEP_RELEASES", 5)

# What an account may have until its group or an admin says otherwise
# (section 5.3). The names are those of the fields that override them.

HUB_ENTITLEMENTS: dict[str, int | bool | str] = {
    "max_sites": _number("HUB_ENTITLEMENT_SITES", 1),
    "creates_sites": _flag("HUB_ENTITLEMENT_CREATES_SITES"),
    "removes_sites": _flag("HUB_ENTITLEMENT_REMOVES_SITES"),
    "plan": os.environ.get("HUB_ENTITLEMENT_PLAN", "").strip(),
    "max_domains": _number("HUB_ENTITLEMENT_CUSTOM_DOMAINS", 0),
    "mcp_access": _flag("HUB_ENTITLEMENT_MCP_ACCESS"),
}

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_tasks_db",
    "hub.accounts",
    "hub.hosting",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "hub.urls"
WSGI_APPLICATION = "hub.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "hub" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "hub.accounts.context_processors.hub",
            ],
        },
    },
]

# SQLite in the data directory unless DATABASE_URL names Postgres (section
# 15.2). django-tasks-db needs exclusive transactions on SQLite, so that two
# workers never take the same job.

DATA_DIR = _data_dir()

DATABASES: dict[str, dict[str, Any]] = {
    "default": dict(
        dj_database_url.config(
            default=f"sqlite:///{DATA_DIR / 'hub.sqlite3'}",
            conn_max_age=60,
        )
    ),
}

if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    DATABASES["default"].setdefault("OPTIONS", {})["transaction_mode"] = "EXCLUSIVE"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Where the hub itself answers, for links to it from outside, and the hello
# site's project, which every new site is given (section 7.2).

HUB_URL = os.environ.get("HUB_URL", "http://127.0.0.1:7080")
HELLO_SITE_DIR = BASE_DIR / "hello"

# Jobs: Django's tasks framework on the database, run by `manage.py
# db_worker` (section 2.3).

TASKS = {
    "default": {
        "BACKEND": "django_tasks_db.DatabaseBackend",
    },
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "sign-in"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "sign-in"

LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

# Static files are served by Muru's edge from the release's own static
# directory, which `collectstatic` fills before the workers start. A
# development run serves them from each application through the URLs.

STATIC_URL = "static/"
STATIC_ROOT = Path(os.environ.get("MURU_STATIC_DIR") or BASE_DIR / "staticfiles")
STATICFILES_DIRS = [BASE_DIR / "hub" / "static"]
