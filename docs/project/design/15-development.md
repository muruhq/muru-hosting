# 15. Development

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

## 15.1 Order of work

Stage 0 is built in three phases, so that each part is developed where it
is quickest to work on, and the hub never has to reach into a cluster
from outside it.

1. **Sites on a laptop.** Each site is a Muru daemon of its own on the
   developer's machine, macOS or Linux, with the helper beside it under
   `muructl run` (section 15.3). This phase builds the helper's API, the
   hub's accounts, sites, its own API, the command line tool, live views,
   MCP server and tracing, all against a real daemon, with no
   Kubernetes.

2. **Sites in Kind.** The hub, still on the laptop, creates and removes
   sites in a local Kind cluster: the namespace, the Deployment, the
   claims, the Service, the Ingress and the policies (section 15.4). Only
   the Kubernetes API is reached from outside the cluster, through the
   kubeconfig.

3. **The hub in Kind.** The hub is built and deployed into the same
   cluster as its web and jobs Deployments (section 15.5), and from there
   reaches each site's helper as a deployment does. The code of phase 1
   that talks to helpers is used unchanged: only the helper's address
   differs.

Where a site runs is a property of the site in the hub, `local` or
`kubernetes`. The `local` kind stays after phase 3, as the quick way to
work on the helper and the hub.

## 15.2 The hub on a laptop

- The hub runs with `muructl run` from the checkout, and the jobs worker
  beside it as the project's `jobs` service, which the run starts, stops
  and restarts with each reload, untraced for now (section 14.3).
  `just dev` runs the two; `just hub` runs the hub alone, with
  `--no-services`.

- **Migrations** run through the hub's declared `migrate` command,
  `muructl command run migrate`, which with no run up uses the run
  table's data directory as the run does. `just hub` and `just dev` run
  it first.

- **SQLite by default.** With no `DATABASE_URL` in the environment, the
  hub uses SQLite in `MURU_DATA_DIR`, which `muructl run` gives every
  project, so a checkout needs no database server. `DATABASE_URL` names
  Postgres, as a deployment does. `django-tasks-db` works on both,
  making its transactions exclusive on SQLite.

- **The data directory is in the checkout.** The hub's run table sets
  `data_dir` to the ignored `.muru-hosting/hub/`, and the settings fall
  back to the same directory when `MURU_DATA_DIR` is unset, so
  `manage.py` run on its own, without Muru, opens the database the run
  serves.

- **Settings come from the environment:** `HUB_DEBUG`, `HUB_SECRET_KEY`
  (required unless `HUB_DEBUG` is on), `HUB_ALLOWED_HOSTS`, `HUB_SIGN_IN`
  (`local` unless it says otherwise), `HUB_ADMIN_SITE`,
  `HUB_DEPLOY_FROM_DISK`, `HUB_MAX_ARCHIVE_BYTES` (the largest source
  archive the API takes), `HUB_KEEP_RELEASES` (how many releases a
  deploy that serves leaves, section 8.6), the entitlements' defaults
  (section 5.3.1) and
  `DATABASE_URL`. The `just` recipes give a development run `HUB_DEBUG=1`,
  `HUB_ADMIN_SITE=1` and `HUB_DEPLOY_FROM_DISK=1`.

- **Code runs on both.** Models and queries use what Django offers on
  both databases. Something only Postgres has is used only with a SQLite
  path beside it, and a test that needs Postgres says so with a marker and
  runs in CI's Postgres job.

- **Tests** run against SQLite, with wrapture's pytest support for
  observing and standing in for collaborators (AGENTS.md).

- **Nothing outside the checkout is needed to start:** the hub runs
  from a fresh checkout after `manage.py createsuperuser` (section 5.8),
  and a site is deployed with the command line tool against the local
  hub. `just deploy OWNER/NAME PATH` builds the tool and runs its
  `deploy` for the directory, with a deploy token made on the hub's own
  machine that lasts minutes, so the development path is the one a
  member uses and nobody has to be signed in. The pinned `muructl`
  reads, checks and packs the directory. The tool's own flags
  follow: `--hold`, `--canary 10,50`, `--before-traffic COMMAND`.
  `manage.py deploy_site` deploys a directory with no hub running to
  call, through the same deploy job.

- **Deploying from the hub's disk is a development setting,**
  `HUB_DEPLOY_FROM_DISK`, which the `just` recipes turn on. It is off by
  default, whatever the sign-in method.

## 15.3 Sites on a laptop

A local site has the parts of a site pod (section 3) as processes and
directories on the developer's machine, run as the developer's own user.

- **The daemon:** a user daemon of the site's own, started with
  `muructl daemon start` and its own `--state-dir`, `--run-dir`,
  `--log-dir` and `--config`, so it never touches the developer's own
  daemon or another site's. Its configuration file is written from the
  same template as a pod's ConfigMap (section 3.2), with a listener on a
  port of the site's own on 127.0.0.1. The hub applies the site's data
  directory, beneath the site directory below, as it does for a pod.

