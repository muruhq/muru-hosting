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
  `muructl-hosting`. Muru runs an executable of that name, found beside
  `muructl` or on the path, as `muructl hosting ...`, and that is the
  form the documentation uses. `muru-hosting ...` is the same command
  run by itself.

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
  | `completion SHELL` | the script that makes bash, zsh or fish complete the tool's commands and flags, under both its names |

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
  steps and its `capacity`, `own` or `shared` (`canary`), or waits for a
  person (`hold`). A site's own policy
  in the hub can only be stricter (section 8.2).

- **It is committed,** so everyone working on the project and its CI
  deploy to the same site. `muructl hosting link OWNER/NAME` writes it,
  having asked the hub the link is for whether it shows the person that
  site, and refuses a site it does not. Where the hub cannot be asked,
  before the person signs in, with a token it no longer takes, or with a
  hub that does not answer, the name is written as given and the tool
  says it was not looked for.

- **Nothing secret is in it.** Tokens are the person's (section 16.4)
  and the site's settings are the site's (section 16.6).

- **Each setting is the first given of** a flag, an environment variable
  (`MURU_HOSTING_HUB`, `MURU_HOSTING_SITE`, `MURU_HOSTING_TARGET`), the
  project's table and, for the hub alone, the hub the person last signed
  in to.

- **The table is the tool's, not Muru's.** Muru refuses a key it does
  not know in `[tool.muru]`, so the tool's settings cannot go beneath
  it. A project that keeps its Muru settings in `muru.toml` keeps a
  `muru.hosting.toml` beside it, with the same keys at its top level.
  Both are where Muru says an external command's settings go: a
  `[tool.muru-NAME]` table, or a `muru.NAME.toml` file.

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
  Tool->>M: pack the source, with its digest and git state
  Tool->>Hub: upload the archive, start a deploy
  Hub->>Jobs: deploy job
  Tool->>Hub: follow the deploy
  Jobs-->>Hub: held, commands run, promoted or canary
  Hub-->>Tool: each step, then serving or failed
  Tool-->>Dev: the release and the site's address, or the log's tail
```

- **Checked before it is sent.** The tool has the developer's `muructl`
  check that the application loads and reads the project's settings
  from it, so a wrong entrypoint, or a command to run before traffic
  that the project does not declare, fails on the developer's machine
  and not after an upload. It then says what the release will
  be: the project's settings beside the site's, each with where it comes
  from, as `muructl deploy --dry-run` does. `--dry-run` stops there.

- **Without a `muructl`** there is no deploy: it is what reads, checks
  and packs the project. The tool needs 0.1.0a40 or later, and a
  workflow installs it as it installs the tool.

- **The same Muru on both sides.** Muru is in alpha, so the tool
  compares the local `muructl` with the Muru the site runs and warns
  when they differ.

- **The source is packed by Muru,** with `muructl source pack`: the
  project's files, without virtual environments, caches, `.git`,
  `muru.local.toml` and what git ignores, with what the project's
  `[tool.muru.pack]` table adds and takes away. The archive is a plain
  tar file and reproducible, so its digest names the source, is the one
  `muructl source pack` gives for the same files on any machine, and a
  repeated upload is recognised. It travels gzipped, with
  `Content-Encoding: gzip`, which the hub's edge decodes before it
  stores and hashes the file (section 2.6.1), so the digest the hub
  checks and records is still the tar file's.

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
  that says which kind of failure it was. A limit the project asks for
  that the site's caps lower is printed once as a warning, as the
  site's daemon words it, and so is each thing the daemon warns of in
  the release; what it notes besides is printed once as a note (section
  8.3.1). What the site's policy changed
  of the deploy is printed once it is queued, and a deploy that waits
  for approval ends the tool's part with the command that approves it
  (section 8.2.1). `--no-wait` returns once the deploy is queued.

## 16.6 The site's own settings

A setting that belongs to the place the application runs is the site's:
its environment variables and its secrets, which Muru keeps on the
application so that every release takes them.

- `muructl hosting env set NAME=VALUE` and `muructl hosting secret set
  NAME` change them through the hub, which a member may do and the audit
  log records, a secret's value never shown again. `secret set` reads
  the value from standard input, so that it is on no command line and
  in no shell's history, and asks a terminal not to show it.

- A change reaches the workers with the next release. A restart of the
  workers does not read the settings again, so the command that offers
  it is `muructl hosting redeploy`, which deploys the serving release's
  source again as a new release (section 8.7).

- The application reads the same names wherever it runs. A project
  names each secret it needs, so the tool says, before a deploy, which
  of them the site has no value for, and sends nothing while one is
  lacking.

A site's secrets are kept by its daemon, in a file store of its own
(section 8.7, ADR 0004).

## 16.7 The tool and Muru

- **The tool may run `muructl`; the hub may not.** The hub controls
  sites through `muru.admin.v1` alone (section 1.3). The tool runs on a
  developer's machine beside their own `muructl`, and uses its
  documented `--json` answers to read, check and pack the project. It
  changes nothing through it. Run as `muructl hosting` it uses the
  `muructl` that ran it, which Muru names in `MURUCTL`; otherwise the one
  in the project's `.venv`, then the one on the path.

- **What it takes from Muru** is in section 11: external commands
  (muruhq/muru#1145), a project's settings and a check's findings as
  JSON (muruhq/muru#1146), and the packing of a source archive
  (muruhq/muru#1147), all in 0.1.0a40.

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
cli-install` also links as `muructl-hosting`, so that `muructl hosting`
runs it. Run that way, its help and its errors name `muructl hosting`.

