# 16. The command line tool

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

Code reaches a site by being pushed to the hub (ADR 0002), and the tool
that pushes it is `muru-hosting`: a command line tool for a site's
members, which deploys a project from the directory it is developed in
and operates the site from a terminal. It is a client of the hub's API
(section 2.6) and of nothing else: it never reaches a site's helper or
daemon.

## 16.1 One workflow, local and hosted

A hosted site is a Muru daemon, and a project deployed to it is the
project its developer has been running under Muru. The tool makes the
hosted site one more place the same project goes:

| Step | Command | Where it runs |
| --- | --- | --- |
| Develop | `muructl run` | a development run on the developer's machine |
| Rehearse, when wanted | `muructl deploy APP .` | a daemon on the developer's machine, with real releases |
| Ship | `muructl hosting deploy` | the hosted site |
| Operate | `muructl hosting logs`, `events`, `rollback`, `command run` | the hosted site |
| Automate | `muructl hosting deploy` in a workflow | CI (section 8.5) |

- **One project file.** A hosted release reads the same `[tool.muru]`
  settings as a local one: the entrypoint, the workers, the static
  entries, the declared commands and services. Nothing is translated
  into a format of the hub's.

- **The same verbs and output.** Where a command means what a `muructl`
  command means, it has that command's name, flags and `--json` shape
  (section 16.2). The hub passes on `muru.admin.v1`'s own objects, so
  the tool prints what `muructl` would.

- **The same split of settings.** What the application is travels with
  the code. What belongs to the place it runs, such as a database's
  address or a secret, is set on the site (section 16.6). What belongs
  to one developer is kept on their machine and never committed
  (section 16.4).

- **It says where it went.** A command that changes something names the
  hub and the site it acted on and where that choice came from, as
  `muructl` names the instance.

## 16.2 The tool

- **A Rust binary,** built from `cli/` in this repository, for macOS and
  Linux. It needs no Python of its own.

- **Two names.** It is installed as `muru-hosting` and as
  `muructl-hosting`. Once Muru runs external subcommands
  (muruhq/muru#1145), `muructl hosting ...` runs it, and that is the form
  the documentation uses. `muru-hosting ...` is the same command without
  Muru.

- **Its commands:**

  | Command | Does |
  | --- | --- |
  | `login`, `logout`, `whoami` | sign in to a hub and say who is signed in (section 16.4) |
  | `link`, `sites` | name the site a project deploys to, and list the sites the person can see |
  | `deploy` | upload the project and deploy it (section 16.5) |
  | `status`, `open`, `preview` | the site's state, its address in a browser, and a held release before it takes traffic |
  | `release list`, `rollback`, `promote`, `rollout` | releases and where traffic goes |
  | `restart`, `maintenance` | the workers and the maintenance page |
  | `command list`, `command run` | the commands the serving release declares |
  | `logs`, `events` | shown, or followed with `--follow` |
  | `env`, `secret` | the site's own settings (section 16.6) |

- **Every command takes `--json`,** `--target` to name another target
  of the project and `--site` to name a site outright.

- **Its exit status says what happened,** so a workflow fails when a
  deploy does: one status for a refusal by the hub, another for a release
  that did not start, another for a canary that was aborted.

## 16.3 The project's settings

A project says where it deploys in a table of the tool's own, beside
Muru's, in `pyproject.toml`:

```toml
[tool.muru-hosting]
hub = "https://hosting.example.com"
site = "acme/shop"

[tool.muru-hosting.targets.staging]
site = "acme/shop-staging"

[tool.muru-hosting.deploy]
before_traffic = ["migrate"]
strategy = "switch"
```

- **`hub` and `site`** are the default target. A named target gives
  another site, and another hub when it says so.

- **`deploy`** says how a deploy from this project goes: the declared
  commands run against the new release before it takes traffic, and
  whether traffic then moves at once (`switch`), as a canary with its
  steps (`canary`), or waits for a person (`hold`). A site's own policy
  in the hub can only be stricter (section 8.2).

- **It is committed,** so everyone working on the project and its CI
  deploy to the same site. `muructl hosting link OWNER/NAME` writes it.

- **Nothing secret is in it.** Tokens are the person's (section 16.4)
  and the site's settings are the site's (section 16.6).

- **Each setting is the first given of** a flag, an environment variable
  (`MURU_HOSTING_HUB`, `MURU_HOSTING_SITE`, `MURU_HOSTING_TARGET`), the
  project's table and, for the hub alone, the hub the person last signed
  in to.

- **The table is the tool's, not Muru's.** Muru refuses a key it does
  not know in `[tool.muru]`, so the tool's settings cannot go beneath
  it. A project that keeps its Muru settings in `muru.toml` has no
  `pyproject.toml` table to put them in, which muruhq/muru#1145 raises;
  until it is settled, such a project keeps a `muru.hosting.toml` beside
  it, named as Muru's own secondary files are (`muru.local.toml`,
  `muru.deploy.toml`), with the same keys at its top level.

