//! Set a local image on exactly one desktop of the current activity.
use dbus::blocking::{Connection, Proxy};
use percent_encoding::{AsciiSet, CONTROLS, utf8_percent_encode};
use serde_json::{Value, json};
use std::{env, fs, io::Read, path::Path, time::Duration};

const SCRIPT: &str = include_str!("wallpaper/screens.js");
const PATH_ESCAPES: &AsciiSet = &CONTROLS
    .add(b' ')
    .add(b'"')
    .add(b'#')
    .add(b'%')
    .add(b'<')
    .add(b'>')
    .add(b'?')
    .add(b'`')
    .add(b'{')
    .add(b'}')
    .add(b'\\');
type Result<T> = std::result::Result<T, &'static str>;

fn image_uri(path: &str) -> Result<String> {
    let path = Path::new(path);
    if !path.is_absolute() || !fs::metadata(path).is_ok_and(|f| f.is_file()) {
        return Err("file");
    }
    let mut header = [0; 16];
    let length = fs::File::open(path)
        .and_then(|mut f| f.read(&mut header))
        .map_err(|_| "file")?;
    let h = &header[..length];
    let image = h.starts_with(b"\x89PNG\r\n\x1a\n")
        || h.starts_with(&[0xff, 0xd8, 0xff])
        || (h.starts_with(b"RIFF") && h.get(8..12) == Some(b"WEBP"));
    if !image {
        return Err("file");
    }
    Ok(format!(
        "file://{}",
        utf8_percent_encode(path.to_str().ok_or("file")?, PATH_ESCAPES)
    ))
}

fn query(proxy: &Proxy<'_, &Connection>, edit: &Value) -> Result<Value> {
    // JSON data is passed as a parsed string; paths and previous values cannot become script.
    let data = json!(edit.to_string())
        .to_string()
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029");
    let code = format!("{SCRIPT}(JSON.parse({data}));");
    let (reply,): (String,) = proxy
        .method_call("org.kde.PlasmaShell", "evaluateScript", (code,))
        .map_err(|_| "unavailable")?;
    serde_json::from_str(&reply).map_err(|_| "unavailable")
}

fn run(args: &[String]) -> Result<Value> {
    let c = Connection::new_session().map_err(|_| "unavailable")?;
    let (owner,): (String,) = c
        .with_proxy(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            Duration::from_secs(2),
        )
        .method_call(
            "org.freedesktop.DBus",
            "GetNameOwner",
            ("org.kde.plasmashell",),
        )
        .map_err(|_| "unavailable")?;
    let shell = c.with_proxy(owner.as_str(), "/PlasmaShell", Duration::from_secs(2));
    let snapshot = || -> Result<Value> {
        let mut state = query(&shell, &Value::Null)?;
        if !state["screens"].is_array() {
            return Err("unavailable");
        }
        state["owner"] = json!(owner);
        Ok(state)
    };
    match args {
        [list] if list == "--list" => snapshot(),
        [set, expected_owner, before, path] if set == "--set" => {
            if expected_owner != &owner {
                return Err("changed");
            }
            let before: Value = serde_json::from_str(before).map_err(|_| "invalid")?;
            let screen = before["id"].as_u64().ok_or("invalid")?;
            let uri = image_uri(path)?;
            let reply = query(&shell, &json!({"before":before,"uri":uri}))?;
            if reply["error"] == "locked" {
                return Err("locked");
            }
            if reply["accepted"] != true {
                return Err("changed");
            }
            for _ in 0..15 {
                let current = snapshot()?;
                if current["screens"].as_array().unwrap().iter().any(|d| {
                    d["id"] == screen
                        && d["activity"] == before["activity"]
                        && d["plugin"] == "org.kde.image"
                        && d["image"] == uri
                }) {
                    return Ok(current);
                }
                std::thread::sleep(Duration::from_millis(80));
            }
            Err("unconfirmed")
        }
        _ => Err("invalid"),
    }
}
fn main() {
    println!(
        "{}",
        run(&env::args().skip(1).collect::<Vec<_>>()).unwrap_or_else(|e| json!({"error":e}))
    );
}
