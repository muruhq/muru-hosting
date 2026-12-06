---
status: accepted
date: 2026-12-07
---

# ADR 0003: A site's daemon stores its sources, and the helper's Sources service goes

## Context and problem statement

Muru's `Deploy` took only a directory the daemon reads, so a release's
code had no way to reach a site's daemon from the hub. The site helper
filled the gap with a service of its own, `muruhosting.site.v1.Sources`:
the hub uploaded an archive, the helper unpacked it into a directory on
the `site` claim it shared with the daemon, and the hub deployed that
directory, then removed it once no release used it (sections 4.3 and
8.6 as first written). Muru 0.1.0a42 adds `StoreSource` to the admin API
(muruhq/muru#865): the daemon takes a plain tar file with its digest,
unpacks it read-only into its state directory, deploys it by digest and
removes it with the last release made from it.

The question is whether the hub moves to Muru's call, and what that
means for the helper and for the archives the hub takes.

## Decision drivers

- Control goes through Muru's admin API and nothing else (AGENTS.md). A
  service of the helper's own was a workaround for a gap Muru has now
  closed.

- The helper is meant to shrink to a proxy and then go, when Muru's
  admin listener arrives (section 12). Each thing it does beyond proxying
  is something to carry until then.

- The hub's API takes a tar file gzipped or not (section 2.6.1), and the
  hub makes archives of its own for the hello site and for a directory
  on its machine. Muru refuses a compressed archive.

## Considered options

- Store sources with `StoreSource` through the helper's proxy, and
  remove the Sources service.

- Keep the Sources service until the helper goes altogether.

## Decision outcome

Chosen option: "Store sources with `StoreSource`", because it removes a
workaround and the parts of the helper, the pod and the hub that only it
needed, and Muru then keeps a source exactly as long as a release needs
it.

- The proxy forwards a call whose requests stream, so `StoreSource`
  passes through it unchanged, after the token and the allowlist are
  checked and before any of the archive is read. `StoreSource` and
  `ListStoredSources` join the allowlist.

- The deploy job sends the archive the hub keeps as the plain tar file
  the daemon takes: one that came gzipped is sent as the tar file inside
  it, read twice through its gzip (once for its digest and length, once
  to send it), and refused when it is longer than the daemon's
  `max_source_size`, which `ListStoredSources` gives. The hub's own
  archives are plain tar files. A deploy records the stored source's
  digest, which `PlanDeploy` and `Deploy` name in `stored_source`.

- The Sources service, its `.proto` and stubs, and the helper's site
  directory setting are removed. The helper no longer mounts the `site`
  claim.

### Consequences

- Good: the daemon removes a source with the last release made from it,
  so the hub has no sources to sweep after a deploy or a prune, and a
  release cannot lose its code to the hub's bookkeeping.

- Good: the stored copy is read-only for the release, as it would be in
  an image.

- Good: the helper is only the allowlisted proxy, which is what the
  admin listener replaces.

- Bad: a gzipped upload is read twice through its gzip at deploy time,
  where the helper read the archive once. A compressed upload is #68.

- Bad: sources a local site's helper unpacked before this change are
  left in the site directory, since nothing lists them any more. A site
  made again with `just site-down` and `just site-up` has none.

## More information

Specification sections 2.6.1, 3, 4, 8.1 and 8.6. muruhq/muru#865 is
Muru's issue, and #35 here the workaround issue this closes.
