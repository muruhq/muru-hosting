# 2. The hub

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

The hub is a Django project in its own namespace, served by `muructl
serve` from an image built with `muructl build --deployment`.

## 2.1 Web

- Pages for members, group leads and admins, the API the command line
  tool and CI use (section 2.6) and the MCP server (section 10).

- Live views (events, logs, a rollout's progress, a command's output) are
  streamed to the browser from the helper's gRPC streams. A WSGI view
  hands the request to an ASGI application on the worker's loop (Muru's
  handoff), which serves it as Server-Sent Events or a WebSocket, so a
  long stream holds no WSGI thread.

- A site's page opens one stream, Server-Sent Events from
  `sites/OWNER/NAME/stream/`. The view checks that the person may see the
  site, puts the site's helper address and token in the ASGI scope's
  state and hands the request on; the ASGI application follows
  `TailLogs` and `WatchEvents` with gRPC's asyncio client and sends the
  log and each event as it comes, the last hundred lines and thirty
  events first. The log is followed afresh when traffic moves to another
  release. A run of a command has a stream of its own, of
  `TailCommandRun`, which ends when the run does.

- A page is sent the log as a sample it can keep up with, since a site
  under load writes thousands of lines a second and a page shows a few
  hundred. The lines that arrive in a quarter of a second go as one
  `log` event, and of more than two hundred of them only the newest,
  after a `log-skipped` event that says how many were left out, which
  the page shows in the log where they would have been. While the
  browser is behind, the lines are kept back and counted the same way.
  The page keeps the last five hundred lines and writes them to the
  panel at most once a frame.

- The stream is open only while the page is shown. A browser allows six
  or so HTTP/1.1 connections to one host and a stream holds one, so
  pages left in background tabs would leave none for the hub's other
  pages. A page closes its stream when it is hidden, and when it is
  shown again opens it, which sends the log and events afresh, and asks
  the hub for the rest of the page.

- The rest of a site's page (its state, releases, rollout, deploys,
  commands, runs and activity) is the hub's own rendering, and the page
  asks the hub for that part again whenever the stream carries a new
  event, and every two seconds while a deploy is under way, since a
  deploy's early steps are the hub's and make no event at the site. It
  does not ask while the page is hidden or the person is selecting text
  or has the keyboard in that part.

- The form that deploys to a site, and beneath it the form that sets
  the site's deploy policy, are on the site's page below its actions
  and any rollout and above its releases, where someone operating the
  site looks for them. What refreshes is the two parts either side of
  them, so what is typed into them stays.

- The Deploys table says how each deploy ended, in words for what
  happened and not for where its release is now: a deploy that moved
  traffic to its release "went live", and stays so after a later
  release takes over. The deploy whose release serves now is marked
  `serving`, as the release is in the Releases table.

- Where the hub is not served by Muru, as under Django's test client,
  the stream's view answers 501. The page then shows the log and events
  it was loaded with and asks for the rest every ten seconds.

- Forms a person types into (a canary's steps, a command's inputs) are
  pages of their own, so that nothing typed is lost to a refresh.

- An action is a form posted to a view that takes it through the service
  layer (section 10.1) and shows the page again with what came of it.
  Those that change what visitors get ask for confirmation first.

## 2.2 Data

- **Database:** Postgres in a deployment. The hub serves many people,
  the migration Job of section 2.4 needs a database a second pod can
  reach, and Postgres gives the job queue `SKIP LOCKED`. On a laptop the
  hub uses SQLite (section 15.2).

- **Data directory:** `muructl serve --data-dir` on a volume, for source
  archives uploaded to the hub before they are sent to a site, and the
  hello site's built archive (section 7.2).

## 2.3 Jobs

