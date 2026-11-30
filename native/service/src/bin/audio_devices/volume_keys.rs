//! Adjust the default audio device for each media-key event.
use super::{Device, Result, devices, json_read, pactl, percent, raw, scale_levels};
use dbus::{
    Message,
    blocking::{BlockingSender, Connection},
    channel::Sender,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{env, fs::File, path::Path, process::Stdio, time::Duration};
use tokio::{
    process::Command,
    time::{Instant, sleep, timeout},
};

#[derive(Deserialize)]
struct Preferences {
    step: i32,
    maximum: i32,
    feedback: bool,
    osd: bool,
    microphone_osd: Option<bool>,
    #[serde(default)]
    mute_osd: bool,
}

async fn preferences(platform: &Path) -> Result<Preferences> {
    let response = timeout(
        Duration::from_secs(1),
        Command::new(platform)
            .arg("--volume-key-settings")
            .kill_on_drop(true)
            .output(),
    )
    .await
    .map_err(|_| "timeout")?
    .map_err(|_| "unavailable")?;
    let prefs: Preferences = serde_json::from_slice(&response.stdout).map_err(|_| "invalid")?;
    if !response.status.success()
        || !(1..=100).contains(&prefs.step)
        || !matches!(prefs.maximum, 100 | 150)
    {
        return Err("invalid");
    }
    Ok(prefs)
}

#[derive(Clone, Copy, PartialEq)]
enum Control {
    Output,
    FineOutput,
    Microphone,
}

impl Control {
    fn mute_change(self, previously_muted: bool, target: i32) -> Option<bool> {
        let mute = target == 0;
        (self != Self::Microphone && mute != previously_muted).then_some(mute)
    }

    fn parse(action: &str) -> Result<(Self, i32)> {
        match action {
            "up" => Ok((Self::Output, 1)),
            "down" => Ok((Self::Output, -1)),
            "fine-up" => Ok((Self::FineOutput, 1)),
            "fine-down" => Ok((Self::FineOutput, -1)),
            "mic-up" => Ok((Self::Microphone, 1)),
            "mic-down" => Ok((Self::Microphone, -1)),
            _ => Err("invalid"),
        }
    }
}

async fn default_device(control: Control) -> Result<Device> {
    if control == Control::Microphone {
        // Reuse the device inventory's monitor-source exclusion, including sink aliases.
        return devices()
            .await?
            .into_iter()
            .find(|d| !d.sink && d.default && !d.levels.is_empty())
            .ok_or("unavailable");
    }
    let (info, sinks) = tokio::try_join!(
        json_read(&["-f", "json", "info"]),
        json_read(&["-f", "json", "list", "sinks"])
    )?;
    let row = sinks
        .as_array()
        .ok_or("invalid")?
        .iter()
        .find(|r| r["name"] == info["default_sink_name"])
        .ok_or("unavailable")?;
    Device::parse(row, &info, true, &[])
        .filter(|d| !d.levels.is_empty())
        .ok_or("invalid")
}

fn show_volume(control: Control, level: i32, maximum: i32, muted: bool) {
    let microphone = control == Control::Microphone;
    let Ok(bus) = Connection::new_session() else {
        return;
    };
    let mut present = Message::new_method_call(
        "org.lumen.Topbar",
        "/AudioIndicator",
        "org.lumen.AudioIndicator",
        "ShowLevel",
    )
    .expect("static indicator method");
    present.append_all((microphone, level, maximum, muted));
    present.set_auto_start(false);
    match bus.send_with_reply_and_block(present, Duration::from_millis(200)) {
        Ok(reply) if reply.read1::<bool>().ok() == Some(false) => {}
        Err(ref err)
            if matches!(
                err.name(),
                Some(
                    "org.freedesktop.DBus.Error.ServiceUnknown"
                        | "org.freedesktop.DBus.Error.NameHasNoOwner"
                        | "org.freedesktop.DBus.Error.UnknownObject"
                        | "org.freedesktop.DBus.Error.UnknownInterface"
                        | "org.freedesktop.DBus.Error.UnknownMethod"
                )
            ) => {}
        // A late reply can still have presented the indicator. Never show it twice.
        _ => return,
    }
    // An older topbar can still be running during a rolling desktop update.
    if let Ok(mut message) = Message::new_method_call(
        "org.kde.plasmashell",
        "/org/kde/osdService",
        "org.kde.osdService",
        if microphone {
            "microphoneVolumeChanged"
        } else {
            "volumeChanged"
        },
    ) {
        message.set_auto_start(false);
        message.set_no_reply(true);
        let value = if muted { 0 } else { level };
        let message = if microphone {
            message.append1(value)
        } else {
            message.append2(value, maximum)
        };
        if bus.send(message).is_ok() {
            bus.channel().flush();
        }
    }
}

pub(super) async fn acquire(lock: &File) -> Result<()> {
    // A held key may launch the next event before the mixer publishes the previous change.
    // Serialize with the existing device editor, but never replay a long queue after a stall.
    let deadline = Instant::now() + Duration::from_millis(800);
    loop {
        match lock.try_lock() {
            Ok(()) => return Ok(()),
            Err(std::fs::TryLockError::WouldBlock) if Instant::now() < deadline => {
                sleep(Duration::from_millis(4)).await
            }
            Err(_) => return Err("busy"),
        }
    }
}

fn play_feedback(platform: &Path, device: &str) {
    // Pulse's per-client default directs the optional tone to the adjusted output.
    let _ = Command::new(platform)
        .arg("--volume-key-feedback")
        .env("PULSE_SINK", device)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

pub(super) async fn mute_feedback(output: bool, level: i32, muted: bool, audible: Option<&str>) {
    let Ok(exe) = env::current_exe() else { return };
    let platform = exe.with_file_name("lumen-notice-settings");
    let Ok(prefs) = preferences(&platform).await else {
        return;
    };
    if prefs.mute_osd {
        show_volume(
            if output {
                Control::Output
            } else {
                Control::Microphone
            },
            level,
            prefs.maximum,
            muted,
        );
    }
    if prefs.feedback
        && let Some(device) = audible
    {
        play_feedback(&platform, device)
    }
}

pub(super) async fn change(direction: &str, lock: File) -> Result<Value> {
    let (control, sign) = Control::parse(direction)?;
    acquire(&lock).await?;
    let platform = env::current_exe()
        .map_err(|_| "unavailable")?
        .with_file_name("lumen-notice-settings");
    let (prefs, device) = tokio::try_join!(preferences(&platform), default_device(control))?;
    let peak = device.levels.iter().copied().max().ok_or("invalid")?;
    let step = if control == Control::FineOutput {
        1
    } else {
        prefs.step
    };
    let target = (percent(peak) as i32 + sign * step).clamp(0, prefs.maximum);
    let microphone = control == Control::Microphone;
    let show = if microphone {
        prefs.microphone_osd.ok_or("unavailable")?
    } else {
        prefs.osd
    };
    // At zero the mixer no longer contains a channel ratio. Keep it for this
    // device and channel map until the next audible step or the end of the session.
    let runtime = env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
    let globally_muted = super::global_mute::active(Path::new(&runtime), !microphone)?;
    let balance = Path::new(&runtime).join(format!("lumen-volume-balance-{}", device.key));
    let mut levels = device.levels.clone();
    if peak == 0
        && (device.muted || microphone)
        && target > 0
        && let Ok(data) = std::fs::read(&balance)
        && let Ok((channels, saved)) = serde_json::from_slice::<(Vec<String>, Vec<u32>)>(&data)
        && channels == device.channels
        && saved.len() == levels.len()
    {
        levels = saved;
    }
    scale_levels(&mut levels, raw(target as u32));
    let index = device.index.to_string();
    if levels != device.levels {
        let command = if microphone {
            "set-source-volume"
        } else {
            "set-sink-volume"
        };
        let mut args = vec![command.to_owned(), index.clone()];
        args.extend(levels.iter().map(u32::to_string));
        pactl(&args.iter().map(String::as_str).collect::<Vec<_>>()).await?;
    }
    // Gain keys must never open a muted microphone, including after a concurrent mute.
    if !globally_muted && let Some(muted) = control.mute_change(device.muted, target) {
        pactl(&["set-sink-mute", &index, if muted { "1" } else { "0" }]).await?;
    }
    let mut observed_mute = device.muted;
    for attempt in 0..6 {
        let current = default_device(control).await?;
        if current.key != device.key || current.channels != device.channels {
            return Err("changed");
        }
        if (microphone || current.muted == (globally_muted || target == 0))
            && current
                .levels
                .iter()
                .zip(&levels)
                .all(|(a, b)| a.abs_diff(*b) <= 96)
        {
            observed_mute = current.muted;
            break;
        }
        if attempt == 5 {
            return Err("rejected");
        }
        sleep(Duration::from_millis(16)).await;
    }
    if target == 0 && peak > 0 {
        if let Ok(data) = serde_json::to_vec(&(&device.channels, &device.levels)) {
            let _ = std::fs::write(&balance, data);
        }
    } else if target > 0 {
        let _ = std::fs::remove_file(&balance);
    }
    drop(lock);
    if show {
        show_volume(control, target, prefs.maximum, observed_mute);
    }
    if !microphone && !globally_muted && prefs.feedback {
        play_feedback(&platform, &device.name);
    }
    Ok(json!({"level":target,"maximum":prefs.maximum,"muted":observed_mute}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn microphone_gain_cannot_write_a_mute_change() {
        for muted in [true, false] {
            for level in [0, 1, 100, 150] {
                assert_eq!(Control::Microphone.mute_change(muted, level), None);
            }
        }
        assert_eq!(Control::FineOutput.mute_change(true, 1), Some(false));
        assert_eq!(Control::Output.mute_change(false, 0), Some(true));
    }

    #[test]
    fn each_advertised_binding_has_one_distinct_key_and_a_supported_command() {
        use std::collections::HashSet;
        let catalog: Value =
            serde_json::from_str(include_str!("../../../../topbar/soundkeys.json")).unwrap();
        let mut keys = HashSet::new();
        let mut names = HashSet::new();
        for row in catalog.as_array().unwrap() {
            let name = row["id"].as_str().unwrap();
            assert!(names.insert(name));
            for key in row["keys"].as_array().unwrap() {
                assert!(keys.insert(key.as_i64().unwrap()));
            }
            let action = name.strip_prefix("volume-").unwrap();
            assert!(Control::parse(action).is_ok() || matches!(action, "mute" | "mic-mute"));
            for property in ["source", "en", "de"] {
                assert!(!row[property].as_str().unwrap().is_empty());
            }
        }
        assert_eq!(keys.len(), 9);
        assert!(Control::parse("mute").is_err());
    }
}
