//! Global output/input mute. Keep ownership separate from the observed mixer mute bit.
use super::{Device, Result, devices, digest, pactl, percent, volume_keys};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    fs::{self, File},
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::time::sleep;

#[derive(Default, Deserialize, Serialize)]
struct Session {
    releasing: bool,
    owned: BTreeSet<String>,
    #[serde(default)]
    already_muted: BTreeSet<String>,
}

impl Session {
    fn target(&self, id: &str, muted: bool) -> Option<bool> {
        if self.releasing {
            (muted && self.owned.contains(id)).then_some(false)
        } else {
            (!muted).then_some(true)
        }
    }

    // Called after readback when a write was required. Reasserting an individual
    // mute after another client cleared it does not grant permission to open it.
    fn record(&mut self, id: String, was_muted: bool) -> bool {
        if self.releasing {
            self.owned.remove(&id)
        } else if was_muted {
            !self.owned.contains(&id) && self.already_muted.insert(id)
        } else {
            !self.already_muted.contains(&id) && self.owned.insert(id)
        }
    }
}

fn session_path(runtime: &Path, output: bool) -> PathBuf {
    runtime.join(if output {
        "lumen-global-mute-outputs.json"
    } else {
        "lumen-global-mute-inputs.json"
    })
}

fn load(path: &Path) -> Result<Option<Session>> {
    match fs::read(path) {
        Ok(data) => serde_json::from_slice(&data)
            .map(Some)
            .map_err(|_| "invalid"),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(_) => Err("unavailable"),
    }
}

pub(super) fn active(runtime: &Path, output: bool) -> Result<bool> {
    Ok(load(&session_path(runtime, output))?.is_some())
}

fn save(path: &Path, session: &Session) -> Result<()> {
    // Writers hold the same mixer lock as gain and device edits.
    let temp = path.with_extension("tmp");
    let mut f = File::create(&temp).map_err(|_| "write")?;
    serde_json::to_writer(&mut f, session).map_err(|_| "write")?;
    f.flush()
        .and_then(|_| fs::rename(temp, path))
        .map_err(|_| "write")
}

fn identity(device: &Device) -> String {
    // A new server, object or active port must never inherit unmute permission.
    digest(&json!([device.key, device.port]))
}

async fn set_mute(device: &Device, muted: bool) -> Result<()> {
    let command = if device.sink {
        "set-sink-mute"
    } else {
        "set-source-mute"
    };
    let id = identity(device);
    let current = devices().await?;
    let current = current
        .iter()
        .find(|d| identity(d) == id && d.mute_known)
        .ok_or("changed")?;
    if current.muted == muted {
        // Another client already acted. Do not claim its change.
        return Err("changed");
    }
    pactl(&[
        command,
        &device.index.to_string(),
        if muted { "1" } else { "0" },
    ])
    .await?;
    for _ in 0..8 {
        let list = devices().await?;
        let d = list
            .iter()
            .find(|d| identity(d) == id && d.mute_known)
            .ok_or("changed")?;
        if d.muted == muted {
            return Ok(());
        }
        sleep(Duration::from_millis(15)).await;
    }
    Err("rejected")
}

async fn apply(path: &Path, session: &mut Session, output: bool) -> Result<()> {
    let mut failure = None;
    for device in devices().await?.iter().filter(|d| d.sink == output) {
        let id = identity(device);
        if session.releasing && !session.owned.contains(&id) {
            continue;
        }
        if !device.mute_known {
            failure = Some("unavailable");
            continue;
        }
        if let Some(target) = session.target(&id, device.muted)
            && let Err(e) = set_mute(device, target).await
        {
            failure = Some(e);
            continue;
        }
        if session.record(id, device.muted) {
            save(path, session)?;
        }
    }
    failure.map_or(Ok(()), Err)
}

pub(super) async fn toggle(runtime: &Path, output: bool, lock: &File) -> Result<Value> {
    volume_keys::acquire(lock).await?;
    let path = session_path(runtime, output);
    let mut session = match load(&path)? {
        Some(mut old) => {
            old.releasing = true;
            old
        }
        None => Session::default(),
    };
    save(&path, &session)?;
    apply(&path, &mut session, output).await?;
    let muted = !session.releasing;
    let group = devices().await?;
    if muted
        && group
            .iter()
            .any(|d| d.sink == output && (!d.mute_known || !d.muted))
    {
        return Err("changed");
    }
    if !muted {
        fs::remove_file(path).map_err(|_| "write")?
    }
    let default = group.iter().find(|d| d.sink == output && d.default);
    let level = default
        .filter(|d| !d.muted)
        .and_then(|d| d.levels.iter().max())
        .map_or(0, |v| percent(*v));
    let audible = default
        .filter(|d| output && !muted && !d.muted)
        .map(|d| d.name.as_str());
    volume_keys::mute_feedback(
        output,
        level as i32,
        muted || default.is_some_and(|d| d.muted),
        audible,
    )
    .await;
    Ok(json!({"muted": muted, "level": level}))
}

pub(super) async fn sync(runtime: &Path, lock: &File) -> Result<Value> {
    volume_keys::acquire(lock).await?;
    let mut failure = None;
    for output in [false, true] {
        let path = session_path(runtime, output);
        // Releasing a microphone must always follow an explicit key press.
        let result = match load(&path) {
            Ok(Some(mut session)) if !session.releasing => apply(&path, &mut session, output).await,
            Ok(_) => Ok(()),
            Err(err) => Err(err),
        };
        if let Err(err) = result {
            failure.get_or_insert(err);
        }
    }
    failure.map_or_else(|| Ok(json!({"synced": true})), Err)
}

#[cfg(test)]
mod tests {
    use super::Session;

    #[test]
    fn only_confirmed_group_mutes_can_be_released_after_restart() {
        let mut session = Session::default();
        assert_eq!(session.target("individual", true), None);
        assert!(session.record("individual".into(), true));
        assert_eq!(session.target("individual", false), Some(true));
        assert!(!session.record("individual".into(), false));

        assert_eq!(session.target("group", false), Some(true));
        assert!(session.record("group".into(), false));
        assert!(!session.record("group".into(), true));
        let mut saved: Session =
            serde_json::from_slice(&serde_json::to_vec(&session).unwrap()).unwrap();
        saved.releasing = true;
        for untouched in ["individual", "reconnected", "unconfirmed"] {
            assert_eq!(saved.target(untouched, true), None);
        }
        assert_eq!(saved.target("group", true), Some(false));
        assert!(saved.record("group".into(), true));
        assert_eq!(saved.target("group", true), None);
    }
}
