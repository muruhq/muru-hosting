---
status: proposed
date: 2026-12-08
---

# ADR 0004: A site's secrets are kept by its daemon, and its variables in the document the hub applies

## Context and problem statement

A site needs settings that belong to the place it runs and not to its
project: a database's address, an API key. Section 16.6 of the
specification has a member set them through the hub, and section 13
left open where a secret's value is kept: in Muru's secret store in the
site's daemon, or in a Kubernetes Secret given to the daemon's
environment. Until Muru 0.1.0a43 the admin API could bind a variable to
a store and key but not write a value, so the first had no way in from
the hub (muruhq/muru#1228).

## Decision drivers

- The hub controls a site through `muru.admin.v1` alone, and the same
  way for a site on a laptop and a site in a pod.

- A secret's value is held in as few places as can be, and is in no
  log, event, export or audit entry.

- A site's project is the same wherever it runs: it names what it
  needs, never where the value is.

## Considered options

- The site's daemon keeps the values, in a file store it may write,
  filled through the admin API.

- A Kubernetes Secret for each site, which the hub writes with the
  Kubernetes API and the daemon reads from its environment or a mounted
  directory.

- The hub keeps the values in its database and gives them to each
  release as its environment.

## Decision outcome

Chosen option: "The site's daemon keeps the values", because it is the
one that goes through the admin API alone and works for every kind of
site. The daemon's file (`deploy/site/muru.toml`) declares a file store,
`site`, marked `writable`, and a `[secrets.default]` that keeps each
secret a project names under the application's name and the secret's.
The hub calls `SetSecret`, `RemoveSecret` and `ListSecrets` with the
application and the secret's name, never a store or a key, and the
helper allows no other form. The hub keeps no value.

A site's environment variables are not secrets and are kept on its
application. The application belongs to the document the hub applies
when it creates the site, and Muru refuses `SetAppSettings` for an
application a document declares, so the variables are a table of that
document, which the hub applies again with each change. `SetAppSettings`
stays off the helper's allowlist.

A change reaches a site's workers with a new release, since Muru reads
a release's variables and secrets when its host starts. The hub offers
a deploy of the serving release's source again in place of the restart
section 16.6 first named.

### Consequences

- Good: one path for every kind of site, with no Kubernetes role for
  the hub to write Secrets with, and a value that passes through the
  hub without being kept by it.

- Good: a release that names a secret with no value is refused by the
  daemon before it is made, and the daemon says which keys have values,
  so the hub and the tool can say what a site lacks.

- Bad: the values are files in the daemon's state directory, on the
  site's own volume, readable by the daemon's user. In stage 0 the
  site's code runs as that user in the same container, so a site's code
  can read its own site's secrets, which it is given anyway; stage 1
  (section 12) puts the store in the controller's container.

- Bad: a backup of a site's state volume holds its secrets, and a site
  made again from nothing has none until they are set again.

- Bad: the document states every variable, so two changes made at the
  same moment can lose one of them (#87).

## More information

Specification sections 3.2, 8.7 and 16.6; issue #62; muruhq/muru#1185,
muruhq/muru#1228, muruhq/muru#1244 and muruhq/muru#1245.
