//! What each command does: settle the hub and the site, call the hub, and say what came of it.

use std::env;
use std::io::{self, BufRead, IsTerminal, Read};
use std::process::{Command, Stdio};
use std::thread::sleep;
use std::time::{Duration, Instant};

use anyhow::{Context as _, Result, anyhow, bail};
use serde_json::{Value, json};

use crate::api::{self, Api, Refusal, Unreachable};
use crate::config::{self, Given, Project, Resolved};
use crate::credentials;
use crate::muru::{self, Muructl};
use crate::{DeclaredCommand, DeployArgs, EnvCommand, Global, RolloutCommand, SecretCommand, exit};

/// What every command starts from: the project, and what it acts on.
pub struct Context {
    global: Global,
    project: Project,
    resolved: Resolved,
}

impl Context {
    /// Read the project in the directory asked for and settle the hub and the site.
    pub fn new(global: Global) -> Result<Context> {
        let dir = match &global.chdir {
            Some(dir) => dir.clone(),
            None => env::current_dir().context("finding the current directory")?,
        };

        if !dir.is_dir() {
            bail!("{} is not a directory", dir.display());
        }

        // The whole path, which messages name plainly wherever the tool
        // runs from, and which a muructl older than 0.1.0a41 needs to check
        // the project.

        let dir = dir
            .canonicalize()
            .with_context(|| format!("finding {}", dir.display()))?;

        let project = config::read_project(&dir)?;
        let given = Given {
            hub: global.hub.clone(),
            site: global.site.clone(),
            target: global.target.clone(),
        };
        let resolved = config::resolve(&given, &project.settings, credentials::last_hub().as_deref())?;

        Ok(Context {
            global,
            project,
            resolved,
        })
    }

    fn hub(&self) -> Result<&str> {
        self.resolved
            .hub
            .as_ref()
            .map(|(hub, _)| hub.as_str())
            .ok_or_else(|| {
                anyhow!(
                    "no hub to talk to: give --hub, set MURU_HOSTING_HUB, or name it in the project \
                 with `muructl hosting link`"
                )
            })
    }

    fn api(&self) -> Result<Api> {
        let hub = self.hub()?;
        let (token, _) = credentials::token(hub)
            .ok_or_else(|| anyhow!("not signed in to {hub}: run `muructl hosting login --hub {hub}`"))?;

        Ok(Api::new(hub, Some(token)))
    }

    fn site(&self) -> Result<&str> {
        self.resolved
            .site
            .as_ref()
            .map(|(site, _)| site.as_str())
            .ok_or_else(|| {
                anyhow!(
                    "no site named: give --site OWNER/NAME, or name it in the project with `muructl \
                 hosting link OWNER/NAME`"
                )
            })
    }

    fn site_path(&self, rest: &str) -> Result<String> {
        Ok(format!("/sites/{}{rest}", self.site()?))
    }

    /// Say which hub and site a command acts on, and where each choice came from.
    fn announce(&self) {
        if let Some((hub, from)) = &self.resolved.hub {
            eprintln!("hub:  {hub} (from {from})");
        }

        if let Some((site, from)) = &self.resolved.site {
            let target = self
                .resolved
                .target
                .as_ref()
                .map(|name| format!(", target {name}"));

            eprintln!("site: {site} (from {from}{})", target.unwrap_or_default());
        }
    }

    fn print_json(&self, given: &Value) -> bool {
        if self.global.json {
            println!("{}", serde_json::to_string_pretty(given).unwrap_or_default());
        }

        self.global.json
    }
}

fn text<'a>(given: &'a Value, key: &str) -> &'a str {
    given[key].as_str().unwrap_or("")
}

/// Write rows as columns, each as wide as its widest cell.
fn table(headings: &[&str], rows: &[Vec<String>]) {
    let mut widths: Vec<usize> = headings.iter().map(|heading| heading.len()).collect();

    for row in rows {
        for (width, cell) in widths.iter_mut().zip(row) {
            *width = (*width).max(cell.chars().count());
        }
    }

    let line = |cells: Vec<&str>| {
        let padded: Vec<String> = cells
            .iter()
            .zip(&widths)
            .map(|(cell, width)| format!("{cell:<width$}"))
            .collect();

        println!("{}", padded.join("  ").trim_end());
    };

    line(headings.to_vec());

    for row in rows {
        line(row.iter().map(String::as_str).collect());
    }
}

/// Write a time the daemon gave, in milliseconds since 1970, as a date and time in UTC.
fn when(unix_ms: &Value) -> String {
    let Some(milliseconds) = unix_ms
        .as_str()
        .and_then(|written| written.parse::<i64>().ok())
        .or_else(|| unix_ms.as_i64())
    else {
        return String::new();
    };

    let seconds = milliseconds.div_euclid(1000);
    let (days, rest) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));

    // Days since 1970 to a date of the civil calendar.

    let shifted = days + 719_468;
    let era = shifted.div_euclid(146_097);
    let day_of_era = shifted.rem_euclid(146_097);
    let year_of_era = (day_of_era - day_of_era / 1460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_shifted = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_shifted + 2) / 5 + 1;
    let month = if month_shifted < 10 {
        month_shifted + 3
    } else {
        month_shifted - 9
    };
    let year = year_of_era + era * 400 + i64::from(month <= 2);

    format!(
        "{year:04}-{month:02}-{day:02} {:02}:{:02}:{:02}",
        rest / 3600,
        rest % 3600 / 60,
        rest % 60
    )
}

fn hostname() -> String {
    Command::new("hostname")
        .output()
        .ok()
        .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| "this machine".to_string())
}

fn browse(url: &str) -> bool {
    let opener = if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };

    Command::new(opener)
        .arg(url)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|status| status.success())
}