| Command | Does |
| --- | --- |
| `login`, `logout`, `whoami` | sign in through the hub's page (section 5.9.1), or with `--with-token` keep a token read from standard input; forget it; say who is signed in |
| `sites`, `link OWNER/NAME` | the sites the person sees; write the site, and the hub where the project names none, into the project's settings, once the hub shows the person the site, or saying it was not looked for |
| `deploy` | check, pack, upload and follow, with `--hold`, `--canary [STEPS]`, `--capacity own\|shared`, `--before-traffic COMMAND`, `--dry-run`, `--no-wait`, `--no-check` and `-m` |
| `status`, `open` | the site's state; its address, or with `--hub-page` its page on the hub, in a browser |
| `preview [RELEASE]` | open a release in a browser before it takes traffic, the site's one held release unless named; `--print` prints the links, `--header` the `Muru-Preview` header for curl or a test client, `--valid-for SECONDS` says how long the links last and `--new-secret` ends those given out before |
| `env`, `env set NAME=VALUE...`, `env unset NAME...` | the site's own environment variables; set or remove some (section 8.7) |
| `secret`, `secret set NAME`, `secret remove NAME` | the site's secrets and whether each has a value; give one the value read from standard input, or remove it |
| `redeploy` | deploy the serving release's source again and follow it, with `--no-wait`, for a change of the site's settings to reach its workers |
| `policy`, `approve DEPLOY`, `decline DEPLOY` | the site's deploy policy, or set it with `--traffic asked\|canary\|approval` and `--committed-only true\|false`; let a deploy that waits for approval go on, or turn it down (section 8.2.1) |
| `release list`, `rollback`, `promote RELEASE` | releases and where traffic goes |
| `release prune --keep N` | remove old releases and unused sources (section 8.6), or with `--dry-run` say which would go |
| `rollout`, `rollout start RELEASE`, `rollout pause`, `resume`, `promote`, `abort` | the site's rollout and its control; a canary started with `--capacity shared` shares the serving release's workers (section 8.4) |
| `restart`, `restart --cancel`, `maintenance on`, `maintenance off` | the workers and the maintenance page |
| `command list`, `command run NAME [INPUT=VALUE]...` | the declared commands; run one and show what it writes, exiting as it did |
| `logs`, `events` | shown, or followed with `--follow` |
| `completion bash`, `zsh`, `fish` | the completion script for both names, which needs no project, hub or token; with muructl's own completion set up, `muructl hosting` completes through it |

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

- **A deploy's check** reads the project with `muructl project show`,
  refuses a command to run before traffic that the project does not
  declare, and runs `muructl check`, saying each problem it finds and
  stopping when it fails. The Muru the site runs is compared with that
  `muructl` and a difference is a warning. With no `muructl`, or one
  older than 0.1.0a40, the deploy stops and says so. The project is
  named to `muructl` by its whole path, which messages name and which a
  `muructl` before 0.1.0a41 needs (muruhq/muru#1156).

- **A deploy's source** is the tar file `muructl source pack` writes,
  gzipped into a file beside it and sent from that file with
  `Content-Encoding: gzip`. Where it came from is what that command
  says of the git checkout: the commit, the ref, sent as the branch's
  name where it is a branch, and whether the checkout has uncommitted
  changes, anywhere in it.

- **A deploy that a newer one replaced** before it started (section
  8.3.1) ends the command with status 1 and the hub's word for why.

- **A deploy is followed** by the hub's stream, or by asking where the
  hub cannot stream. One that moves traffic as a canary is then followed
  through the site's rollout to its end, which a deploy token cannot
  read, so with one the tool stops once the canary has started.

- **`deploy --dry-run`** says what would be uploaded and how traffic
  would move, and which secrets the project names that the site has no
  value for, from the site's settings as the hub gives them. A deploy
  itself stops there, before anything is packed. A deploy token does
  not read a site's settings, so with one the comparison is left to the
  site's daemon, which refuses the release.

- **A deploy whose release did not start** prints the reason Muru gave
  and then the last 30 lines of that release's log, read from the hub
  for the deploy, which a deploy token may read too. A log that cannot
  be read is left out.

- **`preview`** asks the hub for the way in to a release and opens the
  first link, which works once. What it is given is a secret, so it is
  printed only when asked for with `--print`, `--header` or `--json`,
  or when no browser could be opened.

Not built: completing a site's releases and declared commands from the
hub.

## 16.9 Builds for download

The workflow `cli-release` builds the tool for macOS on Apple silicon
and Intel and for Linux on x86-64 and Arm, the Linux builds linked with
musl so that one binary runs whatever C library a machine has. Each
build is an archive holding the tool under both its names, with its
SHA-256 beside it.

- **A tag `cli-vVERSION`** makes a GitHub release holding the four
  archives. The version is the one in `cli/Cargo.toml`, and a tag that
  names another fails the workflow.

- **A run started by hand** builds the archives and keeps them with the
  run, with no release.

How the tool reaches people beyond that (a Homebrew formula, a wheel
that carries the binary) is still open (section 13).
