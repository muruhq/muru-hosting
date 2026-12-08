# 3. The site pod

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

This page describes the site pod of stage 0, which works with Muru as it
is. Section 12 describes the pod of stage 1.

## 3.1 Containers

```mermaid
flowchart LR
  subgraph pod ["Site pod (uid 10000 in both containers)"]
    direction LR

    subgraph main ["main: muructl daemon run"]
      daemon["controller and edge"]
      app["site's releases:<br/>hosts and workers"]
    end

    subgraph side ["helper: muructl serve"]
      helper["site helper<br/>gRPC: muru.admin.v1 proxy"]
    end

    run[("run emptyDir<br/>admin.sock")]
    state[("state claim<br/>main only")]
    site[("site claim<br/>main only")]
    token[("token Secret<br/>helper only")]
  end

  daemon --- run
  helper --- run
  daemon --- state
  daemon --- site
  helper --- token
```

- **main:** the hosting runtime image (muructl, the supported Pythons and
  uv), running `muructl daemon run` as uid 10000 with `--state-dir
  /var/lib/muru` and `--log-dir` on the `state` claim and `--run-dir
  /run/muru` on the `run` emptyDir. The daemon is the container's main
  process, as Muru's guide to the daemon in a container describes, and
  takes SIGTERM as a shutdown within its budget, set to fit the pod's
  `terminationGracePeriodSeconds`.

- **helper:** the helper image, running `muructl serve` on the helper's
  project (section 4), also as uid 10000, so that the admin socket, which
  the daemon guards by file permissions, opens to it. It mounts the `run`
  emptyDir at `/run/muru-site`, a path of its own so it does not meet
  `muructl serve`'s own run directory, and reaches the socket at
  `/run/muru-site/admin.sock`. It mounts no claim: a release's code
  reaches the daemon through the proxied `StoreSource` (section 8.1).

In stage 0 the site's code runs in main beside the daemon, as the same
user, and can reach the state store and the admin socket. That is
accepted for this stage (section 1.5).

## 3.2 The daemon's configuration

A ConfigMap holds the daemon's file:

- the listener, plain HTTP on 8080, since TLS ends at the ingress;

- the trusted proxy settings for the ingress controller's addresses;

- the shutdown budget;

- `keep_releases` in the `[daemon]` table, the number of releases the
  daemon keeps beside the one that serves and the one a rollback
  restores (section 8.6);

- the `[limits]` table, the most a site's code may ask of its edge for
  one request: the largest body (100MB) and WebSocket message (16MB),
  the time in the queue (30 seconds), the deadline (5 minutes) and the
  idle timeouts of the body (60 seconds) and the response (5 minutes).
  Muru takes them as caps: a project's own limits and requests rules
  hold beneath them and are lowered to them, never refused, and a
  deploy says which were (section 8.3.1). They are the platform's, the
  same for every site; caps that follow a site's plan are #21;

- a file secret store, `site`, that the daemon may write
  (`writable = true`), and `[secrets.default]`, which keeps each secret
  a project names in it under the application's name and the secret's.
  The store is in the daemon's state directory, readable by the daemon
  alone, and the hub fills it through the admin API (section 8.7).

The file is written from `deploy/site/muru.toml`, which a site on a laptop
uses too (section 15.3).

What concerns the site's application is applied by the hub with
`ApplyConfig` when it creates the site (section 7.1):

- the application's table, with `data_dir = '/srv/site/data'`, so the
  data directory is on the claim that stage 1 shares. The daemon's own
  file refuses an application's table: the daemon's configuration and
  what is deployed to it are separate files in Muru. The document names
  no deployment, so Muru keeps the application in a deployment of its
  own name. The site's own environment variables are a table of the
  same document, applied again whenever they change (section 8.7);

- hosts and routes, since they change with a site's domains.

## 3.3 Volumes

| Volume | Holds | Mounted in |
| --- | --- | --- |
| `state` claim, ReadWriteOncePod | the state store, logs, the sources the daemon stores | main |
| `site` claim, ReadWriteOncePod | environments, the build cache, `data/` | main |
| `run` emptyDir | the daemon's run directory, admin socket included | main, helper |
| `token` Secret | the bearer token the hub presents, and the helper's TLS certificate | helper |

The claims are ReadWriteOncePod on block-backed storage, since SQLite's
locks and write-ahead log need a local file system and two pods must
never mount them. The sources must outlive the pod: after a restart, the
daemon starts its releases again from the sources it stored.

## 3.4 The Deployment

- One replica, `strategy: Recreate`.

- `automountServiceAccountToken: false`, so no container in the pod holds
  a cluster credential.

- Pod security Restricted: both containers non-root, no capabilities,
  `RuntimeDefault` seccomp, `fsGroup` for the claims.

- Resources from the site's plan (section 5.6).

## 3.5 Upgrading the pod

A new main or helper image changes the pod template, so the pod is
replaced and the site is briefly down. Deploying a site's code never
changes the pod. The hub upgrades images across sites in batches that an
admin starts, and says on each site's page when its pod was last
replaced and why.