/// Sign in to a hub, and keep the token it gives.
pub fn login(context: &Context, with_token: bool, no_browser: bool) -> Result<u8> {
    let hub = context.hub()?;

    let token = if with_token {
        let mut given = String::new();
        io::stdin().lock().read_line(&mut given)?;

        given.trim().to_string()
    } else {
        device_sign_in(hub, no_browser)?
    };

    if token.is_empty() {
        bail!("no token was given");
    }

    // The token is tried before it is kept, and says whose it is.

    let who = Api::new(hub, Some(token.clone())).get("/whoami")?;
    let account = text(&who, "account");
    let kept = credentials::keep(hub, &token, account)?;

    if !context.print_json(&json!({"hub": hub, "account": account, "kept": kept.says()})) {
        println!(
            "Signed in to {hub} as {account}. The token is kept in {}.",
            kept.says()
        );
    }

    Ok(0)
}

/// Take a person through the hub's page, and return the token it then gives.
fn device_sign_in(hub: &str, no_browser: bool) -> Result<String> {
    let api = Api::new(hub, None);
    let started = api.post(
        "/device",
        Some(&json!({"client": format!("muru-hosting on {}", hostname())})),
    )?;
    let page = text(&started, "verification_uri_complete");

    eprintln!("To sign in to {hub}, check that the hub's page shows this code, and agree there:\n");
    eprintln!("    {}\n", text(&started, "user_code"));

    if no_browser || !browse(page) {
        eprintln!("Open {page}\n");
    } else {
        eprintln!("Your browser is opening {page}\n");
    }

    let interval = Duration::from_secs(started["interval"].as_u64().unwrap_or(2).max(1));
    let deadline = Instant::now() + Duration::from_secs(started["expires_in"].as_u64().unwrap_or(600));
    let asking = json!({"device_code": text(&started, "device_code")});

    while Instant::now() < deadline {
        sleep(interval);

        match api.post("/device/token", Some(&asking)) {
            Ok(given) => return Ok(text(&given, "token").to_string()),
            Err(error) => {
                let waiting = error
                    .downcast_ref::<Refusal>()
                    .is_some_and(|refusal| refusal.code == "authorization_pending");

                if !waiting {
                    return Err(error);
                }
            }
        }
    }

    bail!("nobody answered in time: run the command again")
}

/// Forget the token kept for a hub.
pub fn logout(context: &Context) -> Result<u8> {
    let hub = context.hub()?;
    let had = credentials::forget(hub)?;

    if !context.print_json(&json!({"hub": hub, "forgotten": had})) {
        if had {
            println!("The token for {hub} is forgotten here. Revoke it on your account page to end it.");
        } else {
            println!("No token was kept for {hub}.");
        }
    }

    Ok(0)
}

/// Say who is signed in.
pub fn whoami(context: &Context) -> Result<u8> {
    let hub = context.hub()?;
    let (_, kept) = credentials::token(hub)
        .ok_or_else(|| anyhow!("not signed in to {hub}: run `muructl hosting login`"))?;
    let who = context.api()?.get("/whoami")?;

    if context.print_json(&who) {
        return Ok(0);
    }

    let token = &who["token"];
    let reach = match token["sites"].as_array() {
        Some(sites) => sites
            .iter()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>()
            .join(", "),
        None => "every site".to_string(),
    };
    let does = if token["read_only"].as_bool() == Some(true) {
        "reads"
    } else if text(token, "kind") == "deploy" {
        "deploys to"
    } else {
        "reads and changes"
    };

    match who["account"].as_str() {
        Some(account) => println!("{account} at {hub}"),
        None => println!("A deploy token at {hub}"),
    }

    println!("token: {}, which {does} {reach}", text(token, "name"));

    if let Some(expires) = token["expires"].as_str() {
        println!("       expires {}", &expires[..expires.len().min(10)]);
    }

    println!("       from {}", kept.says());

    Ok(0)
}

