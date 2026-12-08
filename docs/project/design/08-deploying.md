# 8. Deploying

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

## 8.1 Where code comes from

Code is pushed to the hub and never pulled (ADR 0002). The hub fetches
nothing from GitHub or anywhere else, has no GitHub App and takes no
webhooks.

- **A source archive is uploaded** to the hub's API (section 2.6) with a
  token (section 5.9), by the command line tool (section 16) from a
  developer's machine or from CI.

- **The hub keeps the archive** in its data directory until the deploy
  job has sent it to the site, and checks its digest and its size
  against a limit that is a setting. It removes the archive once no
  deploy has still to send it (section 8.6).

- **The site's daemon stores the source.** The deploy job sends the
  archive through the helper's proxy with `StoreSource`, as the plain
  tar file the daemon takes: one that came gzipped is sent as the tar
  file inside it, and refused when that is larger than the daemon's
  `max_source_size`. The daemon checks the digest before it unpacks
  anything, keeps the files read-only in its state directory, and
  answers with the digest, which the deploy records and names to
  `PlanDeploy` and `Deploy`. Storing an archive the daemon already holds
  answers with the source it has, so a job run again does no harm
  (ADR 0003).

- **What the code is** comes with it: the commit, the branch, whether
  the tree had uncommitted changes, and a description. The hub takes
  these as stated by the caller, except from a trusted publisher, whose
  commit and repository come from the token GitHub signed (section 8.5).

## 8.2 How a deploy starts

A deploy starts in one of these ways:

- **from a developer's machine:** `muructl hosting deploy` in the
  project's directory, with the person's token.

- **from CI:** the same command in a workflow, with a deploy token for
  the site, or as a trusted publisher with no stored secret (section
  8.5). Running it after the tests is how a deploy waits for CI.

- **through MCP:** an assistant deploys an archive the tool has
  uploaded, or asks for an earlier release again (section 10).

A site's policy, set by a member, says what a deploy may do:

- whether traffic moves at once, as a canary, or only when a member
  approves, which a project's own choice (section 16.3) can make
  stricter and never looser;

- whether a tree with uncommitted changes is refused, so that every
  release of the site is a commit someone can look up;

- whether deploys are taken from trusted publishers alone.

### 8.2.1 The deploy policy as built

A site's owner or member sets the policy on the site's page, through the
API (`GET` and `POST /policy`) or with `muructl hosting policy`, and each
change is an audit entry. It applies to deploys queued after it is set.

- **Traffic** is one of three. `asked` leaves the deploy's own choice
  alone. `canary` makes a deploy that asks to switch go as a canary, at
  10% and then 50%, each step held for a minute and judged once it has
  20 requests, the hub's defaults for a canary. `approval` starts the
  release held and stops the deploy there, in a state of its own,
  `approval`, until a member approves it; the deploy then goes on and
  moves traffic as it asked, a switch or a canary.

- **A stricter choice is kept.** A held deploy stays held under either
  policy, since a held release already waits for a person to give it
  traffic, and a canary keeps its own steps. What the policy changed is
  recorded on the deploy as a sentence, given in the API's answer as
  `policy`, shown beside the deploy on the site's page, printed by the
  tool and added to the deploy's audit entry.

- **Approval comes before the commands.** A deploy that waits has a
  ready, held release and has run nothing with it, so a migration named
  to run before traffic runs only once a member has approved, and the
  held release can be looked at first. Approving queues the deploy's job
  again, which takes its turn on the site as any deploy does and finds
  every step before the approval done. Turning the deploy down ends it
  as `declined` and drains its release. Either is taken on the site's
  page, through the API (`POST /deploys/ID/approve` and `/decline`) or
  with `muructl hosting approve` and `decline`, by a person: a deploy
  token approves nothing, its own deploy included. A member may approve
  a deploy they made themselves; the policy holds back what a deploy
  token in CI does, not a member's own choice.

- **A newer deploy replaces one that waits.** A deploy that takes its
  turn ends each older one still waiting as `superseded`, as it does one
  still queued, and leaves its release held, out of traffic, until
  someone drains it or prunes the site's releases.

