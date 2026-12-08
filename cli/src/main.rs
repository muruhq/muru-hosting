//! `muru-hosting`: deploy a project to a muru-hosting site and operate the site.
//!
//! A client of the hub's API and of nothing else (specification section
//! 16). Installed also as `muructl-hosting`, so that `muructl hosting ...`
//! runs it once Muru runs external subcommands. A proof of concept, as the
//! hub is: nothing here is stable.

mod api;
mod commands;
mod config;
mod credentials;
mod muru;

use std::io::Write as _;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Args, CommandFactory, FromArgMatches, Parser, Subcommand};

/// What a command's exit status says (specification section 16.2).
pub mod exit {
    pub const FAILED: u8 = 1;
    pub const REFUSED: u8 = 3;
    pub const NOT_STARTED: u8 = 4;
    pub const CANARY_ABORTED: u8 = 5;
    pub const UNREACHABLE: u8 = 6;
}

#[derive(Parser)]
#[command(
    name = "muru-hosting",
    version,
    about = "Deploy a project to a muru-hosting site and operate the site",
    long_about = "Deploy a project to a muru-hosting site and operate the site, from the \
                  project's directory.\n\nThe hub and the site are the first given of a flag, an \
                  environment variable and the project's [tool.muru-hosting] table. muru-hosting \
                  is a proof of concept: nothing here is stable.",
    after_help = "Exit status: 0 done, 1 failed, 2 wrong usage, 3 refused by the hub, 4 the \
                  release did not start, 5 the canary was aborted, 6 the hub or the site did \
                  not answer."
)]
struct Cli {
    #[command(flatten)]
    global: Global,

    #[command(subcommand)]
    command: Action,
}

#[derive(Args, Clone)]
pub struct Global {
    /// The hub's address, such as https://hosting.example.com
    #[arg(long, global = true, env = "MURU_HOSTING_HUB", value_name = "URL")]
    pub hub: Option<String>,

    /// The site, as OWNER/NAME
    #[arg(long, global = true, env = "MURU_HOSTING_SITE", value_name = "OWNER/NAME")]
    pub site: Option<String>,

    /// Another target the project names, in place of its default
    #[arg(long, global = true, env = "MURU_HOSTING_TARGET", value_name = "NAME")]
    pub target: Option<String>,

    /// Answer in JSON, as the hub gave it
    #[arg(long, global = true)]
    pub json: bool,

    /// The project's directory, in place of the current one
    #[arg(long, short = 'C', global = true, value_name = "DIR")]
    pub chdir: Option<PathBuf>,
}

#[derive(Subcommand)]
enum Action {
    /// Sign in to a hub, through its page in your browser
    Login {
        /// Read a token made on the hub's account page from standard input, and keep that
        #[arg(long)]
        with_token: bool,

        /// Show the page's address without opening a browser
        #[arg(long)]
        no_browser: bool,
    },

    /// Forget the token kept for a hub
    Logout,

    /// Say who is signed in, and what their token reaches
    Whoami,

    /// List the sites you can see
    Sites,

    /// Name the site this project deploys to, in the project's settings
    Link {
        /// The site, as OWNER/NAME
        site: String,
    },

    /// Upload the project and deploy it
    Deploy(DeployArgs),

    /// Show how the site stands
    Status,

    /// Let a deploy that waits for a member's approval move traffic as it asked
    Approve {
        /// The deploy's number, as `deploy` gave it
        deploy: u64,
    },

    /// Turn down a deploy that waits for a member's approval, and stop its release
    Decline {
        /// The deploy's number, as `deploy` gave it
        deploy: u64,
    },

    /// Show the site's deploy policy, or set it
    Policy {
        /// How a deploy may move traffic: asked, as each deploy asks; canary, a deploy that asks
        /// to switch goes as a canary; approval, a release waits held until a member approves it
        #[arg(long, value_parser = ["asked", "canary", "approval"])]
        traffic: Option<String>,

        /// Take only deploys of a commit with no uncommitted changes: true or false
        #[arg(long)]
        committed_only: Option<bool>,
    },

