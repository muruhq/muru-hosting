//! The hub's API as the tool calls it (specification section 2.6).
//!
//! JSON beneath `/api/v1/`, with the token as a bearer token. A refusal by
//! the hub is kept as what it said, with its code, so that a command's exit
//! status can say what kind of failure it was.

use std::fmt;
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{Context, Result, anyhow};
use flate2::Compression;
use flate2::write::GzEncoder;
use serde_json::Value;

/// What the hub said when it refused a call.
#[derive(Debug)]
pub struct Refusal {
    pub status: u16,
    pub code: String,
    pub message: String,
}

impl fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}", self.message)
    }
}

impl std::error::Error for Refusal {}

/// A hub that could not be reached at all.
#[derive(Debug)]
pub struct Unreachable(pub String);

impl fmt::Display for Unreachable {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}", self.0)
    }
}

impl std::error::Error for Unreachable {}

/// One hub, and the token to reach it with.
pub struct Api {
    agent: ureq::Agent,
    hub: String,
    token: Option<String>,
}

/// Write text so that it can stand in a URL's query.
pub fn encode(text: &str) -> String {
    let mut written = String::new();

    for byte in text.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => written.push(byte as char),
            _ => written.push_str(&format!("%{byte:02X}")),
        }
    }

    written
}

/// Write a query from names and values, leaving out nothing.
pub fn query(pairs: &[(&str, String)]) -> String {
    pairs
        .iter()
        .map(|(name, given)| format!("{name}={}", encode(given)))
        .collect::<Vec<_>>()
        .join("&")
}

/// Gzip a file into one beside it, named for it with `.gz` added, and say where.
pub fn compress(archive: &Path) -> Result<PathBuf> {
    let mut name = archive.as_os_str().to_owned();
    name.push(".gz");
    let compressed = PathBuf::from(name);

    let mut plain = File::open(archive).with_context(|| format!("reading {}", archive.display()))?;
    let written = File::create(&compressed).with_context(|| format!("writing {}", compressed.display()))?;
    let mut encoder = GzEncoder::new(BufWriter::new(written), Compression::default());

    io::copy(&mut plain, &mut encoder)
        .and_then(|_| encoder.finish()?.flush())
        .with_context(|| format!("compressing {}", archive.display()))?;

    Ok(compressed)
}

impl Api {
    /// Make a client for a hub, with a token where there is one.
    pub fn new(hub: &str, token: Option<String>) -> Api {
        let agent = ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(10))
            .timeout_read(Duration::from_secs(120))
            .user_agent(concat!("muru-hosting/", env!("CARGO_PKG_VERSION")))
            .build();

        Api {
            agent,
            hub: hub.trim_end_matches('/').to_string(),
            token,
        }
    }

    /// The hub's address.
    pub fn hub(&self) -> &str {
        &self.hub
    }

    fn url(&self, path: &str) -> String {
        // A stream or a run is named by the hub with its whole address.

        if path.starts_with("http://") || path.starts_with("https://") {
            return path.to_string();
        }

        format!("{}/api/v1{path}", self.hub)
    }

    fn request(&self, method: &str, path: &str) -> ureq::Request {
        let request = self.agent.request(method, &self.url(path));

        match &self.token {
            Some(token) => request.set("Authorization", &format!("Bearer {token}")),
            None => request,
        }
    }

    fn failure(&self, error: ureq::Error) -> anyhow::Error {
        match error {
            ureq::Error::Status(status, response) => {
                let said: Value = response.into_json().unwrap_or(Value::Null);
                let code = said["error"]["code"].as_str().unwrap_or("refused").to_string();
                let message = said["error"]["message"]
                    .as_str()
                    .map(str::to_string)
                    .unwrap_or_else(|| format!("the hub answered {status}"));

                Refusal {
                    status,
                    code,
                    message,
                }
                .into()
            }
            ureq::Error::Transport(transport) => {
                Unreachable(format!("the hub at {} did not answer: {transport}", self.hub)).into()
            }
        }
    }

    fn answer(&self, sent: Result<ureq::Response, ureq::Error>) -> Result<Value> {
        let response = sent.map_err(|error| self.failure(error))?;

        response
            .into_json()
            .map_err(|error| anyhow!("the hub's answer was not JSON: {error}"))
    }

    /// Read something.
    pub fn get(&self, path: &str) -> Result<Value> {
        self.answer(self.request("GET", path).call())
    }

    /// Take an action, with a JSON body where it has one.
    pub fn post(&self, path: &str, given: Option<&Value>) -> Result<Value> {
        let request = self.request("POST", path);

        self.answer(match given {
            Some(given) => request.send_json(given),
            None => request.call(),
        })
    }

    /// Send a source archive, a tar file as muructl packed it, as a request's body.
    ///
    /// The body is the tar file gzipped, sent with `Content-Encoding: gzip`,
    /// which the hub's edge decodes, so the digest the hub checks is still
    /// the tar file's. It is compressed into a file beside the archive and
    /// read from there as it is sent, never held whole in memory.
    pub fn upload(&self, path: &str, archive: &Path) -> Result<Value> {
        let compressed = compress(archive)?;
        let file = File::open(&compressed).with_context(|| format!("reading {}", compressed.display()))?;
        let size = file.metadata()?.len();
        let request = self
            .request("POST", path)
            .set("Content-Type", "application/x-tar")
            .set("Content-Encoding", "gzip")
            .set("Content-Length", &size.to_string())
            .timeout(Duration::from_secs(1800));

        self.answer(request.send(file))
    }

    /// Follow a stream of Server-Sent Events, giving each to `each` until it says to stop.
    ///
    /// The stream ending by itself is not an error. `each` returns false to
    /// stop.
    pub fn stream(&self, path: &str, mut each: impl FnMut(&str, &str) -> bool) -> Result<()> {
        let response = self
            .request("GET", path)
            .set("Accept", "text/event-stream")
            .call()
            .map_err(|error| self.failure(error))?;
        let lines = BufReader::new(response.into_reader()).lines();
        let (mut event, mut data) = (String::new(), Vec::<String>::new());

        for line in lines {
            let Ok(line) = line else { break };

            if line.is_empty() {
                if !event.is_empty() && !each(&event, &data.join("\n")) {
                    break;
                }

                event.clear();
                data.clear();
            } else if let Some(named) = line.strip_prefix("event:") {
                event = named.trim().to_string();
            } else if let Some(carried) = line.strip_prefix("data:") {
                data.push(carried.strip_prefix(' ').unwrap_or(carried).to_string());
            }
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_query_is_written_so_that_any_text_can_stand_in_it() {
        let written = query(&[
            ("description", "From a laptop & back".into()),
            ("ref", "feat/x".into()),
        ]);

        assert_eq!(written, "description=From%20a%20laptop%20%26%20back&ref=feat%2Fx");
    }

    #[test]
    fn a_compressed_file_holds_the_same_bytes_and_is_smaller() {
        let dir = tempfile::tempdir().unwrap();
        let archive = dir.path().join("source.tar");
        let plain = b"the same line of a source file\n".repeat(400);
        std::fs::write(&archive, &plain).unwrap();

        let compressed = compress(&archive).unwrap();
        let mut read = Vec::new();
        io::Read::read_to_end(
            &mut flate2::read::GzDecoder::new(File::open(&compressed).unwrap()),
            &mut read,
        )
        .unwrap();

        assert_eq!(compressed, dir.path().join("source.tar.gz"));
        assert_eq!(read, plain);
        assert!(std::fs::metadata(&compressed).unwrap().len() < plain.len() as u64 / 10);
    }
}
