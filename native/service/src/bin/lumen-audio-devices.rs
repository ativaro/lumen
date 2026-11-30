//! Device controls for Lumen Sound. Reads metadata only; the channel test is playback-only.
#[path = "audio_devices/cards.rs"]
mod cards;
#[path = "audio_devices/global_mute.rs"]
mod global_mute;
#[path = "audio_devices/recording.rs"]
mod recording;
#[path = "audio_devices/volume_keys.rs"]
mod volume_keys;

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{env, fs::OpenOptions, path::PathBuf, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
    time::timeout,
};

type Result<T> = std::result::Result<T, &'static str>;
const NORMAL: u32 = 65_536;

async fn pactl(args: &[&str]) -> Result<Vec<u8>> {
    const LIMIT: u64 = 16 * 1024 * 1024;
    timeout(Duration::from_secs(3), async {
        let mut child = Command::new("/usr/bin/pactl")
            .args(args)
            .env("LC_ALL", "C")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(|_| "unavailable")?;
        let mut data = Vec::new();
        child
            .stdout
            .take()
            .ok_or("unavailable")?
            .take(LIMIT + 1)
            .read_to_end(&mut data)
            .await
            .map_err(|_| "unavailable")?;
        if data.len() as u64 > LIMIT {
            return Err("invalid");
        }
        if !child.wait().await.map_err(|_| "unavailable")?.success() {
            return Err("rejected");
        }
        Ok(data)
    })
    .await
    .map_err(|_| "timeout")?
}
async fn json_read(args: &[&str]) -> Result<Value> {
    serde_json::from_slice(&pactl(args).await?).map_err(|_| "invalid")
}
fn digest(v: &Value) -> String {
    Sha256::digest(v.to_string())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
fn percent(v: u32) -> u32 {
    ((u64::from(v) * 100 + 32768) / 65536) as u32
}
fn raw(v: u32) -> u32 {
    (v * NORMAL + 50) / 100
}

fn scale_levels(levels: &mut [u32], target: u32) {
    let peak = levels.iter().copied().max().unwrap_or(0);
    for v in levels {
        *v = if peak == 0 {
            target
        } else {
            ((u64::from(*v) * u64::from(target) + u64::from(peak) / 2) / u64::from(peak)) as u32
        };
    }
}

struct Device {
    index: u64,
    name: String,
    sink: bool,
    key: String,
    stamp: String,
    description: String,
    state: String,
    channels: Vec<String>,
    levels: Vec<u32>,
    ports: Vec<Value>,
    port: Value,
    default: bool,
    muted: bool,
    mute_known: bool,
}
impl Device {
    fn parse(row: &Value, info: &Value, sink: bool, monitors: &[&str]) -> Option<Self> {
        let index = row["index"].as_u64()?;
        let name = row["name"].as_str()?;
        let props = &row["properties"];
        if !sink
            && (props["device.class"] == "monitor"
                || monitors.contains(&name)
                || row["monitor_of_sink"]
                    .as_u64()
                    .is_some_and(|n| n != u64::from(u32::MAX)))
        {
            return None;
        }
        let key = digest(&json!([
            info["cookie"].as_str()?,
            sink,
            index,
            name,
            props["object.serial"]
        ]));
        let default = info[if sink {
            "default_sink_name"
        } else {
            "default_source_name"
        }] == name;
        let channels: Vec<String> = row["channel_map"]
            .as_str()
            .unwrap_or("")
            .split(',')
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .collect();
        let levels: Vec<_> = channels
            .iter()
            .filter_map(|c| u32::try_from(row["volume"][c]["value"].as_u64()?).ok())
            .collect();
        let (channels, levels) = if channels.len() == levels.len() && channels.len() <= 32 {
            (channels, levels)
        } else {
            (vec![], vec![])
        };
        let ports: Vec<_> = row["ports"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|port| {
                let id = port["name"].as_str()?;
                let label = port["description"].as_str().unwrap_or(id);
                let available =
                    !matches!(port["availability"].as_str(), Some("not available" | "no"));
                Some(json!({"id":id, "label":label, "available":available}))
            })
            .collect();
        let port = row["active_port"].clone();
        let muted = row["mute"].as_bool().unwrap_or(false);
        let stamp = digest(&json!([key, channels, levels, port, ports, default, muted]));
        Some(Self {
            index,
            name: name.to_owned(),
            sink,
            key,
            stamp,
            state: row["state"].as_str().unwrap_or("").to_owned(),
            description: row["description"].as_str().unwrap_or(name).to_owned(),
            channels,
            levels,
            ports,
            port,
            default,
            muted,
            mute_known: row["mute"].is_boolean(),
        })
    }
    fn view(&self) -> Value {
        let channels = self
            .channels
            .iter()
            .zip(&self.levels)
            .map(|(id, v)| json!({"id":id,"percent":percent(*v)}))
            .collect::<Vec<_>>();
        json!({"key":self.key,"stamp":self.stamp,"output":self.sink,"name":self.description,
            "address":self.name,"default":self.default,"channels":channels,"ports":self.ports,"port":self.port,
            "state":self.state,"muted":self.muted,"balance":self.balance()})
    }
    fn stereo(&self) -> Option<(usize, usize)> {
        if self.channels.len() != 2 {
            return None;
        }
        Some((
            self.channels.iter().position(|c| c == "front-left")?,
            self.channels.iter().position(|c| c == "front-right")?,
        ))
    }
    fn balance(&self) -> Option<i32> {
        let (l, r) = self.stereo()?;
        let (l, r) = (f64::from(self.levels[l]), f64::from(self.levels[r]));
        if l.max(r) == 0. {
            return None;
        }
        Some(((r - l) * 100. / l.max(r)).round() as i32)
    }
    fn new_levels(&self, action: &str, channel: &str, value: i32) -> Result<Vec<u32>> {
        let mut levels = self.levels.clone();
        match action {
            "channel" if (0..=100).contains(&value) => {
                let n = self
                    .channels
                    .iter()
                    .position(|c| c == channel)
                    .ok_or("changed")?;
                levels[n] = raw(value as u32);
            }
            "balance" if (-100..=100).contains(&value) => {
                let (l, r) = self.stereo().ok_or("invalid")?;
                let peak = levels[l].max(levels[r]);
                if peak == 0 {
                    return Err("invalid");
                }
                levels[l] = (u64::from(peak) * (100 - value.max(0)) as u64 / 100) as u32;
                levels[r] = (u64::from(peak) * (100 + value.min(0)) as u64 / 100) as u32;
            }
            "level" if (0..=100).contains(&value) && !levels.is_empty() => {
                scale_levels(&mut levels, raw(value as u32));
            }
            _ => return Err("invalid"),
        }
        Ok(levels)
    }
}
async fn devices() -> Result<Vec<Device>> {
    let (info, outputs, inputs) = tokio::try_join!(
        json_read(&["-f", "json", "info"]),
        json_read(&["-f", "json", "list", "sinks"]),
        json_read(&["-f", "json", "list", "sources"])
    )?;
    let outputs = outputs.as_array().ok_or("invalid")?;
    let monitors = outputs
        .iter()
        .filter_map(|r| r["monitor_source"].as_str())
        .collect::<Vec<_>>();
    Ok(outputs
        .iter()
        .filter_map(|r| Device::parse(r, &info, true, &monitors))
        .chain(
            inputs
                .as_array()
                .ok_or("invalid")?
                .iter()
                .filter_map(|r| Device::parse(r, &info, false, &monitors)),
        )
        .collect())
}
fn pcm(channel: usize, count: usize) -> Vec<u8> {
    // 320 ms at 48 kHz, with soft attack/release and a peak below -24 dBFS.
    let frames = 15360;
    let mut data = Vec::with_capacity(count * frames * 2);
    for i in 0..frames {
        let envelope = (i.min(frames - 1 - i) as f64 / 720.).min(1.);
        let sample =
            (1800. * envelope * (std::f64::consts::TAU * 440. * i as f64 / 48000.).sin()) as i16;
        for c in 0..count {
            data.extend_from_slice(&if c == channel { sample } else { 0i16 }.to_le_bytes());
        }
    }
    data
}
async fn tone(device: &Device, channel: &str) -> Result<()> {
    if !device.sink {
        return Err("invalid");
    }
    let index = device
        .channels
        .iter()
        .position(|c| c == channel)
        .ok_or("changed")?;
    if device.muted || device.levels[index] == 0 {
        return Err("silent");
    }
    let mut child = Command::new("/usr/bin/paplay")
        .args([
            "--raw",
            "--rate=48000",
            "--format=s16le",
            "--no-remix",
            "--no-remap",
            "--client-name=Lumen Sound",
            "--stream-name=Lumen channel test",
            "--property=media.role=test",
            "--property=node.dont-fallback=true",
            "--property=node.dont-reconnect=true",
            &format!("--channels={}", device.channels.len()),
            &format!("--channel-map={}", device.channels.join(",")),
            &format!("--device={}", device.index),
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| "unavailable")?;
    timeout(Duration::from_secs(4), async {
        let mut stdin = child.stdin.take().ok_or("failed")?;
        stdin
            .write_all(&pcm(index, device.channels.len()))
            .await
            .map_err(|_| "failed")?;
        drop(stdin);
        if !child.wait().await.map_err(|_| "failed")?.success() {
            return Err("failed");
        }
        Ok(())
    })
    .await
    .map_err(|_| "timeout")?
}
fn view(all: &[Device]) -> Value {
    json!({"devices":all.iter().map(Device::view).collect::<Vec<_>>()})
}
async fn run(args: &[String]) -> Result<Value> {
    if args == ["--cards"] {
        return cards::list().await;
    }
    if args == ["--list"] {
        return Ok(view(&devices().await?));
    }
    let runtime = env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
    let lock = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(PathBuf::from(&runtime).join("lumen-audio-devices.lock"))
        .map_err(|_| "unavailable")?;
    if args == ["--sync-global-mute"] {
        return global_mute::sync(PathBuf::from(runtime).as_path(), &lock).await;
    }
    if let [option, direction] = args
        && option == "--volume-key"
    {
        if matches!(direction.as_str(), "mute" | "mic-mute") {
            return global_mute::toggle(
                PathBuf::from(runtime).as_path(),
                direction == "mute",
                &lock,
            )
            .await;
        }
        return volume_keys::change(direction, lock).await;
    }
    lock.try_lock().map_err(|_| "busy")?;
    if let [kind, key, stamp, profile] = args
        && kind == "--set-card-profile"
    {
        return timeout(Duration::from_secs(8), cards::change(key, stamp, profile))
            .await
            .map_err(|_| "timeout")?;
    }
    if let [kind, id, action, value] = args
        && kind == "--recording"
    {
        return recording::change(id, action, value).await;
    }
    let all = devices().await?;
    let (d, action, param, value) = match args {
        [kind, id, name, value] if kind == "--output-level" || kind == "--input-level" => {
            let d = all
                .iter()
                .find(|d| {
                    d.sink == (kind == "--output-level")
                        && d.index.to_string() == *id
                        && d.name == *name
                })
                .ok_or("changed")?;
            (d, "level", "", value.as_str())
        }
        [key, stamp, action, param, value] => {
            let d = all
                .iter()
                .find(|d| &d.key == key && &d.stamp == stamp)
                .ok_or("changed")?;
            (d, action.as_str(), param.as_str(), value.as_str())
        }
        _ => return Err("invalid"),
    };
    let unit = if d.sink { "sink" } else { "source" };
    let idx = d.index.to_string();
    let mut levels = None;
    match action {
        "default" => {
            pactl(&[&format!("set-default-{unit}"), &d.name]).await?;
        }
        "port"
            if d.ports
                .iter()
                .any(|p| p["id"] == param && p["available"] == true) =>
        {
            pactl(&[&format!("set-{unit}-port"), &idx, param]).await?;
        }
        "channel" | "balance" | "level" => {
            let targets = d.new_levels(action, param, value.parse().map_err(|_| "invalid")?)?;
            let mut cmd = vec![format!("set-{unit}-volume"), idx];
            cmd.extend(targets.iter().map(u32::to_string));
            pactl(&cmd.iter().map(String::as_str).collect::<Vec<_>>()).await?;
            levels = Some(targets);
        }
        "test" => tone(d, param).await?,
        _ => return Err("invalid"),
    }
    // Policy backends may acknowledge the command before exposing the new state.
    // Retry the readback only; never repeat a device change or a test tone.
    for attempt in 0..5 {
        if attempt > 0 {
            tokio::time::sleep(Duration::from_millis(65)).await;
        }
        let after = devices().await?;
        let current = after.iter().find(|r| r.key == d.key).ok_or("changed")?;
        let matched = match action {
            "default" => current.default,
            "port" => current.port == param,
            "test" => true,
            _ => levels.as_ref().is_some_and(|v| {
                current.channels == d.channels
                    && v.len() == current.levels.len()
                    && v.iter()
                        .zip(&current.levels)
                        .all(|(a, b)| a.abs_diff(*b) <= 96)
            }),
        };
        if matched {
            return Ok(view(&after));
        }
    }
    Err("rejected")
}
#[tokio::main(flavor = "current_thread")]
async fn main() {
    println!(
        "{}",
        run(&env::args().skip(1).collect::<Vec<_>>())
            .await
            .unwrap_or_else(|error| json!({"error":error}))
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn gain_follows_channel_map_order_and_respects_hardware_state() {
        let row = json!({"index":5,"name":"test","channel_map":"front-right,front-left",
           "volume":{"front-left":{"value":32768},"front-right":{"value":65536}},
           "ports":[{"name":"headphone","description":"Headphones","availability":"available"},
                    {"name":"line","availability":"not available"}],"active_port":"headphone"});
        let info = json!({"cookie":"test-server","default_sink_name":"test"});
        let d = Device::parse(&row, &info, true, &[]).unwrap();
        assert_eq!(d.balance(), Some(50));
        assert_eq!(d.new_levels("balance", "", -100), Ok(vec![0, 65536]));
        assert_eq!(d.new_levels("level", "", 50), Ok(vec![32768, 16384]));
        assert_eq!(d.new_levels("channel", "front-left", 101), Err("invalid"));
        assert_eq!(d.ports[1]["available"], false);
        let mut repl = row.clone();
        repl["index"] = 6.into();
        assert_ne!(Device::parse(&repl, &info, true, &[]).unwrap().key, d.key);
        repl = row.clone();
        repl["active_port"] = "line".into();
        assert_ne!(
            Device::parse(&repl, &info, true, &[]).unwrap().stamp,
            d.stamp
        );
    }
    #[test]
    fn surround_keeps_untouched_channels_and_zero_level_can_recover() {
        let r = json!({"index":7,"name":"test","channel_map":"front-left,front-right,lfe","volume":
            {"front-left":{"value":0},"front-right":{"value":0},"lfe":{"value":0}}});
        let d = Device::parse(&r, &json!({"cookie":"test"}), true, &[]).unwrap();
        assert_eq!(d.balance(), None);
        assert_eq!(d.new_levels("channel", "lfe", 25), Ok(vec![0, 0, 16384]));
        assert_eq!(d.new_levels("level", "", 50), Ok(vec![32768; 3]));
        assert_eq!(d.new_levels("channel", "mono", 25), Err("changed"));
    }
}