- **The site directory:** a directory per site in the checkout's
  ignored `.muru-hosting/sites/OWNER-NAME/`, standing in for the `site`
  claim, with the daemon's state and logs beside it. The run directory,
  which holds the admin socket, is under `/tmp`, since a Unix socket path
  is limited to 104 bytes on macOS.

- **The helper:** the helper's project under `muructl run`, with the
  admin socket's path, the site directory, its listening address and its
  token in its settings, all of which a pod gives it too. The script
  takes the socket's path from `muructl daemon status --json`, given the
  daemon's location flags; a pod's manifest names it from where the
  helper's container mounts the daemon's run directory (section 3.1). It listens on
  127.0.0.1 without TLS, which is a setting; the token is still required.

- **Starting and registering:** `just site-up OWNER/NAME` starts a site's
  daemon and helper (`scripts/local-site.py`) and registers the site
  with the hub through `manage.py register_site`, which records the
  helper's address and token, the site's directory and its address on a
  site of the `local` kind. The owner's account must exist, and the site
  is refused beyond the number of sites the owner may have (section
  5.3). The recipe asks the hub first (`register_site --check`), so a
  site that would be refused has nothing started for it. `just
  site-start OWNER/NAME` starts the daemon and helper of a site already
  registered, as after the machine restarts. `just site-restart
  OWNER/NAME` puts both on the pinned `muructl`, as after Muru is
  upgraded: the helper is stopped and started, and the daemon is
  re-executed where it runs with `muructl daemon upgrade`, its hosts
  and edge serving throughout, or shut down and started where Muru
  refuses that. The site keeps its state, releases, token, ports and
  registration. `just site-down OWNER/NAME`
  forgets the site, stops both and removes the directories. The hub's job for creating a
  `local` site starts nothing: it deploys the hello site through the
  helper, as for any site (section 7.1). Removing one forgets it.

- **Ports:** the daemon and the helper each take a free port on
  127.0.0.1 when the site is first started, kept with the helper's pid in
  the site's directory, so a site keeps its address across restarts.

- **The jobs worker** carries out the deploy, so the hub runs with it
  (`just dev`) for a new site to get its hello site. `just worker` runs
  it on its own beside `just hub`.

- **Deploying a directory from a site's page** is offered only with
  `HUB_DEPLOY_FROM_DISK` (section 15.2), which stands for a developer's
  machine: the directory is one of the hub's own machine, so anywhere
  else it would hand a member every directory the hub can read. `just
  deploy` does the same from the command line.

- **Deploys** go through the helper's `Sources` service and the admin
  API exactly as in a pod, since the helper and the daemon share the
  site directory and the user.

- **Tracing:** the hub exports to the viewer on the laptop (section
  14.4). The jobs worker and the helpers are to export there too, so that
  one viewer shows an upload, its job and the helper's calls together;
  section 14 says what is left before they do.

The same arrangement runs on Linux, which lets CI test the helper
against a real daemon with no cluster: the test suite starts a daemon
and the helper under `muructl run`, calls the helper as the hub does,
and takes a site from registration through the hello site to a deploy of
a directory.

### 15.3.1 The packages

One uv workspace holds the hub at the root and the packages it shares
with the helper: `packages/stubs` for the generated gRPC stubs and
`helper` for the site helper, so one environment runs the hub, the
helper and the tests. The hello site in `hello/` is not a member: it is a
project of its own, as a site's code is, with its own `uv.lock`.

The stubs are generated with their modules beneath
`muruhosting_stubs`, so that `muru.admin.v1` never meets Muru's own
`muru` package in a worker. The `.proto` file of the pinned release is
kept beside them, so an upgrade of Muru shows what changed in the API.

### 15.3.2 Example projects

`examples/` holds projects to deploy to a site while working on the hub:
`flask-guestbook` (WSGI, with SQLite in the site's data directory, static
files and three declared commands) and `fastapi-ticker` (ASGI, with a
response that stays open and one declared command). Each is a project of
its own with its own `uv.lock`, outside the workspace, so a site's daemon
builds and serves it as it would anyone's code. Both have a page that
fails and a page that is slow, for trying a canary's gates. They are
linted with the rest of the repository but not type-checked, since their
dependencies are not the hub's.

## 15.4 Sites in Kind

The hub on a laptop manages sites in a local Kind cluster that already
has an ingress controller installed, mapped to the host's ports as Kind's
ingress guide describes.

- **The cluster:** the hub uses the kubeconfig's current context, or the
  context its settings name, so it never acts on a cluster by accident; a
  context that is not a Kind cluster's is refused unless the settings say
  otherwise.

- **Images:** the site runtime and helper images are built locally and
  loaded with `kind load docker-image`, with `imagePullPolicy:
  IfNotPresent`.

