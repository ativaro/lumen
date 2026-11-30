//! The detached process owns the write lock and the rollback deadline. Only an
//! explicit keep byte accepts a preview; losing the settings window closes the socket.
use super::{
    Result, doctor,
    layout::{self, Move, Point},
    read, uuid, write_lock,
};
use serde_json::{Value, json};
use std::{path::Path, time::Duration};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::UnixStream,
    time::{sleep, timeout},
};

const PREVIEW_SECONDS: u64 = 15;

pub(super) enum Request<'a> {
    Display {
        key: &'a str,
        mode: &'a str,
        scale: &'a str,
        rotation: Option<&'a str>,
    },
    Arrangement {
        key: &'a str,
        positions: &'a str,
    },
    Mirror {
        key: &'a str,
        source: &'a str,
    },
    Activation(&'a str),
}

#[derive(Clone)]
struct Settings {
    mode: Value,
    scale: f64,
    rotation: u64,
}

impl Settings {
    fn current(row: &Value) -> Result<Self> {
        let mode = &row["mode"];
        if mode["id"].as_str().is_none() {
            return Err("changed");
        }
        let scale = row["scale"]
            .as_f64()
            .filter(|s| *s > 0.0)
            .ok_or("changed")?;
        Ok(Self {
            mode: mode.clone(),
            scale,
            rotation: row["rotation"].as_u64().ok_or("changed")?,
        })
    }

    fn matches(&self, other: &Self) -> bool {
        same_mode(&self.mode, &other.mode)
            && same_scale(self.scale, other.scale)
            && self.rotation == other.rotation
    }
}

fn same_mode(a: &Value, b: &Value) -> bool {
    ["id", "width", "height", "millihz"]
        .iter()
        .all(|key| a[*key] == b[*key])
}

fn same_scale(a: f64, b: f64) -> bool {
    (a - b).abs() < 0.0001
}

fn rotation_name(rotation: u64) -> Result<&'static str> {
    match rotation {
        1 => Ok("normal"),
        2 => Ok("left"),
        4 => Ok("inverted"),
        8 => Ok("right"),
        _ => Err("invalid"),
    }
}

pub(super) fn active<'a>(state: &'a Value, key: &str) -> Result<&'a Value> {
    if !uuid(key) {
        return Err("invalid");
    }
    let mut rows = state["outputs"]
        .as_array()
        .ok_or("invalid")?
        .iter()
        .filter(|r| r["key"] == key);
    let row = rows.next().ok_or("changed")?;
    if rows.next().is_some() || row["enabled"] != true {
        return Err("changed");
    }
    Ok(row)
}

async fn change(
    key: &str,
    mode: Option<&Value>,
    scale: Option<f64>,
    rotation: Option<u64>,
    mut args: Vec<String>,
) -> Result<()> {
    if let Some(mode) = mode {
        let id = mode["id"].as_str().ok_or("invalid")?;
        args.push(format!("output.{key}.mode.{id}"));
    }
    if let Some(scale) = scale {
        args.push(format!("output.{key}.scale.{scale}"));
    }
    if let Some(rotation) = rotation {
        args.push(format!(
            "output.{key}.rotation.{}",
            rotation_name(rotation)?
        ));
    }
    if !args.is_empty() {
        doctor(&args.iter().map(String::as_str).collect::<Vec<_>>()).await?;
    }
    Ok(())
}