## 16.4 Signing in

- **`muructl hosting login`** opens the hub's page for making a token in
  the person's browser, signed in as for any page, and takes the token
  back without it being typed: the device authorisation flow, with the
  code shown in the terminal to confirm in the browser. A token made by
  hand on the account page can be given in its place.

- **The token is kept in the operating system's keychain,** by hub, and
  in a file readable by the person alone where there is no keychain.
  Nothing about a person is written into the project.

- **In CI,** the token comes from the environment
  (`MURU_HOSTING_TOKEN`), a deploy token for the site kept as the
  workflow's secret, or from the workflow's own identity with no secret
  at all (section 8.5).

- **A token's scope** is what section 5.9 gives it. The tool asks for no
  more than the sites and actions the person chooses when signing in.

## 16.5 A deploy

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Developer
  participant Tool as muructl hosting
  participant M as muructl (local)
  participant Hub
  participant Jobs as Hub jobs

  Dev->>Tool: deploy
  Tool->>M: the project's settings, and check it loads
  Tool->>Hub: what would this deploy be? (the site's settings, its Muru)
  Tool->>Tool: pack the source, with its digest and git state
  Tool->>Hub: upload the archive, start a deploy
  Hub->>Jobs: deploy job
  Tool->>Hub: follow the deploy
  Jobs-->>Hub: held, commands run, promoted or canary
  Hub-->>Tool: each step, then serving or failed
  Tool-->>Dev: the release and the site's address, or the log's tail
```

- **Checked before it is sent.** With a `muructl` on the machine, the
  tool has it check that the application loads and reads the project's
  settings from it, so a wrong entrypoint fails on the developer's
  machine and not after an upload. It then says what the release will
  be: the project's settings beside the site's, each with where it comes
  from, as `muructl deploy --dry-run` does. `--dry-run` stops there.

- **Without a `muructl`,** the tool uploads what it is given and says
  that nothing was checked.

- **The same Muru on both sides.** Muru is in alpha, so the tool
  compares the local `muructl` with the Muru the site runs and warns
  when they differ.

- **The source is packed as Muru would have it:** the project's files,
  without virtual environments, caches, `.git`, `muru.local.toml` and
  what git ignores. The archive is reproducible, so its digest names the
  source and a repeated upload is recognised. Muru is asked to do the
  packing itself (muruhq/muru#1147); until it does, the tool packs by
  these rules.

- **Where the code came from** goes with it as the release's metadata:
  the commit, the branch, whether the tree had uncommitted changes, and
  a description. A site may refuse a tree with uncommitted changes
  (section 8.2).

- **Held, then run, then traffic.** By default the release starts
  without traffic, the commands the project lists in `before_traffic`
  run against it, and traffic moves by the project's strategy within
  the site's policy. `--hold` leaves it held, for `preview` and a later
  `promote`.

- **Followed to the end.** The tool shows each step as it happens, from
  the hub's stream, and ends when the release serves or the deploy has
  failed. On a failure it prints the reason Muru gave, the tail of the
  release's log and the command that shows more, and exits with a status
  that says which kind of failure it was. `--no-wait` returns once the
  deploy is queued.

## 16.6 The site's own settings

A setting that belongs to the place the application runs is the site's:
its environment variables and its secrets, which Muru keeps on the
application so that every release takes them.

- `muructl hosting env set NAME=VALUE` and `muructl hosting secret set
  NAME` change them through the hub, which a member may do and the audit
  log records, a secret's value never shown again.

- A change reaches the workers with the next release, or with a restart
  the command offers.

- The application reads the same names wherever it runs. A project that
  declares the names it needs lets the tool say, before a deploy, which
  of them the site lacks.

Where a site's secrets are kept is an open question (section 13).

## 16.7 The tool and Muru

- **The tool may run `muructl`; the hub may not.** The hub controls
  sites through `muru.admin.v1` alone (section 1.3). The tool runs on a
  developer's machine beside their own `muructl`, and uses its
  documented `--json` answers to read and check the project. It changes
  nothing through it.

- **What it needs of Muru** is in section 11: external subcommands
  (muruhq/muru#1145), a project's settings and a check's findings as
  JSON (muruhq/muru#1146), and the packing of a source archive
  (muruhq/muru#1147).

- **A hosted site is not a Muru instance.** `muructl logs --instance`
  never reaches one: that would have `muructl` route its own commands to
  a plugin, and make the hub part of Muru. The tool's commands mirror
  `muructl`'s under `muructl hosting`.

- **Assistants.** An assistant develops with Muru's MCP server and
  ships and watches with the hub's (section 10), or with this tool's
  `--json`. Whether one skill should teach both is an open question
  (section 13).

## 16.8 What is built so far

The tool in `cli/`, as one binary, `muru-hosting`, which `just
cli-install` also links as `muructl-hosting`.

| Command | Does |
| --- | --- |
| `login`, `logout`, `whoami` | sign in through the hub's page (section 5.9.1), or with `--with-token` keep a token read from standard input; forget it; say who is signed in |
| `sites`, `link OWNER/NAME` | the sites the person sees; write the site, and the hub where the project names none, into the project's settings |
| `deploy` | check, pack, upload and follow, with `--hold`, `--canary [STEPS]`, `--before-traffic COMMAND`, `--dry-run`, `--no-wait`, `--no-check` and `-m` |
| `status`, `open` | the site's state; its address, or with `--hub-page` its page on the hub, in a browser |
| `release list`, `rollback`, `promote RELEASE` | releases and where traffic goes |
| `rollout`, `rollout start RELEASE`, `rollout pause`, `resume`, `promote`, `abort` | the site's rollout and its control |
| `restart`, `restart --cancel`, `maintenance on`, `maintenance off` | the workers and the maintenance page |
| `command list`, `command run NAME [INPUT=VALUE]...` | the declared commands; run one and show what it writes, exiting as it did |
| `logs`, `events` | shown, or followed with `--follow` |

- **Every command takes** `--hub`, `--site`, `--target`, `--json` and
  `-C DIR`, the first three also from `MURU_HOSTING_HUB`,
  `MURU_HOSTING_SITE` and `MURU_HOSTING_TARGET`. A command that changes
  something says on standard error which hub and site it acts on and
  where each came from.

- **The token** is `MURU_HOSTING_TOKEN` where that is set, else the one
  kept for the hub: in the keychain on macOS, and in
  `~/.config/muru-hosting/credentials.toml`, readable by the person
  alone, elsewhere or with `MURU_HOSTING_KEYCHAIN=0`. The hub last
  signed in to is kept beside it.

- **The exit status** is 0 when done, 1 for a failure, 2 for wrong
  usage, 3 for a refusal by the hub, 4 for a release that did not start,
  5 for a canary that was aborted and 6 for a hub or a site that did not
  answer.

- **A deploy's check** runs the developer's `muructl check` on the
  project, found in the project's `.venv` or on the path, and stops when
  it fails. The Muru the site runs is compared with that `muructl` and a
  difference is a warning. With no `muructl` the tool says nothing was
  checked.

- **A deploy's source** is packed by the tool's own rules (`pack.rs`;
  #65): the files git does not ignore, without `.git`, `.venv`, caches,
  `.muru` and `muru.local.toml`, with no times or owners. Where it came
  from is read from git, for a project that is a directory within a
  checkout as well: only changes beneath it make it dirty.

- **A deploy is followed** by the hub's stream, or by asking where the
  hub cannot stream. One that moves traffic as a canary is then followed
  through the site's rollout to its end, which a deploy token cannot
  read, so with one the tool stops once the canary has started.

- **`deploy --dry-run`** says what would be uploaded and how traffic
  would move. It does not yet set the project's settings beside the
  site's, which the hub does not give (#62).

Not built: `preview`, `env` and `secret` (#62), the tail of a failed
release's log after a deploy fails, release builds for download, and
running under `muructl hosting` itself, which waits on muruhq/muru#1145.
