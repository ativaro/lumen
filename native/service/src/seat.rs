//! The seat key: the person's own key of the desktop application's conversation.
//!
//! The Lumen Server issues it only when the person connects this desktop in her browser, and takes it only where
//! a task is created, where a decision of hers is sent and where the ticket of an app session is issued: with it
//! a task counts as typed by her, and so does every task of a session issued with it; with the device token alone
//! (which every program on the computer may hold, an MCP client or the local engine among them) it does not. The
//! key lives in `seat.json` beside the pairing and never in `connection.json`, from which the engine's
//! configuration and the connector's `mcp-config` are made.
//!
//! Only this service reads it. It sends it itself where it offers and answers this computer's AI model
//! (`model.rs`, `programs.rs`), and lends it to nobody who asks for something else than the three requests:
//!
//! * A request cannot choose where the key goes. The service takes the paired server, the device and the token
//!   from its own configuration folder (`connection.json`), reads the key from `seat.json` beside it, and sends
//!   only to that server and only the requests the Server accepts it for (`bridge::SEAT_PATHS`). What the request
//!   names (server, device) must be that pairing, or the service refuses.
//! * The request must carry the proof of this service run: a file in the service's private runtime folder
//!   (`seat-proof`, 0600), created anew at every start. The proof does not tell the person's conversation from
//!   another program of the same user: it makes the socket as strong as the files, so that a program without access
//!   to the user's files (a sandbox that reaches the socket) cannot send as her. What reads her files can read the
//!   key itself, and what runs inside her conversation's process can use it. No answer to the Qt side and no log
//!   carries the key (the service writes none of its requests).

