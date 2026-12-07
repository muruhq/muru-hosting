//! Where a project deploys: the tool's own table beside Muru's.
//!
//! A project names its hub and site in `[tool.muru-hosting]` of its
//! `pyproject.toml`, or, where it keeps its Muru settings in `muru.toml`,
//! at the top level of a `muru.hosting.toml` beside it (specification
//! section 16.3). Each setting is the first given of a flag, an environment
//! variable, the project's table and, for the hub alone, the hub the person
//! last signed in to.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, anyhow, bail};
use toml_edit::{DocumentMut, Item, Table, value};

pub const PYPROJECT: &str = "pyproject.toml";
pub const OWN_FILE: &str = "muru.hosting.toml";

/// One place a project deploys to.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Target {
    pub hub: Option<String>,
    pub site: Option<String>,
}

/// How a deploy from the project goes, unless a flag says otherwise.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct DeployPolicy {
    pub before_traffic: Vec<String>,
    pub strategy: Option<String>,
    pub steps: Option<String>,
    pub step_hold: Option<u64>,
    pub min_requests: Option<u64>,
    pub capacity: Option<String>,
}

/// The tool's settings as a project gives them.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Settings {
    pub default: Target,
    pub targets: BTreeMap<String, Target>,
    pub deploy: DeployPolicy,
}

/// A project's directory, and the file its settings were read from.
#[derive(Debug, Default, Clone)]
pub struct Project {
    pub dir: PathBuf,
    pub file: Option<PathBuf>,
    pub settings: Settings,
}

/// What a command acts on, and where each choice came from.
#[derive(Debug, Clone)]
pub struct Resolved {
    pub hub: Option<(String, String)>,
    pub site: Option<(String, String)>,
    pub target: Option<String>,
}

/// What the command line and the environment give, ahead of the project.
#[derive(Debug, Default, Clone)]
pub struct Given {
    pub hub: Option<String>,
    pub site: Option<String>,
    pub target: Option<String>,
}

fn text(table: &Table, key: &str) -> Option<String> {
    table.get(key).and_then(Item::as_str).map(str::to_string)
}

fn number(table: &Table, key: &str) -> Option<u64> {
    table
        .get(key)
        .and_then(Item::as_integer)
        .and_then(|given| u64::try_from(given).ok())
}

fn target_of(table: &Table) -> Target {
    Target {
        hub: text(table, "hub").map(|hub| tidy_hub(&hub)),
        site: text(table, "site"),
    }
}

/// Write a hub's address without the slash it may end with.
pub fn tidy_hub(hub: &str) -> String {
    hub.trim().trim_end_matches('/').to_string()
}

fn settings_of(table: &Table) -> Settings {
    let mut settings = Settings {
        default: target_of(table),
        ..Settings::default()
    };

    if let Some(targets) = table.get("targets").and_then(Item::as_table_like) {
        for (name, item) in targets.iter() {
            if let Some(target) = item.as_table() {
                settings.targets.insert(name.to_string(), target_of(target));
            }
        }
    }

    if let Some(deploy) = table.get("deploy").and_then(Item::as_table) {
        let commands = deploy.get("before_traffic").and_then(Item::as_array);

        settings.deploy = DeployPolicy {
            before_traffic: commands
                .map(|list| {
                    list.iter()
                        .filter_map(|name| name.as_str().map(str::to_string))
                        .collect()
                })
                .unwrap_or_default(),
            strategy: text(deploy, "strategy"),
            steps: deploy.get("steps").and_then(steps_of),
            step_hold: number(deploy, "step_hold"),
            min_requests: number(deploy, "min_requests"),
            capacity: text(deploy, "capacity"),
        };
    }

    settings
}

/// Read a canary's steps, given as a list of percentages or as text.
fn steps_of(item: &Item) -> Option<String> {
    if let Some(written) = item.as_str() {
        return Some(written.to_string());
    }

    let steps: Vec<String> = item
        .as_array()?
        .iter()
        .filter_map(|step| step.as_integer().map(|percent| percent.to_string()))
        .collect();

    Some(steps.join(","))
}

fn parse(path: &Path) -> Result<DocumentMut> {
    let written = fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;

    written
        .parse::<DocumentMut>()
        .with_context(|| format!("{} is not TOML this tool can read", path.display()))
}

/// Read a project's settings for this tool, from whichever file holds them.
///
/// A directory with neither file, or with no table of the tool's, is a
/// project with nothing set.
pub fn read_project(dir: &Path) -> Result<Project> {
    let mut project = Project {
        dir: dir.to_path_buf(),
        ..Project::default()
    };

    let own = dir.join(OWN_FILE);

    if own.is_file() {
        project.settings = settings_of(parse(&own)?.as_table());
        project.file = Some(own);

        return Ok(project);
    }

    let pyproject = dir.join(PYPROJECT);

    if pyproject.is_file() {
        let document = parse(&pyproject)?;
        let table = document
            .get("tool")
            .and_then(|tool| tool.get("muru-hosting"))
            .and_then(Item::as_table);

        if let Some(table) = table {
            project.settings = settings_of(table);
            project.file = Some(pyproject);
        }
    }

    Ok(project)
}

