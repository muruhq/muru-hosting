//! The developer's own `muructl`, asked about a project before it is deployed.
//!
//! The tool runs beside the `muructl` a project is developed with and has
//! it read the project's settings, check that the application loads and
//! pack the source, each through a documented `--json` answer
//! (specification section 16.7). It changes nothing through it.

use std::env;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use anyhow::{Context, Result, anyhow, bail};
use serde_json::Value;

/// The first release of Muru whose `muructl` answers what the tool asks.
const NEEDED: &str = "0.1.0a40";

/// A `muructl` to run.
pub struct Muructl {
    path: PathBuf,
}

/// What `muructl check` found.
pub struct Check {
    pub ok: bool,
    pub entrypoint: String,
    pub python: String,
    pub problems: Vec<String>,
}

/// A packed source: what names it, and where git says it came from.
#[derive(Debug, Default, PartialEq)]
pub struct Packed {
    pub sha256: String,
    pub size: u64,
    pub files: u64,
    pub commit: Option<String>,
    pub git_ref: Option<String>,
    pub dirty: Option<bool>,
}

impl Packed {
    /// The branch the source is on, where its ref is a branch.
    pub fn branch(&self) -> Option<&str> {
        self.git_ref.as_deref()?.strip_prefix("refs/heads/")
    }
}

/// Write a Muru version so that two spellings of one release compare equal.
pub fn version_of(written: &str) -> String {
    written
        .trim()
        .trim_start_matches("muructl")
        .trim()
        .replace("-alpha.", "a")
        .replace("-beta.", "b")
        .replace("-rc.", "rc")
}

/// Read what `muructl source pack --json` says of the archive it wrote.
pub fn packed_of(said: &Value) -> Result<Packed> {
    let digest = said["digest"].as_str().unwrap_or_default();
    let sha256 = digest
        .strip_prefix("sha256:")
        .filter(|hex| hex.len() == 64)
        .ok_or_else(|| anyhow!("muructl source pack gave no SHA-256 digest, but {digest:?}"))?;
    let metadata = &said["metadata"];
    let given = |key: &str| {
        metadata[key]
            .as_str()
            .filter(|value| !value.is_empty())
            .map(str::to_string)
    };

    Ok(Packed {
        sha256: sha256.to_string(),
        size: said["size"].as_u64().unwrap_or_default(),
        files: said["files"].as_u64().unwrap_or_default(),
        commit: given("commit"),
        git_ref: given("ref"),
        dirty: given("dirty").map(|dirty| dirty == "true"),
    })
}

/// Read what `muructl check --json` says it found.
pub fn check_of(said: &Value) -> Check {
    let problems = said["problems"]
        .as_array()
        .map(|problems| {
            problems
                .iter()
                .map(|problem| {
                    format!(
                        "{} ({}): {}",
                        problem["severity"].as_str().unwrap_or("problem"),
                        problem["concerns"].as_str().unwrap_or("the project"),
                        problem["message"].as_str().unwrap_or_default()
                    )
                })
                .collect()
        })
        .unwrap_or_default();

    Check {
        ok: said["ok"].as_bool().unwrap_or(false),
        entrypoint: said["entrypoint"].as_str().unwrap_or_default().to_string(),
        python: said["interpreter"]["version"]
            .as_str()
            .unwrap_or_default()
            .to_string(),
        problems,
    }
}

impl Muructl {
    /// Find the developer's `muructl`.
    ///
    /// It is the one that ran the tool as `muructl hosting`, which says so
    /// in `MURUCTL`, else the one in the project's environment, else the
    /// one on the path.
    pub fn find(dir: &Path) -> Option<Muructl> {
        if let Some(running) = env::var_os("MURUCTL").filter(|given| !given.is_empty()) {
            return Some(Muructl {
                path: PathBuf::from(running),
            });
        }

        let in_project = dir.join(".venv").join("bin").join("muructl");

        if in_project.is_file() {
            return Some(Muructl { path: in_project });
        }

        let found = Command::new("muructl")
            .arg("--version")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|status| status.success());