- **Committed code only** refuses a deploy that does not name its commit
  and say its tree had no uncommitted changes, so that every release of
  the site is a commit someone can look up. The refusal comes when Muru's
  edge asks the hub first, before any of the archive is read, and for a
  directory deployed from the hub's own machine before it is packed.

- **The hello site is not held to the policy.** It is the hub's own
  project, not the site's code, and redeploying it resets a site.

- **Trusted publishers alone** waits for trusted publishing itself
  (#13).

## 8.3 The deploy job

```mermaid
sequenceDiagram
  autonumber
  participant Tool as muructl hosting
  participant Hub
  participant Jobs as Hub jobs
  participant H as Site helper
  participant D as Site daemon

  Tool->>Hub: upload the archive (token, digest, metadata)
  Hub->>Hub: check the token, the role and the site's policy
  Hub->>Jobs: deploy job (site, archive)
  Hub-->>Tool: the deploy, to follow
  Jobs->>H: StoreSource
  Jobs->>H: PlanDeploy (refused: fail with Muru's reason)
  Jobs->>H: Deploy held, then WaitRelease
  H->>D: build the environment, run before_fork gates, start
  Jobs->>H: RunCommand for each command asked for before traffic
  alt by the site's policy
    Jobs->>H: PromoteRelease (blue/green)
  else canary
    Jobs->>H: StartRollout, follow WatchEvents
  else approval
    Jobs->>Hub: wait for a member to approve
  end
  Hub-->>Tool: each step, then serving or failed
  D->>D: remove the releases beyond keep_releases, and their sources
```

- The upload is answered once the archive is stored and the job is
  queued. The caller follows the deploy as a stream, or asks for its
  state.

- The site pod needs no access to where the code came from, and the code
  it receives has a known hash.

- The release id is Muru's next `rN`. The deploy request gives the
  release its metadata: the commit, the branch, whether the tree was
  clean, the deploy's description and the hub's id for the deploy, and
  for a trusted publisher the repository and the workflow run. Muru
  keeps it with the release, so its own views show where a release's
  code came from, and the site's page reads it from the release. The
  hub's deploy record keeps what Muru does not: who asked, and how far
  the job got.

- The site's migrations are its own. A `before_fork` gate in its
  `[tool.muru.commands]` runs before any worker forks, and a failure
  fails the start before any traffic moves, which the hub reports. A
  declared command the deploy names to run before traffic runs against
  the held release, and its failure leaves traffic where it was.

- One deploy job runs at a time for a site. A newer deploy that arrives
  while one runs waits behind it and replaces any older one waiting.

### 8.3.1 What the job does so far

- **How traffic moves is the deploy's own,** given with the upload: at
  once (`switch`), not at all (`hold`), or as a canary with its steps,
  each step's hold, the requests a step needs and its capacity (section
  8.4), made stricter where the site's policy asks (section 8.2.1).

- **A deploy that asks for more than a switch starts its release held,**
  as does one that waits for approval, which stops once the release is
  ready, before anything runs with it (section 8.2.1).
  The job then runs each command named to run before traffic, in order,
  with the held release (`RunCommand` naming the release, detached), and
  waits for each to end, for at most half an hour. A command that fails,
  or cannot be started, fails the deploy with what the daemon said, and
  traffic stays where it was. The held release, which now will get no
  traffic, is drained and stopped (`DrainRelease`) and the deploy's
  message says so, unless the deploy asked for the release to be held.
  A release the daemon says is serving is never stopped, and one that
  could not be stopped is said to be still running.

- **Then traffic.** A switch is `PromoteRelease`. A canary is
  `StartRollout`, after which the deploy has ended, as `canary`: the
  rollout goes on in the daemon, and is followed and controlled as any
  rollout is (section 8.4). The job does not follow it to its end.