    /// The site's own environment variables: show them, or set or remove some
    Env {
        #[command(subcommand)]
        command: Option<EnvCommand>,
    },

    /// The site's secrets: show which have a value, or set or remove one
    Secret {
        #[command(subcommand)]
        command: Option<SecretCommand>,
    },

    /// Deploy the serving release's source again, for the site's settings to reach its workers
    Redeploy {
        /// Return once the deploy is queued
        #[arg(long)]
        no_wait: bool,
    },

    /// Open the site in a browser
    Open {
        /// Open the site's page on the hub in its place
        #[arg(long)]
        hub_page: bool,
    },

    /// Open a release in a browser before it takes traffic
    ///
    /// The browser is given a link that works once, and from then on its
    /// requests go to the release, whatever serves everyone else, until
    /// it closes or visits /_muru/preview/leave. A link, and the header
    /// `--header` prints, let whoever holds them see the release: treat
    /// them as a password for it.
    Preview {
        /// The release, such as r7; the site's one held release unless given
        release: Option<String>,

        /// Print the links and open nothing
        #[arg(long)]
        print: bool,

        /// Print the Muru-Preview header, which previews the release for curl or a test client
        #[arg(long, conflicts_with = "print")]
        header: bool,

        /// How long the links last, in seconds: a minute unless given, an hour at most
        #[arg(long, value_name = "SECONDS")]
        valid_for: Option<u64>,

        /// End every link, cookie and header given out before
        #[arg(long)]
        new_secret: bool,
    },

    /// The site's releases
    Release {
        #[command(subcommand)]
        command: ReleaseCommand,
    },

    /// Move traffic back to the release that served before
    Rollback,

    /// Move traffic to a release
    Promote {
        /// The release, such as r7
        release: String,
    },

    /// The site's rollout: show it, start a canary, or control one
    Rollout {
        #[command(subcommand)]
        command: Option<RolloutCommand>,
    },

    /// Restart the serving release's workers, one at a time
    Restart {
        /// Stop a restart that is under way
        #[arg(long)]
        cancel: bool,
    },

    /// Turn the maintenance page on or off
    Maintenance {
        #[arg(value_parser = ["on", "off"])]
        state: String,
    },

    /// The commands the serving release declares
    Command {
        #[command(subcommand)]
        command: DeclaredCommand,
    },

    /// Show the serving release's log
    Logs {
        /// How many of its last lines
        #[arg(long, short = 'n', default_value_t = 100)]
        lines: u32,

        /// Keep showing lines as they are written
        #[arg(long, short = 'f')]
        follow: bool,
    },

    /// Show the site's events
    Events {
        /// How many of the most recent
        #[arg(long, short = 'n', default_value_t = 30)]
        last: u32,

        /// Keep showing events as they are recorded
        #[arg(long, short = 'f')]
        follow: bool,
    },

    /// Print the script that makes a shell complete the tool's commands and flags
    ///
    /// The script completes both of the tool's names, so `muructl hosting`
    /// completes once muructl's own completion is set up. Load it when the
    /// shell starts: `eval "$(muru-hosting completion zsh)"` in ~/.zshrc
    /// after compinit, `eval "$(muru-hosting completion bash)"` in
    /// ~/.bashrc, or `muru-hosting completion fish | source` in fish's
    /// config.fish.
    Completion {
        /// The shell
        shell: CompletionShell,
    },
}

/// A shell the tool writes completion for.
#[derive(Clone, Copy, clap::ValueEnum)]
pub enum CompletionShell {
    Bash,
    Zsh,
    Fish,
}

