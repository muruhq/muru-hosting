# 14. Tracing and observability

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

The hub's web application is traced with
[wrapture](https://wrapture.readthedocs.io), through Muru's tracing
setting, and exports its traces over OTLP. The jobs worker and the site
helpers are not traced yet (sections 14.3 and 14.5). This serves
three ends: visibility while the hub is developed, dogfooding wrapture,
and finding what Muru must add for a trace to run through the edge, the
helper and the daemon (section 14.5).

## 14.1 Tracing the hub's web application

- Tracing is wanted for every development run, and in a deployment only
  where something receives the traces. The hub's run table,
  `[tool.muru.run]`, turns it on for every `muructl run`, and the
  committed application settings leave it off. A deployment that has a
  receiver turns it on with a settings file mounted from a ConfigMap,
  Muru's way of changing a container's settings without a new image.

- In a development run the first receiver is Muru's debug toolbar, which
  the run table turns on: each page's Trace, SQL and Outbound panels show
  the request's tree, its queries and its calls to site helpers, with no
  exporter running. The same spans are exported to the viewer of section
  14.4. While no viewer is listening, the exporter logs each batch it
  could not send; the export cannot be switched off from the environment
  (GrahamDumpleton/wrapture#7).

- The wrapture configuration is a file of its own, `tracing/wrapture.toml`,
  named by the run table's `tracing = { config = ... }`, and by the same
  key of a deployment's settings where tracing is on there:

  - instrumentation for `django`, `sqlite3` and `psycopg` (from
    wrapture-instrumentation-postgresql), `grpc` for the calls to site
    helpers, and the HTTP client the hub uses to fetch a CI issuer's
    signing keys (section 8.5);

  - an `[otel]` table with `service_name = "muru-hosting-hub"` and the
    traces signal, leaving the endpoint to the environment
    (`OTEL_EXPORTER_OTLP_ENDPOINT`), so one file serves every place the
    hub runs.

- Django's instrumentation records each request as the root of its tree
  with its matched route, so `tracing_middleware` stays off for the
  Django entry point. The MCP server's ASGI mount (section 10.1) is not a
  Django view, so its mount has `tracing_middleware = true`.

- lightkube is built on `httpx2`, which the `httpx` instrumentation may
  not cover. The hub's Kubernetes module is the hub's own code, so its
  calls are recorded by section 14.2 whatever the client underneath.

## 14.2 Spans in the hub's own code

For code it owns, wrapture's guidance is to mark the source rather than
configure from outside, so the hub does:

- every action of the service layer (section 10.1) is
  `@wrapture.observed`, with the site, the action and the kind of caller
  (page, API, MCP) as data, so a trace reads in the hub's own
  terms whichever way the action came;

- the functions of the Kubernetes module and of the client for site
  helpers are observed with the category `external`;

- the API's upload is the actions `sites.check_upload`, for the edge's
  precheck, and `sites.deploy_upload`, which marks keeping the archive
  the edge received as a `wrapture.block`.

Data never includes a secret, a token or a source archive's contents: the
client for site helpers records no arguments at all.

The decorator is the hub's own `hub.tracing.observed`, which is
`wrapture.observed` with the function's signature kept for mypy
(GrahamDumpleton/wrapture#6).

### 14.2.1 Streams

The streams of section 2.1 are not traced. They call the helper with
gRPC's asyncio client, which wrapture's `grpc` instrumentation does not
cover, and each lasts as long as a page is open, which a span does not
describe well. The request that opens one is traced up to its handoff.

## 14.3 Tracing the jobs worker

The jobs worker is not traced yet. It is Django's `db_worker` command
from `django-tasks-db`, declared as the hub's `jobs` service, which Muru
runs beside a development run and the hub's release and replaces with
them (section 2.3). Muru's tracing setting is documented for the web
entry points and gRPC, not for a service, and the worker is left
untraced by choice until two things are settled:

- whether the tracing setting reaches a service, or the worker applies
  wrapture's configuration for itself;

- a way to leave out what the worker does between jobs. It asks the
  database for work every second, and each of those queries, outside any
  job, is exported as a trace of its own, which buries the jobs.

The hub's code is ready for it, since a job continues the trace that
enqueued it:

- enqueueing records `wrapture.trace_headers()` with the job;

- running it opens `wrapture.block("job:NAME", joins=headers)`, and each
  step of the job is a block beneath it;

- a job resumed after the worker restarts joins the same trace again.

Once the worker is traced, a deploy reads as one trace: the request
that asked for it, the job, its calls to the helper, and the steps
between. This was seen to work, with the worker
applying wrapture's configuration for itself, before being set aside for
the two reasons above.

## 14.4 Viewing traces

[otel-desktop-viewer](https://github.com/CtrlSpice/otel-desktop-viewer)
receives OTLP and shows traces, metrics and logs in a browser, keeping
them in memory. Nothing is persisted: traces are for visibility during
development and are lost when the viewer stops.

- **Locally:** `just viewer` runs the viewer, installed with Homebrew,
  receiving on `localhost:4318` and showing traces at
  `http://localhost:8000/`. That address is the exporter's default, so
  `just hub` needs nothing in its environment to reach it, and
  `OTEL_EXPORTER_OTLP_ENDPOINT` names another.

- **In Kubernetes:** an optional Deployment in the hub's namespace, one
  replica of the published image at a pinned release tag
  (`ghcr.io/ctrlspice/otel-desktop-viewer`), with a ClusterIP Service for
  OTLP and the interface. The web Deployment and the jobs worker both
  export to it, so an upload's trace and the job it starts are seen
  together, which a sidecar in either Deployment could not give. The
  interface is reached with
  `kubectl -n muru-hosting port-forward svc/otel-viewer 8000:8000`, never
  through an Ingress, since it has no sign-in; a NetworkPolicy admits
  OTLP from the hub's namespace only.

- **Bounding its memory:** the viewer deletes its oldest telemetry when
  its store passes `--db-max-size` (512MB by default in memory), checking
  every 30 seconds. It has no limit by age. The Deployment runs it with
  `--host 0.0.0.0 --open-browser=false --db-max-size 128MB` and a memory
  limit of 512Mi, since the size measured is the store's, not the
  process's, and can overshoot between checks.

## 14.5 What a trace needs from Muru

A full trace of a deploy runs from the upload through the hub and
the jobs worker to the helper, the daemon and the release it starts.
Today it stops at the hub's call to the helper, which is a span of the
hub's and carries the trace's identity in its metadata. Section 11.1
lists the Muru issues:

- the helper is not traced yet, by choice. Muru records each RPC of a
  gRPC release as a request and joins the `traceparent` in the call's
  metadata (muruhq/muru#856), so turning tracing on for the helper is
  what remains, with the next item in the way on a laptop;

- on macOS, a worker of a release that imported `grpc` before forking is
  killed when it first reads the system's proxy settings, which the OTLP
  exporter does (muruhq/muru#869). It ended the helper's worker at its
  first export. Muru documents it, with `preload = "false"` or
  `NO_PROXY` as what avoids it, and has not fixed it. The hub is not
  affected while it imports `grpc` only in its workers, at the first
  request that needs it;

- the daemon's work for an admin call is in no trace (muruhq/muru#857);

- the edge neither forwards trace context nor exports its own spans, so a
  page's time in the edge and its wait for a worker are missing
  (muruhq/muru#639, muruhq/muru#135);

- Muru's metrics and events are not exported over OTLP (muruhq/muru#136,
  muruhq/muru#137).

## 14.6 Telemetry for hosted sites

A site member debugging their own application wants its traces, metrics
and logs too. That is a later aim, and section 13 holds its questions:
where a site's telemetry is collected, how it is kept apart from other
sites', and whether members see it in the hub, through MCP, or in a
viewer of their own.

## 14.7 Imports

The hub's run table turns on Muru's import report, which records what each
import cost as the hub loads. `muructl debug imports`, run from the
checkout while `just hub` serves, prints it, with the modules each worker
loaded on first use since the fork; the debug toolbar's Timing panel shows
the same for one request. `unwrapt` is a dependency for it.

`lazy_imports` is on beside it, so that what the report advises can be
acted on: a module of the hub's own names the imports to defer in its
`__lazy_modules__`, and an entry of `[tool.unwrapt.lazy_modules]` in
`pyproject.toml` defers one in a package the hub depends on. The report
then shows the deferrals in place, and which of them a worker went on to
load.

The report is wanted for development runs alone, since it adds to every
load, so it is set in `[tool.muru.run]` and a deployed hub has none.
`lazy_imports` belongs to the application in every mode, since it changes
how the hub loads.
