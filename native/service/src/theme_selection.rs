//! Validate a desktop theme selection before changing the session through its platform helper.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, Read},
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::{process::Command, time::timeout};

type Result<T> = std::result::Result<T, &'static str>;

async fn execute(program: &Path, args: &[&str]) -> Result<Vec<u8>> {
    let mut cmd = Command::new(program);
    cmd.args(args).stdin(Stdio::null()).kill_on_drop(true);
    cmd.env("QT_QPA_PLATFORM", "offscreen");
    let seconds = if args.first() == Some(&"--unpack") {
        45
    } else {
        5
    };
    let out = timeout(Duration::from_secs(seconds), cmd.output())
        .await
        .map_err(|_| "timeout")?
        .map_err(|_| "unavailable")?;
    if !out.status.success() {
        return Err("failed");
    }
    Ok(out.stdout)
}

pub(super) async fn platform(helper_name: &str, args: &[&str]) -> Result<Value> {
    let helper = env::current_exe()
        .map_err(|_| "unavailable")?
        .with_file_name(helper_name);
    let bytes = execute(&helper, args).await?;
    let data: Value = serde_json::from_slice(&bytes).map_err(|_| "unavailable")?;
    if let Some(error) = data.get("error") {
        return Err(match error.as_str() {
            Some("invalid-package") => "invalid-package",
            Some("read") => "read",
            Some("missing") => "missing",
            Some("locked") => "locked",
            Some("changed") => "changed",
            Some("write") => "write",
            Some("profile") => "profile",
            Some("keymap") => "keymap",
            _ => "unavailable",
        });
    }
    Ok(data)
}

fn theme_id(request: &Value) -> Result<&str> {
    request["theme"]
        .as_str()
        .filter(|id| {
            !id.is_empty()
                && id.len() <= 255
                && !matches!(*id, "." | "..")
                && !id.contains('/')
                && !id.chars().any(char::is_control)
        })
        .ok_or("invalid")
}

async fn preview(helper: &str, id: &str) -> Result<Value> {
    sample(helper, "--preview", id).await
}

pub(super) async fn sample(helper: &str, op: &str, id: &str) -> Result<Value> {
    let data = platform(helper, &[op, id]).await?;
    let images = data["images"].as_array().ok_or("unavailable")?;
    let stamp: String = Sha256::digest(json!([id, images]).to_string().as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    Ok(json!({"images":images, "stamp":stamp}))
}

fn check(before: &Value, now: &Value, expected: &Value, actual: &Value) -> Result<()> {
    if now["locked"] != false {
        return Err("locked");
    }
    if before != now || !expected.is_string() || expected != actual {
        return Err("changed");
    }
    Ok(())
}

pub(super) fn read_request() -> Result<Value> {
    let mut input = Vec::new();
    io::stdin()
        .take(16385)
        .read_to_end(&mut input)
        .map_err(|_| "invalid")?;
    if input.len() > 16384 {
        return Err("invalid");
    }
    serde_json::from_slice(&input).map_err(|_| "invalid")
}

pub(super) fn session_lock(lock_name: &str) -> Result<fs::File> {
    let runtime = env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .ok_or("unavailable")?;
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(runtime.join(lock_name))
        .map_err(|_| "unavailable")?;
    lock.try_lock().map_err(|_| "busy")?;
    Ok(lock)
}

async fn run(helper: &str, lock_name: &str, op: &str) -> Result<Value> {
    if op == "--list" {
        return platform(helper, &["--list"]).await;
    }
    if !matches!(op, "--apply" | "--preview") {
        return Err("invalid");
    }
    let request = read_request()?;
    let id = theme_id(&request)?;
    if op == "--preview" {
        return preview(helper, id).await;
    }
    let _lock = session_lock(lock_name)?;
    let sample = preview(helper, id).await?;
    let current = platform(helper, &["--state"]).await?;
    check(
        &request["before"],
        &current["state"],
        &request["stamp"],
        &sample["stamp"],
    )?;
    if current["state"]["theme"] == id {
        return Ok(json!({"state":current["state"]}));
    }
    if current.get("applyProgram").is_none() {
        return platform(helper, &["--apply", id, &current["state"].to_string()]).await;
    }
    let tool = current["applyProgram"]
        .as_str()
        .map(Path::new)
        .filter(|p| p.is_absolute())
        .ok_or("unavailable")?;
    // Plasma also accepts a path and takes its basename. This keeps a theme
    // named e.g. "-reverse" out of QApplication's command-line option parser.
    execute(tool, &[&format!("./{id}")]).await?;
    let confirmed = platform(helper, &["--state"]).await?;
    if confirmed["state"]["theme"] != id {
        return Err("write");
    }
    Ok(json!({"state":confirmed["state"]}))
}

pub async fn serve(helper: &str, lock_name: &str) {
    let reply = run(helper, lock_name, &env::args().nth(1).unwrap_or_default()).await;
    println!("{}", reply.unwrap_or_else(|error| json!({"error":error})));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_theme_ids_are_accepted() {
        for id in ["", "../theme", "x\ny", "."] {
            assert_eq!(theme_id(&json!({"theme":id})), Err("invalid"));
        }
        assert_eq!(theme_id(&json!({"theme":"My Icons ✓"})), Ok("My Icons ✓"));
    }
    #[test]
    fn changes_require_the_same_state_and_preview() {
        let state = json!({"theme":"a","locked":false});
        let stamp = json!("test");
        assert!(check(&state, &state, &stamp, &stamp).is_ok());
        assert_eq!(check(&json!({}), &state, &stamp, &stamp), Err("changed"));
        assert_eq!(check(&state, &state, &Value::Null, &stamp), Err("changed"));
        assert_eq!(check(&state, &state, &stamp, &json!("new")), Err("changed"));
        assert_eq!(
            check(&state, &json!({"locked":true}), &stamp, &stamp),
            Err("locked")
        );
    }
}
