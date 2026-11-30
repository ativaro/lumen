//! Read the session's displays, choose the primary output and preview display settings.
#[path = "lumen-displays/activation.rs"]
mod activation;
#[path = "lumen-displays/layout.rs"]
mod layout;
#[path = "lumen-displays/mirror.rs"]
mod mirror;
#[path = "lumen-displays/preview.rs"]
mod preview;
use regex::Regex;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    env,
    fs::{File, OpenOptions},
    path::Path,
    time::Duration,
};
use tokio::{process::Command, time::timeout};

type Result<T> = std::result::Result<T, &'static str>;

async fn doctor(args: &[&str]) -> Result<Vec<u8>> {
    let output = timeout(
        Duration::from_millis(2500),
        Command::new("/usr/bin/kscreen-doctor")
            .env("LC_ALL", "C")
            .args(args)
            .kill_on_drop(true)
            .output(),
    )
    .await
    .map_err(|_| "timeout")?
    .map_err(|_| "unavailable")?;
    if !output.status.success() {
        return Err("unavailable");
    }
    Ok(output.stdout)
}

fn uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        })
}

fn snapshot(bytes: &[u8]) -> Result<Value> {
    // KScreen 6 emits geometry as JSON but exposes the stable output UUID only in
    // its output headers. Request both in one invocation so hotplug cannot mix snapshots.
    let mut stream = serde_json::Deserializer::from_slice(bytes).into_iter::<Value>();
    let config = stream.next().and_then(|item| item.ok()).ok_or("invalid")?;
    let headers = std::str::from_utf8(&bytes[stream.byte_offset()..]).map_err(|_| "invalid")?;
    let ansi = Regex::new(r"\x1b\[[0-9;]*m").expect("static SGR pattern");
    let clean = ansi.replace_all(headers, "");
    let mut identities = HashMap::new();
    let mut switchable = HashSet::new();
    let mut lines = clean.lines().peekable();
    while let Some(line) = lines.next() {
        if let Some((id, rest)) = line
            .strip_prefix("Output: ")
            .and_then(|s| s.split_once(' '))
            && let Some((name, key)) = rest.rsplit_once(' ')
            && uuid(key)
        {
            identities.insert((id, name), key);
            // KScreen exposes Disable in the text header, but omits the
            // capability flags from JSON. Unsupported outputs report a different label.
            if matches!(lines.peek().map(|s| s.trim()), Some("enabled" | "disabled")) {
                switchable.insert(key);
            }
        }
    }

    let mut outputs = Vec::new();
    let mut order = Vec::new();
    let mut geometry = std::collections::BTreeMap::new();
    let mut positions = std::collections::BTreeMap::new();
    let configured = config["outputs"].as_array().ok_or("invalid")?;
    let mirror_sources: HashSet<_> = configured
        .iter()
        .filter(|r| r["connected"] == true && r["enabled"] == true)
        .filter_map(|r| r["replicationSource"].as_u64().filter(|id| *id != 0))
        .collect();
    // On a new Wayland session the compositor can number outputs from zero
    // until the first write. Replicas are not independent Wayland screens.
    let first_rank = configured
        .iter()
        .filter(|r| {
            r["connected"] == true
                && r["enabled"] == true
                && r["replicationSource"].as_u64().unwrap_or(0) == 0
        })
        .filter_map(|r| r["priority"].as_u64())
        .min();
    let mut keys_by_id = HashMap::new();
    for item in configured {
        if item["connected"].as_bool() != Some(true) {
            continue;
        }
        let name = item["name"].as_str().ok_or("invalid")?;
        let id = item["id"].as_u64().ok_or("invalid")?.to_string();
        let key = item["uuid"]
            .as_str()
            .filter(|s| uuid(s))
            .or_else(|| identities.get(&(id.as_str(), name)).copied());
        let enabled = item["enabled"].as_bool().ok_or("invalid")?;
        if let Some(key) = key {
            keys_by_id.insert(item["id"].as_u64().ok_or("invalid")?, key);
        }
        let priority = item["priority"].as_u64();
        let modes: Vec<_> = item["modes"].as_array().into_iter().flatten().filter_map(|m| {
            let id = m["id"].as_str()?;
            let width = m["size"]["width"].as_u64()?;
            let height = m["size"]["height"].as_u64()?;
            let hz = m["refreshRate"].as_f64()?;
            if id.is_empty() || width == 0 || height == 0 || hz <= 0.0 { return None; }
            Some(json!({"id":id,"width":width,"height":height,"millihz":(hz*1000.0).round() as u64}))
        }).collect();
        let mode = modes.iter().find(|m| m["id"] == item["currentModeId"]);
        let preferred = item["preferredModes"]
            .as_array()
            .into_iter()
            .flatten()
            .find_map(|id| modes.iter().find(|m| m["id"] == *id));
        let stamp = digest(&json!([
            key,
            enabled,
            mode,
            item["scale"],
            modes,
            item["pos"],
            item["rotation"],
            item["replicationSource"],
            item["followPreferredMode"]
        ]));
        let logical_size =
            mode.and_then(|m| layout::size(m, item["scale"].as_f64()?, &item["rotation"]).ok());
        if enabled {
            geometry.insert(
                name,
                json!([
                    key,
                    mode,
                    item["rotation"],
                    item["scale"],
                    item["replicationSource"]
                ]),
            );
            positions.insert(name, &item["pos"]);
        }
        outputs.push(json!({"key":key,"name":name,"enabled":enabled,
            "primary":enabled && priority.is_some() && priority == first_rank && item["replicationSource"].as_u64().unwrap_or(0) == 0,"scale":item["scale"],
            "width":mode.map(|m| &m["width"]), "height":mode.map(|m| &m["height"]),
            "mode":mode, "preferredMode":preferred, "modes":modes, "priority":priority,
            "canSwitch":key.is_some_and(|k| switchable.contains(k)) && item["clones"].as_array().is_none_or(Vec::is_empty)
                && env::var_os("WAYLAND_DISPLAY").is_some(), "settings":stamp, "logicalSize":logical_size,
            "position":item["pos"], "rotation":item["rotation"], "replicated":item["replicationSource"].as_u64().unwrap_or(0) != 0,
            "canRotate":enabled && key.is_some() && matches!(item["rotation"].as_u64(), Some(1 | 2 | 4 | 8))
                && item["replicationSource"].as_u64().unwrap_or(0) == 0
                && item["clones"].as_array().is_none_or(Vec::is_empty)
                && !item["id"].as_u64().is_some_and(|id| mirror_sources.contains(&id)),
            "automaticMode":item["followPreferredMode"] == true,
            "canPromote":enabled && key.is_some() && priority.is_some() && item["replicationSource"].as_u64().unwrap_or(0) == 0}));
        order.push((
            name,
            key,
            enabled,
            priority,
            item["replicationSource"].as_u64(),
        ));
    }
    for (row, item) in outputs
        .iter_mut()
        .zip(configured.iter().filter(|r| r["connected"] == true))
    {
        let source = item["replicationSource"].as_u64().and_then(|id| {
            if id == 0 {
                Some("none")
            } else {
                keys_by_id.get(&id).copied()
            }
        });
        let available = row["enabled"] == true
            && row["key"].is_string()
            && source.is_some()
            && item["clones"].as_array().is_none_or(Vec::is_empty)
            && env::var_os("WAYLAND_DISPLAY").is_some();
        row["mirrorOf"] = json!(source);
        row["canSupplyMirror"] = json!(available && source == Some("none"));
        row["canSetMirror"] =
            json!(available && !mirror_sources.contains(&item["id"].as_u64().ok_or("invalid")?));
    }
    order.sort_unstable();
    let basis = digest(&json!(geometry));
    let switches: std::collections::BTreeMap<_, _> = outputs
        .iter()
        .map(|r| {
            (
                r["name"].as_str().unwrap_or_default(),
                json!([r["settings"], r["canSwitch"], r["priority"]]),
            )
        })
        .collect();
    Ok(
        json!({"outputs":outputs,"switchStamp":digest(&json!(switches)),"order":digest(&json!(order)),
        "layoutStamp":digest(&json!([basis,positions])),"layoutBasis":basis}),
    )
}

