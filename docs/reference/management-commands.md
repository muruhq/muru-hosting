# Management commands

These commands are run on the hub's own machine, with the hub's
settings, as `python manage.py COMMAND`. In a checkout, `just manage
COMMAND` runs one with the development settings. Whoever can run them
is trusted as the hub itself is: they ask for no account and no token.

## The hub's own

| Command | Does |
| --- | --- |
| `register_site OWNER/NAME` | Records a site whose daemon and helper run on this machine. The hub then deploys the hello site to it |
| `forget_site OWNER/NAME` | Forgets a site that runs on this machine. The site's daemon and its files are left as they are |
| `deploy_site OWNER/NAME PATH` | Queues a deploy of a directory to a site, which the jobs worker carries out. The commit is recorded when the directory is a git checkout with no uncommitted changes |
| `deploy_token OWNER/NAME` | Makes a deploy token for a site and prints it. The token deploys to that site through the hub's API and does nothing else |

### register_site

The owner's account must exist, and the site is refused beyond the
number of sites its owner may have.

| Flag | Gives |
| --- | --- |
| `--helper HOST:PORT` | The address of the site's helper |
| `--token-file FILE` | A file holding the helper's token |
| `--site-dir DIR` | The site's directory, as its daemon reads it |
| `--url URL` | Where the site answers |
| `--check` | Only says whether the site could be registered, and needs none of the other flags |

`just site-up OWNER/NAME` starts a site's daemon and helper on this
machine and runs this command with what it started.

### deploy_token

| Flag | Gives |
| --- | --- |
| `--name TEXT` | What the token is for, as the site's page shows it |
| `--minutes N` | How many minutes the token lasts: 15 unless given |

## Django's and the job queue's

| Command | Does |
| --- | --- |
| `migrate` | Makes the hub's database, or brings it up to date |
| `createsuperuser` | Makes an account that is a platform admin. The first account is made this way, and the others on the hub's Accounts page |
| `db_worker` | Runs the jobs worker, which carries out deploys. `just dev` runs it beside the hub, and `just worker` runs it on its own |
