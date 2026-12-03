# 5. Accounts and permissions

```{admonition} Design specification
:class: note

This page is part of the muru-hosting design specification and describes
intended design. See the [specification index](index.md) for how it is
maintained.
```

## 5.1 Signing in

People sign in to the hub with accounts of its own (section 5.8). That
is the hub's sign-in, and nothing in the design needs another (ADR 0002).

Signing in with GitHub is a method that may be added beside it, through
django-allauth's GitHub provider and an OAuth application that has no
access to repositories. With it, who may sign in is an admin setting made
of rules, any one of which admits a person:

- a listed GitHub username;

- membership of a GitHub organisation;

- membership of a team within an organisation, which is how a course
  maps: the course's organisation and its student team, as GitHub
  Classroom arranges them.

Membership is checked at each sign-in and refreshed on a schedule, so
someone removed from a team loses access within that period. The first
platform admin is named in the hub's settings; the others are listed
users or members of a named admin team.

## 5.2 Groups

A group collects sites: a course, a team, a customer. It has leads
(staff, team leads) and its members, listed by an admin or a lead. With
GitHub sign-in it may follow a GitHub team instead, so that its members
are known without listing them.

## 5.3 Owners and entitlements

Every site has one owner, the account it counts against, and may have
other members. An account may own several sites. What an account may
have is its entitlements, set by an admin, with defaults from the hub's
settings, then the group, then the account itself:

| Entitlement | Default | Says |
| --- | --- | --- |
| Sites | 1 | how many sites the account may own |
| Creates its own sites | off | whether the account may create sites itself, up to its number, or only an admin creates them for it |
| Removes its own sites | off | whether the owner may remove a site, or only an admin |
| Plan | the group's | the plan new sites take; an admin may set another per site |
| Custom domains | 0 per site | how many domains of its own each site may have (section 9) |
| MCP access | off | whether the account may use the hub's MCP server, and with which tool sets (section 10) |

- An admin creating a site for an account, or giving an existing site a
  new owner, is refused beyond the owner's number, unless the admin
  raises it.

- Lowering the number below what an account owns keeps its sites and
  refuses new ones.

- A group's bulk creation gives each member of the group one site,
  counted the same way.

### 5.3.1 How entitlements are held and resolved so far

- **The defaults are settings** of the hub, read from the environment:
  `HUB_ENTITLEMENT_SITES`, `HUB_ENTITLEMENT_CREATES_SITES`,
  `HUB_ENTITLEMENT_REMOVES_SITES`, `HUB_ENTITLEMENT_PLAN`,
  `HUB_ENTITLEMENT_CUSTOM_DOMAINS` and `HUB_ENTITLEMENT_MCP_ACCESS`.

- **A group and an account each hold the same fields,** any of them left
  empty to take the level above's. An admin sets them on the group's and
  the account's pages, and an account's own page shows each value with
  the level that set it.

- **An account in several groups** has the most any of them gives: the
  largest number, and a switch on if one group turns it on. A plan has no
  order, so the first group by name that names one decides.

- **Only the number of sites is acted on.** Registering a site (section
  15.3) is refused beyond the owner's number. The others are held and
  shown for what will read them: creating and removing its own sites
  wait on the hub creating sites at all (section 6), the plan on plans
  (section 5.6), custom domains on section 9 and MCP access, with its
  tool sets, on section 10. Giving a site a new owner is not built.

## 5.4 Roles

