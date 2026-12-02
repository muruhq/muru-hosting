# 8. Deploying

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

## 8.1 The GitHub App

One GitHub App, installed on the repositories (or organisations) whose
code is deployed, covers sign-in, webhooks, fetching code and reporting
back:

- permissions: contents read, metadata read, deployments write, members
  read (for the sign-in rules of section 5.1);

- events: `push`, `workflow_run`, `installation`,
  `installation_repositories`;

- user authorisation, for sign-in.

## 8.2 Triggers

A site's trigger is one of:

- **push:** a push to the site's branch deploys its head commit.

- **after CI:** a `workflow_run` that completed with success on the
  site's branch, for a workflow the site names, deploys that run's
  commit.

- **from Actions:** a workflow step calls the hub's API with its GitHub
  Actions OIDC token, whose audience is the hub's URL. The hub verifies
  the token against GitHub's keys and checks its `repository`, `ref` and
  `workflow_ref` claims against the site. No shared secret is involved.

- **by hand:** a member picks a commit on the site's page, or asks for one
  through MCP.

## 8.3 The deploy job

```mermaid
sequenceDiagram
  autonumber
  participant GH as GitHub
  participant Hub
  participant Jobs as Hub jobs
  participant H as Site helper
  participant D as Site daemon

  GH->>Hub: webhook (push or workflow_run)
  Hub->>Hub: verify the signature, drop a repeated delivery, match the site
  Hub-->>GH: 202
  Hub->>Jobs: deploy job (site, commit)
  Jobs->>GH: create a deployment, status in_progress
  Jobs->>GH: the commit's tarball (installation token)
  Jobs->>H: UploadSource
  Jobs->>H: PlanDeploy (refused: fail with Muru's reason)
  Jobs->>H: Deploy held, then WaitRelease
  H->>D: build the environment, run before_fork gates, start
  alt by the site's policy
    Jobs->>H: PromoteRelease (blue/green)
  else canary
    Jobs->>H: StartRollout, follow WatchEvents
  else approval
    Jobs->>Hub: wait for a member to approve
  end
  Jobs->>GH: deployment status success or failure, with the site's URL
  Jobs->>H: PruneReleases by plan, RemoveSource for sources no release uses
```

- The webhook's signature is checked with the App's webhook secret, a
  delivery seen before is dropped, and the answer is sent before any
  work, since GitHub waits only ten seconds.

- GitHub credentials stay in the hub. The site pod needs no access to
  GitHub, and the code it receives has a known hash.

- The release id is Muru's next `rN`. The deploy request gives the
  release its metadata: the commit, the deploy's description and the
  hub's id for the deploy, with the branch, author and link once deploys
  come from GitHub. Muru keeps it with the release, so its own views show
  where a release's code came from, and the site's page reads it from
  the release. The hub's deploy record keeps what Muru does not: who
  asked, and how far the job got.

- The site's migrations are its own: a `before_fork` gate in its
  `[tool.muru.commands]` runs before any worker forks, and a failure
  fails the start before any traffic moves, which the hub reports.

- One deploy job runs at a time for a site. A newer commit that arrives
  while one runs waits behind it and replaces any older one waiting.

## 8.4 Other operations

| Operation | Through |
| --- | --- |
| Roll back | `Rollback` to the retained release |
| Deploy without traffic | `Deploy` with `hold`, which a deploy from a site's page can ask for; the deploy's record ends as held, not serving |
| Promote a held release, or one kept warm | `PromoteRelease` |
| Start a canary of a held release | `StartRollout` with its steps, each step's hold and the requests a step needs before it is judged; the other gates keep Muru's defaults |
| Control a canary | `PauseRollout`, `ResumeRollout`, `PromoteRollout`, `AbortRollout` |
| Restart workers | `RestartRelease` for the serving release, which returns once its workers are marked; the daemon replaces them one at a time within each group's surge and carries on without the hub. The site's page shows the release's `restart` (how many are marked and left) while it is under way, and `CancelRestart` stops it |
| Maintenance page | `SetMaintenance` |
| Declared commands | `ListCommands`, `RunCommand` with `detach`, then `TailCommandRun` streamed to the browser, and `StopCommandRun`. The hub runs only a command the serving release declares, with its declared inputs, and its audit entry shows a secret input as `***`. A run is shown only when the daemon's record of it is for the site's application |
| Logs and events | `TailLogs` and `WatchEvents` streamed; `ListEvents` for history |
| Metrics | `GetMetrics` read by the hub for its charts, or Prometheus scraping each site |
| Custom domains | section 9 |
| Recreate the pod (admin) | delete the pod; the Deployment makes another |