fn digest(value: &Value) -> String {
    Sha256::digest(value.to_string())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

async fn read() -> Result<Value> {
    snapshot(&doctor(&["--json", "--outputs"]).await?)
}

fn target<'a>(state: &'a Value, key: &str) -> Result<&'a Value> {
    let mut matches = state["outputs"]
        .as_array()
        .ok_or("invalid")?
        .iter()
        .filter(|v| v["key"] == key);
    let item = matches.next().ok_or("changed")?;
    if matches.next().is_some() || item["canPromote"] != true {
        return Err("changed");
    }
    Ok(item)
}

fn write_lock() -> Result<File> {
    let runtime = env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
    let lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(Path::new(&runtime).join("lumen-displays.lock"))
        .map_err(|_| "unavailable")?;
    lock.try_lock().map_err(|_| "busy")?;
    Ok(lock)
}

async fn run(args: &[String]) -> Result<Value> {
    if args == ["--list"] {
        return read().await;
    }
    if let [action, socket, key, stamp, mode, scale, rotation @ ..] = args
        && action == "--preview"
        && rotation.len() <= 1
    {
        return preview::serve(
            socket,
            stamp,
            preview::Request::Display {
                key,
                mode,
                scale,
                rotation: rotation.first().map(String::as_str),
            },
        )
        .await;
    }
    if let [action, socket, stamp, enabled] = args
        && action == "--active"
    {
        return preview::serve(socket, stamp, preview::Request::Activation(enabled)).await;
    }
    if let [action, socket, key, stamp, positions] = args
        && action == "--arrange"
    {
        return preview::serve(
            socket,
            stamp,
            preview::Request::Arrangement { key, positions },
        )
        .await;
    }
    if let [action, socket, key, stamp, source] = args
        && action == "--mirror"
    {
        return preview::serve(socket, stamp, preview::Request::Mirror { key, source }).await;
    }
    if let [action, stamp, coordinates] = args
        && action == "--check-arrangement"
    {
        let state = read().await?;
        if state["layoutStamp"] != stamp.as_str() {
            return Err("changed");
        }
        layout::arrangement(&state, coordinates)?;
        return Ok(json!({"valid":true}));
    }
    let [action, key, seen] = args else {
        return Err("invalid");
    };
    if action != "--primary" || !uuid(key) {
        return Err("invalid");
    }
    let _lock = write_lock()?;
    let state = read().await?;
    if target(&state, key)?["primary"] == true {
        return Ok(state);
    }
    if state["order"] != seen.as_str() {
        return Err("changed");
    }
    doctor(&[&format!("output.{key}.priority.1")]).await?;
    let result = read().await?;
    if target(&result, key)?["primary"] != true {
        return Err("changed");
    }
    Ok(result)
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let result = run(&env::args().skip(1).collect::<Vec<_>>()).await;
    println!("{}", result.unwrap_or_else(|error| json!({"error":error})));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rotates_independent_displays_only() {
        let mut outputs: Vec<Value> = (1..=6)
            .map(|id| {
                json!({
                    "id":id,"uuid":format!("00000000-0000-0000-0000-{id:012}"),
                    "name":format!("test-{id}"),"rotation":1,"connected":true,"enabled":true
                })
            })
            .collect();
        outputs[1]["replicationSource"] = json!(1);
        outputs[2]["clones"] = json!([4]);
        outputs[3]["clones"] = json!([3]);
        outputs[4]["rotation"] = json!(16);
        let state = snapshot(json!({"outputs":outputs}).to_string().as_bytes()).unwrap();
        let eligibility: Vec<_> = state["outputs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|row| row["canRotate"].as_bool().unwrap())
            .collect();
        assert_eq!(eligibility, [false, false, false, false, false, true]);
    }
    #[test]
    fn matches_identity_with_name_and_id_in_the_same_snapshot() {
        let key = "00000000-0000-0000-0000-000000000001";
        let data = json!({"outputs":[{"id":7,"connected":true,"name":"lab.1 left","priority":2,"enabled":true},
            {"id":8,"name":"ghost","connected":false}]});
        let state = snapshot(
            format!("{data}\n\x1b[01;32mOutput: \x1b[0;0m7 lab.1 left {key}\n").as_bytes(),
        )
        .unwrap();
        assert_eq!(state["outputs"].as_array().unwrap().len(), 1);
        assert_eq!(target(&state, key).unwrap()["primary"], true);
        assert!(target(&snapshot(data.to_string().as_bytes()).unwrap(), key).is_err());
    }
}