use std::io::{Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use serde_json::Value;

/// What a request cannot choose: where this service keeps the pairing and the key, and the proof of this run.
pub struct Own {
    /// `$XDG_CONFIG_HOME/lumen-server`, else `$HOME/.config/lumen-server`.
    pub config: Option<PathBuf>,
    /// The content of `$XDG_RUNTIME_DIR/lumen/seat-proof`.
    pub proof: Option<String>,
}

impl Own {
    pub fn process() -> Own {
        let runtime = std::env::var_os("XDG_RUNTIME_DIR")
            .map(PathBuf::from)
            .filter(|path| path.is_absolute());
        Own {
            config: config_folder(),
            proof: runtime
                .and_then(|folder| private(&folder.join("lumen/seat-proof")))
                .and_then(|raw| String::from_utf8(raw).ok()),
        }
    }
}

fn config_folder() -> Option<PathBuf> {
    let absolute = |name: &str| {
        std::env::var_os(name)
            .map(PathBuf::from)
            .filter(|path| path.is_absolute())
    };
    let root = absolute("XDG_CONFIG_HOME")
        .or_else(|| absolute("HOME").map(|home| home.join(".config")))?;
    Some(root.join("lumen-server"))
}

/// The paired server of this service's own configuration folder.
pub struct Link {
    pub server: String,
    pub device: String,
    pub token: String,
    pub ca_file: String,
}

/// The pairing in `connection.json` of the service's own folder, by the rules of the engine's reader (the user's
/// own private regular file, no link, at most 64 KiB, a plain HTTPS address, a device ID and a token).
pub fn link(own: &Own) -> Option<Link> {
    let (pairing, _) = crate::engine::pairing_file(&own.config.as_ref()?.join("connection.json"))
        .ok()
        .flatten()?;
    let text = |key: &str| {
        pairing
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned()
    };
    Some(Link {
        server: text("server"),
        device: text("device_id"),
        token: text("token"),
        ca_file: text("ca_file"),
    })
}

/// The key in `seat.json` beside the pairing, when it names the server and device of `link`; `None` otherwise,
/// which the caller answers with the device token.
pub fn key(own: &Own, link: &Link) -> Option<String> {
    let value: Value =
        serde_json::from_slice(&private(&own.config.as_ref()?.join("seat.json"))?).ok()?;
    let key = value["seat_token"].as_str()?;
    let bound = !link.server.is_empty()
        && value["server"].as_str() == Some(link.server.as_str())
        && !link.device.is_empty()
        && value["device_id"].as_str() == Some(link.device.as_str());
    (bound && (32..=200).contains(&key.len()) && key.bytes().all(|b| (33..=126).contains(&b)))
        .then(|| key.to_owned())
}

/// A file that only this user can read: the user's own regular file, not a link, 0600, at most 64 KiB.
pub(crate) fn private(path: &Path) -> Option<Vec<u8>> {
    private_up_to(path, 65536)
}

/// [`private`] for a file of at most `max` bytes.
pub(crate) fn private_up_to(path: &Path, max: u64) -> Option<Vec<u8>> {
    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file()
        || meta.uid() != crate::sys::uid()
        || meta.mode() & 0o077 != 0
        || meta.size() > max
    {
        return None;
    }
    let mut raw = Vec::new();
    (&mut file).take(max + 1).read_to_end(&mut raw).ok()?;
    Some(raw)
}

/// Whether `given` is the proof of this run, compared whole (every byte, however early one differs).
pub fn proof_ok(own: &Own, given: &str) -> bool {
    let Some(proof) = own.proof.as_deref().filter(|_| !given.is_empty()) else {
        return false;
    };
    proof.len() == given.len()
        && proof
            .bytes()
            .zip(given.bytes())
            .fold(0u8, |difference, (a, b)| difference | (a ^ b))
            == 0
}

/// The proof of this run: 32 random bytes as hex in `folder/seat-proof` (0600), made anew at every start so that
/// no earlier run's proof is good for this one.
pub fn issue_proof(folder: &Path) -> std::io::Result<()> {
    let path = folder.join("seat-proof");
    let _ = std::fs::remove_file(&path);
    let mut random = [0u8; 32];
    std::fs::File::open("/dev/urandom")?.read_exact(&mut random)?;
    let text: String = random.iter().map(|byte| format!("{byte:02x}")).collect();
    std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?
        .write_all(text.as_bytes())
}

/// The proof goes with the service.
pub fn drop_proof(folder: &Path) {
    let _ = std::fs::remove_file(folder.join("seat-proof"));
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    const SERVER: &str = "https://server.test";
    const DEVICE: &str = "6f9619ff-8b86-d011-b42d-00cf4fc964ff";
    const KEY: &str = "synthetic-seat-key-0123456789-abcdefghijklmnop";
    const TOKEN: &str = "synthetic-device-token-0123456789-abcdefghi";

    fn folder(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("lumen-seat-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&folder);
        std::fs::create_dir_all(&folder).unwrap();
        folder
    }

    fn write(path: &Path, text: &str, mode: u32) {
        std::fs::write(path, text).unwrap();
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode)).unwrap();
    }

    fn pairing(server: &str) -> String {
        serde_json::json!({"server": server, "device_id": DEVICE, "token": TOKEN}).to_string()
    }

    fn seat(server: &str, device: &str, key: &str) -> String {
        serde_json::json!({"server": server, "device_id": device, "seat_token": key}).to_string()
    }

    fn own(folder: &Path) -> Own {
        Own {
            config: Some(folder.to_owned()),
            proof: Some("proof".into()),
        }
    }

    #[test]
    fn the_service_reads_pairing_and_key_from_its_own_folder_and_a_request_chooses_neither() {
        let folder = folder("own");
        write(&folder.join("connection.json"), &pairing(SERVER), 0o600);
        write(&folder.join("seat.json"), &seat(SERVER, DEVICE, KEY), 0o600);
        let own = own(&folder);
        let link = link(&own).unwrap();
        assert_eq!(
            (
                link.server.as_str(),
                link.device.as_str(),
                link.token.as_str()
            ),
            (SERVER, DEVICE, TOKEN)
        );
        assert_eq!(key(&own, &link).as_deref(), Some(KEY));
        // Another folder, without a pairing: no link and so no key to send anywhere.
        let elsewhere = Own {
            config: Some(folder.join("elsewhere")),
            proof: Some("proof".into()),
        };
        assert!(link_of(&elsewhere).is_none());
        let none = Own {
            config: None,
            proof: None,
        };
        assert!(link_of(&none).is_none());
        std::fs::remove_dir_all(&folder).unwrap();
    }

    fn link_of(own: &Own) -> Option<Link> {
        link(own)
    }

    #[test]
    fn a_key_of_another_server_or_device_or_a_file_others_can_read_is_no_key() {
        let folder = folder("refuse");
        write(&folder.join("connection.json"), &pairing(SERVER), 0o600);
        let own = own(&folder);
        let link = link(&own).unwrap();
        let path = folder.join("seat.json");
        write(&path, &seat(SERVER, DEVICE, KEY), 0o600);
        assert_eq!(key(&own, &link).as_deref(), Some(KEY));
        for (server, device) in [
            ("https://other.test", DEVICE),
            (SERVER, "11111111-1111-1111-1111-111111111111"),
        ] {
            write(&path, &seat(server, device, KEY), 0o600);
            assert_eq!(key(&own, &link), None, "{server} {device}");
        }
        for mode in [0o640, 0o604, 0o660] {
            write(&path, &seat(SERVER, DEVICE, KEY), mode);
            assert_eq!(key(&own, &link), None, "{mode:o}");
        }
        for text in ["short", "a key with blanks in it of a sufficient length ok"] {
            write(&path, &seat(SERVER, DEVICE, text), 0o600);
            assert_eq!(key(&own, &link), None, "{text}");
        }
        write(&path, "not json", 0o600);
        assert_eq!(key(&own, &link), None);
        std::fs::remove_file(&path).unwrap();
        assert_eq!(key(&own, &link), None);
        // A link is not followed, for the key or for the pairing.
        write(&folder.join("real.json"), &seat(SERVER, DEVICE, KEY), 0o600);
        std::os::unix::fs::symlink(folder.join("real.json"), &path).unwrap();
        assert_eq!(key(&own, &link), None);
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn the_proof_is_new_at_every_start_private_and_compared_whole() {
        let folder = folder("proof");
        issue_proof(&folder).unwrap();
        let first = std::fs::read_to_string(folder.join("seat-proof")).unwrap();
        assert_eq!(first.len(), 64);
        assert_eq!(
            std::fs::metadata(folder.join("seat-proof")).unwrap().mode() & 0o777,
            0o600
        );
        issue_proof(&folder).unwrap();
        let second = std::fs::read_to_string(folder.join("seat-proof")).unwrap();
        assert_ne!(first, second);
        let own = Own {
            config: None,
            proof: Some(second.clone()),
        };
        assert!(proof_ok(&own, &second));
        assert!(!proof_ok(&own, &first) && !proof_ok(&own, "") && !proof_ok(&own, &second[..63]));
        assert!(!proof_ok(
            &Own {
                config: None,
                proof: None
            },
            &second
        ));
        drop_proof(&folder);
        assert!(!folder.join("seat-proof").exists());
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