        found.then(|| Muructl {
            path: PathBuf::from("muructl"),
        })
    }

    /// Where it is, for a person to read.
    pub fn says(&self) -> String {
        self.path.display().to_string()
    }

    /// The Muru release it is of.
    pub fn version(&self) -> Option<String> {
        let output = Command::new(&self.path).arg("--version").output().ok()?;

        Some(version_of(&String::from_utf8_lossy(&output.stdout)))
    }

    /// Run a command that answers in JSON, and give the answer with whether it succeeded.
    ///
    /// What the command writes to standard error is the person's to read.
    /// One that answers with an error fails with it. One that answers
    /// nothing fails naming the release the tool needs, since an older
    /// `muructl` fails that way.
    fn ask(&self, arguments: &[&str], dir: &Path, more: &[&Path]) -> Result<(bool, Value)> {
        let asked = arguments.join(" ");
        let output = Command::new(&self.path)
            .args(arguments)
            .arg(dir)
            .args(more)
            .arg("--json")
            .stderr(Stdio::inherit())
            .output()
            .with_context(|| format!("running {}", self.path.display()))?;

        match serde_json::from_slice::<Value>(&output.stdout) {
            Ok(said) => match said["error"].as_str() {
                Some(error) if !output.status.success() => bail!("muructl {asked}: {error}"),
                _ => Ok((output.status.success(), said)),
            },
            Err(_) => bail!(
                "`muructl {asked}` did not answer ({}); the tool needs muructl {NEEDED} or later, \
                 and {} is {}",
                output.status,
                self.path.display(),
                self.version()
                    .unwrap_or_else(|| "of no release it will say".into())
            ),
        }
    }

    /// The project's settings as Muru reads them (`muructl project show`).
    pub fn project(&self, dir: &Path) -> Result<Value> {
        let (shown, said) = self.ask(&["project", "show"], dir, &[])?;

        if !shown {
            bail!("muructl could not read the project in {}", dir.display());
        }

        Ok(said)
    }

    /// Have the application loaded in a throwaway host (`muructl check`).
    pub fn check(&self, dir: &Path) -> Result<Check> {
        let (_, said) = self.ask(&["check"], dir, &[])?;

        Ok(check_of(&said))
    }

    /// Pack the project's source into a file (`muructl source pack`).
    pub fn pack(&self, dir: &Path, archive: &Path) -> Result<Packed> {
        let (written, said) = self.ask(&["source", "pack"], dir, &[Path::new("--output"), archive])?;

        if !written {
            bail!("muructl could not pack the source in {}", dir.display());
        }

        packed_of(&said)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn two_spellings_of_one_muru_release_compare_equal() {
        assert_eq!(version_of("muructl 0.1.0-alpha.40\n"), "0.1.0a40");
        assert_eq!(version_of("0.1.0a40"), "0.1.0a40");
    }

    #[test]
    fn a_packed_source_is_named_by_its_digest_and_says_where_it_came_from() {
        let packed = packed_of(&json!({
            "digest": format!("sha256:{}", "ab".repeat(32)),
            "size": 20480,
            "files": 5,
            "metadata": {"commit": "81b6dfc", "dirty": "true", "ref": "refs/heads/main"},
        }))
        .unwrap();

        assert_eq!(packed.sha256, "ab".repeat(32));
        assert_eq!((packed.size, packed.files), (20480, 5));
        assert_eq!(packed.commit.as_deref(), Some("81b6dfc"));
        assert_eq!(packed.branch(), Some("main"));
        assert_eq!(packed.dirty, Some(true));
    }

    #[test]
    fn a_source_in_no_checkout_or_at_a_tag_has_no_branch() {
        let digest = format!("sha256:{}", "0".repeat(64));
        let bare = packed_of(&json!({"digest": digest, "metadata": {}})).unwrap();
        let tagged = packed_of(&json!({"digest": digest, "metadata": {"ref": "refs/tags/v1"}})).unwrap();

        assert_eq!(
            (bare.commit.as_deref(), bare.dirty, bare.branch()),
            (None, None, None)
        );
        assert_eq!(tagged.branch(), None);
        assert!(packed_of(&json!({"digest": "md5:1"})).is_err());
    }

    #[test]
    fn a_check_that_fails_says_what_it_found() {
        let check = check_of(&json!({
            "ok": false,
            "entrypoint": "shop:app",
            "interpreter": {"version": "3.14.0"},
            "problems": [{"severity": "error", "concerns": "application", "message": "no attribute 'app'"}],
        }));

        assert!(!check.ok);
        assert_eq!(check.problems, ["error (application): no attribute 'app'"]);
    }
}