Django's tasks framework (`django.tasks`) with the database backend from
the `django-tasks-db` package. Its `db_worker` command is the hub
project's `jobs` service, so Muru runs it with the same release, settings
and secrets as the web workers and replaces it with them beside a
development run or under a daemon. In Kubernetes the worker is a second
Deployment of the same image, as Muru's Kubernetes guide runs a
background worker, and the web Deployment runs no services
(`MURU_SERVE_SERVICES=none`). Section 14.3 says how it is traced.

- Creating a site, deploying an uploaded archive, adding a domain and
  removing a site are jobs.

- Each job records its steps, so a worker restarted in the middle resumes
  from the last finished one. The slow parts (builds, starts, gates)
  happen in the site's daemon, so a job mostly calls and waits.

- Jobs for one site run one at a time.

## 2.4 Running the hub

- **Image:** the hub's project built with `muructl build --deployment`.

- **Migrations:** a declared `migrate` command, run by a Job from the new
  image before the Deployment moves to it, as Muru's Kubernetes guide
  describes.

- **Secrets:** the Django secret key and the database password, from
  Kubernetes Secrets given as environment variables. The hub holds no
  credential for GitHub.

- **Replicas:** the web Deployment can run several replicas, since its
  state is in Postgres; the jobs worker runs one.

## 2.5 Kubernetes rights

- The jobs worker's ServiceAccount is the only one in the system with
  cluster rights: namespaces and, within site namespaces, Deployments,
  Services, Ingresses, PersistentVolumeClaims, NetworkPolicies,
  ResourceQuotas, LimitRanges, Secrets, ConfigMaps and cert-manager
  Certificates.

- The web Deployment's ServiceAccount has none. It shows pod status from
  the jobs' records, or through a read-only role if that proves too slow
  (section 13).

## 2.6 The API

The hub's actions over HTTP, for the command line tool (section 16), CI
and anything else a member writes. It is JSON over HTTPS beneath
`/api/v1/`, with a token (section 5.9) in the `Authorization` header.

- **Each call goes through the service layer** of section 10.1, as a
  page's action does: the role is checked, the action is carried out and
  the audit entry says that it came through the API and with which
  token. The API can do nothing a page cannot.

- **What it offers:**

  - who the token is, and the sites it can see;

  - a site's state, its releases and their metadata, and its settings
    as a deploy would use them;

  - uploading a source archive and starting a deploy of it (section
    8.3), a deploy's state, and its steps as a stream;

  - rollback, promotion, a rollout's control, restart, maintenance, the
    declared commands and their runs;

  - logs and events, as bounded reads and as streams;

  - the exchange of a CI workflow's OIDC token for a deploy token
    (section 8.5).

- **An upload is a plain request body,** which Muru's edge receives
  and stores before the hub sees the request, so that no thread of the
  hub's waits while a large archive arrives. The edge asks the hub first
  with the headers alone, and a caller the hub refuses sends nothing.
  The SHA-256 is given and checked, a size limit is a setting, and an
  archive already held is not stored twice.

- **Streams are Server-Sent Events,** served through Muru's handoff as
  the pages' are (section 2.1), so following a deploy holds no WSGI
  thread.

- **Sites' own objects are Muru's.** A release, an event or a command
  run is given as `muru.admin.v1` gives it, in the JSON form of the
  message, so the tool can print what `muructl` would (section 16.1).

- **The version is in the path,** and the hub serves a description of
  the API, which the tool's tests are checked against.

- **JSON, not gRPC,** although the hub speaks gRPC to helpers: an upload
  is naturally an HTTP body, Django serves it without another server,
  and a workflow can call it with nothing but curl.

### 2.6.1 What is built so far

The calls a deploy needs and the calls that operate a site, in
`hub/api/`. A deploy's:

| Call | Does | A deploy token may |
| --- | --- | --- |
| `GET /api/v1/` | the API's description, an OpenAPI document, with no token | |
| `POST /api/v1/device`, `POST /api/v1/device/token` | ask for a tool to be signed in, and take the token once a person has agreed (section 5.9.1), with no token | |
| `GET /api/v1/whoami` | who the token is and what it reaches | yes |
| `GET /api/v1/sites` | the sites the person sees, as far as the token reaches | no |
| `GET /api/v1/sites/OWNER/NAME` | the hub's record of a site, the person's roles on it, and its releases and rollout as the daemon's own messages | no |
| `GET /api/v1/sites/OWNER/NAME/deploys` | the site's newest deploys | no |
| `POST /api/v1/sites/OWNER/NAME/deploys` | deploy the archive in the body | yes |
| `GET /api/v1/sites/OWNER/NAME/deploys/ID` | how far a deploy has got | yes |
| `GET /api/v1/sites/OWNER/NAME/deploys/ID/stream` | the deploy's steps as Server-Sent Events | yes |
| `GET /api/v1/sites/OWNER/NAME/deploys/ID/log` | the last `lines` of the log of the release the deploy made, which say why one did not start | yes |

A site's, each beneath `/api/v1/sites/OWNER/NAME`, none of which a
deploy token may call:

| Call | Does |
| --- | --- |
| `GET /releases` | the site's releases, newest first, with the serving one and the one before it |
| `POST /releases/RELEASE/promote` | move traffic to a release |
| `POST /preview` | links that show a release to a browser whatever serves, and the `Muru-Preview` header that does the same, from JSON with `release` (the site's one held release unless given), `valid_for` in seconds and `new_secret`; the answer is a secret, is not to be cached, and is in no record the hub keeps |
| `POST /rollback` | move traffic back to the release before |
| `GET /rollout`, `POST /rollout` | the latest rollout; start a canary of a held release, from JSON with `release`, `steps`, `hold_seconds`, `min_requests` and `capacity` (`own` or `shared`) |
| `POST /rollout/ACTION` | `pause`, `resume`, `promote` or `abort` the rollout |
| `POST /restart`, `POST /restart/cancel` | restart the serving release's workers one at a time, and stop that |
| `POST /maintenance` | the maintenance page on or off, from JSON with `on` |
| `GET /policy`, `POST /policy` | the site's deploy policy; set it from JSON with `traffic` (`asked`, `canary` or `approval`) and `committed_only`, keeping what is left out (section 8.2.1) |
| `POST /deploys/ID/approve`, `POST /deploys/ID/decline` | let a deploy that waits for approval go on, or turn it down and stop its release |
| `GET /settings` | the site's own environment variables, its secrets with whether each has a value and never the value, and the Muru the site runs; for those who may change the site (section 8.7) |
| `POST /env` | set and remove the site's own environment variables, from JSON with `set`, an object of names and values, and `unset`, a list of names |
| `POST /secrets/NAME`, `POST /secrets/NAME/remove` | give a secret the `value` in the JSON, or remove its value |
| `POST /redeploy` | deploy the serving release's source again; 202 with the deploy, as an upload's |
| `POST /releases/prune` | remove the old releases and unused sources (section 8.6), from JSON with `keep` and `dry_run`; the answer lists what went and the bytes given back |
| `GET /commands` | the commands the serving release declares |
| `POST /commands/COMMAND/runs` | run one, with its `inputs` as JSON; 202 with the run's id and where to follow it |
| `GET /runs`, `GET /runs/RUN` | the runs the daemon keeps; one run with the last `lines` it wrote |
| `POST /runs/RUN/stop`, `GET /runs/RUN/stream` | stop a run; what it writes as Server-Sent Events until it ends |
| `GET /logs`, `GET /logs/stream` | the last `lines` of the serving release's log; the log as Server-Sent Events |
| `GET /events`, `GET /events/stream` | the daemon's `last` events, oldest first; its events as Server-Sent Events |

- **An action answers with a sentence,** `{"message": ...}`, the one a
  page would show for it, and is recorded in the audit log as a page's
  is. A token made read-only is refused every one of them.

- **The daemon's own messages are passed on** as protobuf's JSON gives
  them, with the admin API's field names: a release, a rollout, a
  command, a run, an event. A 64-bit number is therefore text, as that
  form has it.

- **A site whose daemon does not answer** is 502 with the code
  `site-unreachable`, so that a caller can tell it from a refusal of
  what it asked.

- **The log and event streams** are the site page's feed (section 2.1)
  asked for one half of it: `log` events for the log, going on with the
  next release's when traffic moves, or `event` events whose data is the
  daemon's message. A follower of the log is sent every line, one to an
  event, not the sample a page is sent. A run's stream is the one its
  page follows.

- **An upload** is a tar archive as the request's body, plain as
  `muructl source pack` writes one or gzipped, with its
  `sha256` in the query and, optionally, `commit`, `ref`, `dirty`,
  `description`, and how its traffic moves: `strategy` (`switch`, `hold`
  or `canary`, with `steps`, `step_hold`, `min_requests` and `capacity` for a
  canary; `hold=true` is the short form of the second) and
  `before_traffic`, given once for each declared command to run with the
  release before it takes traffic (section 8.3.1).

  A `[[tool.muru.requests]]` rule in the hub's project has Muru's edge
  receive the body of a `POST` to the path, with `upload = "raw"`,
  `precheck = true` and `hash = ["sha256"]`. The edge sends the view the
  request's headers alone first (`muru.uploads.is_precheck`), and the
  view admits the caller and checks everything the query asks for: a
  refusal is the caller's answer and the body is never read, and an
  answer of 200 lets the edge read it. A body with a `Content-Length`
  beyond `HUB_MAX_ARCHIVE_BYTES` (100MB by default) is answered 413 then
  too. A body may be sent compressed, with a `Content-Encoding` of
  `gzip`, `zstd` or `br`: the rule's `request_encoding = "decode"` has
  the edge decode it, holding what was sent and what it decodes to
  within the rule's limit, so the file and its SHA-256 are the decoded
  archive's and the digest in the query is the tar file's however it
  travelled. Any other coding is answered 415 by the edge. The edge
  stores the body as one file with its SHA-256 and sends
  the request again with the file (`muru.uploads.files`), and the view
  admits the caller again and keeps the file in the hub's data
  directory, linked into place where it can be. It is refused, leaving
  nothing, when it is neither form, when its digest is not the one
  given, and beyond the limit. A request without the file, as when the
  hub runs without Muru, is refused. One that came gzipped goes to the
  site as the tar file inside it, since the daemon takes a plain tar
  file (section 8.1).

  The rule raises Muru's limit on the body for this path alone, to
  100MB, the default of the hub's own limit, and every other path keeps
  Muru's default. A larger `HUB_MAX_ARCHIVE_BYTES` needs the rule raised
  with it, and Muru's cap on what a request may ask for. The
  request's deadline starts once the body has arrived, so a large
  archive on a slow link needs no longer one. The answer is 202 with the
  deploy, where to ask for it and where to follow it.

- **Following a deploy** reads the hub's record of it, since its early
  steps are the hub's and make no event at the site: a `deploy` event
  each time its state, step, release or message changes, then
  `finished`. The
  view hands the request to an ASGI application (Muru's handoff), and
  answers 501 where the hub cannot, when the caller asks for the deploy
  instead.

- **A refusal** is JSON with a code and a sentence: 401 with no token
  that works, 403 where the caller has no right, 404 for a site they may
  not see, 400 for what they gave. A signed-in browser's session is not
  a token, and the API takes no cookies.

- **How a call came** is kept for the length of the request
  (`hub/hosting/callers.py`), so the service layer narrows by the token
  and the audit entry names it without each view passing it on.

- **The description** is written from a table kept beside the views,
  and a test fails when a route and the table differ.

Not built: the limits that apply to a site among its settings, which
the admin API does not give (#86), the exchange of a CI workflow's token
(#13).