// Re-read the output on every attempt. Restore only fields this preview still
// owns. If another program changed a field after the preview, preserve its value.
async fn restore(
    initial: &Value,
    key: &str,
    old: &Settings,
    trial: &Settings,
    moves: &[Move],
) -> Result<()> {
    let state = read().await?;
    let mut mode = None;
    let mut scale = None;
    let mut rotation = None;
    let mut external_layout = None;
    if let Ok(row) = active(&state, key) {
        let now = Settings::current(row)?;
        if !same_mode(&old.mode, &trial.mode) && same_mode(&now.mode, &trial.mode) {
            mode = Some(
                row["modes"]
                    .as_array()
                    .ok_or("rollback_failed")?
                    .iter()
                    .find(|m| same_mode(m, &old.mode))
                    .ok_or("rollback_failed")?,
            );
        }
        if !same_scale(old.scale, trial.scale) && same_scale(now.scale, trial.scale) {
            scale = Some(old.scale);
        }
        if old.rotation != trial.rotation && now.rotation == trial.rotation {
            rotation = Some(old.rotation);
        }
        // Preserve a newer turn. Compute the adjacent edges using the scale
        // and mode that will actually be in effect after this rollback.
        if now.rotation != trial.rotation
            && now.rotation != old.rotation
            && old.rotation != trial.rotation
        {
            let resulting = layout::size(
                mode.unwrap_or(&now.mode),
                scale.unwrap_or(now.scale),
                &json!(now.rotation),
            )?;
            external_layout = Some(layout::plan(initial, active(initial, key)?, resulting));
        }
    }
    let destination = |m: &Move| match &external_layout {
        None => m.old,
        Some(Ok(layout)) => layout
            .iter()
            .find(|n| n.key == m.key)
            .map_or(m.old, |n| n.trial),
        Some(Err(_)) => m.trial, // A new ambiguous layout belongs to its editor.
    };
    let position = |snapshot: &Value, m: &Move| active(snapshot, &m.key).ok().and_then(Point::read);
    let positions = moves
        .iter()
        .filter(|m| destination(m) != m.trial && position(&state, m) == Some(m.trial))
        .map(|m| destination(m).argument(&m.key))
        .collect();
    change(key, mode, scale, rotation, positions).await?;
    let verified = read().await?;
    // A field still at the preview value needs a retry. An unrelated value
    // belongs to a newer edit, including one made during our readback.
    let mut retry = false;
    let mut changed = false;
    let mut verify = |at_old: bool, at_trial: bool| {
        if !at_old {
            retry |= at_trial;
            changed |= !at_trial;
        }
    };
    if let Ok(row) = active(&verified, key) {
        let now = Settings::current(row)?;
        if !same_mode(&old.mode, &trial.mode) {
            verify(
                same_mode(&now.mode, &old.mode),
                same_mode(&now.mode, &trial.mode),
            );
        }
        if !same_scale(old.scale, trial.scale) {
            verify(
                same_scale(now.scale, old.scale),
                same_scale(now.scale, trial.scale),
            );
        }
        if old.rotation != trial.rotation {
            verify(now.rotation == old.rotation, now.rotation == trial.rotation);
        }
    } else {
        verify(false, false);
    }
    for m in moves {
        let p = position(&verified, m);
        verify(p == Some(destination(m)), p == Some(m.trial));
    }
    if retry {
        Err("rollback_failed")
    } else if changed {
        Err("changed")
    } else {
        Ok(())
    }
}

async fn send(socket: &mut UnixStream, value: Value) -> Result<()> {
    let msg = value.to_string() + "\n";
    timeout(Duration::from_secs(1), socket.write_all(msg.as_bytes()))
        .await
        .map_err(|_| "timeout")?
        .map_err(|_| "closed")
}

pub(super) async fn confirmation(socket: &mut UnixStream) -> Result<bool> {
    send(socket, json!({"preview":PREVIEW_SECONDS})).await?;
    Ok(matches!(
        timeout(Duration::from_secs(PREVIEW_SECONDS), socket.read_u8()).await,
        Ok(Ok(b'K'))
    ))
}

fn display_changes(
    state: &Value,
    row: &Value,
    old: &Settings,
    mode_id: &str,
    scale: &str,
    rotation: Option<&str>,
) -> Result<(Settings, Vec<Move>)> {
    let mode = row["modes"]
        .as_array()
        .ok_or("invalid")?
        .iter()
        .find(|m| m["id"] == mode_id)
        .ok_or("changed")?;
    let scale = scale.parse::<f64>().map_err(|_| "invalid")?;
    let rotation = rotation
        .map(str::parse::<u64>)
        .transpose()
        .map_err(|_| "invalid")?
        .unwrap_or(old.rotation);
    if rotation != old.rotation {
        rotation_name(rotation)?;
        if row["canRotate"] != true {
            return Err("layout");
        }
    }
    let trial = Settings {
        mode: mode.clone(),
        scale,
        rotation,
    };
    let mode_changed = !same_mode(&trial.mode, &old.mode);
    let scale_changed = !same_scale(trial.scale, old.scale);
    if (!mode_changed && !scale_changed && rotation == old.rotation)
        || !scale.is_finite()
        || (mode_changed && row["automaticMode"] == true)
        || (scale_changed
            && (!(0.5..=4.0).contains(&scale) || std::env::var_os("WAYLAND_DISPLAY").is_none()))
    {
        return Err("invalid");
    }
    let moves = layout::plan(state, row, layout::size(mode, scale, &json!(rotation))?)?;
    Ok((trial, moves))
}