| Role | Held by | Can |
| --- | --- | --- |
| Platform admin | listed users, the admin team | everything: create and remove sites and groups, set entitlements, plans and quotas, set owners and members, change domains, recreate a site's pod, upgrade site images, read the audit log |
| Group lead | named in the group | read every site in the group and its audit entries; create sites in the group when an admin allows it, in bulk for the group's members |
| Site owner | the account a site counts against | what a member can, and set the site's members and viewers; create and remove its own sites only where its entitlements allow |
| Site member | named on the site | deploy, promote, roll back, start and control rollouts, restart workers (Muru's rolling restart), run the site's declared commands, set maintenance, read logs, events, metrics and command runs, set the site's own settings and its deploy policy, name its trusted publishers (section 5.5), add custom domains within the site's number |
| Site viewer | named on the site | read what members read |

Creating and removing sites, quotas and pod-level actions are admin
operations, except where an owner's entitlements allow it to create or
remove its own sites.

### 5.4.1 What is checked so far

Every action of the service layer finds the rule that admits whoever
asked before it does anything, and refuses without one. A page answers
404 for a site or a group the person may not see and 403 for an action
they have no right to, and shows no action it would refuse.

- **Seeing a site** (`sites_visible_to`): its owner, the accounts named
  on it as members or viewers, the leads of its group, and platform
  admins. Reading a site's state, releases, log, events, command runs,
  deploys and activity asks only this. The service layer's reads of a
  site take whoever is asking and refuse someone who may not see it, as
  its actions do, so that a page, the API and anything else that reads
  cannot forget to ask.

- **A token** narrows all of the above and adds nothing (section
  5.9.1). An action or a read that came with one is refused where the
  token does not reach, whatever its person may do.

- **Acting on a site** (`may_operate`): its owner, its members and
  platform admins. That covers deploying, rollback, promotion, rollouts,
  restarts, maintenance and the declared commands and their runs.

- **Saying who is on a site** (`may_manage_access`): its owner and
  platform admins name its members and viewers, on a page of the site's
  own. Only a platform admin puts a site in a group.

- **Groups:** a platform admin makes and removes groups, sets what they
  give their members and names their leads. A lead sees the group, lists
  and removes its members, and reads its sites.

- **Accounts:** a platform admin makes accounts, disables and enables
  them, gives one a new password, makes one a platform admin and sets its
  entitlements. Nobody disables or demotes the account they are signed in
  with. A person changes their own password.

- **A disabled account** stands on nothing: it keeps its sites and its
  places on sites and in groups, and none of them admits it.

- **A management command** is run by whoever has the hub's own machine,
  and is admitted as that.

Where several rules would admit a person, the entry names the first of
owner, member and platform admin, so an admin acting on a site of their
own is recorded as its owner.

Not checked, because what they guard is not built: a lead creating sites
in the group, an owner creating or removing its own sites, deploy policy,
trusted publishers, custom domains and the pod-level actions.

## 5.5 The repository rule

A repository is tied to a site by being named as one of its trusted
publishers (section 8.5). The rule is then about a workflow, not a
person: a deploy is admitted when the token GitHub signed for the
workflow matches a publisher of the site, by the repository's and its
owner's ids, the workflow, and the branch and environment where the
publisher names them. The hub asks GitHub nothing but its signing keys,
and records which publisher admitted the deploy.

Having write access to a repository makes nobody a member of a site.

## 5.6 Plans

A plan bounds a site: memory and CPU for the pod, the sizes of its
claims, the releases it retains, whether canaries are allowed, and its
scaling bounds. Kubernetes enforces resources through the namespace's
ResourceQuota and LimitRange; the hub refuses member actions beyond the
plan's Muru bounds.

## 5.7 Audit

Every action records who took it, which rule admitted them, the site,
the Muru call with its arguments (secrets redacted), the way it came (a
page, the API or MCP, with the token and the client's name) and its
outcome. For a trusted publisher, who took it is the publisher and the
workflow run.
The hub's audit log is the only record of the person, since Muru's
events name the helper's user (section 11.2).

### 5.7.1 What is recorded so far

Each action adds an entry, whether it was taken on a site, an account or
a group:

- **Who took it,** or nobody for a management command run on the hub's
  machine or for a deploy token, and whether it came from a page, a
  command or the API.

- **The token it came with,** for one that came through the API. A
  token is revoked and never deleted, so an entry goes on naming it.

- **The rule that admitted them:** platform admin, site owner, site
  member, group lead, their own account (a person changing their own
  password, or making or revoking a token of their own), a deploy token
  of the site, or the hub's own machine.

- **What it was taken on,** in words as well as by the site, so that an
  entry outlives a site that is forgotten.

- **The action,** what it was given, whether it succeeded and what came
  of it.

- **The calls made of the site's daemon,** each by its name in
  `muru.admin.v1` (or the helper's own, for a source) with the arguments
  the hub gave it. Only calls that change the site are kept, and a call
  the daemon refused is kept with the failure. A command's inputs lose
  the values of those it declares secret, an environment is kept by its
  names alone, and a source archive by its size. A deploy's entry is made
  when the deploy is queued and gains the calls of its job as the job
  makes them.

A site's page lists its latest entries as its activity, to everyone who
sees the site, and a platform admin reads the whole log on a page of its
own. A password is never in an entry.

Making and revoking a token are actions like any other, and a token
itself is never in an entry.

Not recorded, because what they come from is not built: MCP as a way an
action came, the client's name, and a trusted publisher with its workflow
run. Reading is not recorded.

## 5.8 Local accounts

The hub's accounts are its own: a username and a password held by
Django's own authentication.

- **Sign-in is a setting,** `local` by default. `github` is the method
  of section 5.1, for when it exists.

- **Accounts** are made by an admin, the first with `manage.py
  createsuperuser` and the others on the hub's pages. A superuser is a
  platform admin.

- **The Django admin site is a setting of its own,** `HUB_ADMIN_SITE`,
  off by default since the hub's pages make accounts and groups, and
  turned on by the `just` recipes for a development run.

- **A person** changes their own password, which signs them out
  everywhere else, and an admin can disable an account, which ends its
  sessions and its tokens. An admin can also give an account a new
  password, for a person who has lost theirs.

- **Groups, owners, entitlements, roles, plans and the audit log** work
  on these accounts, and the MCP server's sign-in (section 10.3) and the
  command line tool's (section 16.4) go through the same sign-in page.

- **Development settings are separate from sign-in.** Deploying a
  directory of the hub's own machine from a site's page, and `manage.py
  deploy_site OWNER/NAME PATH`, are for a developer's machine (section
  15.3) and are switched on by a setting of their own, never by the
  sign-in method.

## 5.9 Tokens

Everything that is not a browser reaches the hub with a token: the
command line tool, CI and an MCP client.

| Token | Made by | Can | Lasts |
| --- | --- | --- | --- |
| Personal | a person, on their account page or by `muructl hosting login` | what the person can, narrowed to the sites, the tool sets and the read-only flag chosen when it is made | until its expiry, chosen when it is made |
| Deploy | a member, on a site's page | deploy to that site and follow the deploy | until its expiry or its removal |
| Publisher | the hub, for a workflow that matched a trusted publisher (section 8.5) | deploy to that site and follow the deploy | minutes |

- **A token is shown once** and kept as a hash, with a prefix that says
  which kind it is, so one found in a repository can be recognised.

- **A token can only narrow.** A personal token is checked against the
  person's role at the moment of each call, as section 10.3 describes,
  so removing a person from a site ends what their tokens can do there.

- **Every token is listed** where it was made, with when it was last
  used, and can be revoked there. An admin can revoke any token.

- **A deploy token is a secret someone has to keep,** in a CI system's
  settings. It is how CI deploys until trusted publishing, which needs
  none.

### 5.9.1 What is built so far

Personal tokens and deploy tokens, checked on every call of the API
(section 2.6.1).

- **A personal token** is made on the person's account page, with a
  name, a number of days it lasts (at most 366), whether it only reads,
  and optionally the sites it reaches, each of which the person must be
  able to see. It starts `mhp_`.

- **A deploy token** is made on a page of the site's own by whoever may
  deploy to the site, with a name and a number of days, or none for one
  that lasts until it is revoked. It starts `mhd_`. `manage.py
  deploy_token OWNER/NAME` makes one on the hub's own machine that lasts
  minutes, which `just deploy` uses.

- **Kept as a digest.** A token is 32 random bytes, shown on the page
  that answers its making and never again, and the hub keeps its SHA-256
  and how it starts.

- **What narrows.** A personal token acts as its person, so every rule
  of section 5.4.1 is asked of the person at the moment of the call. On
  top of that a read-only token takes no action, and a token made for
  some sites sees and reaches no other. A token narrowed to sites that
  have all since been removed reaches nothing, not everything.

- **What a deploy token does:** uploading an archive to its site, asking
  how a deploy of its site stands, and following one. Everything else
  refuses it, in the service layer as well as in the API's views. The
  audit entry of its deploy names the token and nobody.

- **What ends a token:** its expiry, its revoking, and for a personal
  token the disabling of its account. A person revokes their own,
  whoever may deploy to a site revokes its deploy tokens, and a platform
  admin revokes any, from the account's page.

- **A token cannot make or revoke tokens.** Those come from a signed-in
  person or the hub's own machine.

- **Signing a tool in** is the device authorisation flow of RFC 8628
  (`hub/hosting/devices.py`). The tool asks, with no token, and is given
  a device code and a user code of eight letters. The person opens
  `/device/`, signed in as for any page, sees what is asking and the
  code it shows, and agrees, choosing the token's name, days, sites and
  whether it only reads, or refuses. The tool asks again every two
  seconds and, once the person has agreed, is given a personal token
  made at that moment: the hub keeps only a digest of the device code
  and never the token's secret. A request lasts ten minutes, gives one
  token, and its answer is recorded in the audit log.

Not built: a token's tool sets for MCP (section 10.3), publisher tokens
(section 8.5), and a list of every token for an admin.