/// Write the completion script for a shell, for each name the tool is installed as.
fn completion(shell: CompletionShell) -> u8 {
    let shell = match shell {
        CompletionShell::Bash => clap_complete::Shell::Bash,
        CompletionShell::Zsh => clap_complete::Shell::Zsh,
        CompletionShell::Fish => clap_complete::Shell::Fish,
    };
    let mut script = Vec::new();

    for name in ["muru-hosting", "muructl-hosting"] {
        clap_complete::generate(shell, &mut Cli::command(), name, &mut script);
    }

    // Written at once, so that a reader that stops early, as `head` does,
    // ends it quietly.

    match std::io::stdout().write_all(&script) {
        Err(error) if error.kind() != std::io::ErrorKind::BrokenPipe => {
            eprintln!("error: writing the script: {error}");

            exit::FAILED
        }
        _ => 0,
    }
}

#[derive(Args)]
pub struct DeployArgs {
    /// What the deploy is, in a few words
    #[arg(long, short = 'm', value_name = "TEXT")]
    pub description: Option<String>,

    /// Start the release and leave traffic where it is
    #[arg(long, conflicts_with = "canary")]
    pub hold: bool,

    /// Move traffic step by step, as rising percentages such as 10,50
    #[arg(long, value_name = "STEPS", num_args = 0..=1, default_missing_value = "")]
    pub canary: Option<String>,

    /// How a canary's releases are sized: own, each at its own size, or shared, the two sharing
    /// the serving release's workers by their shares of the traffic
    #[arg(long, value_parser = ["own", "shared"])]
    pub capacity: Option<String>,

    /// A declared command to run with the release before it takes traffic; may be given again
    #[arg(long, value_name = "COMMAND")]
    pub before_traffic: Vec<String>,

    /// Say what would be deployed, and stop
    #[arg(long)]
    pub dry_run: bool,

    /// Return once the deploy is queued
    #[arg(long)]
    pub no_wait: bool,

    /// Upload without having muructl check that the application loads
    #[arg(long)]
    pub no_check: bool,
}

#[derive(Subcommand)]
enum ReleaseCommand {
    /// List the site's releases, newest first
    List,

    /// Remove old releases, and the sources no release is left from
    Prune {
        /// How many of the newest to keep, beside the serving release and the one a rollback restores
        #[arg(long, default_value_t = 3)]
        keep: u32,

        /// Say what would go, and remove nothing
        #[arg(long)]
        dry_run: bool,
    },
}

#[derive(Subcommand)]
pub enum RolloutCommand {
    /// Start a canary of a held release
    Start {
        /// The held release, such as r7
        release: String,

        /// Its steps, as rising percentages
        #[arg(long, default_value = "10,50")]
        steps: String,

        /// How long each step holds, in seconds
        #[arg(long, default_value_t = 60)]
        step_hold: u64,

        /// The requests a step needs before it is judged
        #[arg(long, default_value_t = 20)]
        min_requests: u64,

        /// own: each release at its own size; shared: the two share the serving release's
        /// workers, each by its share of the traffic
        #[arg(long, value_parser = ["own", "shared"], default_value = "own")]
        capacity: String,
    },

    /// Hold the rollout at its step
    Pause,

    /// Let a paused rollout go on
    Resume,

    /// Give the candidate all the traffic now
    Promote,

    /// Take the candidate out of traffic
    Abort,
}

#[derive(Subcommand)]
pub enum EnvCommand {
    /// Set variables, which the site's next release takes
    Set {
        /// A variable, as NAME=VALUE; may be given again
        #[arg(value_name = "NAME=VALUE", required = true)]
        variables: Vec<String>,
    },

    /// Remove variables
    Unset {
        /// A variable's name; may be given again
        #[arg(value_name = "NAME", required = true)]
        names: Vec<String>,
    },
}

#[derive(Subcommand)]
pub enum SecretCommand {
    /// Give a secret a value, read from standard input and never shown again
    Set {
        /// The secret's name, as the project names it, such as stripe_key
        name: String,
    },

    /// Remove a secret's value
    Remove {
        /// The secret's name
        name: String,
    },
}

#[derive(Subcommand)]
pub enum DeclaredCommand {
    /// List the commands, with what each takes
    List,

