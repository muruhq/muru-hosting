# Common steps. `just` lists them.

# A recipe's arguments reach its commands as "$@", so one with a space in
# it stays one argument. `{{args}}` would join them with spaces.
set positional-arguments

default:
    @just --list

# What a development run of the hub has in its environment: Django's debug
# mode, the Django admin site, and deploying a directory of this machine
# from a site's page, which is for a developer's machine alone.
dev := "env HUB_DEBUG=1 HUB_ADMIN_SITE=1 HUB_DEPLOY_FROM_DISK=1"

# The development environment and the git hooks
bootstrap:
    uv sync
    uv run pre-commit install
    uv run pre-commit install --hook-type commit-msg

# ruff, mypy and the repository text checks
lint:
    uv run ruff format --check
    uv run ruff check
    uv run mypy
    sh scripts/check-no-em-dashes.sh
    git ls-files '*.py' ':!packages/stubs/src' | xargs uv run python scripts/check-layout.py
    uv run python scripts/check-user-docs.py

# The hub's tests, on SQLite unless DATABASE_URL names Postgres
test *args:
    uv run pytest "$@"

# Run the hub under Muru at http://127.0.0.1:7080/ without its jobs worker, migrating its database first; arguments go to muructl run, as in `just hub --open`
hub *args: migrate
    {{dev}} uv run muructl run --no-services "$@"

# Run the hub with its jobs worker, a service Muru runs beside it, which a deploy from a site's page needs; arguments go to muructl run, as in `just dev --open`
dev *args: migrate
    {{dev}} uv run muructl run "$@"

# Run the hub's jobs worker on its own, beside `just hub`
worker:
    {{dev}} uv run python manage.py db_worker

# Apply the hub's database migrations to the development database, with the hub's declared migrate command
migrate:
    {{dev}} uv run muructl command run migrate

# Start a site on this machine (its own Muru daemon and the site helper) and register it with the hub, as OWNER/NAME
site-up site:
    {{dev}} uv run python manage.py register_site {{site}} --check
    {{dev}} uv run python manage.py register_site $(uv run python scripts/local-site.py up {{site}})

# Start the daemon and helper of a site already registered, as after this machine restarts
site-start site:
    uv run python scripts/local-site.py up {{site}} > /dev/null

# Put a site's daemon and helper on the pinned muructl, as after Muru is upgraded, keeping its releases and registration
site-restart site:
    uv run python scripts/local-site.py restart {{site}} > /dev/null

# Forget a site on this machine, stop its daemon and helper and remove its directories
site-down site:
    -{{dev}} uv run python manage.py forget_site {{site}}
    uv run python scripts/local-site.py down {{site}}

# Deploy a directory to a site with the command line tool, through the running hub's API, as OWNER/NAME PATH and then the tool's own flags (--hold, --canary 10,50, --before-traffic COMMAND). It deploys with a deploy token made here that lasts minutes, so nobody has to be signed in, and has the pinned muructl read, check and pack the directory.
deploy site path *args:
    #!/usr/bin/env sh
    set -eu
    site="$1" path="$2"
    shift 2
    cargo build --quiet --manifest-path cli/Cargo.toml
    token=$({{dev}} uv run python manage.py deploy_token "$site" --name "just deploy")
    MURU_HOSTING_TOKEN="$token" MURUCTL="$PWD/.venv/bin/muructl" cli/target/debug/muru-hosting \
        --hub "${HUB_URL:-http://127.0.0.1:7080}" --site "$site" -C "$path" deploy "$@"

# Run the command line tool as built from cli/, as in `just cli whoami`
cli *args:
    cargo run --quiet --manifest-path cli/Cargo.toml -- "$@"

# Format check, clippy and tests for the command line tool
cli-check:
    cargo fmt --manifest-path cli/Cargo.toml --check
    cargo clippy --manifest-path cli/Cargo.toml --all-targets -- -D warnings
    cargo test --manifest-path cli/Cargo.toml

# Build the command line tool and put it on the path as muru-hosting and as muructl-hosting, in ~/.local/bin unless a directory is given
cli-install dir="$HOME/.local/bin":
    cargo build --release --manifest-path cli/Cargo.toml
    install -m 755 cli/target/release/muru-hosting "{{dir}}/muru-hosting"
    ln -sf muru-hosting "{{dir}}/muructl-hosting"

# Receive the hub's traces at localhost:4318 and show them at http://localhost:8000/
viewer:
    otel-desktop-viewer

# Regenerate the gRPC stubs from the admin.proto the pinned muructl writes out
stubs:
    uv run python scripts/generate-stubs.py

# A manage.py command with the development settings, such as `just manage createsuperuser`
manage *args:
    {{dev}} uv run python manage.py "$@"

# Build the documentation from nothing, with warnings as errors
docs:
    rm -rf docs/_build
    uv run sphinx-build -W --keep-going -b html docs docs/_build/html

# Build the documentation and serve it with live reload on port 8000
docs-serve:
    uv run sphinx-autobuild docs docs/_build/html --port 8000

# Install or update the Muru skill for coding agents from the pinned muructl
skill:
    uv run muructl mcp skill install
