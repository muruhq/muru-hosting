//! A project's source made into the archive the hub takes.
//!
//! The archive holds the project's files without version control, virtual
//! environments, caches, `muru.local.toml` and what git ignores, and is the
//! same bytes for the same files, so that its digest names the source
//! (specification section 16.5).
//!
//! These rules are the tool's own until Muru packs a source itself
//! (muruhq/muru#1147; #65 in this repository), when `muructl` is asked to
//! make the archive and this module goes.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{Context, Result, bail};
use flate2::{Compression, GzBuilder};
use ignore::WalkBuilder;
use sha2::{Digest, Sha256};

/// What is never part of a source, wherever it is found.
const EXCLUDED: &[&str] = &[
    ".git",
    ".venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".muru",
    ".muru-hosting",
    "muru.local.toml",
];

/// A source archive, and what names it.
pub struct Archive {
    pub data: Vec<u8>,
    pub sha256: String,
    pub files: usize,
}

/// Where a project's code came from, as far as git says.
#[derive(Debug, Default, PartialEq)]
pub struct GitState {
    pub commit: Option<String>,
    pub branch: Option<String>,
    pub dirty: Option<bool>,
}

/// List a project's files, each relative to the project, in a settled order.
pub fn files(dir: &Path) -> Result<Vec<PathBuf>> {
    let mut found = Vec::new();
    let walk = WalkBuilder::new(dir)
        .hidden(false)
        .require_git(false)
        .follow_links(false)
        .filter_entry(|entry| {
            let name = entry.file_name().to_string_lossy();

            !EXCLUDED.contains(&name.as_ref())
        })
        .build();

    for entry in walk {
        let entry = entry.with_context(|| format!("reading {}", dir.display()))?;
        let kind = entry.file_type();

        if kind.is_some_and(|kind| kind.is_file() || kind.is_symlink()) {
            found.push(entry.path().strip_prefix(dir)?.to_path_buf());
        }
    }

    found.sort();

    Ok(found)
}

#[cfg(unix)]
fn executable(metadata: &fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;

    metadata.permissions().mode() & 0o111 != 0
}

#[cfg(not(unix))]
fn executable(_metadata: &fs::Metadata) -> bool {
    false
}

/// Pack a project's directory into a gzipped tar archive.
///
/// No member carries a time or an owner, and each is readable by all and
/// executable or not as its file is, so the bytes depend on the files
/// alone.
pub fn pack(dir: &Path) -> Result<Archive> {
    let listed = files(dir)?;

    if listed.is_empty() {
        bail!("{} holds no files to deploy", dir.display());
    }

    let compressed = GzBuilder::new()
        .mtime(0)
        .operating_system(255)
        .write(Vec::new(), Compression::default());
    let mut tar = tar::Builder::new(compressed);

    for relative in &listed {
        let path = dir.join(relative);
        let metadata = fs::symlink_metadata(&path).with_context(|| format!("reading {}", path.display()))?;
        let mut header = tar::Header::new_gnu();

        header.set_mtime(0);
        header.set_uid(0);
        header.set_gid(0);

        if metadata.file_type().is_symlink() {
            let aims_at = fs::read_link(&path)?;

            header.set_entry_type(tar::EntryType::Symlink);
            header.set_mode(0o777);
            header.set_size(0);
            tar.append_link(&mut header, relative, &aims_at)?;
        } else {
            let contents = fs::read(&path).with_context(|| format!("reading {}", path.display()))?;

            header.set_entry_type(tar::EntryType::Regular);
            header.set_mode(if executable(&metadata) { 0o755 } else { 0o644 });
            header.set_size(contents.len() as u64);
            tar.append_data(&mut header, relative, contents.as_slice())?;
        }
    }

    let mut compressed = tar.into_inner()?;
    compressed.flush()?;
    let data = compressed.finish()?;
    let sha256 = Sha256::digest(&data)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();

    Ok(Archive {
        data,
        sha256,
        files: listed.len(),
    })
}

fn git(dir: &Path, arguments: &[&str]) -> Option<String> {
    let output = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(arguments)
        .output()
        .ok()?;

    output
        .status
        .success()
        .then(|| String::from_utf8_lossy(&output.stdout).trim().to_string())
}

/// Say which commit and branch a project is at, and whether it has uncommitted changes.
///
/// The project may be a directory within a checkout, when only changes
/// beneath it count. A directory that is in no checkout has nothing to say.
pub fn git_state(dir: &Path) -> GitState {
    if git(dir, &["rev-parse", "--is-inside-work-tree"]).as_deref() != Some("true") {
        return GitState::default();
    }

    GitState {
        commit: git(dir, &["rev-parse", "HEAD"]).filter(|commit| !commit.is_empty()),
        branch: git(dir, &["symbolic-ref", "--short", "-q", "HEAD"]).filter(|branch| !branch.is_empty()),
        dirty: git(dir, &["status", "--porcelain", "--", "."]).map(|changes| !changes.is_empty()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    fn project() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();

        for (path, contents) in [
            ("pyproject.toml", "[project]\nname = \"shop\"\n"),
            ("shop/__init__.py", ""),
            ("shop/app.py", "app = None\n"),
            (".gitignore", "*.log\nbuild/\n"),
            ("debug.log", "noise"),
            ("build/out.txt", "built"),
            (".venv/pyvenv.cfg", "home = /usr"),
            ("shop/__pycache__/app.cpython-314.pyc", "bytes"),
            (".git/HEAD", "ref: refs/heads/main\n"),
            ("muru.local.toml", "port = 1\n"),
            (".env.example", "NAME=value\n"),
        ] {
            let path = root.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, contents).unwrap();
        }

        dir
    }

    fn names(archive: &Archive) -> Vec<String> {
        let mut plain = Vec::new();
        flate2::read::GzDecoder::new(archive.data.as_slice())
            .read_to_end(&mut plain)
            .unwrap();

        tar::Archive::new(plain.as_slice())
            .entries()
            .unwrap()
            .map(|entry| entry.unwrap().path().unwrap().to_string_lossy().into_owned())
            .collect()
    }

    #[test]
    fn a_source_is_the_projects_files_and_nothing_a_release_should_not_have() {
        let dir = project();
        let archive = pack(dir.path()).unwrap();

        assert_eq!(
            names(&archive),
            [
                ".env.example",
                ".gitignore",
                "pyproject.toml",
                "shop/__init__.py",
                "shop/app.py"
            ]
        );
        assert_eq!(archive.files, 5);
    }

    #[test]
    fn the_same_files_make_the_same_archive() {
        let first = project();
        let second = project();

        // The second project's files are written later, and one is touched again.

        fs::write(second.path().join("shop/app.py"), "app = None\n").unwrap();

        let one = pack(first.path()).unwrap();
        let two = pack(second.path()).unwrap();

        assert_eq!(one.sha256, two.sha256);
        assert_eq!(one.sha256.len(), 64);

        fs::write(second.path().join("shop/app.py"), "app = 1\n").unwrap();

        assert_ne!(one.sha256, pack(second.path()).unwrap().sha256);
    }

    #[test]
    fn an_empty_directory_is_not_a_source() {
        let dir = tempfile::tempdir().unwrap();

        assert!(pack(dir.path()).is_err());
    }

    #[test]
    fn a_directory_in_no_checkout_has_no_git_state() {
        let dir = tempfile::tempdir().unwrap();

        assert_eq!(git_state(dir.path()), GitState::default());
    }
}
