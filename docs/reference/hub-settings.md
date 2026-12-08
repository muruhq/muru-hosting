# The hub's settings

The hub reads its settings from its environment when it starts. A
switch is on when its value is `1`, `true`, `yes` or `on`, and off
otherwise.

| Variable | Default | Gives |
| --- | --- | --- |
| `HUB_DEBUG` | off | Django's debug mode, for a development run. With it the hub serves its own static files and needs no secret key |
| `HUB_SECRET_KEY` | none | Django's secret key. Required unless `HUB_DEBUG` is on |
| `HUB_ALLOWED_HOSTS` | `localhost,.localhost,127.0.0.1` | The host names the hub answers to, separated by commas |
| `HUB_URL` | `http://127.0.0.1:7080` | Where the hub answers, for links to it from outside |
| `HUB_SIGN_IN` | `local` | How people sign in. `local` is accounts of the hub's own, each a username and a password. `github` is accepted as a value, and with it nobody can sign in, since the hub has no sign-in through GitHub |
| `HUB_ADMIN_SITE` | off | Serves the Django admin site at `/admin/` |
| `HUB_DEPLOY_FROM_DISK` | off | Lets a site's page deploy a directory of the hub's own machine. It is for a developer's machine alone: anywhere else it would hand a member every directory the hub can read |
| `HUB_MAX_ARCHIVE_BYTES` | `104857600` | The largest source archive the API takes, in bytes |
| `DATABASE_URL` | none | The hub's database, as a URL that names Postgres. With none, the hub uses SQLite in a file of its data directory |
| `MURU_DATA_DIR` | `.muru-hosting/hub/` in the checkout | The hub's data directory, which holds its SQLite database and the source archives it has been sent. Muru sets it for an application it runs |

The `just` recipes that run the hub (`just dev`, `just hub`, `just
worker`, `just manage`) turn on `HUB_DEBUG`, `HUB_ADMIN_SITE` and
`HUB_DEPLOY_FROM_DISK`.

## What an account may have

These give what an account may have until its group or an admin says
otherwise.

| Variable | Default | Gives |
| --- | --- | --- |
| `HUB_ENTITLEMENT_SITES` | `1` | How many sites an account may own |
| `HUB_ENTITLEMENT_CREATES_SITES` | off | Whether an account may create sites |
| `HUB_ENTITLEMENT_REMOVES_SITES` | off | Whether an account may remove its sites |
| `HUB_ENTITLEMENT_PLAN` | none | The plan an account is on |
| `HUB_ENTITLEMENT_CUSTOM_DOMAINS` | `0` | How many custom domains an account may have |
| `HUB_ENTITLEMENT_MCP_ACCESS` | off | Whether an account may use the hub from an AI assistant |