/// Settle the hub and the site a command acts on, and say where each came from.
pub fn resolve(given: &Given, project: &Settings, last_hub: Option<&str>) -> Result<Resolved> {
    let from_file = "the project's settings".to_string();
    let named = match &given.target {
        Some(name) => Some(
            project
                .targets
                .get(name)
                .ok_or_else(|| anyhow!("the project has no target {name}"))?,
        ),
        None => None,
    };

    // A named target gives another site, and another hub when it says so.

    let project_hub = named
        .and_then(|target| target.hub.clone())
        .or_else(|| project.default.hub.clone());
    let project_site = match named {
        Some(target) => target.site.clone(),
        None => project.default.site.clone(),
    };

    let hub = given
        .hub
        .clone()
        .map(|hub| (tidy_hub(&hub), "--hub or MURU_HOSTING_HUB".to_string()))
        .or_else(|| project_hub.map(|hub| (hub, from_file.clone())))
        .or_else(|| last_hub.map(|hub| (hub.to_string(), "the hub you last signed in to".to_string())));

    let site = given
        .site
        .clone()
        .map(|site| (site, "--site or MURU_HOSTING_SITE".to_string()))
        .or_else(|| project_site.map(|site| (site, from_file.clone())));

    if let Some((site, _)) = &site {
        check_site(site)?;
    }

    Ok(Resolved {
        hub,
        site,
        target: given.target.clone(),
    })
}

/// Refuse a site that is not written OWNER/NAME.
pub fn check_site(site: &str) -> Result<()> {
    let ok = |part: &str| {
        !part.is_empty()
            && part
                .chars()
                .all(|character| character.is_ascii_alphanumeric() || "-_.".contains(character))
    };

    match site.split_once('/') {
        Some((owner, name)) if ok(owner) && ok(name) => Ok(()),
        _ => bail!("give the site as OWNER/NAME, not {site:?}"),
    }
}

/// Write the site a project deploys to into the project, and say which file took it.
///
/// A project with a `pyproject.toml` takes it there. One that keeps its
/// Muru settings in `muru.toml` takes a `muru.hosting.toml` beside it.
pub fn link(dir: &Path, site: &str, hub: Option<&str>, target: Option<&str>) -> Result<PathBuf> {
    check_site(site)?;

    let own = dir.join(OWN_FILE);
    let pyproject = dir.join(PYPROJECT);
    let in_own = own.is_file() || (!pyproject.is_file() && dir.join("muru.toml").is_file());

    if !in_own && !pyproject.is_file() {
        bail!(
            "{} has no pyproject.toml and no muru.toml, so it is not a project to link",
            dir.display()
        );
    }

    let path = if in_own { own } else { pyproject };
    let mut document = if path.is_file() {
        parse(&path)?
    } else {
        DocumentMut::new()
    };

    {
        let mut table = document.as_table_mut();

        if !in_own {
            let tool = table.entry("tool").or_insert(Item::Table(Table::new()));
            let tool = tool
                .as_table_mut()
                .ok_or_else(|| anyhow!("tool in {} is not a table", path.display()))?;
            tool.set_implicit(true);
            let ours = tool.entry("muru-hosting").or_insert(Item::Table(Table::new()));
            table = ours
                .as_table_mut()
                .ok_or_else(|| anyhow!("tool.muru-hosting in {} is not a table", path.display()))?;
        }

        if let Some(name) = target {
            let targets = table.entry("targets").or_insert(Item::Table(Table::new()));
            let targets = targets
                .as_table_mut()
                .ok_or_else(|| anyhow!("targets in {} is not a table", path.display()))?;
            targets.set_implicit(true);
            let named = targets.entry(name).or_insert(Item::Table(Table::new()));
            table = named
                .as_table_mut()
                .ok_or_else(|| anyhow!("the target {name} in {} is not a table", path.display()))?;
        }

        if let Some(hub) = hub {
            table["hub"] = value(tidy_hub(hub));
        }

        table["site"] = value(site);
    }

    fs::write(&path, document.to_string()).with_context(|| format!("writing {}", path.display()))?;

    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn project(written: &str) -> Settings {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join(PYPROJECT), written).unwrap();

        read_project(dir.path()).unwrap().settings
    }

    const SHOP: &str = r#"
[project]
name = "shop"

[tool.muru]
entrypoint = "shop:app"

