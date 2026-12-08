# 4. The site helper

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

The site helper is a small Python gRPC service in each site pod of stage
0, hosted by `muructl serve` as a grpcio servicer. It stands in for the
admin listener that Muru's split controller will have (section 12), and
is removed when that arrives.

## 4.1 The admin API proxy

Each call to `muru.admin.v1` is checked for the hub's bearer token and
against an allowlist, then forwarded to the admin socket unchanged,
streams included, and the answer is returned unchanged. A call whose
requests stream, a source's upload, is checked before any of its stream
is read.

- The allowlist is what the hub may ever do. Which person may do what is
  the hub's check (section 5), not the helper's.

- The proxy is generic over the service's descriptor, so a new Muru call
  needs only an allowlist entry.

- The stubs come from the `.proto` files of the pinned Muru release,
  which its `muructl proto export` writes out.

## 4.2 The allowlist

| Kind | Calls |
| --- | --- |
| Reading | GetStatus, Probe, ListProcesses, ListApps, GetApp, GetAppData, ListReleases, GetRelease, WaitRelease, ListRollouts, GetRollout, GetScaleStatus, ApplicationUrls, ListEvents, WatchEvents, ListHosts, ListRoutes, ListUpstreams, DiffConfig, ExportConfig, TailLogs, ListLogs, GetMetrics, ListWebSockets, ListOverlays, PreviewOverlay, ListCommands, ListCommandRuns, GetCommandRun, TailCommandRun, ListConditions, ListStoredSources, ListSecrets for an application's secrets only |
| Changing | StoreSource, PlanDeploy, Deploy, Rollback, DrainRelease, PromoteRelease, PruneReleases, RemoveRelease, StartRollout, PauseRollout, ResumeRollout, PromoteRollout, AbortRollout, SetScale, SetMaintenance, ControlOverlay, ApplyConfig, RunCommand for declared commands only, StopCommandRun, RestartRelease, CancelRestart, Debug for status, stacks and tasks only, SetSecret and RemoveSecret for a secret named by its application and name only, PreviewRelease, which is listed here since it can give a release a new preview secret |
| Refused | Shutdown, UpgradeDaemon, ReloadConfig, RemoveApp, DashboardLogin, cache and log file maintenance, the development request records, RunCommand with `argv` (one-off code), Debug restart (one worker; RestartRelease is the hub's restart), inspect and memory, SetAppSettings (an application the hub's document declares is changed by applying the document), a secret named by its store and key, and any call not listed above |

A refused call is answered `PERMISSION_DENIED` with the reason, and never
reaches the daemon. A call a later Muru release adds is refused until it
is listed.

## 4.3 Sources

Removed. The helper had a service of its own, `muruhosting.site.v1.Sources`,
that unpacked a release's code into a directory the daemon could deploy,
while Muru's admin API had no way to take it. The daemon now stores a
release's source itself, through the proxied `StoreSource`
(ADR 0003, section 8.1, muruhq/muru#865). The section's
number is kept, since issues name it.

## 4.4 Health

- `muructl serve`'s own `/livez` and `/readyz` for the helper's process.

- The hub knows the daemon is up by asking the proxied `GetStatus`,
  which answers only while the admin socket does. Muru's edge answers
  the standard gRPC health service for a release itself, serving while
  the release has workers, and a release cannot add to that answer
  (muruhq/muru#864), so the helper has no health service of its own.

## 4.5 Between the hub and the helper

- TLS with a certificate from the cluster's issuer (cert-manager), and
  the token as a bearer credential on every call.

- The helper's own settings are the admin socket's path and the token
  (or a file holding it), from the environment.
  Where it listens, and TLS, are Muru's: the listener of `muructl serve`
  in a pod, and `muructl run --port` on a laptop.

- A NetworkPolicy admits the helper's port from the hub's namespace only.

- The hub calls in over the cluster network. A connection from each site
  out to the hub, as muruhq/muru#549 discusses for many instances, is an
  option for later.
