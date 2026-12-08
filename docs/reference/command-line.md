# The command line tool

`muru-hosting` deploys a project to a site and operates the site, from
the project's directory. It is also installed as `muructl-hosting`, so
that `muructl hosting ...` runs it: the two forms are the same command.

It talks to the hub's API and to nothing else. For a deploy it runs the
`muructl` it finds beside the project to read, check and pack the
project: the one that ran it as `muructl hosting`, else the one in the
project's `.venv`, else the one on the path.

## Commands

| Command | Does |
| --- | --- |
| `login` | Sign in to a hub through its page in your browser. `--with-token` reads a token made on the hub's account page from standard input, and `--no-browser` shows the page's address without opening it |
| `logout` | Forget the token kept for a hub |
| `whoami` | Say who is signed in, and what the token reaches |
| `sites` | List the sites you can see |
| `link OWNER/NAME` | Name the site the project deploys to, in the project's settings |
| `deploy` | Check, pack and upload the project, and follow the deploy to its end |
| `redeploy` | Deploy the serving release's source again, so that a change to the site's variables and secrets reaches its workers |
| `status` | Show how the site stands |
| `open` | Open the site in a browser, or with `--hub-page` its page on the hub |
| `preview [RELEASE]` | Open a release in a browser before it takes traffic: the site's one held release unless one is named |
| `release list` | List the site's releases, newest first |
| `release prune` | Remove old releases and the sources no release is left from, keeping the newest `--keep N`; `--dry-run` says what would go |
| `promote RELEASE` | Move traffic to a release |
| `rollback` | Move traffic back to the release that served before |
| `rollout` | Show the site's rollout. `rollout start RELEASE` starts a canary of a held release, and `rollout pause`, `resume`, `promote` and `abort` control one |
| `approve DEPLOY`, `decline DEPLOY` | Let a deploy that waits for a member's approval go on, or turn it down |
| `policy` | Show the site's deploy policy, or set it with `--traffic asked\|canary\|approval` and `--committed-only true\|false` |
| `restart` | Restart the serving release's workers, one at a time; `--cancel` stops a restart under way |
| `maintenance on\|off` | Turn the maintenance page on or off |
| `command list` | List the commands the serving release declares |
| `command run NAME [INPUT=VALUE]...` | Run a declared command and show what it writes, exiting with its status |
| `env` | Show the site's own environment variables. `env set NAME=VALUE...` sets some and `env unset NAME...` removes some |
| `secret` | Show the site's secrets and whether each has a value. `secret set NAME` reads a value from standard input, and `secret remove NAME` removes one |
| `logs` | Show the last lines of the serving release's log, `-n` of them, or follow it with `--follow` |
| `events` | Show the site's most recent events, `-n` of them, or follow them with `--follow` |
| `completion bash\|zsh\|fish` | Print the script that makes a shell complete the tool's commands |

Every command takes these flags:

| Flag | Environment variable | Gives |
| --- | --- | --- |
| `--hub URL` | `MURU_HOSTING_HUB` | The hub's address |
| `--site OWNER/NAME` | `MURU_HOSTING_SITE` | The site |
| `--target NAME` | `MURU_HOSTING_TARGET` | Another target the project names, in place of its default |
| `--json` | | The answer in JSON, as the hub gave it |
| `-C DIR` | | The project's directory, in place of the current one |

The hub and the site are each the first given of the flag, the
environment variable and the project's settings. With none of those, the
hub is the one last signed in to.

## A deploy

`deploy` reads the project with `muructl`, has it check that the
application loads, packs the source and uploads it. It then shows each
step of the deploy until the release serves, is held, or has failed.

| Flag | Does |
| --- | --- |
| `-m TEXT` | Says what the deploy is, in a few words |
| `--hold` | Starts the release and leaves traffic where it is |
| `--canary [STEPS]` | Moves traffic step by step, as rising percentages such as `10,50` |
| `--capacity own\|shared` | Sizes a canary's releases each at its own size, or has the two share the serving release's workers |
| `--before-traffic COMMAND` | Runs a command the project declares with the new release before it takes traffic; may be given again |
| `--dry-run` | Says what would be deployed and which secrets the site lacks, and stops |
| `--no-wait` | Returns once the deploy is queued |
| `--no-check` | Uploads without having `muructl` check that the application loads |

Where the code came from goes with a deploy: the commit, the branch and
whether the checkout had uncommitted changes. A site whose policy takes
committed code only refuses a checkout with uncommitted changes.

When a release does not start, the tool prints the reason Muru gave and
the last lines of that release's log.

## A preview

`preview` gives your browser a link that works once. From then on that
browser's requests to the site go to the release, whatever serves
everyone else, until the browser closes or visits `/_muru/preview/leave`
at the site's address.

| Flag | Does |
| --- | --- |
| `--print` | Prints the links and opens nothing |
| `--header` | Prints the `Muru-Preview` header, which previews the release for curl or a test client |
| `--valid-for SECONDS` | Says how long the links last: a minute unless given, an hour at most |
| `--new-secret` | Ends every link, cookie and header given out before |

A link, until it is used, and the header let whoever holds them see the
release. Treat them as a password for it.

```console
$ curl -H "$(muructl hosting preview --header)" https://blog.example.com/
```

## The project's settings

A project says where it deploys in a table of its `pyproject.toml`,
which `link` writes:

```toml
[tool.muru-hosting]
hub = "https://hosting.example.com"
site = "acme/shop"

[tool.muru-hosting.targets.staging]
site = "acme/shop-staging"

[tool.muru-hosting.deploy]
before_traffic = ["migrate"]
strategy = "canary"
steps = [10, 50]
```

| Key | Gives |
| --- | --- |
| `hub` | The hub's address |
| `site` | The site, as `OWNER/NAME` |
| `targets.NAME.site`, `targets.NAME.hub` | Another site to deploy to, chosen with `--target NAME`, and its hub where that differs |
| `deploy.before_traffic` | The declared commands to run with a new release before it takes traffic |
| `deploy.strategy` | How traffic moves: `switch`, at once; `canary`, step by step; `hold`, not until a person promotes the release |
| `deploy.steps` | A canary's steps, as rising percentages |
| `deploy.step_hold` | How long each step of a canary holds, in seconds |
| `deploy.min_requests` | The requests a step needs before it is judged |
| `deploy.capacity` | `own` or `shared`, as `--capacity` |

A flag given to `deploy` takes the place of the table's setting. A
site's own deploy policy can make a deploy stricter than the project
asks, and the tool says when it has.

A project that keeps its Muru settings in `muru.toml` keeps these in
`muru.hosting.toml` beside it, with the same keys at the top level.

Nothing secret belongs in the table. It is committed with the project,
so that everyone who works on it deploys to the same site.

## Tokens

`login` keeps a token for the hub: in the keychain on macOS, and in
`~/.config/muru-hosting/credentials.toml`, readable by you alone,
elsewhere or with `MURU_HOSTING_KEYCHAIN=0`.

`MURU_HOSTING_TOKEN` in the environment is used in place of a kept
token. That is how a deploy token reaches the tool in CI. A deploy token
deploys to its one site and follows that deploy, and takes no other
action.

## Exit status

| Status | Means |
| --- | --- |
| 0 | Done |
| 1 | Failed |
| 2 | Wrong usage |
| 3 | Refused by the hub |
| 4 | The release did not start |
| 5 | The canary was aborted |
| 6 | The hub or the site did not answer |