[tool.muru-hosting]
hub = "https://hosting.example.com/"
site = "acme/shop"

[tool.muru-hosting.targets.staging]
site = "acme/shop-staging"

[tool.muru-hosting.targets.elsewhere]
hub = "https://other.example.com"
site = "acme/shop"

[tool.muru-hosting.deploy]
before_traffic = ["migrate"]
strategy = "canary"
steps = [10, 50]
"#;

    #[test]
    fn a_project_says_where_it_deploys_and_how() {
        let settings = project(SHOP);

        assert_eq!(
            settings.default.hub.as_deref(),
            Some("https://hosting.example.com")
        );
        assert_eq!(settings.default.site.as_deref(), Some("acme/shop"));
        assert_eq!(
            settings.targets["staging"].site.as_deref(),
            Some("acme/shop-staging")
        );
        assert_eq!(settings.deploy.before_traffic, ["migrate"]);
        assert_eq!(settings.deploy.strategy.as_deref(), Some("canary"));
        assert_eq!(settings.deploy.steps.as_deref(), Some("10,50"));
    }

    #[test]
    fn each_setting_is_the_first_given() {
        let settings = project(SHOP);

        let plain = resolve(&Given::default(), &settings, Some("https://last.example.com")).unwrap();
        assert_eq!(plain.hub.unwrap().0, "https://hosting.example.com");
        assert_eq!(plain.site.unwrap().0, "acme/shop");

        let staging = Given {
            target: Some("staging".into()),
            ..Given::default()
        };
        let staging = resolve(&staging, &settings, None).unwrap();
        assert_eq!(staging.hub.unwrap().0, "https://hosting.example.com");
        assert_eq!(staging.site.unwrap().0, "acme/shop-staging");

        let elsewhere = Given {
            target: Some("elsewhere".into()),
            site: Some("acme/other".into()),
            ..Given::default()
        };
        let elsewhere = resolve(&elsewhere, &settings, None).unwrap();
        assert_eq!(elsewhere.hub.unwrap().0, "https://other.example.com");
        assert_eq!(elsewhere.site.unwrap().0, "acme/other");

        let nowhere = Given {
            target: Some("production".into()),
            ..Given::default()
        };
        assert!(resolve(&nowhere, &settings, None).is_err());
    }

    #[test]
    fn the_last_hub_signed_in_to_stands_in_for_the_hub_alone() {
        let resolved = resolve(
            &Given::default(),
            &Settings::default(),
            Some("https://last.example.com"),
        )
        .unwrap();

        assert_eq!(resolved.hub.unwrap().0, "https://last.example.com");
        assert!(resolved.site.is_none());
    }

    #[test]
    fn a_site_is_owner_and_name() {
        assert!(check_site("acme/shop").is_ok());
        assert!(check_site("shop").is_err());
        assert!(check_site("acme/shop/extra").is_err());
        assert!(check_site("acme/sh op").is_err());
    }

    #[test]
    fn linking_writes_the_tools_table_and_leaves_the_rest() {
        let dir = tempfile::tempdir().unwrap();
        let before = "# The shop.\n[project]\nname = \"shop\"\n\n[tool.muru]\nentrypoint = \"shop:app\"\n";
        fs::write(dir.path().join(PYPROJECT), before).unwrap();

        let path = link(dir.path(), "acme/shop", Some("http://127.0.0.1:7080/"), None).unwrap();
        link(dir.path(), "acme/shop-staging", None, Some("staging")).unwrap();
        let after = fs::read_to_string(&path).unwrap();

        assert!(after.starts_with(before));
        assert!(
            after.contains("[tool.muru-hosting]\nhub = \"http://127.0.0.1:7080\"\nsite = \"acme/shop\"\n")
        );
        assert!(after.contains("[tool.muru-hosting.targets.staging]\nsite = \"acme/shop-staging\"\n"));

        let settings = read_project(dir.path()).unwrap().settings;
        assert_eq!(
            settings.targets["staging"].site.as_deref(),
            Some("acme/shop-staging")
        );
    }

    #[test]
    fn a_project_with_muru_toml_keeps_a_file_of_the_tools_own() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join("muru.toml"), "entrypoint = \"shop:app\"\n").unwrap();

        let path = link(dir.path(), "acme/shop", None, None).unwrap();

        assert_eq!(path.file_name().unwrap(), OWN_FILE);
        assert_eq!(fs::read_to_string(&path).unwrap(), "site = \"acme/shop\"\n");
        assert_eq!(
            read_project(dir.path()).unwrap().settings.default.site.as_deref(),
            Some("acme/shop")
        );
    }

    #[test]
    fn a_directory_that_is_no_project_is_not_linked() {
        let dir = tempfile::tempdir().unwrap();

        assert!(link(dir.path(), "acme/shop", None, None).is_err());
    }
}