    /// Run one, and show what it writes
    Run {
        /// The command's name
        name: String,

        /// An input, as NAME=VALUE; may be given again
        #[arg(value_name = "NAME=VALUE")]
        inputs: Vec<String>,

        /// Return once the run has started
        #[arg(long)]
        no_wait: bool,
    },
}

fn run(cli: Cli) -> anyhow::Result<u8> {
    // Completion needs no project, hub or token, so it works wherever the
    // shell starts.

    if let Action::Completion { shell } = cli.command {
        return Ok(completion(shell));
    }

    let context = commands::Context::new(cli.global)?;

    match cli.command {
        Action::Login {
            with_token,
            no_browser,
        } => commands::login(&context, with_token, no_browser),
        Action::Logout => commands::logout(&context),
        Action::Whoami => commands::whoami(&context),
        Action::Sites => commands::sites(&context),
        Action::Link { site } => commands::link(&context, &site),
        Action::Deploy(arguments) => commands::deploy(&context, &arguments),
        Action::Status => commands::status(&context),
        Action::Approve { deploy } => commands::act(&context, &format!("/deploys/{deploy}/approve"), None),
        Action::Decline { deploy } => commands::act(&context, &format!("/deploys/{deploy}/decline"), None),
        Action::Policy {
            traffic,
            committed_only,
        } => commands::site_policy(&context, traffic, committed_only),
        Action::Env { command } => commands::site_env(&context, command),
        Action::Secret { command } => commands::site_secret(&context, command),
        Action::Redeploy { no_wait } => commands::redeploy(&context, no_wait),
        Action::Open { hub_page } => commands::open(&context, hub_page),
        Action::Preview {
            release,
            print,
            header,
            valid_for,
            new_secret,
        } => commands::preview(&context, release, print, header, valid_for, new_secret),
        Action::Release {
            command: ReleaseCommand::List,
        } => commands::releases(&context),
        Action::Release {
            command: ReleaseCommand::Prune { keep, dry_run },
        } => commands::prune(&context, keep, dry_run),
        Action::Rollback => commands::act(&context, "/rollback", None),
        Action::Promote { release } => commands::act(&context, &format!("/releases/{release}/promote"), None),
        Action::Rollout { command } => commands::rollout(&context, command),
        Action::Restart { cancel } => commands::act(
            &context,
            if cancel { "/restart/cancel" } else { "/restart" },
            None,
        ),
        Action::Maintenance { state } => {
            let on = serde_json::json!({"on": state == "on"});

            commands::act(&context, "/maintenance", Some(&on))
        }
        Action::Command { command } => commands::declared(&context, command),
        Action::Logs { lines, follow } => commands::logs(&context, lines, follow),
        Action::Events { last, follow } => commands::events(&context, last, follow),
        Action::Completion { shell } => Ok(completion(shell)),
    }
}

/// Read the command line, under the name the tool was run by.
///
/// Run as `muructl hosting`, which muructl says with `MURUCTL` in the
/// environment, its help and its errors name that command.
fn parse() -> Cli {
    if std::env::var_os("MURUCTL").is_none() {
        return Cli::parse();
    }

    let matches = Cli::command().bin_name("muructl hosting").get_matches();

    Cli::from_arg_matches(&matches).unwrap_or_else(|error| error.exit())
}

fn main() -> ExitCode {
    let cli = parse();

    match run(cli) {
        Ok(status) => ExitCode::from(status),
        Err(error) => {
            eprintln!("error: {error:#}");

            // What kind of failure it was is in the exit status, for a
            // workflow to act on.

            let status = if let Some(refusal) = error.downcast_ref::<api::Refusal>() {
                if refusal.status == 502 {
                    exit::UNREACHABLE
                } else {
                    exit::REFUSED
                }
            } else if error.downcast_ref::<api::Unreachable>().is_some() {
                exit::UNREACHABLE
            } else {
                exit::FAILED
            };

            ExitCode::from(status)
        }
    }
}
