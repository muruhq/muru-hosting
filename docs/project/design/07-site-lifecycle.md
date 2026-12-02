# 7. Site lifecycle

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

## 7.1 Creating a site

```mermaid
sequenceDiagram
  autonumber
  actor Admin
  participant Hub
  participant Jobs as Hub jobs
  participant K as Kubernetes
  participant H as Site helper
  participant D as Site daemon

  Admin->>Hub: create site (name, owner, group, members, plan)
  Hub->>Hub: check the owner's entitlements
  Hub->>Jobs: create-site job
  Jobs->>K: apply namespace, quota, secrets, claims, config, Deployment, Service, Ingress, policy
  Jobs->>K: watch until the pod is ready
  Jobs->>H: health: serving (the admin socket answers)
  Jobs->>H: ApplyConfig: the application's data directory, hosts and routes
  Jobs->>H: UploadSource (the hello site's archive)
  H-->>Jobs: /srv/site/sources/hello-VERSION
  Jobs->>H: PlanDeploy, then Deploy, then WaitRelease
  H->>D: forwarded
  D-->>H: r1 serving
  H-->>Jobs: r1 serving
  Jobs->>Hub: site ready
  Hub-->>Admin: ready, members told
```

An owner whose entitlements let it create its own sites starts the same
job from its account page.

The hello site goes through the same deploy job as code its owner
pushes (section 8.3), so every new site proves that path before its
owner's first deploy, and a broken pipeline shows at creation.

A release takes nothing from the release before it: its settings come
from its own source and from what the hub's deploy request gives, so a
site's first release of its owner's code has nothing of the hello site's
settings. Muru keeps settings meant to last across releases on the
application, which the hub does not set.

The deploy job records how far it has got: the source's directory once
uploaded, and the release's id, taken from `PlanDeploy`, before the
release is made. A job run again skips the upload, and does not deploy
again a release the daemon already has.

## 7.2 The hello site

A small Muru application kept in this repository and built into an
archive with the hub's image.

- It shows the site's name, its hostname and the release serving
  (`MURU_RELEASE`), and the steps to deploy a project of the owner's
  own: add `[tool.muru]` settings, sign in with `muructl hosting login`,
  name the site with `muructl hosting link`, and run `muructl hosting
  deploy`.

- The hub fills in what it knows through environment variables on the
  release: the hub's address, the site's name as the tool takes it, and
  the site's page in the hub.

- It includes a minimal example project to copy. Until it does, the
  repository's `examples/` directory holds two: a Flask application and a
  FastAPI one, each with a `[tool.muru]` table, a `uv.lock` and declared
  commands (section 15.3.2).

- It carries a small original browser game, a static file served by the
  edge from the release's static directory and opened by clicking the
  logo five times. The player routes requests arriving at an edge to
  workers before the queue overflows, and partway through switches
  traffic from a blue release to a green one without dropping any:
  switching before the green workers are ready ends the game. It is
  played with buttons, the keys 1 to 3 and S, or by tapping a worker.

The hello site is release `r1`. The owner's first deploy becomes `r2`
and the hello release is retained like any other, so a rollback works on
a site's first day.

## 7.3 Removing a site

An admin, or an owner whose entitlements allow it, removes a site. A job
snapshots its volumes when the plan says so, removes its namespace and
everything in it, and marks the site removed in the hub, keeping its
audit entries.