- **Hostnames:** `HOSTING_DOMAIN` is a wildcard name that resolves to the
  host, such as `127-0-0-1.nip.io`, so a site answers at
  `NAME-OWNER.127-0-0-1.nip.io` through the ingress controller. Sites are
  served over HTTP in development; with cert-manager in the cluster and a
  self-signed issuer named in the settings, over HTTPS.

- **Storage:** the access mode of the claims is a setting.
  ReadWriteOncePod needs a CSI driver, which Kind's default storage class
  may not be, so development uses ReadWriteOnce.

- **Network policies** are applied as in a deployment, and enforced only
  if the cluster's network plugin enforces them.

- **Ingress class:** the class of the cluster's ingress controller is a
  setting, so the hub works with whichever controller is installed.

- **What this phase checks:** that a site's objects are applied, updated
  and removed as section 6 describes, that its pod becomes ready with the
  helper healthy, and that its hostname reaches the daemon through the
  ingress, which answers 503 until a release serves.

- **The helper is not reached.** A hub outside the cluster cannot reach
  a helper's Service, and the hub has no code for doing so. In this
  phase a development setting ends the creating job once the pod is
  ready, before the hello site's deploy, which phase 3 checks.

## 15.5 The hub in Kind

- **Image:** the hub built with `muructl build --deployment` and loaded
  with `kind load docker-image`, deployed as section 2.4 describes, with
  its migration Job.

- **Database:** a single Postgres pod in the hub's namespace, from the
  development manifests, without a backup.

- **Address:** the hub answers at `hub.127-0-0-1.nip.io` through the
  ingress controller, which is the address the command line tool is
  given.

- **Tracing:** the viewer Deployment of section 14.4, reached with
  `kubectl port-forward`.

## 15.6 Development commands

The commands for running the hub, the worker, local sites, the viewer
and the Kind images are recipes in the `justfile`, added as the code
they run is.

## 15.7 Reaching a local hub from CI

A workflow on GitHub's runners deploys by calling the hub (section 8.5),
so trying that path needs a hub on a laptop, or in Kind, to be reachable
from the internet for a while.

- **A Cloudflare Tunnel** carries requests to the hub: `cloudflared`
  connects out from the laptop, so no port is opened. A quick tunnel
  gives a throwaway name with no account, which is enough to try a
  workflow.

- **Muru is to run the tunnel** as a listener that dials out
  (muruhq/muru#481), started and stopped with the hub's run and trusted
  as the only source of the forwarded host. Until it does, `cloudflared`
  is run by hand against the run's port.

- **The hub is told its public address** (`HUB_PUBLIC_URL`), since the
  audience of a workflow's token is checked against it, and the name is
  added to the hosts Django allows.

- **Everything else is tested without it.** The checks on a workflow's
  token take the issuer and its keys from settings, and the tests sign
  tokens with a key of their own.

## 15.8 The command line tool

The tool (section 16) is a Rust project in `cli/`, built and tested with
Cargo. `just cli-check` runs rustfmt, clippy and its tests, as a job of
its own does in CI; they are apart from `just lint`, which needs no Rust.
`just cli ARGS` runs the tool as built from the checkout, and `just
cli-install` puts it on the path under both its names.

- **Against a real hub.** Its tests run it against a hub under the test
  suite's own server, with a local site behind it where a deploy is
  followed to the end, as the helper's tests use a real daemon.

- **Against the API's description.** The hub serves a description of its
  API (section 2.6), and the tool's requests and the answers it expects
  are checked against it, so a change to one that breaks the other fails
  a test.

- **`just deploy` uses it** (section 15.2), so the development path is
  the one a member uses.

What is built:

- **Its own parts** have unit tests in `cli/`: the project's settings,
  what it reads of `muructl`'s answers, and what it writes.

- **Against a hub,** `tests/test_cli.py` builds the tool and runs it
  against the hub on pytest-django's live server, with the stand-in for
  a site's helper behind it: signing in with a token and through the
  hub's page, linking a project, a deploy checked, packed, uploaded and
  followed, what its exit status says, and the commands that operate a
  site. Django's own server cannot stream, so there the tool follows a
  deploy by asking.

- **Against the description:** every call the hub's API receives in
  those tests, with its method, its path, the names in its query and the
  keys of its JSON body, is looked for in the description the hub
  serves, and one that is not there fails the test that made it. What
  the tool reads of an answer is checked by what it then prints.

- **The whole chain,** in `tests/test_cli_under_muru.py`: the hub and
  its jobs worker under `muructl run`, with a database file of their
  own, a real daemon and helper, and the tool deploying a project that
  the site then serves. A hub under Muru streams, so this is where the
  tool follows a deploy's stream and a site's events.

- **In CI** the `test` and `test-postgres` jobs build the tool before
  the tests. On a machine with no Rust those tests are skipped.