async fn preview(socket: &mut UnixStream, stamp: &str, request: Request<'_>) -> Result<Value> {
    let _lock = write_lock()?;
    if timeout(Duration::from_secs(2), socket.read_u8())
        .await
        .ok()
        .and_then(|r| r.ok())
        != Some(b'P')
    {
        return Err("closed");
    }
    let state = read().await?;
    let arranging = matches!(request, Request::Arrangement { .. });
    let (key, old, trial, moves) = match request {
        Request::Activation(enabled) => {
            if state["switchStamp"] != stamp {
                return Err("changed");
            }
            return super::activation::preview(socket, &state, enabled).await;
        }
        Request::Mirror { key, source } => {
            if state["layoutStamp"] != stamp {
                return Err("changed");
            }
            return super::mirror::preview(socket, &state, key, source).await;
        }
        Request::Arrangement { key, positions } => {
            if state["layoutStamp"] != stamp {
                return Err("changed");
            }
            let old = Settings::current(active(&state, key)?)?;
            (
                key,
                old.clone(),
                old,
                layout::arrangement(&state, positions)?,
            )
        }
        Request::Display {
            key,
            mode,
            scale,
            rotation,
        } => {
            let row = active(&state, key)?;
            if row["settings"] != stamp {
                return Err("changed");
            }
            let old = Settings::current(row)?;
            let (trial, moves) = display_changes(&state, row, &old, mode, scale, rotation)?;
            (key, old, trial, moves)
        }
    };
    let positions_match = |snapshot: &Value| {
        if arranging && snapshot["layoutBasis"] != state["layoutBasis"] {
            return false;
        }
        if !moves
            .iter()
            .all(|m| active(snapshot, &m.key).ok().and_then(Point::read) == Some(m.trial))
        {
            return false;
        }
        if arranging {
            // Unmoved monitors also define the layout that the user is confirming.
            for r in state["outputs"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|r| r["enabled"] == true)
            {
                let Some(k) = r["key"].as_str() else {
                    return false;
                };
                if !moves.iter().any(|m| m.key == k)
                    && active(snapshot, k).ok().and_then(Point::read) != Point::read(r)
                {
                    return false;
                }
            }
        }
        true
    };
    let decision: Result<bool> = async {
        change(
            key,
            (!same_mode(&old.mode, &trial.mode)).then_some(&trial.mode),
            (!same_scale(old.scale, trial.scale)).then_some(trial.scale),
            (old.rotation != trial.rotation).then_some(trial.rotation),
            moves.iter().map(|m| m.trial.argument(&m.key)).collect(),
        )
        .await?;
        let applied = read().await?;
        if !trial.matches(&Settings::current(active(&applied, key)?)?) || !positions_match(&applied)
        {
            return Err("rejected");
        }
        let keep = confirmation(socket).await?;
        if keep {
            let current = read().await?;
            if !trial.matches(&Settings::current(active(&current, key)?)?)
                || !positions_match(&current)
            {
                return Err("changed");
            }
        }
        Ok(keep)
    }
    .await;
    if matches!(decision, Ok(true)) {
        return Ok(json!({"result":"kept"}));
    }
    for attempt in 0..3 {
        match restore(&state, key, &old, &trial, &moves).await {
            Ok(()) => return decision.map(|_| json!({"result":"restored"})),
            Err("changed") => return Err("changed"),
            Err(_) if attempt < 2 => sleep(Duration::from_millis(200)).await,
            Err(_) => return Err("rollback_failed"),
        }
    }
    Err("rollback_failed")
}

pub(super) async fn serve(path: &str, stamp: &str, request: Request<'_>) -> Result<Value> {
    let runtime = std::env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
    let endpoint = Path::new(path);
    if endpoint.parent() != Some(Path::new(&runtime))
        || !endpoint
            .file_name()
            .and_then(|n| n.to_str())
            .and_then(|n| n.strip_prefix("lumen-display-"))
            .is_some_and(uuid)
    {
        return Err("invalid");
    }
    let mut socket = UnixStream::connect(endpoint).await.map_err(|_| "closed")?;
    let response = preview(&mut socket, stamp, request)
        .await
        .unwrap_or_else(|error| json!({"error":error}));
    let _ = send(&mut socket, response.clone()).await;
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn restore_identifies_the_original_modeline() {
        let a = json!({"id":"1","width":1920,"height":1080,"millihz":60000});
        let mut b = a.clone();
        b["id"] = json!("2");
        assert!(!same_mode(&a, &b));
    }
}