- **One deploy at a time for a site.** A job takes its turn before it
  does anything: with the site's row locked, it looks for another deploy
  whose job is at work on the site and, finding none, marks its own as
  under way. Finding one, it waits and asks again every two seconds,
  holding its worker while it does. A deploy that a newer one has
  followed by the time its turn would come does not run and ends as
  `superseded`, a state of its own, which whoever follows it is told as
  they are of any end. A deploy that starts also ends, as `superseded`,
  each older deploy of the site still queued or waiting for approval, so
  that one whose job never ran or failed before it began does not stay
  queued. A deploy
  that has recorded no step for longer
  than any step may take (35 minutes) is one whose job died: it is ended
  as failed and holds the site no longer. Taking a dead job's deploy up
  again is not built (#90).

- **A helper that cannot be reached is asked again,** where the call
  does no harm made twice: after 2, 5 and 15 seconds, and the deploy
  fails with what the last attempt said. Those calls are the ones that
  only read, `StoreSource`, which answers with the source the daemon
  already holds, `PlanDeploy`, which changes nothing, and `Deploy`,
  which is made only after the job has asked for the release by the id
  it recorded and found none, a check that is made again before every
  attempt. A call that moves traffic, starts a command or stops a
  release is made once, since Muru cannot tell a call made again from a
  new one (section 11.2). Only a call that did not reach the helper, or
  whose connection was lost, is made again: one the daemon refused, or
  that ran out of time, is not.

- **Traffic is not moved by hand while a deploy is at work.** A
  rollback, a promotion and the start of a canary are refused, naming
  the deploy, until it has ended. Pausing or aborting a canary that is
  under way, a restart and the maintenance page are not, since a deploy
  that started a canary has ended.

- **A limit the site's caps lower is said, not refused.** The plan
  (`PlanDeploy`) lists each limit the project asks for a request that
  the site's `[limits]` lower (section 3.2), as the daemon words it,
  such as "the release asks for request_deadline 3600s; lowered to the
  cap of 300s". The job records the list on the deploy, which gives it
  as `lowered`, the site's page shows it beside the deploy's state, and
  the tool prints each line as a warning (section 16.5). The release is
  served with the lowered values.

- **What else the daemon says of the release is kept with it.** The
  plan also lists what the daemon warns of (`warnings`), such as a
  worker group or a requests rule that names a client class nothing
  defines, and what it notes (`notes`): where each secret the release
  names is kept, never a value, the client classes the project defines,
  and that `${app:revision}` is empty where the deploy came from no
  commit. Neither refuses the deploy. The job records both on the
  deploy with `lowered`, before the release is made, which gives them
  as `warnings` and `notes`; the site's page shows them beside the
  deploy's state and the tool prints each once. The daemon gives the
  same on the answer of `Deploy` (`deploy_warnings`, `deploy_notes`)
  and on no later reading of the release, so the plan is where the hub
  takes them from.

- **Every source is said to come from the hub.** The daemon warns when
  the serving release's source came from somewhere other than the
  deploy's does, by what `StoreSource` was told of each (`packed_from`),
  which is how it tells two projects deployed as one application. The
  hub gives the same words for every source, so the warning is not made
  of every deploy; which deploy made a release is in the release's
  metadata (section 8.3).

- **Each step is recorded on the deploy** before the next is taken: the
  runs started with their ids, and what the job is doing now. A job run
  again waits for the run it started and does not start another, and
  leaves a canary it started as it is.

- **An error the job does not expect ends the deploy as failed,**
  wherever it happens, the deploy's message naming the kind of error
  and not its text, which the jobs worker logs. The deploy is ended by an
  update of its state alone, which works where the job could not read
  it, as with a worker running code older than the database, and a site
  being created is settled as failed with it. The task is still
  recorded as failed.

- **The calls are on the audit entry** of the action that queued the
  deploy, as its other calls are (section 5.7).

Not built: taking up a deploy whose job stopped part way (#90).

## 8.4 Other operations

| Operation | Through |
| --- | --- |
| Roll back | `Rollback` to the retained release |
| Deploy without traffic | `Deploy` with `hold`, which a deploy from a site's page can ask for; the deploy's record ends as held, not serving |
| Promote a held release, or one kept warm | `PromoteRelease` |
| Preview a release before it takes traffic | `PreviewRelease`, for the release named or the site's one held release, with the links built from the name in the site's address. The links and the header are given to whoever asked and kept nowhere: the audit entry names the release and who asked, and the answer is in no span |
| Start a canary of a held release | `StartRollout` with its steps, each step's hold, the requests a step needs before it is judged and its capacity; the other gates keep Muru's defaults |
| Control a canary | `PauseRollout`, `ResumeRollout`, `PromoteRollout`, `AbortRollout` |
| Restart workers | `RestartRelease` for the serving release, which returns once its workers are marked; the daemon replaces them one at a time within each group's surge and carries on without the hub. The site's page shows the release's `restart` (how many are marked and left) while it is under way, and `CancelRestart` stops it |
| Maintenance page | `SetMaintenance` |
| Declared commands | `ListCommands`, `RunCommand` with `detach`, then `TailCommandRun` streamed to the browser, and `StopCommandRun`. The hub runs only a command the serving release declares, with its declared inputs, and its audit entry shows a secret input as `***`. A run is shown only when the daemon's record of it is for the site's application |
| Logs and events | `TailLogs` and `WatchEvents` streamed; `ListEvents` for history. `TailLogs` naming the release a deploy made gives the end of that release's log, which says why one did not start |
| Metrics | `GetMetrics` read by the hub for its charts, or Prometheus scraping each site |
| Custom domains | section 9 |
| Recreate the pod (admin) | delete the pod; the Deployment makes another |

A canary's capacity is `own` unless whoever starts it asks for
`shared`: on the site's page, with `capacity` through the API, or with
the tool's `--capacity`. With `own` the candidate runs its own workers
beside the serving release's, so a site's memory holds both for as long
as the canary goes on. With `shared` the two releases share the serving
release's worker count, each sized by its share of the traffic, so the
canary needs no more memory than the site uses now and the serving
release runs fewer workers meanwhile; the page says so while the
canary runs, with the workers the two share. Sharing by default where a
site's pod has a memory limit follows from the pod's resources (#17).

## 8.5 Trusted publishing from CI

A workflow in GitHub Actions deploys without a secret kept in GitHub, as
PyPI's trusted publishing works. It is added after deploys with a token.

- **A site names its trusted publishers:** a repository, kept with
  GitHub's numeric ids for the repository and its owner as well as its
  name, a workflow file, and optionally a branch and a GitHub
  environment. The ids matter because a name that is given up can be
  taken by someone else. A member with the right role adds and removes
  them.

- **The workflow** has `id-token: write` and runs `muructl hosting
  deploy`. The tool sees that it is in a workflow, asks GitHub for the
  workflow's OIDC token with the hub's address as its audience, and
  gives it to the hub in exchange for a token.

- **The hub verifies the token** against GitHub's published keys, which
  it fetches and caches, checks its issuer, audience and expiry, and
  matches its `repository_id`, `repository_owner_id`,
  `job_workflow_ref`, `ref` and `environment` claims against the site's
  publishers. A match gives a token that lasts minutes and can deploy to
  that site and follow the deploy, and nothing else (section 5.9).

- **The record is the claims:** the repository, the commit, the workflow
  run and the person who started it go into the audit entry and the
  release's metadata, so a release links to the run that made it.

- **A publisher tied to a GitHub environment** takes that environment's
  protection rules, its reviewers and its branches, as the gate on a
  deploy, which the hub then need not have.

- **The issuer is part of a publisher,** so another CI system that
  signs such tokens can be added without changing the design.

- **The hub has to be reachable** from the workflow's runner. Section
  15.7 says how that is done for a hub on a laptop. The tests sign
  tokens with a key of their own, since the issuer and its keys are
  settings.

## 8.6 Old releases and their sources

Every deploy leaves a release on the site: the daemon's record of it, its
environment, bytecode and log, and the source it stored for it. Removing
them is a prune.

- **The daemon decides which releases go.** A prune keeps a number of
  the newest releases that have not failed. The daemon never takes the
  release that serves, the one a rollback restores, or one that is
  running or in a rollout, and keeps the number asked for beside them.

- **The site's daemon prunes by itself.** Its configuration sets
  `keep_releases` (5, in `deploy/site/muru.toml`, section 3.2), and each
  time a release takes all the traffic the daemon removes the releases
  beyond it, with their logs and the logs left by releases already
  gone, however the release was deployed. A site inside a storage limit
  does not fill, and the hub asks for nothing.

- **A source goes with the last release made from it.** The daemon
  removes it, so the hub removes nothing. Two deploys of the same
  archive share a source, which stays while either release does. A
  prune says which sources went, or would, from the daemon's list of
  them (`ListStoredSources`) and the releases each was made from.

- **By hand it is the owner's and an admin's,** from the site's page,
  the API and the command line tool, with `PruneReleases` and the
  number to keep (3 where none is given, 100 at most). It is refused
  while a deploy is at work on the site, and is in the audit log with
  what went. A dry run changes nothing, records nothing and says what
  would go.

- **The hub's own copy of an archive goes once it has been sent.** The
  hub needs an archive from its upload until the site's daemon has
  stored the source, which the deploy records, and for nothing after:
  the daemon holds the source for as long as a release made from it, and
  a deploy of the serving release again (section 8.7) is made from
  there. At the end of each deploy's job the hub removes every archive
  in its data directory that no deploy has still to send. Archives are
  named by digest and one may be waited for by deploys of several sites,
  so it stays while any deploy that has not ended has still to send it,
  a deploy whose job died (section 8.3.1) not counting. The archive of
  the deploy that just ended goes at once, unless the same source was
  uploaded again after that deploy was recorded; any other that nothing
  waits for goes once it has been in the directory five minutes, since
  one newer than that may be an upload whose deploy is not recorded
  yet. Forgetting a site removes the archives only its deploys waited
  to send. A deploy whose archive is gone before it is sent fails
  saying so.

- **What is not removed:** the rows of the deploys (#73).

## 8.7 A site's own variables and secrets

What belongs to the place an application runs, such as a database's
address or an API key, is set on the site and not in the project: its
environment variables and its secrets. A member sets and removes them
on the site's page of variables and secrets, through the API and with
the command line tool (section 16.6), and each change is an audit entry
that names the variable or the secret and never a value (ADR 0004).

- **A variable is kept on the site's application in Muru,** so every
  release takes it, beneath what the release is given itself. The
  application belongs to the document the hub applies for the site
  (section 3.2), and Muru refuses `SetAppSettings` for an application a
  document declares, so the hub states the variables in the document's
  `[app.site.env]` table and applies it again: it reads those the
  application has (`GetApp`), makes the change and applies the whole
  table. A member reads a variable's value; a viewer reads none of a
  site's settings.

- **Changes to one site's variables are made one at a time.** Since the
  document states every variable, two changes that each read the same
  table would lose one of them. The hub therefore holds a lock on the
  site's row in its database from the read to the apply, the lock a
  deploy's job takes to find its turn on the site (section 8.3.1), so a
  second change waits and reads what the first applied. On SQLite,
  where the hub's transactions are exclusive, the wait is for the
  database and not for the one site, for as long as the two calls to
  the daemon take.

- **A secret is one the project names,** as `STRIPE_KEY = { secret =
  "stripe_key" }` in its `[tool.muru.env]` table, or in the `env` of a
  command or a service. A secret the project does not name is delivered
  to nothing. The site's daemon keeps the value in a file store of its
  own (section 3.2), and the hub names the application and the secret,
  never a store or a key (`SetSecret`, `RemoveSecret`, `ListSecrets`).
  The value is never given back by any call, shown on any page or kept
  by the hub.

- **A release that names a secret with no value is refused** by the
  daemon when the deploy is planned, before a release is made, and the
  deploy fails saying which. The command line tool asks first and sends
  nothing (section 16.5).

- **A change reaches the workers with the next release.** Muru reads a
  release's variables and secrets when its host starts, and a restart
  of the workers does not read them again. The hub therefore offers to
  deploy the serving release's source again, on the page, as `POST
  /redeploy` and as `muructl hosting redeploy`: a new release of the
  same archive, with the environment the hub gave the first, the usual
  drain, the release before it to roll back to, and the site's deploy
  policy applied. The source is the one the site's daemon holds for the
  serving release, which the new deploy names by the digest the first
  recorded, so the hub sends nothing and needs no archive. It is refused
  where the daemon's list of sources (`ListStoredSources`) has no such
  digest.

- **A site made before this** has a daemon whose file names no store:
  `just site-restart` writes the file again and restarts the daemon on
  it.
