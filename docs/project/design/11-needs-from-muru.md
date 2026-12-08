# 11. What the design needs from Muru

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

This section is the list of what the design takes from Muru, and of what
Muru lacks. It is kept current: a gap found in the work is added here and
filed in Muru's tracker in the same change, and an entry is updated when
Muru closes it. The pinned Muru release is 0.1.0a43.

## 11.1 Muru issues the design builds on

| Muru issue | What it gives | Used in |
| --- | --- | --- |
| [muruhq/muru#871](https://github.com/muruhq/muru/issues/871) | a rolling restart as one admin API call, `RestartRelease` (in 0.1.0a37) | restarting a site's workers (section 8.4) |
| [muruhq/muru#866](https://github.com/muruhq/muru/issues/866) | release metadata kept with each release (in 0.1.0a36) | where a release's code came from (section 8.3) |
| [muruhq/muru#858](https://github.com/muruhq/muru/issues/858) | `muructl proto export`, the admin API's `.proto` files of the installed release (in 0.1.0a36) | the stubs (section 4.1) |
| [muruhq/muru#1145](https://github.com/muruhq/muru/issues/1145) | external commands: `muructl NAME` runs `muructl-NAME`, told which `muructl` ran it, and a place for such a command's settings (in 0.1.0a40) | the command line tool as `muructl hosting` (section 16.2) |
| [muruhq/muru#1146](https://github.com/muruhq/muru/issues/1146) | `muructl project show --json` and `muructl check --json`, with no daemon (in 0.1.0a40) | the tool reading and checking a project before an upload (section 16.5) |
| [muruhq/muru#1147](https://github.com/muruhq/muru/issues/1147) | `muructl source pack`: a project's source as a reproducible tar file, with its digest and git state (in 0.1.0a40) | the archive the tool uploads (section 16.5) |
| [muruhq/muru#865](https://github.com/muruhq/muru/issues/865) | `StoreSource`: the daemon stores a source archive, deploys it by its digest and removes it with the last release made from it (in 0.1.0a42) | a release's code reaching the site (section 8.1) |
| [muruhq/muru#1151](https://github.com/muruhq/muru/issues/1151), [muruhq/muru#1154](https://github.com/muruhq/muru/issues/1154) | an application's own request settings for some of its paths, `[[tool.muru.requests]]`, an upload received by the edge among them, under `muructl run`, `muructl serve` and the daemon (in 0.1.0a41) | the API's upload of a source archive (section 2.6.1) |
| [muruhq/muru#1153](https://github.com/muruhq/muru/issues/1153) | the operator's limits as caps a release's own settings cannot pass, and the plan of a deploy listing what they lower (in 0.1.0a41) | a site's caps on a request (sections 3.2 and 8.3.1) |
| [muruhq/muru#1157](https://github.com/muruhq/muru/issues/1157) | `keep_releases`: the daemon removes an application's older releases itself as a release takes the traffic (in 0.1.0a42) | a site's old releases (section 8.6) |
| [muruhq/muru#153](https://github.com/muruhq/muru/issues/153) | a request body sent with a `Content-Encoding` decoded by the edge, `request_encoding = "decode"`, an upload stored and hashed as decoded (in 0.1.0a43) | a source archive compressed on its way to the hub (sections 2.6.1 and 16.5) |
| [muruhq/muru#1185](https://github.com/muruhq/muru/issues/1185), [muruhq/muru#1228](https://github.com/muruhq/muru/issues/1228) | a project names the secrets it needs and the daemon's file binds them to a store; `SetSecret`, `RemoveSecret` and `ListSecrets` for a file store the daemon may write (in 0.1.0a43) | a site's own secrets, set through the hub (section 8.7) |
| [muruhq/muru#146](https://github.com/muruhq/muru/issues/146) | the admin API over TCP with tokens and roles | stage 1: replaces the helper's proxy |
| [muruhq/muru#148](https://github.com/muruhq/muru/issues/148) | the controller split from where the processes run | stage 1: the supervisor in the site's container |
| [muruhq/muru#187](https://github.com/muruhq/muru/issues/187) | an admin API client and access model for applications | the shared access model, and a published client in place of this repository's stubs |
| [muruhq/muru#549](https://github.com/muruhq/muru/issues/549) | a separate admin UI for production systems | this repository is one, for hosting |
| [muruhq/muru#90](https://github.com/muruhq/muru/issues/90) | the audit log | the principal behind each change, beside the hub's own log |
| [muruhq/muru#321](https://github.com/muruhq/muru/issues/321) | rollouts whose capacity follows traffic, `capacity = "shared"` on a canary (in 0.1.0a37) | canaries inside a site's memory limit (section 8.4) |
| [muruhq/muru#133](https://github.com/muruhq/muru/issues/133) | ACME certificates in the edge | custom domains with TLS in the pod (section 9.2) |
| [muruhq/muru#856](https://github.com/muruhq/muru/issues/856) | gRPC entry points traced, joining the caller's trace (in 0.1.0a38) | the helper's RPCs in the hub's traces, once the helper is traced (section 14.5) |
| [muruhq/muru#857](https://github.com/muruhq/muru/issues/857) | admin API calls joining the caller's trace, with the controller's work as spans | a deploy's trace through the daemon (section 14.5) |
| [muruhq/muru#488](https://github.com/muruhq/muru/issues/488), [muruhq/muru#490](https://github.com/muruhq/muru/issues/490) | application services: a project's long-running processes, run with its release, and under `muructl run` (in 0.1.0a38) | the jobs worker as the hub's `jobs` service (sections 2.3 and 14.3) |
| [muruhq/muru#869](https://github.com/muruhq/muru/issues/869) | on macOS, a worker surviving its first proxy lookup when the host imported `grpc`; documented in 0.1.0a39, not fixed | a traced helper on a laptop (section 14.5) |
| [muruhq/muru#481](https://github.com/muruhq/muru/issues/481) | the edge reached through a Cloudflare Tunnel, a listener that dials out | a hub on a laptop reached by a CI workflow (section 15.7) |
| [muruhq/muru#639](https://github.com/muruhq/muru/issues/639) | the edge forwarding W3C trace context | a page's trace starting at the edge |
| [muruhq/muru#135](https://github.com/muruhq/muru/issues/135) | edge spans, deploys and rollouts exported over OTLP | the edge's and the controller's time in a trace |
| [muruhq/muru#136](https://github.com/muruhq/muru/issues/136), [muruhq/muru#137](https://github.com/muruhq/muru/issues/137) | Muru's metrics and events over OTLP | metrics and events beside the traces, and for hosted sites (section 14.6) |

## 11.2 Gaps found so far

Each is filed in Muru's tracker when the work reaches it. Each one that
the code works around also has an issue in this repository with the
`workaround` label, which says where the workaround is and what to change
once Muru closes the gap.

Items 1, 2, 3, 7 to 11 and 14 to 24 are closed, and say what
replaced them;
their numbers are kept, since issues here name them.

1. **Deploying from an uploaded archive through the admin API.**
   Closed: the hub stores a release's source with `StoreSource` and
   deploys it by its digest, and the helper's `Sources` service is gone
   (sections 4.3 and 8.1, ADR 0003,
   [muruhq/muru#865](https://github.com/muruhq/muru/issues/865)).

2. **Release metadata.** Closed: `DeployRequest` and `Release` carry
   `metadata`, which the hub fills from its deploy (section 8.3).
   [muruhq/muru#866](https://github.com/muruhq/muru/issues/866).

3. **The admin socket's path is not given to releases.** Closed in the
   documentation: `muructl daemon status --json`, given a daemon's
   location flags, says where its socket is, which the script for a
   local site uses. The helper keeps the path as a setting by design,
   since it runs beside the daemon, not under it, and in a pod the path
   is where its container mounts the run directory (section 15.3).
   Giving a release the path is left to muruhq/muru#187.
   [muruhq/muru#867](https://github.com/muruhq/muru/issues/867).

4. **No idempotency keys on changing calls,** which Muru's own design
   calls for. A hub job that times out on a promote or a rollback cannot
   safely retry it.

5. **No principal on whose behalf a call is made,** for Muru's events and
   audit log. muruhq/muru#90 and muruhq/muru#187 have an application as
   the principal, not a person behind it.

6. **No guide for the daemon in a Kubernetes pod:** probes for the
   daemon's container, the shutdown budget against the grace period,
   volumes and a non-root daemon. Muru's Kubernetes guide covers `muructl
   serve` alone.

7. **The `.proto` files of a release are not published.** Closed:
   `muructl proto export` writes them out, `just stubs` takes them from
   the pinned `muructl`, and a test checks them with `muructl proto
   status` ([muruhq/muru#858](https://github.com/muruhq/muru/issues/858)).

8. **A project's command run on its own ignores the run table's
   `data_dir`.** Closed: `just migrate` runs the declared command
   ([muruhq/muru#859](https://github.com/muruhq/muru/issues/859)).

9. **The run table does not take `tracing` or `import_report`.**
   Closed: the hub's run table turns on both, `tracing` (section 14.1,
   [muruhq/muru#860](https://github.com/muruhq/muru/issues/860)) and
   `import_report` (section 14.7,
   [muruhq/muru#1144](https://github.com/muruhq/muru/issues/1144)).

10. **A deploy takes the previous release's static entries when its source
    has none.** Closed: a release takes nothing from the one before it,
    and `fresh` is gone (section 7.1,
    [muruhq/muru#861](https://github.com/muruhq/muru/issues/861)).

11. **The daemon's configuration file accepts an application's table and
    ignores it.** Closed: the daemon's file refuses one, and applying the
    table with `ApplyConfig`, as the hub does, is the way (section 3.2,
    [muruhq/muru#862](https://github.com/muruhq/muru/issues/862)).

12. **A grpcio client on the admin socket is reset unless it sets an
    authority**
    ([muruhq/muru#863](https://github.com/muruhq/muru/issues/863)). The
    helper names one.

13. **A gRPC release cannot add to the health the edge answers for it**
    ([muruhq/muru#864](https://github.com/muruhq/muru/issues/864)), so
    the helper has no health service and the hub asks `GetStatus`
    (section 4.4).

14. **`ListEvents` cannot be asked for the newest events.** Closed:
    `ListEventsRequest` and `WatchEventsRequest` take `last`, which the
    site's page uses
    ([muruhq/muru#870](https://github.com/muruhq/muru/issues/870), done
    by muruhq/muru#1119).

15. **A rolling restart is not one call.** Closed: the hub calls
    `RestartRelease` (section 8.4,
    [muruhq/muru#871](https://github.com/muruhq/muru/issues/871)).

16. **`muructl` runs no external subcommands.** Closed: `muructl
    hosting` runs the tool, installed as `muructl-hosting` (section
    16.2), and Muru names where such a command keeps a project's
    settings, which is where the tool kept them (section 16.3,
    [muruhq/muru#1145](https://github.com/muruhq/muru/issues/1145)).

17. **A project's settings and `muructl check`'s findings are text
    only.** Closed: the tool reads `muructl project show --json` and
    `muructl check --json` before it uploads (section 16.5,
    [muruhq/muru#1146](https://github.com/muruhq/muru/issues/1146)).

18. **Nothing says what a project's source archive holds, and nothing
    makes one.** Closed: the tool uploads what `muructl source pack`
    writes, and packs nothing itself (section 16.5,
    [muruhq/muru#1147](https://github.com/muruhq/muru/issues/1147)).

19. **An application under `muructl serve` or `muructl run` cannot have
    the edge receive its uploads.** Closed in 0.1.0a41: a
    `[[tool.muru.requests]]` rule in the hub's project has the edge
    receive a source archive sent to the API, asking the hub first, and
    raises the limit on a body for that path alone (section 2.6.1,
    [muruhq/muru#1151](https://github.com/muruhq/muru/issues/1151),
    [muruhq/muru#1154](https://github.com/muruhq/muru/issues/1154)).

20. **A node's limits on a request are defaults a release can exceed.**
    Closed in 0.1.0a41: the operator's limits are caps a release's own
    settings cannot pass. The site's daemon configuration sets them in
    its `[limits]` table, and the plan of a deploy says which of the
    project's limits they lower (sections 3.2 and 8.3.1,
    [muruhq/muru#1153](https://github.com/muruhq/muru/issues/1153)).

21. **`muructl check` given a relative project directory does not find
    the project's own modules.** Closed in 0.1.0a41. The tool still
    names a project to `muructl` by its whole path, for its messages and
    for an older `muructl` (section 16.8,
    [muruhq/muru#1156](https://github.com/muruhq/muru/issues/1156)).

22. **The daemon keeps every release until it is asked to prune.**
    Closed: the site's daemon configuration sets `keep_releases`, and
    the daemon removes the older releases each time a release takes
    the traffic (section 8.6,
    [muruhq/muru#1157](https://github.com/muruhq/muru/issues/1157)).

23. **The edge stores an upload sent with `Content-Encoding` as it
    arrived.** Closed in 0.1.0a43: the hub's upload rule sets
    `request_encoding = "decode"`, so the edge decodes a `gzip`, `zstd`
    or `br` body within the body limit, as sent and as decoded, and
    stores and hashes the decoded file. The tool gzips a source archive
    on its way to the hub, and the digest stays the tar file's
    (sections 2.6.1 and 16.5,
    [muruhq/muru#153](https://github.com/muruhq/muru/issues/153)).

24. **Nothing in the admin API writes a secret's value.** Closed in
    0.1.0a43: a project names each secret it reads, the site's daemon
    binds every name to a file store of its own that it may write, and
    the hub sets, removes and lists a site's secrets by the application
    and the secret's name (section 8.7, ADR 0004,
    [muruhq/muru#1228](https://github.com/muruhq/muru/issues/1228),
    [muruhq/muru#1185](https://github.com/muruhq/muru/issues/1185)).

25. **The admin API does not give the daemon's `[limits]`.** A site's
    settings through the hub's API leave out the caps that apply, and
    `deploy --dry-run` cannot say which of a project's limits they
    would lower, since a plan names a cap only when a stored source
    exceeds it (sections 2.6.1 and 16.5,
    [muruhq/muru#1255](https://github.com/muruhq/muru/issues/1255);
    #86 here).

## 11.3 Needed for stage 1

Beyond muruhq/muru#146 and muruhq/muru#148, stage 1 (section 12) needs of
Muru:

- the state directory split into a part the controller alone holds and a
  part shared with the site's container;

- relays writing log files in the controller's container from pipes
  passed across from the site's container;

- the worker protocol hardened as an input from workers the site
  controls, with fuzzing, since the edge reads it in a trusted container;

- environment builds run through the supervisor, never in the
  controller's container, since a build backend runs the site's code;

- pruning of the build cache by policy, since a hosted site cannot be
  pruned by hand; releases, with their environments, are pruned by the
  daemon's `keep_releases` (item 22 of section 11.2);

- a guide and manifests for a site of this shape, and its Compose
  equivalent for development.
