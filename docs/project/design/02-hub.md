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
  `TailLogs` and `WatchEvents` with gRPC's asyncio client and sends each
  log line and event as it comes, the last hundred lines and thirty
  events first. The log is followed afresh when traffic moves to another
  release. A run of a command has a stream of its own, of
  `TailCommandRun`, which ends when the run does.

- The rest of a site's page (its state, releases, rollout, deploys,
  commands, runs and activity) is the hub's own rendering, and the page
  asks the hub for that part again whenever the stream carries a new
  event, and every two seconds while a deploy is under way, since a
  deploy's early steps are the hub's and make no event at the site. It
  does not ask while the page is hidden or the person is selecting text
  or has the keyboard in that part.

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

- **An upload is a plain request body,** streamed to the hub's data
  directory and never held in memory, with its SHA-256 given and
  checked. A size limit is a setting, and an archive already held is not
  stored twice.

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
