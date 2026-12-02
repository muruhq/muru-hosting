---
status: accepted
date: 2026-12-03
---

# ADR 0002: Code is pushed to the hub by a command line tool, never pulled from GitHub

## Context and problem statement

The specification had GitHub as both the identity and the source: people
signed in with GitHub, and one GitHub App delivered webhooks, fetched each
commit's tarball and reported deployment statuses (sections 5.1 and 8 as
first written). None of that was built. What was built is a deploy job
that takes an archive the hub already holds and sends it to the site
through the helper (section 8.3), fed by a management command that
archives a directory on the hub's own machine.

The question is how code should reach the hub, and with it how people
sign in, before the GitHub part is built.

## Decision drivers

- The purpose is Muru's (section 1.1). A developer already runs their
  project with `muructl run` and deploys it to a local daemon with
  `muructl deploy`. The hosted site is a Muru daemon too, so shipping to
  it should be one more step of the same workflow, with the same verbs
  and the same project settings.

- The deploy job needs only an archive. Where the archive came from does
  not change the job, the helper or what is asked of Muru.

- A GitHub App gives the hub a private key that reads every repository
  it is installed on, needs a webhook endpoint reachable from GitHub, and
  ties a proof of concept to one forge.

- A person should be able to try uncommitted work on a site, and deploy
  code that lives anywhere.

- If the proof of concept were ever taken further, its users would be
  given a single binary, not a Python tool with an environment of its
  own.

## Considered options

- Pull from GitHub with a GitHub App, as first specified: webhooks for
  pushes and finished CI runs, the hub fetching each commit.

- A git remote on the hub to push to (`git push hosting main`).

- A command line tool that uploads an archive to an API on the hub,
  written in Python and installed with `uv tool`.

- The same tool written in Rust, installed as a binary that `muructl`
  can run as a subcommand of its own.

## Decision outcome

Chosen option: "The same tool written in Rust", because it makes the
hosted site a step in the Muru workflow, needs nothing from GitHub, and
is the shape a real service's tool would have.

- **Code is pushed, never pulled.** The hub fetches nothing. A source
  archive is uploaded to the hub's API (section 2.6) with a token
  (section 5.9), and the deploy job carries on as before.

- **The tool is `muru-hosting`, in Rust** (section 16). It is also
  installed as `muructl-hosting`, so that `muructl hosting deploy` runs
  it once Muru runs external subcommands (muruhq/muru#1145). It uses the
  developer's own `muructl` to check and describe the project before it
  uploads, and keeps `muructl`'s verbs and output.

- **Automation is the same tool in CI.** A GitHub Actions workflow runs
  it, first with a deploy token and later with the workflow's OIDC token
  and no stored secret, as PyPI's trusted publishing works (section 8.5).

- **Sign-in is the hub's own accounts.** GitHub sign-in becomes a method
  that may be added later, through an OAuth application with no access to
  repositories (section 5.1).

- **There is no GitHub App.** Webhooks, the push and after-CI triggers,
  picking a commit on a site's page and deployment statuses written by
  the hub are all dropped.

### Consequences

- Good: the hub holds no credential for anyone's code and needs no
  endpoint GitHub can reach for webhooks. Code from any forge, or from
  none, is deployed the same way.

- Good: one API serves the tool, CI and, for its tokens, the MCP server.
  Phase 1 loses the GitHub App, its webhooks and two of its triggers.

- Good: uncommitted work can be deployed, and the release's metadata
  says whether the tree was clean.

- Good: it asks new things of Muru that any tool built on it would want:
  external subcommands, a project's settings as JSON, and a defined
  source archive (section 11.2).

- Bad: deploying on a push is no longer a matter of linking a
  repository. Someone has to add a workflow, which is harder for the
  teaching use (section 1.2). A published workflow to copy softens it.

- Bad: a workflow on GitHub's runners has to reach the hub, so testing
  that path from a laptop needs a tunnel (section 15.7), where webhooks
  needed one in the other direction.

- Bad: a live release is no longer always a commit someone can look up.
  A site may refuse a deploy from a tree with uncommitted changes
  (section 8.2).

- Bad: the repository takes on a second language, with its own
  toolchain, checks and release builds.

- Bad: the hub's rule against running `muructl` does not fit the tool,
  which runs the developer's own. AGENTS.md states the difference.

## More information

- Sections 2.6, 5.1, 5.9, 8 and 16 of the specification carry the
  design, and section 11 what it needs from Muru.

- muruhq/muru#1145, muruhq/muru#1146 and muruhq/muru#1147 are the needs
  filed with Muru, and muruhq/muru#481 the tunnel.

- Issues #48 (the API and tokens), #49 (the tool) and #13 (trusted
  publishing) are the work here. #12, the GitHub App, is closed as not
  planned, and #11, sign-in with GitHub, is kept without commitment.