/// List the sites the person can see.
pub fn sites(context: &Context) -> Result<u8> {
    let listed = context.api()?.get("/sites")?;

    if context.print_json(&listed) {
        return Ok(0);
    }

    let rows: Vec<Vec<String>> = listed["sites"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .map(|site| {
            vec![
                text(site, "site").to_string(),
                text(site, "state").to_string(),
                text(site, "address").to_string(),
            ]
        })
        .collect();

    if rows.is_empty() {
        println!("You can see no sites at {}.", context.hub()?);
    } else {
        table(&["SITE", "STATE", "ADDRESS"], &rows);
    }

    Ok(0)
}

/// Write the site a project deploys to into the project's settings.
pub fn link(context: &Context, site: &str) -> Result<u8> {
    // The hub is written where a flag gives it, and where the project names
    // none yet, so that the file is enough for whoever else deploys from it.

    let unnamed = context.project.settings.default.hub.is_none() && context.global.target.is_none();
    let hub = match &context.global.hub {
        Some(hub) => Some(hub.clone()),
        None if unnamed => context.resolved.hub.as_ref().map(|(hub, _)| hub.clone()),
        None => None,
    };

    // The site is looked for at the hub the link is for, so that a mistyped
    // site, or one the person cannot see, is not linked. Where that cannot
    // be asked, the name is written as given, since a project may be linked
    // before its person signs in.

    let looked_at = hub
        .as_deref()
        .or_else(|| context.resolved.hub.as_ref().map(|(hub, _)| hub.as_str()));
    let unchecked = look_for_site(looked_at, site)?;

    if let Some(why) = &unchecked {
        eprintln!("warning: {site} was not looked for, since {why}");
    }

    let path = config::link(
        &context.project.dir,
        site,
        hub.as_deref(),
        context.global.target.as_deref(),
    )?;
    let said = json!({
        "file": path,
        "site": site,
        "hub": hub,
        "target": context.global.target,
        "checked": unchecked.is_none(),
    });

    if !context.print_json(&said) {
        let target = context
            .global
            .target
            .as_ref()
            .map(|name| format!(" for the target {name}"));

        println!(
            "{} now names {site}{}.",
            path.display(),
            target.unwrap_or_default()
        );

        if let Some(hub) = hub {
            println!("Its hub is {hub}.");
        }
    }

    Ok(0)
}

/// Ask a hub whether it shows the person a site, and say why not where it cannot be asked.
///
/// A site the hub does not show the person is an error, carrying the hub's
/// refusal. No hub, no token for it, a token it does not take and a hub
/// that does not answer are each a reason the site was not looked for.
fn look_for_site(hub: Option<&str>, site: &str) -> Result<Option<String>> {
    let Some(hub) = hub else {
        return Ok(Some("no hub is named".to_string()));
    };
    let Some((token, _)) = credentials::token(hub) else {
        return Ok(Some(format!("you are not signed in to {hub}")));
    };

    let Err(error) = Api::new(hub, Some(token)).get(&format!("/sites/{site}")) else {
        return Ok(None);
    };

    if error.downcast_ref::<Unreachable>().is_some() {
        return Ok(Some(format!("{error:#}")));
    }

    match error.downcast_ref::<Refusal>().map(|refusal| refusal.status) {
        Some(401) => Ok(Some(format!(
            "the token kept for {hub} no longer works: run `muructl hosting login --hub {hub}`"
        ))),
        Some(403 | 404) => Err(error.context(format!("{site} was not linked"))),
        _ => Err(error),
    }
}

/// How a deploy's traffic moves and what runs first: the flags, over the project's settings.
struct Policy {
    strategy: String,
    steps: Option<String>,
    step_hold: Option<u64>,
    min_requests: Option<u64>,
    capacity: Option<String>,
    before_traffic: Vec<String>,
}

fn policy(context: &Context, arguments: &DeployArgs) -> Result<Policy> {
    let project = &context.project.settings.deploy;
    let flagged = if arguments.hold {
        Some("hold".to_string())
    } else {
        arguments.canary.as_ref().map(|_| "canary".to_string())
    };
    let strategy = flagged
        .or_else(|| project.strategy.clone())
        .unwrap_or_else(|| "switch".into());

    if !["switch", "hold", "canary"].contains(&strategy.as_str()) {
        bail!("the project's deploy strategy is {strategy:?}, not switch, hold or canary");
    }

    if let Some(capacity) = &project.capacity
        && !["own", "shared"].contains(&capacity.as_str())
    {
        bail!("the project's canary capacity is {capacity:?}, not own or shared");
    }

    let steps = arguments.canary.clone().filter(|steps| !steps.is_empty());

    Ok(Policy {
        steps: steps
            .or_else(|| project.steps.clone())
            .filter(|_| strategy == "canary"),
        step_hold: project.step_hold.filter(|_| strategy == "canary"),
        min_requests: project.min_requests.filter(|_| strategy == "canary"),
        capacity: arguments
            .capacity
            .clone()
            .or_else(|| project.capacity.clone())
            .filter(|_| strategy == "canary"),
        before_traffic: if arguments.before_traffic.is_empty() {
            project.before_traffic.clone()
        } else {
            arguments.before_traffic.clone()
        },
        strategy,
    })
}

/// Upload the project and deploy it, following the deploy to its end.
pub fn deploy(context: &Context, arguments: &DeployArgs) -> Result<u8> {
    let api = context.api()?;
    let dir = &context.project.dir;
    let site_path = context.site_path("")?;
    let policy = policy(context, arguments)?;

    context.announce();

    // The developer's own muructl reads the project, checks it and packs
    // it, so what is sent is what Muru would make of the project.

    let muructl = Muructl::find(dir).ok_or_else(|| {
        anyhow!(
            "no muructl was found, and a deploy has it read, check and pack the project: install \
             muructl in the project's environment or put it on the path"
        )
    })?;
    let project = muructl.project(dir)?;

    eprintln!(
        "project: {} ({}), read by {}",
        text(&project, "app"),
        text(&project, "file"),
        muructl.says()
    );

    // A command to run before traffic is one the project declares, which
    // is known here, before anything is sent.

    for name in &policy.before_traffic {
        if project["settings"]["commands"].get(name).is_none() {
            bail!("the project declares no command named {name:?} to run before traffic");
        }
    }

    // Checked before it is sent: a wrong entrypoint fails here, not after
    // an upload.

    if arguments.no_check {
        eprintln!("check: skipped, as asked");
    } else {
        let check = muructl.check(dir)?;

        for problem in &check.problems {
            eprintln!("check: {problem}");
        }

        if !check.ok {
            bail!("muructl check found the application would not start; --no-check uploads it anyway");
        }

        eprintln!("check: {} loads, on Python {}", check.entrypoint, check.python);
    }

    // The same Muru on both sides, while Muru promises nothing between
    // releases.

    // A deploy token deploys and reads nothing else, so with one the site's
    // own state is not known here.

    let site = match api.get(&site_path) {
        Ok(site) => site,
        Err(error)
            if error
                .downcast_ref::<Refusal>()
                .is_some_and(|refusal| refusal.status == 403) =>
        {
            Value::Null
        }
        Err(error) => return Err(error),
    };
    let theirs = muru::version_of(text(&site["live"], "muru_version"));
    let ours = muructl.version().unwrap_or_default();

    if !theirs.is_empty() && ours != theirs {
        eprintln!("warning: the site runs Muru {theirs} and the muructl here is {ours}");
    }

    // A release that names a secret the site has no value for is refused
    // by the site's daemon, which is known here before anything is sent.

    let lacking = lacking_secrets(&api, &site_path, &project)?;

    for (secret, variables) in &lacking {
        eprintln!(
            "{}: the site has no value for the secret {secret} ({}): set it with `muructl \
             hosting secret set {secret}`",
            if arguments.dry_run { "warning" } else { "error" },
            variables.join(", ")
        );
    }

    if !lacking.is_empty() && !arguments.dry_run {
        bail!("the site would refuse the release, which names a secret that has no value");
    }

    // The archive is muructl's, written to a file that goes when this
    // returns, and is sent as it is: its digest is the one `muructl source
    // pack` gives for the same files anywhere.

    let scratch = tempfile::tempdir().context("making a directory for the archive")?;
    let archive = scratch.path().join("source.tar");
    let packed = muructl.pack(dir, &archive)?;

    // The hub knows a branch by its short name, and any other ref whole.

    let at = packed
        .branch()
        .map(str::to_string)
        .or_else(|| packed.git_ref.clone());
    let description = arguments
        .description
        .clone()
        .unwrap_or_else(|| match packed.branch() {
            Some(branch) => format!("From {branch} on {}", hostname()),
            None => format!("From {}", hostname()),
        });

    let mut asked: Vec<(&str, String)> = vec![
        ("sha256", packed.sha256.clone()),
        ("description", description.clone()),
        ("strategy", policy.strategy.clone()),
    ];

    if let Some(commit) = &packed.commit {
        asked.push(("commit", commit.clone()));
    }

    if let Some(at) = &at {
        asked.push(("ref", at.clone()));
    }

    if let Some(dirty) = packed.dirty {
        asked.push(("dirty", dirty.to_string()));
    }

    if let Some(steps) = &policy.steps {
        asked.push(("steps", steps.clone()));
    }

    if let Some(hold) = policy.step_hold {
        asked.push(("step_hold", hold.to_string()));
    }

    if let Some(requests) = policy.min_requests {
        asked.push(("min_requests", requests.to_string()));
    }

    if let Some(capacity) = &policy.capacity {
        asked.push(("capacity", capacity.clone()));
    }

    for name in &policy.before_traffic {
        asked.push(("before_traffic", name.clone()));
    }

    let commit = match (&packed.commit, packed.dirty) {
        (Some(commit), Some(true)) => format!("{} with uncommitted changes", &commit[..commit.len().min(12)]),
        (Some(commit), _) => commit[..commit.len().min(12)].to_string(),
        (None, _) => "no commit".to_string(),
    };

    eprintln!(
        "source: {} files, {} bytes, sha256 {}, {commit}",
        packed.files,
        packed.size,
        &packed.sha256[..12]
    );

    let before = if policy.before_traffic.is_empty() {
        String::new()
    } else {
        format!(", after running {}", policy.before_traffic.join(", "))
    };

    let sharing = if policy.capacity.as_deref() == Some("shared") {
        ", sharing the serving release's workers"
    } else {
        ""
    };

    eprintln!("traffic: {}{sharing}{before}", policy.strategy);

    if arguments.dry_run {
        let would = json!({
            "hub": api.hub(),
            "site": context.site()?,
            "files": packed.files,
            "bytes": packed.size,
            "sha256": packed.sha256,
            "commit": packed.commit,
            "ref": at,
            "dirty": packed.dirty,
            "description": description,
            "strategy": policy.strategy,
            "capacity": policy.capacity,
            "before_traffic": policy.before_traffic,
            "site_muru": theirs,
            "muru": ours,
            "secrets_lacking": lacking.iter().map(|(secret, _)| secret).collect::<Vec<_>>(),
        });

        if !context.print_json(&would) {
            println!("Nothing was uploaded: this was a dry run.");
        }

        return Ok(0);
    }

    let made = api.upload(&format!("{site_path}/deploys?{}", api::query(&asked)), &archive)?;

    follow_to_end(
        context,
        &api,
        &site_path,
        text(&site, "address"),
        made,
        arguments.no_wait,
    )
}

/// Say that a deploy is queued, follow it to its end unless asked not to, and say how it ended.
fn follow_to_end(
    context: &Context,
    api: &Api,
    site_path: &str,
    address: &str,
    mut made: Value,
    no_wait: bool,
) -> Result<u8> {
    eprintln!("deploy {} is queued", made["id"]);

    if !text(&made, "policy").is_empty() {
        eprintln!("policy: {}", text(&made, "policy"));
    }

    if no_wait {
        context.print_json(&made);

        return Ok(0);
    }

    // Where the release's log is read is said when the deploy is made, and
    // not again by the stream that follows it.

    let log = text(&made, "log").to_string();

    made = follow_deploy(api, &made)?;
    context.print_json(&made);

    match text(&made, "state") {
        "serving" => {
            if !context.global.json {
                match address {
                    "" => println!("Release {} is serving.", text(&made, "release")),
                    address => println!("Release {} is serving at {address}", text(&made, "release")),
                }
            }

            Ok(0)
        }
        "held" => {
            if !context.global.json {
                println!(
                    "Release {} is started and held. `muructl hosting promote {}` gives it the traffic.",
                    text(&made, "release"),
                    text(&made, "release")
                );
            }

            Ok(0)
        }
        "canary" => follow_canary(context, api, site_path, text(&made, "release")),
        "approval" => {
            if !context.global.json {
                println!(
                    "Release {} is started and held, and waits for a member's approval. \
                     `muructl hosting approve {}` gives it traffic.",
                    text(&made, "release"),
                    made["id"]
                );
            }

            Ok(0)
        }
        "superseded" => {
            // Nothing of it ran, so there is no release to look at.

            eprintln!("error: the deploy did not run: {}", text(&made, "message"));

            Ok(exit::FAILED)
        }
        _ => {
            eprintln!("error: the deploy failed: {}", text(&made, "message"));
            show_log_tail(api, &log, &made);
            eprintln!("`muructl hosting events` and `muructl hosting logs` show more.");

            Ok(exit::NOT_STARTED)
        }
    }
}

/// How many of the last lines of a failed release's log a deploy shows.
const LOG_TAIL: u32 = 30;

/// Show the end of the log of the release a failed deploy made, where it made one.
///
/// What the release wrote as it started is usually why it did not, so
/// it goes to standard error below the reason Muru gave. A log that
/// cannot be read is left out: the deploy's failure is what is reported.
fn show_log_tail(api: &Api, log: &str, deploy: &Value) {
    if log.is_empty() || text(deploy, "release").is_empty() {
        return;
    }

    let Ok(read) = api.get(&format!("{log}?lines={LOG_TAIL}")) else {
        return;
    };

    let lines = read["lines"].as_array().map(Vec::as_slice).unwrap_or_default();

    if lines.is_empty() {
        return;
    }

    eprintln!("the end of release {}'s log:", text(deploy, "release"));

    for line in lines {
        eprintln!("  {}", line.as_str().unwrap_or(""));
    }
}

/// Deploy the source of the serving release again, as a new release, and follow it.
///
/// A release reads the site's variables and secrets when it starts, so
/// this is how a change to them reaches the site's workers.
pub fn redeploy(context: &Context, no_wait: bool) -> Result<u8> {
    let api = context.api()?;
    let site_path = context.site_path("")?;

    context.announce();

    let site = api.get(&site_path)?;
    let made = api.post(&format!("{site_path}/redeploy"), None)?;

    follow_to_end(context, &api, &site_path, text(&site, "address"), made, no_wait)
}

/// Name each secret a project's settings read, with the variables that take it.
///
/// A variable names a secret as `{ secret = "NAME" }`, in the project's own
/// `env` table and in that of each command and service it declares.
fn secrets_named(settings: &Value) -> Vec<(String, Vec<String>)> {
    let mut named = std::collections::BTreeMap::<String, Vec<String>>::new();
    let mut tables = vec![&settings["env"]];

    for kind in ["commands", "services"] {
        if let Some(declared) = settings[kind].as_object() {
            tables.extend(declared.values().map(|one| &one["env"]));
        }
    }

    for table in tables {
        let Some(table) = table.as_object() else {
            continue;
        };

        for (variable, value) in table {
            if let Some(secret) = value["secret"].as_str() {
                let variables = named.entry(secret.to_string()).or_default();

                if !variables.contains(variable) {
                    variables.push(variable.clone());
                }
            }
        }
    }

    named.into_iter().collect()
}

/// Find the secrets the project names that the site has no value for.
///
/// A project that names none asks the hub nothing. A token that may not
/// read the site's settings, as a deploy token may not, leaves it to the
/// site's daemon to refuse the release.
fn lacking_secrets(api: &Api, site_path: &str, project: &Value) -> Result<Vec<(String, Vec<String>)>> {
    let named = secrets_named(&project["settings"]);

    if named.is_empty() {
        return Ok(named);
    }

    let settings = match api.get(&format!("{site_path}/settings")) {
        Ok(settings) => settings,
        Err(error)
            if error
                .downcast_ref::<Refusal>()
                .is_some_and(|refusal| refusal.status == 403) =>
        {
            eprintln!("secrets: not compared with the site's, which this token does not read");

            return Ok(Vec::new());
        }
        Err(error) => return Err(error),
    };
    let set: Vec<&str> = settings["secrets"]
        .as_array()
        .map(|secrets| {
            secrets
                .iter()
                .filter(|secret| secret["set"].as_bool() == Some(true))
                .map(|secret| text(secret, "name"))
                .collect()
        })
        .unwrap_or_default();

    Ok(named
        .into_iter()
        .filter(|(secret, _)| !set.contains(&secret.as_str()))
        .collect())
}

fn show_step(deploy: &Value, seen: &mut (String, String)) {
    let now = (
        text(deploy, "state").to_string(),
        text(deploy, "step").to_string(),
    );

    if now == *seen {
        return;
    }

    let release = match text(deploy, "release") {
        "" => String::new(),
        release => format!(" (release {release})"),
    };
    let step = if now.1.is_empty() {
        String::new()
    } else {
        format!(": {}", now.1)
    };

    eprintln!("{}{release}{step}", now.0);
    *seen = now;
}

/// Say, once, what the site's daemon said of the release when the deploy was planned.
///
/// Each limit the release asks for a request that the site's caps lower,
/// and each thing the daemon warns of, is a warning and not a failure: the
/// site serves the release all the same. What it notes besides is a note.
/// Each is worded as the daemon words it. The three are recorded together,
/// with the release's id, so a deploy that has one has them all.
fn show_planned(deploy: &Value, said: &mut bool) {
    if *said || deploy["release"].as_str().is_none_or(str::is_empty) {
        return;
    }

    for (key, label) in [("lowered", "warning"), ("warnings", "warning"), ("notes", "note")] {
        let lines = deploy[key].as_array().map(Vec::as_slice).unwrap_or_default();

        for line in lines.iter().filter_map(Value::as_str) {
            eprintln!("{label}: {line}");
        }
    }

    *said = true;
}

/// Show each step of a deploy as it happens, and return the deploy as it ended.
///
/// The hub's stream is followed, and where the hub cannot stream, or the
/// stream ends early, the deploy is asked for until it has finished.
fn follow_deploy(api: &Api, made: &Value) -> Result<Value> {
    let mut seen = (String::new(), String::new());
    let mut said = false;
    let mut latest = made.clone();

    let streamed = api.stream(text(made, "stream"), |event, data| {
        if let Ok(deploy) = serde_json::from_str::<Value>(data)
            && deploy.is_object()
            && deploy.get("state").is_some()
        {
            show_step(&deploy, &mut seen);
            show_planned(&deploy, &mut said);
            latest = deploy;
        }

        event != "finished"
    });

    if let Err(error) = streamed {
        let cannot = error
            .downcast_ref::<Refusal>()
            .is_some_and(|refusal| refusal.status == 501);

        if !cannot {
            return Err(error);
        }
    }

    while latest["finished"].as_bool() != Some(true) {
        sleep(Duration::from_millis(500));
        latest = api.get(text(made, "url"))?;
        show_step(&latest, &mut seen);
        show_planned(&latest, &mut said);
    }

    Ok(latest)
}

/// Follow a canary a deploy started until it is promoted or rolled back.
fn follow_canary(context: &Context, api: &Api, site_path: &str, release: &str) -> Result<u8> {
    let mut seen = String::new();

    loop {
        // A deploy token starts a canary and cannot read how it goes.

        let rollout = match api.get(&format!("{site_path}/rollout")) {
            Ok(read) => read["rollout"].clone(),
            Err(error)
                if error
                    .downcast_ref::<Refusal>()
                    .is_some_and(|refusal| refusal.status == 403) =>
            {
                eprintln!("The canary of release {release} has started. This token cannot follow it.");

                return Ok(0);
            }
            Err(error) => return Err(error),
        };

        if text(&rollout, "candidate") != release {
            eprintln!("The canary of release {release} is no longer the site's rollout.");

            return Ok(exit::FAILED);
        }

        let state = text(&rollout, "state").to_string();
        let now = format!("{state} {}% {}", rollout["percent"], text(&rollout, "message"));

        if now != seen {
            eprintln!("canary: {now}");
            seen = now;
        }

        match state.as_str() {
            "promoted" => {
                if !context.global.json {
                    println!("Release {release} has all the traffic.");
                }

                return Ok(0);
            }
            "rolled_back" => {
                eprintln!(
                    "error: the canary of release {release} was aborted: {}",
                    text(&rollout, "message")
                );

                return Ok(exit::CANARY_ABORTED);
            }
            _ => sleep(Duration::from_secs(2)),
        }
    }
}

/// Show how the site stands.
pub fn status(context: &Context) -> Result<u8> {
    let site = context.api()?.get(&context.site_path("")?)?;

    if context.print_json(&site) {
        return Ok(0);
    }

    let live = &site["live"];

    println!("{} is {}", text(&site, "site"), text(&site, "state"));
    println!("address:  {}", text(&site, "address"));
    println!("hub page: {}", text(&site, "page"));

    if !text(live, "error").is_empty() {
        println!("The site's daemon did not answer: {}", text(live, "error"));

        return Ok(exit::UNREACHABLE);
    }

    println!("muru:     {}", text(live, "muru_version"));

    match text(live, "current_release") {
        "" => println!("serving:  nothing"),
        release => println!("serving:  {release}"),
    }

    if live["maintenance"].as_bool() == Some(true) {
        println!("The maintenance page is on.");
    }

    let rollout = &live["rollout"];

    if ["running", "paused", "awaiting_approval"].contains(&text(rollout, "state")) {
        println!(
            "rollout:  {} against {}, {} at {}%",
            text(rollout, "candidate"),
            text(rollout, "baseline"),
            text(rollout, "state"),
            rollout["percent"]
        );
    }

    Ok(0)
}

/// Open the site, or its page on the hub, in a browser.
pub fn open(context: &Context, hub_page: bool) -> Result<u8> {
    let site = context.api()?.get(&context.site_path("")?)?;
    let address = text(&site, if hub_page { "page" } else { "address" });

    if address.is_empty() {
        bail!("the site has no address yet");
    }

    if context.print_json(&json!({"address": address})) || !io::stdout().is_terminal() || !browse(address) {
        println!("{address}");
    }

    Ok(0)
}

/// Open one of the site's releases in a browser before it takes traffic, or print the way in.
pub fn preview(
    context: &Context,
    release: Option<String>,
    print: bool,
    header: bool,
    valid_for: Option<u64>,
    new_secret: bool,
) -> Result<u8> {
    let api = context.api()?;
    let mut asked = json!({"new_secret": new_secret});

    if let Some(release) = release {
        asked["release"] = json!(release);
    }

    if let Some(seconds) = valid_for {
        asked["valid_for"] = json!(seconds);
    }

    let made = api.post(&context.site_path("/preview")?, Some(&asked))?;

    if context.print_json(&made) {
        return Ok(0);
    }

    if new_secret {
        eprintln!(
            "release {} has a new preview secret: links, cookies and headers given out before no \
             longer preview it",
            text(&made, "release")
        );
    }

    if header {
        println!("Muru-Preview: {}", text(&made, "header"));

        return Ok(0);
    }

    let links: Vec<&str> = made["links"]
        .as_array()
        .map(|links| links.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();

    let Some(first) = links.first() else {
        let why = match text(&made, "unreachable") {
            "" => "the site has no address".to_string(),
            why => why.to_string(),
        };

        bail!(
            "there is no link to release {}: {why}; `--header` prints the header that previews it",
            text(&made, "release")
        );
    };

    // A link works once, so only the first is opened, and one that could
    // not be opened is printed to be followed by hand.

    if print || !io::stdout().is_terminal() || !browse(first) {
        for link in &links {
            println!("{link}");
        }

        return Ok(0);
    }

    eprintln!("opened a preview of release {}", text(&made, "release"));

    Ok(0)
}

/// List the site's releases.
pub fn releases(context: &Context) -> Result<u8> {
    let listed = context.api()?.get(&context.site_path("/releases")?)?;

    if context.print_json(&listed) {
        return Ok(0);
    }

    let current = text(&listed, "current_release");
    let rows: Vec<Vec<String>> = listed["releases"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .map(|release| {
            let metadata = &release["metadata"];
            let commit = text(metadata, "commit");
            let dirty = if text(metadata, "dirty") == "true" {
                "+"
            } else {
                ""
            };

            vec![
                text(release, "id").to_string(),
                if text(release, "id") == current {
                    "serving".to_string()
                } else {
                    text(release, "state").to_string()
                },
                when(&release["created_unix_ms"]),
                format!("{}{dirty}", &commit[..commit.len().min(12)]),
                text(metadata, "description").to_string(),
            ]
        })
        .collect();

    table(
        &["RELEASE", "STATE", "CREATED (UTC)", "COMMIT", "DESCRIPTION"],
        &rows,
    );

    Ok(0)
}

/// Remove the site's old releases, or say which would go.
pub fn prune(context: &Context, keep: u32, dry_run: bool) -> Result<u8> {
    let api = context.api()?;

    if !dry_run {
        context.announce();
    }

    let pruned = api.post(
        &context.site_path("/releases/prune")?,
        Some(&json!({"keep": keep, "dry_run": dry_run})),
    )?;

    if !context.print_json(&pruned) {
        println!("{}", text(&pruned, "message"));

        if let Some(kept) = pruned["kept"].as_object() {
            for (release, why) in kept {
                println!("  {release} is kept: {}", why.as_str().unwrap_or_default());
            }
        }
    }

    Ok(0)
}

/// Take an action on the site that the hub answers with a sentence.
pub fn act(context: &Context, path: &str, given: Option<&Value>) -> Result<u8> {
    let api = context.api()?;
    let path = context.site_path(path)?;

    context.announce();

    let said = api.post(&path, given)?;

    if !context.print_json(&said) {
        println!("{}", text(&said, "message"));
    }

    Ok(0)
}

/// Show the site's deploy policy, or set what is given of it and show what it is then.
pub fn site_policy(context: &Context, traffic: Option<String>, committed_only: Option<bool>) -> Result<u8> {
    let api = context.api()?;
    let path = context.site_path("/policy")?;

    let answer = if traffic.is_none() && committed_only.is_none() {
        api.get(&path)?
    } else {
        let mut given = serde_json::Map::new();

        if let Some(traffic) = traffic {
            given.insert("traffic".into(), json!(traffic));
        }

        if let Some(committed_only) = committed_only {
            given.insert("committed_only".into(), json!(committed_only));
        }

        context.announce();
        api.post(&path, Some(&Value::Object(given)))?
    };

    if context.print_json(&answer) {
        return Ok(0);
    }

    let policy = &answer["policy"];
    let committed = if policy["committed_only"].as_bool() == Some(true) {
        "yes"
    } else {
        "no"
    };

    println!("traffic:        {}", text(policy, "traffic"));
    println!("committed only: {committed}");

    Ok(0)
}

/// Split what was given as NAME=VALUE into the two.
fn pair(given: &str) -> Result<(&str, &str)> {
    given
        .split_once('=')
        .filter(|(name, _)| !name.is_empty())
        .ok_or_else(|| anyhow!("give a variable as NAME=VALUE, not {given:?}"))
}

/// Show the site's own environment variables, or set or remove some.
pub fn site_env(context: &Context, command: Option<EnvCommand>) -> Result<u8> {
    let given = match command {
        None => {
            let settings = context.api()?.get(&context.site_path("/settings")?)?;

            if context.print_json(&settings["env"]) {
                return Ok(0);
            }

            match settings["env"].as_object() {
                Some(env) if !env.is_empty() => {
                    for (name, value) in env {
                        println!("{name}={}", value.as_str().unwrap_or_default());
                    }
                }
                _ => println!("The site has no variables of its own."),
            }

            return Ok(0);
        }
        Some(EnvCommand::Set { variables }) => {
            let mut set = serde_json::Map::new();

            for variable in &variables {
                let (name, value) = pair(variable)?;
                set.insert(name.to_string(), json!(value));
            }

            json!({"set": set})
        }
        Some(EnvCommand::Unset { names }) => json!({"unset": names}),
    };

    act(context, "/env", Some(&given))
}

/// Read a secret's value from standard input, without showing it where that is a terminal.
fn read_secret(name: &str) -> Result<String> {
    let stdin = io::stdin();
    let typed = stdin.is_terminal();

    // A terminal is asked not to show what is typed, where `stty` is there
    // to ask; a pipe or a file is read as it is.

    let hidden = typed
        && Command::new("stty")
            .arg("-echo")
            .status()
            .is_ok_and(|status| status.success());

    if typed {
        eprint!("The value of {name}: ");
    }

    let mut value = String::new();
    let read = if typed {
        stdin.lock().read_line(&mut value)
    } else {
        stdin.lock().take(1024 * 1024).read_to_string(&mut value)
    };

    if hidden {
        let _ = Command::new("stty").arg("echo").status();
        eprintln!();
    }

    read.context("reading the secret's value from standard input")?;

    Ok(value.trim_end_matches(['\r', '\n']).to_string())
}

/// Show the site's secrets, never their values, or set or remove one.
pub fn site_secret(context: &Context, command: Option<SecretCommand>) -> Result<u8> {
    match command {
        None => {
            let settings = context.api()?.get(&context.site_path("/settings")?)?;

            if context.print_json(&settings["secrets"]) {
                return Ok(0);
            }

            let rows: Vec<Vec<String>> = settings["secrets"]
                .as_array()
                .map(|secrets| {
                    secrets
                        .iter()
                        .map(|secret| {
                            let variables: Vec<&str> = secret["variables"]
                                .as_array()
                                .map(|names| names.iter().filter_map(Value::as_str).collect())
                                .unwrap_or_default();
                            let value = match (secret["set"].as_bool(), text(secret, "set_at")) {
                                (Some(true), "") => "set".to_string(),
                                (Some(true), at) => format!("set {at}"),
                                _ => "not set".to_string(),
                            };

                            vec![text(secret, "name").to_string(), variables.join(" "), value]
                        })
                        .collect()
                })
                .unwrap_or_default();

            if rows.is_empty() {
                println!("The site has no secrets.");
            } else {
                table(&["SECRET", "READ AS", "VALUE"], &rows);
            }

            Ok(0)
        }
        Some(SecretCommand::Set { name }) => {
            // The site is settled before the value is asked for.

            context.api()?;
            context.site()?;

            let value = read_secret(&name)?;

            if value.is_empty() {
                bail!("no value was given for the secret {name}");
            }

            act(
                context,
                &format!("/secrets/{}", api::encode(&name)),
                Some(&json!({"value": value})),
            )
        }
        Some(SecretCommand::Remove { name }) => {
            act(context, &format!("/secrets/{}/remove", api::encode(&name)), None)
        }
    }
}

/// Show the site's rollout, start a canary, or control one.
pub fn rollout(context: &Context, command: Option<RolloutCommand>) -> Result<u8> {
    match command {
        None => {
            let latest = context.api()?.get(&context.site_path("/rollout")?)?;

            if context.print_json(&latest) {
                return Ok(0);
            }

            let rollout = &latest["rollout"];

            if rollout.is_null() {
                println!("The site has had no rollout.");
            } else {
                println!(
                    "{} against {}: {} at {}%",
                    text(rollout, "candidate"),
                    text(rollout, "baseline"),
                    text(rollout, "state"),
                    rollout["percent"]
                );

                if !text(rollout, "message").is_empty() {
                    println!("{}", text(rollout, "message"));
                }
            }

            Ok(0)
        }
        Some(RolloutCommand::Start {
            release,
            steps,
            step_hold,
            min_requests,
            capacity,
        }) => {
            let asked = json!({
                "release": release,
                "steps": steps,
                "hold_seconds": step_hold,
                "min_requests": min_requests,
                "capacity": capacity,
            });

            act(context, "/rollout", Some(&asked))
        }
        Some(RolloutCommand::Pause) => act(context, "/rollout/pause", None),
        Some(RolloutCommand::Resume) => act(context, "/rollout/resume", None),
        Some(RolloutCommand::Promote) => act(context, "/rollout/promote", None),
        Some(RolloutCommand::Abort) => act(context, "/rollout/abort", None),
    }
}

/// List the commands the serving release declares, or run one.
pub fn declared(context: &Context, command: DeclaredCommand) -> Result<u8> {
    let api = context.api()?;

    match command {
        DeclaredCommand::List => {
            let listed = api.get(&context.site_path("/commands")?)?;

            if context.print_json(&listed) {
                return Ok(0);
            }

            let rows: Vec<Vec<String>> = listed["commands"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default()
                .iter()
                .map(|command| {
                    let inputs: Vec<String> = command["inputs"]
                        .as_array()
                        .map(Vec::as_slice)
                        .unwrap_or_default()
                        .iter()
                        .map(|input| {
                            let required = input["required"].as_bool() == Some(true);

                            format!("{}{}", text(input, "name"), if required { "" } else { "?" })
                        })
                        .collect();

                    vec![
                        text(command, "name").to_string(),
                        inputs.join(" "),
                        text(command, "description").to_string(),
                    ]
                })
                .collect();

            if rows.is_empty() {
                println!("The serving release declares no commands.");
            } else {
                table(&["COMMAND", "INPUTS", "DESCRIPTION"], &rows);
            }

            Ok(0)
        }
        DeclaredCommand::Run {
            name,
            inputs,
            no_wait,
        } => {
            let mut given = serde_json::Map::new();

            for input in &inputs {
                let (key, value) = input
                    .split_once('=')
                    .ok_or_else(|| anyhow!("give an input as NAME=VALUE, not {input:?}"))?;

                given.insert(key.to_string(), Value::String(value.to_string()));
            }

            context.announce();

            let path = context.site_path(&format!("/commands/{name}/runs"))?;
            let started = api.post(&path, Some(&json!({"inputs": given})))?;

            eprintln!("{name} started as run {}", started["run"]);

            if no_wait {
                context.print_json(&started);

                return Ok(0);
            }

            // What the run writes is shown until it ends. A hub that cannot
            // stream is asked for the run until it has ended.

            let json = context.global.json;
            let streamed = api.stream(text(&started, "stream"), |event, data| {
                if event == "log" && !json {
                    println!("{data}");
                }

                event != "finished"
            });

            if let Err(error) = streamed
                && !error
                    .downcast_ref::<Refusal>()
                    .is_some_and(|refusal| refusal.status == 501)
            {
                return Err(error);
            }

            let mut ended = api.get(text(&started, "url"))?;

            while ended["run"]["under_way"].as_bool() == Some(true) {
                sleep(Duration::from_secs(1));
                ended = api.get(text(&started, "url"))?;
            }

            context.print_json(&ended);

            if ended["run"]["ok"].as_bool() == Some(true) {
                Ok(0)
            } else {
                eprintln!("error: {name} failed: {}", text(&ended["run"], "message"));

                Ok(exit::FAILED)
            }
        }
    }
}

/// Show the serving release's log, and with `follow` keep showing it.
pub fn logs(context: &Context, lines: u32, follow: bool) -> Result<u8> {
    let api = context.api()?;

    if !follow {
        let read = api.get(&context.site_path(&format!("/logs?lines={lines}"))?)?;

        if !context.print_json(&read) {
            for line in read["lines"].as_array().map(Vec::as_slice).unwrap_or_default() {
                println!("{}", line.as_str().unwrap_or(""));
            }
        }

        return Ok(0);
    }

    let json = context.global.json;

    api.stream(
        &context.site_path(&format!("/logs/stream?lines={lines}"))?,
        |event, data| {
            if event == "log" {
                if json {
                    println!("{}", json!({"line": data}));
                } else {
                    println!("{data}");
                }
            }

            true
        },
    )?;

    Ok(0)
}

fn show_event(event: &Value) {
    println!(
        "{}  {:<7} {}  {}  {}",
        when(&event["time_unix_ms"]),
        text(event, "level"),
        text(event, "type"),
        text(event, "subject"),
        text(event, "message")
    );
}

/// Show the site's events, and with `follow` keep showing them.
pub fn events(context: &Context, last: u32, follow: bool) -> Result<u8> {
    let api = context.api()?;

    if !follow {
        let read = api.get(&context.site_path(&format!("/events?last={last}"))?)?;

        if !context.print_json(&read) {
            for event in read["events"].as_array().map(Vec::as_slice).unwrap_or_default() {
                show_event(event);
            }
        }

        return Ok(0);
    }

    let json = context.global.json;

    api.stream(
        &context.site_path(&format!("/events/stream?last={last}"))?,
        |event, data| {
            if event == "event" {
                if json {
                    println!("{data}");
                } else if let Ok(event) = serde_json::from_str::<Value>(data) {
                    show_event(&event);
                }
            }

            true
        },
    )?;

    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_from_the_daemon_is_written_as_a_date() {
        assert_eq!(when(&json!("0")), "1970-01-01 00:00:00");
        assert_eq!(when(&json!("1796271559744")), "2026-12-03 04:19:19");
        assert_eq!(when(&json!(951782400000_i64)), "2000-02-29 00:00:00");
        assert_eq!(when(&Value::Null), "");
    }

    #[test]
    fn the_secrets_a_project_names_are_found_wherever_it_names_them() {
        let settings = json!({
            "env": {
                "PLAIN": "x",
                "STRIPE_KEY": {"secret": "stripe_key"},
                "API_KEY": {"secret": "api_key", "as": "file"},
            },
            "commands": {"migrate": {"env": {"ADMIN_KEY": {"secret": "api_key"}}}},
            "services": {"jobs": {"env": {"STRIPE_KEY": {"secret": "stripe_key"}}}},
        });

        assert_eq!(
            secrets_named(&settings),
            vec![
                (
                    "api_key".to_string(),
                    vec!["API_KEY".to_string(), "ADMIN_KEY".to_string()]
                ),
                ("stripe_key".to_string(), vec!["STRIPE_KEY".to_string()]),
            ]
        );
        assert!(secrets_named(&json!({"entrypoint": "shop:app"})).is_empty());
    }

    #[test]
    fn a_variable_is_given_as_a_name_and_a_value() {
        assert_eq!(pair("A=1").unwrap(), ("A", "1"));
        assert_eq!(pair("A=").unwrap(), ("A", ""));
        assert_eq!(pair("A=b=c").unwrap(), ("A", "b=c"));
        assert!(pair("A").is_err());
        assert!(pair("=1").is_err());
    }
}
