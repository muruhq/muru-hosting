//! Where a person's tokens are kept, by hub, and which hub they last signed in to.
//!
//! A token goes in the operating system's keychain where this tool reaches
//! one, and otherwise in a file readable by the person alone
//! (specification section 16.4). Nothing about a person is written into a
//! project. `MURU_HOSTING_TOKEN` in the environment stands ahead of both,
//! for CI.

use std::env;
use std::fs;
use std::path::PathBuf;

use anyhow::{Context, Result, anyhow};
use toml_edit::{DocumentMut, Item, Table, value};

const STATE_FILE: &str = "state.toml";
const TOKENS_FILE: &str = "credentials.toml";

/// Where a token was found, or was put.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Kept {
    Environment,
    Keychain,
    File,
}

impl Kept {
    /// Say where that is, for a person to read.
    pub fn says(self) -> &'static str {
        match self {
            Kept::Environment => "MURU_HOSTING_TOKEN",
            Kept::Keychain => "the keychain",
            Kept::File => "the credentials file",
        }
    }
}

/// The directory the tool keeps its own files in.
pub fn directory() -> Result<PathBuf> {
    if let Some(given) = env::var_os("MURU_HOSTING_CONFIG_DIR") {
        return Ok(PathBuf::from(given));
    }

    if let Some(given) = env::var_os("XDG_CONFIG_HOME") {
        return Ok(PathBuf::from(given).join("muru-hosting"));
    }

    let home =
        env::var_os("HOME").ok_or_else(|| anyhow!("HOME is not set, so there is nowhere to keep a token"))?;

    Ok(PathBuf::from(home).join(".config").join("muru-hosting"))
}

fn read(name: &str) -> Result<DocumentMut> {
    let path = directory()?.join(name);

    if !path.is_file() {
        return Ok(DocumentMut::new());
    }

    fs::read_to_string(&path)
        .with_context(|| format!("reading {}", path.display()))?
        .parse::<DocumentMut>()
        .with_context(|| format!("{} is not TOML this tool can read", path.display()))
}

/// Write one of the tool's own files, readable by the person alone.
fn write(name: &str, document: &DocumentMut) -> Result<()> {
    let dir = directory()?;
    fs::create_dir_all(&dir).with_context(|| format!("making {}", dir.display()))?;

    let path = dir.join(name);

    #[cfg(unix)]
    {
        use std::io::Write;
        use std::os::unix::fs::OpenOptionsExt;

        let mut file = fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .open(&path)
            .with_context(|| format!("writing {}", path.display()))?;
        file.write_all(document.to_string().as_bytes())?;
    }

    #[cfg(not(unix))]
    fs::write(&path, document.to_string()).with_context(|| format!("writing {}", path.display()))?;

    Ok(())
}

/// The hub the person last signed in to, if they have signed in to one.
pub fn last_hub() -> Option<String> {
    read(STATE_FILE)
        .ok()?
        .get("last_hub")
        .and_then(Item::as_str)
        .map(str::to_string)
}

fn set_last_hub(hub: Option<&str>) -> Result<()> {
    let mut state = read(STATE_FILE)?;

    match hub {
        Some(hub) => state["last_hub"] = value(hub),
        None => {
            state.remove("last_hub");
        }
    }

    write(STATE_FILE, &state)
}

fn keychain_wanted() -> bool {
    env::var("MURU_HOSTING_KEYCHAIN").map_or(true, |given| given != "0")
}

#[cfg(target_os = "macos")]
mod keychain {
    const SERVICE: &str = "muru-hosting";

    pub fn get(hub: &str) -> Option<String> {
        keyring::Entry::new(SERVICE, hub).ok()?.get_password().ok()
    }

    pub fn set(hub: &str, token: &str) -> bool {
        keyring::Entry::new(SERVICE, hub).is_ok_and(|entry| entry.set_password(token).is_ok())
    }

    pub fn remove(hub: &str) -> bool {
        keyring::Entry::new(SERVICE, hub).is_ok_and(|entry| entry.delete_credential().is_ok())
    }
}

#[cfg(not(target_os = "macos"))]
mod keychain {
    pub fn get(_hub: &str) -> Option<String> {
        None
    }

    pub fn set(_hub: &str, _token: &str) -> bool {
        false
    }

    pub fn remove(_hub: &str) -> bool {
        false
    }
}

fn from_file(hub: &str) -> Option<String> {
    read(TOKENS_FILE)
        .ok()?
        .get(hub)
        .and_then(|entry| entry.get("token"))
        .and_then(Item::as_str)
        .map(str::to_string)
}

/// Find the token to reach a hub with, and say where it was found.
pub fn token(hub: &str) -> Option<(String, Kept)> {
    if let Ok(given) = env::var("MURU_HOSTING_TOKEN")
        && !given.trim().is_empty()
    {
        return Some((given.trim().to_string(), Kept::Environment));
    }

    if keychain_wanted()
        && let Some(found) = keychain::get(hub)
    {
        return Some((found, Kept::Keychain));
    }

    from_file(hub).map(|found| (found, Kept::File))
}

/// Keep a token for a hub, which becomes the hub last signed in to.
pub fn keep(hub: &str, token: &str, account: &str) -> Result<Kept> {
    set_last_hub(Some(hub))?;

    let mut tokens = read(TOKENS_FILE)?;
    let in_keychain = keychain_wanted() && keychain::set(hub, token);

    // The file names the account either way, and holds the token only
    // where no keychain took it.

    let mut entry = Table::new();
    entry["account"] = value(account);

    if !in_keychain {
        entry["token"] = value(token);
    }

    tokens[hub] = Item::Table(entry);
    write(TOKENS_FILE, &tokens)?;

    Ok(if in_keychain { Kept::Keychain } else { Kept::File })
}

/// Forget the token kept for a hub, and say whether there was one.
pub fn forget(hub: &str) -> Result<bool> {
    let mut tokens = read(TOKENS_FILE)?;
    let in_file = tokens.remove(hub).is_some();

    if in_file {
        write(TOKENS_FILE, &tokens)?;
    }

    let in_keychain = keychain_wanted() && keychain::remove(hub);

    if last_hub().as_deref() == Some(hub) {
        set_last_hub(None)?;
    }

    Ok(in_file || in_keychain)
}
