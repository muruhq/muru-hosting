# Your first site

This tutorial takes a fresh checkout of muru-hosting to a site that
serves a project of your own. Everything runs on your own machine: the
hub, one site with its own Muru daemon, and the command line tool that
deploys to it.

```{admonition} A proof of concept
:class: warning

muru-hosting is a proof of concept for trying Muru with a real
application. What this tutorial sets up is for looking at how it works,
not for hosting anything that matters.
```

## What you need

- [uv](https://docs.astral.sh/uv/), which makes the Python environment
- [just](https://just.systems/), which runs the repository's commands
- A Rust toolchain with Cargo, which builds the command line tool
- git, and a checkout of the muru-hosting repository

The commands are run from the checkout unless a step says otherwise.

## Set up the checkout

```console
$ just bootstrap
```

This makes the environment in `.venv/`, with the release of Muru that
muru-hosting is built against, and installs the git hooks.

## Make your account

The hub's accounts are its own. The first is made from the command
line, and is a platform admin:

```console
$ just migrate
$ just manage createsuperuser
```

The first command makes the hub's database, a file in the checkout's
ignored `.muru-hosting/` directory. Give the account the username
`alice`, which the rest of this tutorial uses, and a password.

## Run the hub

```console
$ just dev
```

The hub is now at <http://127.0.0.1:7080/>, with its jobs worker beside
it, which carries out deploys. Leave it running, sign in on that page
as `alice`, and open another terminal for the steps that follow.

## Start a site

A site is named for its owner and itself, as `alice/blog`:

```console
$ just site-up alice/blog
registered alice/blog; the hello site is being deployed to it
```

This starts a Muru daemon for the site, and the helper through which the
hub reaches it, and tells the hub about the site. The hub then deploys
the hello site to it, as it does for every new site.

Open <http://127.0.0.1:7080/sites/alice/blog/>. The page shows the
site's releases, its deploys, its log and its events, and the site's own
address, where the hello site answers once its deploy reads "Went live".

## Install the command line tool

```console
$ just cli-install
```

This builds the tool and puts it in `~/.local/bin` as `muru-hosting`,
and as `muructl-hosting`, the name under which `muructl hosting` runs
it. This tutorial uses `muru-hosting`. Check that `~/.local/bin` is on
your path:

```console
$ muru-hosting --version
```

The tool has `muructl` read, check and pack a project before it is
uploaded, so `muructl` has to be on the path too. The checkout's
environment has the right one. Still in the checkout, add it for this
terminal:

```console
$ export PATH="$PWD/.venv/bin:$PATH"
```

## Sign in from the terminal

```console
$ muru-hosting login --hub http://127.0.0.1:7080
```

The tool shows a code and opens the hub's page in your browser. Check
that the page shows the same code and agree there. The tool is given a
token of its own, which it keeps in the keychain on macOS and in a file
only you can read elsewhere.

```console
$ muru-hosting whoami
```

## Write a project

A project is a directory with a `pyproject.toml` that says how Muru
serves it. Make one somewhere outside the checkout:

```console
$ mkdir ~/shop
$ cd ~/shop
```

`shop.py`:

```python
def application(environ, start_response):
    start_response("200 OK", [("Content-Type", "text/plain")])

    return [b"Welcome to the shop\n"]
```

`pyproject.toml`:

```toml
[project]
name = "shop"
version = "1"
requires-python = ">=3.12"

[tool.muru]
entrypoint = "shop:application"
```

## Link the project to the site

```console
$ muru-hosting link alice/blog
```

This writes a `[tool.muru-hosting]` table into `pyproject.toml`, naming
the site and the hub, so that commands run in this directory act on
that site with no flags.

## Deploy it

```console
$ muru-hosting deploy
```

The tool checks that the application loads, packs the directory and
uploads it, then follows the deploy step by step until it says which
release serves and where, with the site's own port:

```text
Release r2 is serving at http://127.0.0.1:PORT/
```

Open that address, or run `muru-hosting open`, and the shop answers. The
site's page on the hub shows the new release and the deploy, with you as
the person who made it.

## Try a change before it takes traffic

Change the greeting in `shop.py`, then deploy with `--hold`:

```console
$ muru-hosting deploy --hold
```

The new release starts, and the site goes on serving the one before.
Look at the held release in your browser:

```console
$ muru-hosting preview
```

Your browser now sees the held release at the site's address, while
everyone else sees the serving one. Visiting `/_muru/preview/leave` at
the site's address ends the preview.

When the release looks right, give it the traffic, naming the release
the deploy said it made, such as `r3`:

```console
$ muru-hosting promote r3
```

And if it turns out to be wrong after all:

```console
$ muru-hosting rollback
```

## Look at the site

```console
$ muru-hosting status
$ muru-hosting release list
$ muru-hosting logs
$ muru-hosting events
```

`logs --follow` and `events --follow` keep showing lines as they
arrive. `muru-hosting --help` lists every command.

## Stop

Stop the hub with Ctrl-C in its terminal. The site's daemon keeps
running until the site is taken down, which also removes its releases
and its data:

```console
$ just site-down alice/blog
```

To keep the site and start it again after your machine restarts, run
`just site-start alice/blog` in place of taking it down.

## Where to go from here

- [](../reference/command-line.md) lists the tool's commands and the
  settings a project can give it.
- [](../reference/hub-settings.md) lists the settings the hub reads.
- [](../reference/management-commands.md) lists the commands run on the
  hub's own machine.
- `examples/` in the repository holds a Flask and a FastAPI project
  with static files and declared commands, to deploy in the same way.
