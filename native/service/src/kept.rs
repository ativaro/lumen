//! What a window of Chat & Meet keeps over its restart: one text per server, device and account, in `chat-kept/`
//! beside the pairing (`$XDG_CONFIG_HOME/lumen-server`), the user's own files (folder 0700, file 0600, no link).
//! The window hands the text over as it is and takes it back; nothing here reads what it holds (the words
//! of a draft, an unsent message, never a file). A request names its file by `scope`, 64 lowercase hex digits
//! the window makes of the server, the account and the device it is bound to, and cannot name any other path.
//!
//! `kept.read` answers `{"text": "…"}` (empty when nothing is kept), `kept.write` keeps the text (an empty one takes
//! the file away; a text is kept only while the pairing is there) and `kept.forget` takes the whole folder away, when
//! the pairing ends. All answer `{"failed":"unusable"}` for what they cannot do.

use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use serde_json::{Map, Value, json};

use crate::seat::Own;

/// A bound, not a limit anyone meets: far more than the words of a person's drafts and unsent messages.
const MAX: u64 = 4 << 20;

fn folder(own: &Own) -> Option<PathBuf> {
    Some(own.config.as_ref()?.join("chat-kept"))
}

fn scope(request: &Map<String, Value>) -> Option<&str> {
    let scope = request.get("scope")?.as_str()?;
    (scope.len() == 64
        && scope
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')))
    .then_some(scope)
}

/// `kept.read`, `kept.write` and `kept.forget`.
pub fn serve(op: &str, request: &Map<String, Value>, own: &Own) -> Value {
    let answer = folder(own).and_then(|folder| match op {
        "kept.read" => read(&folder, scope(request)?).map(|text| json!({"text": text})),
        "kept.write" => write(&folder, scope(request)?, request.get("text")?.as_str()?)
            .map(|()| json!({"ok": true})),
        "kept.forget" => forget(&folder).map(|()| json!({"ok": true})),
        _ => None,
    });
    answer.unwrap_or_else(|| json!({"failed": "unusable"}))
}

fn read(folder: &Path, scope: &str) -> Option<String> {
    let path = folder.join(format!("{scope}.json"));
    match std::fs::symlink_metadata(&path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Some(String::new()),
        Err(_) => return None,
        Ok(_) => {}
    }
    crate::private(folder, crate::sys::uid()).ok()?;
    String::from_utf8(crate::seat::private_up_to(&path, MAX)?).ok()
}

fn write(folder: &Path, scope: &str, text: &str) -> Option<()> {
    let path = folder.join(format!("{scope}.json"));
    if text.len() as u64 > MAX {
        return None;
    }
    if text.is_empty() {
        return match std::fs::remove_file(&path) {
            Ok(()) => Some(()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Some(()),
            Err(_) => None,
        };
    }
    // A window that is still open when its pairing ends must not bring a text back.
    std::fs::symlink_metadata(folder.parent()?.join("connection.json")).ok()?;
    match std::fs::DirBuilder::new().mode(0o700).create(folder) {
        Err(error) if error.kind() != std::io::ErrorKind::AlreadyExists => return None,
        _ => {}
    }
    crate::private(folder, crate::sys::uid()).ok()?;
    let next = folder.join(format!(".{scope}.{}.tmp", std::process::id()));
    let _ = std::fs::remove_file(&next);
    let kept = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&next)
        .and_then(|mut out| out.write_all(text.as_bytes()).and_then(|()| out.sync_all()))
        .and_then(|()| std::fs::rename(&next, &path))
        // The rename is what survives a crash only once the folder says so.
        .and_then(|()| std::fs::File::open(folder).and_then(|dir| dir.sync_all()));
    if kept.is_err() {
        let _ = std::fs::remove_file(&next);
    }
    kept.ok()
}

fn forget(folder: &Path) -> Option<()> {
    use std::os::unix::fs::MetadataExt;
    let meta = match std::fs::symlink_metadata(folder) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Some(()),
        Err(_) => return None,
        Ok(meta) => meta,
    };
    // Taking away needs no more than the user's own folder, also one whose rights were widened; a link is not followed.
    if !meta.is_dir() || meta.uid() != crate::sys::uid() {
        return None;
    }
    std::fs::remove_dir_all(folder).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    const A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const B: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    /// A configuration folder of its own, 0700 like the real one, with a pairing in it.
    fn config(name: &str) -> (Own, PathBuf) {
        let path = std::env::temp_dir().join(format!("lumen-kept-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(&path)
            .unwrap();
        std::fs::write(path.join("connection.json"), "{}").unwrap();
        (
            Own {
                config: Some(path.clone()),
                proof: None,
            },
            path,
        )
    }

    fn ask(own: &Own, op: &str, request: Value) -> Value {
        serve(op, request.as_object().unwrap(), own)
    }

    fn failed(answer: &Value) -> bool {
        answer["failed"] == "unusable"
    }

    #[test]
    fn a_text_is_kept_per_scope_in_the_users_own_file() {
        let (own, config) = config("keeps");
        assert_eq!(
            ask(&own, "kept.read", json!({"scope": A})),
            json!({"text": ""})
        );
        assert_eq!(
            ask(
                &own,
                "kept.write",
                json!({"scope": A, "text": "{\"Entwurf\":\"Grüße ✓\"}"})
            ),
            json!({"ok": true})
        );
        assert_eq!(
            ask(&own, "kept.read", json!({"scope": A})),
            json!({"text": "{\"Entwurf\":\"Grüße ✓\"}"})
        );
        // Another account, server or device has another scope and reads nothing of it.
        assert_eq!(
            ask(&own, "kept.read", json!({"scope": B})),
            json!({"text": ""})
        );
        let folder = config.join("chat-kept");
        let mode = |path: &Path| std::fs::metadata(path).unwrap().mode() & 0o777;
        assert_eq!(
            (mode(&folder), mode(&folder.join(format!("{A}.json")))),
            (0o700, 0o600)
        );
        // Nothing but that file is left in the folder: no temporary one.
        assert_eq!(std::fs::read_dir(&folder).unwrap().count(), 1);
        // Kept again, the new text replaces it.
        ask(&own, "kept.write", json!({"scope": A, "text": "neu"}));
        assert_eq!(ask(&own, "kept.read", json!({"scope": A}))["text"], "neu");
        let _ = std::fs::remove_dir_all(config);
    }

    #[test]
    fn an_empty_text_takes_the_file_away_and_forget_takes_the_folder() {
        let (own, config) = config("forgets");
        ask(&own, "kept.write", json!({"scope": A, "text": "x"}));
        ask(&own, "kept.write", json!({"scope": B, "text": "y"}));
        assert_eq!(
            ask(&own, "kept.write", json!({"scope": A, "text": ""})),
            json!({"ok": true})
        );
        assert_eq!(
            ask(&own, "kept.read", json!({"scope": A})),
            json!({"text": ""})
        );
        assert_eq!(
            ask(&own, "kept.write", json!({"scope": A, "text": ""})),
            json!({"ok": true}),
            "nothing to take away is no failure"
        );
        assert_eq!(ask(&own, "kept.read", json!({"scope": B}))["text"], "y");
        assert_eq!(ask(&own, "kept.forget", json!({})), json!({"ok": true}));
        assert!(!config.join("chat-kept").exists());
        assert_eq!(
            ask(&own, "kept.forget", json!({})),
            json!({"ok": true}),
            "again is no failure"
        );
        let _ = std::fs::remove_dir_all(config);
    }

    #[test]
    fn a_request_cannot_name_a_path_or_send_what_is_not_text() {
        let (own, config) = config("refuses");
        for name in [
            "../connection",
            "",
            "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            &A[1..],
            &format!("{A}0"),
        ] {
            assert!(
                failed(&ask(&own, "kept.read", json!({"scope": name}))),
                "{name}"
            );
            assert!(
                failed(&ask(
                    &own,
                    "kept.write",
                    json!({"scope": name, "text": "x"})
                )),
                "{name}"
            );
        }
        assert!(failed(&ask(&own, "kept.read", json!({}))));
        assert!(failed(&ask(
            &own,
            "kept.write",
            json!({"scope": A, "text": 5})
        )));
        assert!(failed(&ask(&own, "kept.write", json!({"scope": A}))));
        let big = "x".repeat(MAX as usize + 1);
        assert!(failed(&ask(
            &own,
            "kept.write",
            json!({"scope": A, "text": big})
        )));
        assert!(failed(&ask(
            &Own {
                config: None,
                proof: None
            },
            "kept.read",
            json!({"scope": A})
        )));
        assert!(
            !config.join("chat-kept").exists(),
            "a refused request leaves nothing"
        );
        let _ = std::fs::remove_dir_all(config);
    }

    #[test]
    fn what_others_could_read_or_a_link_is_not_used() {
        let (own, config) = config("others");
        ask(&own, "kept.write", json!({"scope": A, "text": "x"}));
        let file = config.join("chat-kept").join(format!("{A}.json"));
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert!(
            failed(&ask(&own, "kept.read", json!({"scope": A}))),
            "a file others can read"
        );
        // Written anew, it is the user's private file again.
        ask(&own, "kept.write", json!({"scope": A, "text": "y"}));
        assert_eq!(ask(&own, "kept.read", json!({"scope": A}))["text"], "y");
        std::fs::remove_file(&file).unwrap();
        let elsewhere = config.join("elsewhere");
        std::fs::write(&elsewhere, "z").unwrap();
        std::fs::set_permissions(&elsewhere, std::fs::Permissions::from_mode(0o600)).unwrap();
        std::os::unix::fs::symlink(&elsewhere, &file).unwrap();
        assert!(
            failed(&ask(&own, "kept.read", json!({"scope": A}))),
            "a link"
        );
        std::fs::set_permissions(
            config.join("chat-kept"),
            std::fs::Permissions::from_mode(0o755),
        )
        .unwrap();
        assert!(
            failed(&ask(&own, "kept.write", json!({"scope": B, "text": "x"}))),
            "a folder others can open"
        );
        // Taking away needs only the user's own folder.
        assert_eq!(ask(&own, "kept.forget", json!({})), json!({"ok": true}));
        assert!(!config.join("chat-kept").exists());
        let _ = std::fs::remove_dir_all(config);
    }

    #[test]
    fn a_text_is_kept_only_while_the_pairing_is_there() {
        let (own, config) = config("unpaired");
        assert_eq!(
            ask(&own, "kept.write", json!({"scope": A, "text": "x"})),
            json!({"ok": true})
        );
        // The pairing ends; a window that is still open writes again and nothing comes back.
        std::fs::remove_file(config.join("connection.json")).unwrap();
        ask(&own, "kept.forget", json!({}));
        assert!(failed(&ask(
            &own,
            "kept.write",
            json!({"scope": A, "text": "zu spät"})
        )));
        assert!(!config.join("chat-kept").exists());
        // An empty text only takes away: it needs no pairing.
        assert_eq!(
            ask(&own, "kept.write", json!({"scope": A, "text": ""})),
            json!({"ok": true})
        );
        let _ = std::fs::remove_dir_all(config);
    }
}
