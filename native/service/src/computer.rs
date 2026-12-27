//! "Lumen may use this computer": the switch, commands and file transfers once it is on. Its window also keeps
//! the switch for this computer's AI model (`model.rs`), which is apart from this one.
//!
//! * The switch is `computer.json` (0600) beside the pairing, bound to that server and device, off
//!   without it. Only the local window (`files/computer_dialog.py`, through `lumen-service computer`)
//!   turns it on; the service socket has no operation for it. `lumen-service computer off` only
//!   turns it off, and the model's switch with it. Off ends every running command.
//! * Every command is its own systemd user service (`lumen-computer-<job>.service`), so it is no
//!   child of the server connection: it survives its restart, has the session's display and can raise
//!   the password window of `pkexec`. In the unit, `lumen-service computer-job <folder>` runs the
//!   command with the PATH of the person's login shell and writes the receipt.
//! * One folder per job (`$XDG_STATE_HOME/lumen/computer/<job>`): `job.json`, `command`, `output`,
//!   `end.json` (the runner's receipt) and `stop` (who stopped it). A job whose folder exists is never
//!   started again. A stopped command or one without a receipt is never reported as a success.
//!   A folder the disk cannot take (full) lies in `$XDG_RUNTIME_DIR/lumen/computer/<job>` until
//!   sign-out, and a mark takes its place in the state folder if the disk takes one. With a new
//!   command, finished folders unchanged for thirty days are removed.
//! * As long as a command's unit runs, KDE's power management holds off going to sleep by itself;
//!   if the screen locked meanwhile, activity is reported once afterwards (see `Awake`).
//! * File transfers (`take`, `put`) use the same switch and `lumen-computer-files`. Their receipt
//!   identifies the pieces only: no command folder or unit is created.
//!
//! The requests arrive with the programs' poll (`programs.rs`).

use std::collections::HashSet;
use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::{Engine as _, engine::general_purpose::STANDARD};
use lumen_computer_files as computer_files;
use serde_json::{Value, json};

use crate::{model, seat};

/// The most output bytes of one answer, and the longest wait for an end (the protocol's numbers,
/// the same as on the Server's own computer).
const WINDOW: u64 = 12_000;
const WAIT: u64 = 150;
/// The commands of a conversation a list names.
const LISTED: usize = 30;
/// How long the folder of a finished command stays after its last change.
const KEPT: Duration = Duration::from_secs(30 * 24 * 60 * 60);

const OFF: &str = "„Lumen darf diesen Rechner benutzen“ ist an diesem Rechner ausgeschaltet. Nichts wurde ausgeführt.";
const UNKNOWN: &str = "Diesen Befehl kennt der Rechner nicht.";
const INVALID: &str = "Der Rechner versteht diese Anfrage nicht. Nichts wurde ausgeführt.";
const NOT_STARTED: &str = "Der Befehl ließ sich nicht starten. Nichts wurde ausgeführt.";
const BEGUN: &str = "Dieser Aufruf wurde schon begonnen und sein Zustand ist unbekannt. Nichts wurde neu gestartet.";
const NO_STATE: &str = "Der Rechner kann den Zustand seiner Befehle gerade nicht feststellen.";
pub(crate) const UNSAVED: &str = "Die Einstellung konnte nicht gespeichert werden.";
const MISSING: &str = "Das Ende ist unbekannt: Der Befehl hinterließ keinen Beleg (etwa nach Abmelden, Neustart oder Stromausfall). Nichts wird von selbst neu gestartet.";

/// What an answer says about a command that did not end by itself, by who stopped it.
fn stopped_by(reason: &str) -> &'static str {
    match reason {
        "tool" => "Der Befehl wurde gestoppt, bevor er fertig war.",
        "window" => "Die Person hat den Befehl am Rechner gestoppt, bevor er fertig war.",
        "switch" => {
            "„Lumen darf diesen Rechner benutzen“ wurde am Rechner ausgeschaltet; der Befehl wurde dabei beendet."
        }
        "cancel" => "Der Auftrag wurde abgebrochen; der Befehl wurde dabei beendet.",
        _ => {
            "Der Befehl wurde beendet, bevor er fertig war (etwa durch Abmelden oder Herunterfahren)."
        }
    }
}

/// Where this computer keeps the switch and the jobs.
pub struct Computer {
    pub own: seat::Own,
    jobs: PathBuf,
    /// For the jobs the disk cannot hold: memory that is emptied at sign-out.
    spare: Option<PathBuf>,
}

impl Computer {
    pub fn process() -> Result<Computer, String> {
        let absolute = |name: &str| {
            std::env::var_os(name)
                .map(PathBuf::from)
                .filter(|path| path.is_absolute())
        };
        let state = absolute("XDG_STATE_HOME")
            .or_else(|| absolute("HOME").map(|home| home.join(".local/state")))
            .ok_or(NO_STATE)?;
        Ok(Computer {
            own: seat::Own::process(),
            jobs: state.join("lumen/computer"),
            spare: absolute("XDG_RUNTIME_DIR").map(|runtime| runtime.join("lumen/computer")),
        })
    }

    fn switch_file(&self) -> Option<PathBuf> {
        Some(self.own.config.as_ref()?.join("computer.json"))
    }

    /// Whether the person has turned the switch on for exactly this pairing.
    pub fn enabled(&self, link: &seat::Link) -> bool {
        self.switch_file()
            .and_then(|path| seat::private(&path))
            .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
            .is_some_and(|saved| {
                saved["enabled"] == true
                    && saved["server"] == link.server.as_str()
                    && saved["device_id"] == link.device.as_str()
            })
    }

    fn switch_on(&self, link: &seat::Link) -> std::io::Result<()> {
        let path = self.switch_file().ok_or(std::io::ErrorKind::NotFound)?;
        let raw = json!({"server": link.server, "device_id": link.device, "enabled": true});
        // The lock file and the jobs' folder exist from now on: a disk that fills later may take no
        // new ones.
        let _lock = self.lock()?;
        let _ = folders(&self.jobs);
        replace(&path, raw.to_string().as_bytes())
    }

    /// One at a time: starting a command, and turning the switch off with what runs.
    fn lock(&self) -> std::io::Result<File> {
        let folder = self.own.config.as_ref();
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .mode(0o600)
            .open(
                folder
                    .ok_or(std::io::ErrorKind::NotFound)?
                    .join("computer.lock"),
            )?;
        file.lock()?;
        Ok(file)
    }

    /// Off at once: nothing starts any more, and what runs ends.
    pub fn switch_off(&self) -> Result<(), String> {
        let path = self.switch_file().ok_or(UNSAVED)?;
        if !path.parent().is_some_and(Path::is_dir) {
            return Ok(());
        }
        let _lock = self.lock().map_err(|_| UNSAVED)?;
        match std::fs::remove_file(&path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                return Err(UNSAVED.into());
            }
            _ => {}
        }
        let running: Vec<String> = active()?.into_iter().collect();
        self.stop(&running, "switch");
        Ok(())
    }

    /// A job's folder, in memory when the disk could not hold it.
    fn folder(&self, job: &str) -> PathBuf {
        match &self.spare {
            Some(spare) if spare.join(job).is_dir() => spare.join(job),
            _ => self.jobs.join(job),
        }
    }

    fn named(&self, jobs: &[String]) -> Vec<(String, PathBuf)> {
        jobs.iter()
            .filter(|job| valid(job))
            .map(|job| (job.clone(), self.folder(job)))
            .collect()
    }

    pub fn stop(&self, jobs: &[String], reason: &str) {
        stop(&self.named(jobs), reason)
    }

    /// The same, away from the caller: a unit may take five seconds to end.
    pub fn stop_aside(
        &self,
        jobs: Vec<String>,
        reason: &'static str,
    ) -> tokio::task::JoinHandle<()> {
        let jobs = self.named(&jobs);
        tokio::task::spawn_blocking(move || stop(&jobs, reason))
    }

    /// Creates the job and starts its unit. `Ok` also when the job exists already: nothing starts.
    fn start(
        &self,
        link: &seat::Link,
        job: &str,
        conversation: &str,
        command: &str,
    ) -> Result<(), String> {
        let _lock = self.lock().map_err(|_| NOT_STARTED)?;
        if !self.enabled(link) {
            return Err(OFF.into());
        }
        let kept = self.jobs.join(job);
        let spare = self.spare.as_ref().map(|root| root.join(job));
        if spare.as_ref().is_some_and(|folder| folder.exists()) {
            return Ok(());
        }
        // With a new command, old finished ones go. Without the list of what runs, none does.
        if !kept.exists()
            && let Ok(running) = active()
        {
            for root in [Some(&self.jobs), self.spare.as_ref()]
                .into_iter()
                .flatten()
            {
                sweep(root, &running, SystemTime::now());
            }
        }
        let created = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |since| since.as_millis() as u64);
        let meta = json!({"conversation": conversation, "created": created}).to_string();
        // What the runner needs, and space for at least one answer's output.
        let fill = |folder: &Path| -> std::io::Result<()> {
            replace(&folder.join("job.json"), meta.as_bytes())?;
            replace(&folder.join("command"), command.as_bytes())?;
            let probe = folder.join("probe");
            replace(&probe, &[0; WINDOW as usize])?;
            std::fs::remove_file(probe)
        };
        let written = match fresh(&kept) {
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => return Ok(()),
            made => made.and_then(|()| fill(&kept)),
        };
        let folder = match written {
            Ok(()) => Some(kept.clone()),
            // The disk cannot hold it, as when it is full. What it does take, at least a mark where
            // the folder would be, keeps this call from starting again after a sign-out.
            Err(_) => {
                let _ = File::create_new(&kept);
                spare
                    .clone()
                    .filter(|spare| fresh(spare).and_then(|()| fill(spare)).is_ok())
            }
        };
        let launched = folder
            .as_deref()
            .is_some_and(|folder| launch(job, folder).is_ok());
        let left = |name| folder.as_ref().is_some_and(|at| at.join(name).exists());
        // Nothing ran: the job is not kept. Anything that shows it did keeps it.
        if !launched
            && !left("end.json")
            && !left("output")
            && active().is_ok_and(|active| !active.contains(job))
        {
            for place in [Some(&kept), spare.as_ref()].into_iter().flatten() {
                let _ = std::fs::remove_dir_all(place).or_else(|_| std::fs::remove_file(place));
            }
            return Err(NOT_STARTED.into());
        }
        Ok(())
    }

    /// The job's metadata, when it belongs to this conversation.
    fn meta(&self, job: &str, conversation: &str) -> Option<Value> {
        let meta: Value =
            serde_json::from_slice(&seat::private(&self.folder(job).join("job.json"))?).ok()?;
        (meta["conversation"] == conversation).then_some(meta)
    }

    /// Waits up to `seconds` for the command's own end, without holding up anything else.
    async fn wait(&self, job: &str, seconds: u64) {
        let deadline = Instant::now() + Duration::from_secs(seconds.min(WAIT));
        let end = self.folder(job).join("end.json");
        let mut looked = Instant::now();
        while !end.exists() && Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(100)).await;
            if looked.elapsed() >= Duration::from_secs(1) {
                looked = Instant::now();
                if active().is_ok_and(|active| !active.contains(job)) {
                    break;
                }
            }
        }
    }

    /// The command's state and output as an answer gives them. Without `offset`: the end.
    fn state(&self, job: &str, offset: Option<u64>) -> Result<Value, String> {
        // Ask first, read second: a runner that is gone has written everything it ever will.
        let running = active()?.contains(job);
        Ok(shown(&self.folder(job), job, running, offset))
    }

    fn list(&self, conversation: &str) -> Result<Value, String> {
        let running = active()?;
        // Both places, each job once: a full disk may have left a part of one in the state folder.
        let names: HashSet<String> = [Some(&self.jobs), self.spare.as_ref()]
            .into_iter()
            .flatten()
            .filter_map(|root| std::fs::read_dir(root).ok())
            .flatten()
            .flatten()
            .filter_map(|entry| entry.file_name().into_string().ok())
            .filter(|job| valid(job))
            .collect();
        let mut jobs: Vec<(u64, String)> = names
            .into_iter()
            .filter_map(|job| {
                let created = self.meta(&job, conversation)?["created"].as_u64()?;
                Some((created, job))
            })
            .collect();
        jobs.sort();
        let older = jobs.len().saturating_sub(LISTED);
        let processes: Vec<Value> = jobs[older..]
            .iter()
            .map(|(_, job)| {
                let folder = self.folder(job);
                let (code, interrupted) = ending(&folder, running.contains(job));
                let mut item = json!({"id": job, "command": first(&folder, 200),
                    "exit_code": code, "running": running.contains(job)});
                if let Some(text) = interrupted {
                    item["interrupted"] = json!(text);
                }
                item
            })
            .collect();
        Ok(json!({"processes": processes, "older_not_shown": older}))
    }

    /// One request of the Server for this computer; the answer is the reply's message.
    pub async fn answer(&self, link: &seat::Link, request: &Value) -> Value {
        match self.carry_out(link, request).await {
            Ok(answer) => answer,
            Err(error) => json!({"error": error}),
        }
    }

    async fn carry_out(&self, link: &seat::Link, request: &Value) -> Result<Value, String> {
        if !self.enabled(link) {
            return Err(OFF.into());
        }
        let text = |key: &str| request[key].as_str().ok_or(INVALID);
        let conversation = text("conversation")?;
        let job = text("job")?;
        let wait = request["wait"].as_u64().unwrap_or(0);
        let offset = request["offset"].as_u64();
        let op = text("op")?;
        if op == "status" && job.is_empty() {
            return self.list(conversation);
        }
        if !valid(job) {
            return Err(INVALID.into());
        }
        match op {
            "take" | "put" => {
                let home = std::env::var_os("HOME")
                    .map(PathBuf::from)
                    .filter(|path| path.is_absolute())
                    .ok_or(INVALID)?;
                let request = request.clone();
                return tokio::task::spawn_blocking(move || file_piece(&home, &request))
                    .await
                    .map_err(|_| INVALID)?
                    .map_err(String::from);
            }
            "run" => {
                let command = text("command")?;
                self.start(link, job, conversation, command)?;
                if self.meta(job, conversation).is_none() {
                    let begun = !self.folder(job).join("job.json").exists();
                    return Err(if begun { BEGUN } else { UNKNOWN }.into());
                }
            }
            "status" | "stop" => {
                self.meta(job, conversation).ok_or(UNKNOWN)?;
            }
            _ => return Err(INVALID.into()),
        }
        if op == "stop" {
            let _ = self.stop_aside(vec![job.to_owned()], "tool").await;
            let running = active()?.contains(job);
            let (code, _) = ending(&self.folder(job), running);
            return Ok(json!({"id": job, "stopped": !running, "exit_code": code}));
        }
        self.wait(job, wait).await;
        self.state(job, offset)
    }

    /// What the window shows: the switch and every command that still runs.
    fn view(&self, link: &seat::Link) -> Result<Value, String> {
        let mut running: Vec<(u64, String)> = active()?
            .into_iter()
            .map(|job| {
                let created = seat::private(&self.folder(&job).join("job.json"))
                    .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
                    .and_then(|meta| meta["created"].as_u64())
                    .unwrap_or(0);
                (created, job)
            })
            .collect();
        running.sort();
        let commands: Vec<Value> = running
            .iter()
            .map(|(created, job)| {
                json!({"id": job, "command": first(&self.folder(job), 2000), "started": created})
            })
            .collect();
        Ok(json!({"enabled": self.enabled(link), "commands": commands,
            "model": model::view(&self.own, link)}))
    }
}

/// Resolves the person's path like their shell (including directory links), keeping the final
/// file name separate so the shared transfer code opens it without following a link.
fn file_piece(home: &Path, request: &Value) -> Result<Value, &'static str> {
    let text = |key: &str| request[key].as_str().unwrap_or_default();
    let given = text("path");
    let mut path = home.join(if given == "~" {
        ""
    } else {
        given.strip_prefix("~/").unwrap_or(given)
    });
    let put = text("op") == "put";
    if put && (given.is_empty() || given.ends_with('/') || path.is_dir()) {
        let name = text("name");
        if matches!(name, "" | "." | "..") || name.contains('/') {
            return Err(INVALID);
        }
        path.push(name);
    }
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(INVALID)?;
    let parent = path.parent().ok_or(INVALID)?;
    if put {
        std::fs::create_dir_all(parent)
            .map_err(|_| "Dort lässt sich der Zielordner nicht anlegen.")?;
    }
    let parent = parent.canonicalize().map_err(|_| computer_files::MISSING)?;
    let folder = rustix::fs::open(
        &parent,
        rustix::fs::OFlags::RDONLY | rustix::fs::OFlags::DIRECTORY | rustix::fs::OFlags::CLOEXEC,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| computer_files::MISSING)?;
    let offset = request["offset"].as_u64().unwrap_or(0);
    if !put {
        return computer_files::take(&folder, name, offset);
    }
    let data = STANDARD.decode(text("data")).map_err(|_| INVALID)?;
    let size = request["size"].as_u64().ok_or(INVALID)?;
    let mut answer = computer_files::put(
        &folder,
        name,
        text("job"),
        offset,
        &data,
        size,
        text("sha256"),
    )?;
    if answer["done"] == true {
        answer["path"] = json!(parent.join(name));
    }
    Ok(answer)
}

/// Ends the jobs, each named with its folder, and every process they started. A command whose shell still runs gets
/// `reason` as its stop mark; one that had ended keeps its receipt as it is.
fn stop(jobs: &[(String, PathBuf)], reason: &str) {
    let mut units = Vec::new();
    for (job, folder) in jobs {
        if !folder.is_dir() {
            continue;
        }
        if !folder.join("end.json").exists() {
            // The first reason stays.
            let _ = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(folder.join("stop"))
                .and_then(|mut file| file.write_all(reason.as_bytes()));
        }
        units.push(unit(job));
    }
    if !units.is_empty() {
        let mut command = Command::new("systemctl");
        command.args(["--user", "stop", "--"]).args(&units);
        let _ = command.stdin(Stdio::null()).output();
    }
}

/// A job's name: the tool call's identity, 32 lowercase hexadecimal digits.
fn valid(job: &str) -> bool {
    job.len() == 32 && job.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn unit(job: &str) -> String {
    format!("lumen-computer-{job}.service")
}

/// Removes from `root` the folders of finished commands whose last change is older than `KEPT`:
/// only real folders under a job's name that no unit runs. Files, links and other names stay, and
/// links inside a folder are removed, not followed.
fn sweep(root: &Path, running: &HashSet<String>, now: SystemTime) {
    for entry in std::fs::read_dir(root).into_iter().flatten().flatten() {
        let job = entry
            .file_name()
            .into_string()
            .ok()
            .filter(|job| valid(job) && !running.contains(job));
        // `file_type` does not follow a link.
        if job.is_none() || !entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            continue;
        }
        let folder = entry.path();
        if last_change(&folder)
            .and_then(|at| now.duration_since(at).ok())
            .is_some_and(|age| age > KEPT)
        {
            let _ = std::fs::remove_dir_all(folder);
        }
    }
}

/// The newest change of the folder or of anything in it: about when its command ended.
fn last_change(folder: &Path) -> Option<SystemTime> {
    let mut newest = std::fs::symlink_metadata(folder).ok()?.modified().ok()?;
    for entry in std::fs::read_dir(folder).ok()? {
        newest = newest.max(entry.ok()?.metadata().ok()?.modified().ok()?);
    }
    Some(newest)
}

/// Private folders down to `folder`, as far as they are missing.
fn folders(folder: &Path) -> std::io::Result<()> {
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(folder)
}

/// A new private folder; one that exists is an error.
fn fresh(folder: &Path) -> std::io::Result<()> {
    folders(folder.parent().unwrap_or(folder))?;
    std::fs::DirBuilder::new().mode(0o700).create(folder)
}

/// Writes a private file whole.
pub(crate) fn replace(path: &Path, raw: &[u8]) -> std::io::Result<()> {
    let next = path.with_extension(format!("new{}", std::process::id()));
    let _ = std::fs::remove_file(&next);
    let written = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&next)
        .and_then(|mut out| out.write_all(raw).and_then(|()| out.sync_all()))
        .and_then(|()| std::fs::rename(&next, path));
    if written.is_err() {
        let _ = std::fs::remove_file(&next);
    }
    written
}

/// The jobs whose unit still has a process, by the user's service manager.
pub fn active() -> Result<HashSet<String>, String> {
    let done = Command::new("systemctl")
        .args(["--user", "list-units", "--plain", "--no-legend", "--full"])
        .args(["--state=active,activating,deactivating,reloading"])
        .arg("lumen-computer-*.service")
        .stdin(Stdio::null())
        .output()
        .ok()
        .filter(|done| done.status.success())
        .ok_or(NO_STATE)?;
    Ok(String::from_utf8_lossy(&done.stdout)
        .lines()
        .filter_map(|line| {
            line.split_whitespace()
                .next()?
                .strip_prefix("lumen-computer-")?
                .strip_suffix(".service")
        })
        .filter(|job| valid(job))
        .map(str::to_owned)
        .collect())
}

fn launch(job: &str, folder: &Path) -> Result<(), ()> {
    let program = std::env::current_exe().map_err(|_| ())?;
    // An update replaces the program under a running connection; the new one is at the same place.
    let program = program
        .to_str()
        .map(|path| PathBuf::from(path.trim_end_matches(" (deleted)")))
        .ok_or(())?;
    let done = Command::new("systemd-run")
        .args(["--user", "--quiet", "--collect"])
        .arg(format!("--unit={}", unit(job)))
        .arg("--description=Lumen: command on this computer")
        // The unit is up once the runner runs; TERM, then KILL after five seconds, as on the Server.
        .args(["--property=Type=exec", "--property=TimeoutStopSec=5"])
        .arg("--")
        .arg(program)
        .arg("computer-job")
        .arg(folder)
        .stdin(Stdio::null())
        .output()
        .map_err(|_| ())?;
    if done.status.success() {
        return Ok(());
    }
    eprintln!(
        "lumen-service computer: {}",
        String::from_utf8_lossy(&done.stderr).trim()
    );
    Err(())
}

/// The start of the command's text.
fn first(folder: &Path, characters: usize) -> String {
    let mut raw = Vec::new();
    if let Ok(file) = File::open(folder.join("command")) {
        let _ = file.take(characters as u64 * 4).read_to_end(&mut raw);
    }
    String::from_utf8_lossy(&raw)
        .chars()
        .take(characters)
        .collect()
}

/// The exit code of the receipt, and what to say when the command did not end by itself. Without a
/// receipt or after a stop the code is never zero.
fn ending(folder: &Path, running: bool) -> (Option<i64>, Option<&'static str>) {
    let end = seat::private(&folder.join("end.json"))
        .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok());
    let mark =
        seat::private(&folder.join("stop")).map(|raw| stopped_by(&String::from_utf8_lossy(&raw)));
    match end {
        Some(end) => {
            let code = end["exit_code"].as_i64();
            if end["stopped"] == false {
                (code, None)
            } else {
                let text = mark.unwrap_or_else(|| stopped_by(""));
                (code.filter(|code| *code != 0), Some(text))
            }
        }
        None if running => (None, None),
        None => (None, Some(mark.unwrap_or(MISSING))),
    }
}

/// A part of the output, at most `WINDOW` bytes and no character cut: from `offset`, else the end.
fn shown(folder: &Path, job: &str, running: bool, offset: Option<u64>) -> Value {
    // The receipt is read before the output, so an ended command's output is whole.
    let (code, interrupted) = ending(folder, running);
    let mut data = Vec::new();
    let (mut total, mut from) = (0, 0);
    if let Ok(mut file) = File::open(folder.join("output")) {
        total = file.metadata().map_or(0, |meta| meta.len());
        from = offset.map_or(total.saturating_sub(WINDOW), |offset| offset.min(total));
        if file.seek(SeekFrom::Start(from)).is_ok() {
            let _ = file
                .take((total - from).min(WINDOW + 4))
                .read_to_end(&mut data);
        }
    }
    let continued = |byte: &u8| byte & 0xC0 == 0x80;
    let skip = if from > 0 {
        data.iter()
            .take(3)
            .take_while(|byte| continued(byte))
            .count()
    } else {
        0
    };
    let mut last = data.len().min(WINDOW as usize);
    while last < data.len() && last > skip && continued(&data[last]) {
        last -= 1;
    }
    // A character the command has only half written yet waits for the next answer.
    if running
        && from + last as u64 == total
        && let Err(error) = std::str::from_utf8(&data[skip..last])
        && error.error_len().is_none()
    {
        last = skip + error.valid_up_to();
    }
    let next = from + last as u64;
    let mut answer = json!({
        "id": job,
        "exit_code": code,
        "running": running,
        "output": String::from_utf8_lossy(&data[skip.min(last)..last]),
        "offset": next,
        "more": next < total,
    });
    if offset.is_none() && from > 0 {
        answer["earlier_bytes_not_shown"] = json!(from);
    }
    if let Some(text) = interrupted {
        answer["interrupted"] = json!(text);
    }
    answer
}

/// The shell that knows the person's PATH. Others than these would not understand `-l -c`.
fn login_shell(shell: Option<PathBuf>) -> PathBuf {
    shell
        .filter(|path| {
            path.is_absolute()
                && path
                    .file_name()
                    .and_then(|name| name.to_str())
                    .is_some_and(|name| {
                        matches!(name, "bash" | "zsh" | "fish" | "ksh" | "dash" | "sh")
                    })
                && path.exists()
        })
        .unwrap_or_else(|| "/bin/bash".into())
}

const POWER: &str = "org.freedesktop.PowerManagement.Inhibit";
const POWER_PATH: &str = "/org/freedesktop/PowerManagement/Inhibit";
const SCREEN: &str = "org.freedesktop.ScreenSaver";
const SCREEN_PATH: &str = "/ScreenSaver";
const ANSWER: Duration = Duration::from_secs(5);

/// KDE's power management does not put the computer to sleep by itself for as long as this lives;
/// screen, screen lock, power key, lid and the menu stay as they are. A lock of logind would not do:
/// `idle` keeps the screen on and unlocked, and `sleep` refuses "sleep" in the menu without an
/// administrator. Without it the command runs all the same.
struct Awake {
    bus: dbus::blocking::Connection,
    request: u32,
    /// The screen was not locked when the command began.
    open: bool,
}

fn stay_awake(why: &str) -> Option<Awake> {
    dbus::blocking::Connection::new_session()
        .and_then(|bus| {
            let (request,): (u32,) = bus.with_proxy(POWER, POWER_PATH, ANSWER).method_call(
                POWER,
                "Inhibit",
                ("Lumen", why),
            )?;
            let open = locked(&bus) == Some(false);
            Ok(Awake { bus, request, open })
        })
        .inspect_err(|error| eprintln!("lumen-service: this computer may go to sleep: {error}"))
        .ok()
}

/// [`stay_awake`] for as long as what this returns lives, on a thread of its own: D-Bus answers when it answers,
/// and the caller does not wait for it.
pub fn awake_while(why: &'static str) -> std::sync::mpsc::Sender<()> {
    let (hold, released) = std::sync::mpsc::channel::<()>();
    std::thread::spawn(move || {
        let _awake = stay_awake(why);
        let _ = released.recv();
    });
    hold
}

/// Whether the screen is locked, if the session can say.
fn locked(bus: &dbus::blocking::Connection) -> Option<bool> {
    let answer: Result<(bool,), dbus::Error> = bus
        .with_proxy(SCREEN, SCREEN_PATH, ANSWER)
        .method_call(SCREEN, "GetActive", ());
    answer.ok().map(|(locked,)| locked)
}

impl Drop for Awake {
    /// After a screen that locked during such a request, KDE leaves the idle computer awake for good
    /// (measured with PowerDevil 6.8). Giving the request back and then reporting activity once
    /// starts the time to sleep anew; the screen stays locked.
    fn drop(&mut self) {
        if self.open && locked(&self.bus) == Some(true) {
            let _: Result<(), dbus::Error> = self
                .bus
                .with_proxy(POWER, POWER_PATH, ANSWER)
                .method_call(POWER, "UnInhibit", (self.request,));
            let _: Result<(), dbus::Error> = self
                .bus
                .with_proxy(SCREEN, SCREEN_PATH, ANSWER)
                .method_call(SCREEN, "SimulateUserActivity", ());
        }
    }
}

/// `computer-job <folder>`, the main process of one command's unit: runs the command in bash, begun in
/// the person's home with the environment her login shell gives, writes the receipt when the shell
/// ends and stays as long as anything the command started still runs. So long the computer does not
/// go to sleep by itself.
pub fn job(folder: &Path) -> Result<(), String> {
    crate::sys::note_stop();
    let _awake = stay_awake("Lumen führt einen Befehl aus");
    rustix::process::set_child_subreaper(Some(rustix::process::getpid())).map_err(crate::failed)?;
    let output = OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .open(folder.join("output"))
        .map_err(crate::failed)?;
    let home = std::env::var_os("HOME").ok_or("HOME is not set")?;
    let mut path = Path::new(&home).join(".local/bin").into_os_string();
    path.push(":");
    path.push(std::env::var_os("PATH").unwrap_or_else(|| "/usr/local/bin:/usr/bin".into()));
    // Last: `lumen-document` lies beside this program, in a user installation in a folder of its own.
    if let Some(beside) = std::env::current_exe()
        .ok()
        .as_deref()
        .and_then(Path::parent)
    {
        path.push(":");
        path.push(beside);
    }
    let shell = login_shell(std::env::var_os("SHELL").map(Into::into));
    // A stop that arrived meanwhile starts nothing.
    let started = if crate::sys::stop_noted() || folder.join("stop").exists() {
        Err(std::io::Error::other("stopped before the start"))
    } else {
        Command::new(shell)
            .args(["-l", "-c", "exec bash \"$LUMEN_COMMAND\""])
            .env("LUMEN_COMMAND", folder.join("command"))
            .env("PATH", path)
            .current_dir(&home)
            .stdin(Stdio::null())
            .stdout(output.try_clone().map_err(crate::failed)?)
            .stderr(output)
            .spawn()
    };
    let receipt = |code: i32| {
        let stopped = crate::sys::stop_noted() || folder.join("stop").exists();
        let end = json!({"exit_code": code, "stopped": stopped});
        replace(&folder.join("end.json"), end.to_string().as_bytes()).map_err(crate::failed)
    };
    let shell = match started {
        Ok(child) => child.id(),
        Err(error) => {
            eprintln!("lumen-service computer-job: {error}");
            return receipt(126);
        }
    };
    loop {
        match rustix::process::wait(rustix::process::WaitOptions::empty()) {
            Ok(Some((pid, status))) if pid.as_raw_nonzero().get() as u32 == shell => {
                receipt(
                    status
                        .exit_status()
                        .unwrap_or_else(|| -status.terminating_signal().unwrap_or(1)),
                )?;
            }
            Ok(_) | Err(rustix::io::Errno::INTR) => {}
            // Nothing the command started is left.
            Err(rustix::io::Errno::CHILD) => return Ok(()),
            Err(error) => return Err(crate::failed(error)),
        }
    }
}

/// `computer`: the person's window with the two switches and what runs.
pub fn settings() -> Result<(), String> {
    let computer = Computer::process()?;
    let link = seat::link(&computer.own).ok_or(crate::programs::UNPAIRED)?;
    crate::programs::chooser("computer_dialog.py", computer.view(&link)?, |request| {
        if !seat::link(&computer.own)
            .is_some_and(|now| now.server == link.server && now.device == link.device)
        {
            return Err(crate::programs::UNPAIRED.into());
        }
        let (_, address) = model::saved(&computer.own, &link);
        let saved = match request["op"].as_str() {
            Some("list") => Ok(()),
            Some("on") => computer.switch_on(&link),
            Some("off") => {
                computer.switch_off()?;
                Ok(())
            }
            Some(op @ ("model_on" | "model_off")) => {
                model::save(&computer.own, &link, op == "model_on", &address)
            }
            Some("model_address") => {
                let given = request["address"].as_str().ok_or(INVALID)?;
                let Some(address) = model::normalize(given) else {
                    let mut view = computer.view(&link)?;
                    view["problem"] = json!("address");
                    return Ok(view);
                };
                let enabled = model::on(&computer.own, &link).is_some();
                model::save(&computer.own, &link, enabled, &address)
            }
            Some("stop") => {
                let job = request["id"].as_str().ok_or(INVALID)?;
                computer.stop(&[job.to_owned()], "window");
                Ok(())
            }
            _ => return Err(INVALID.into()),
        };
        let mut view = computer.view(&link)?;
        // The window stays and says why, as on a full disk.
        if let Err(error) = saved {
            use std::io::ErrorKind::{QuotaExceeded, StorageFull};
            let full = matches!(error.kind(), StorageFull | QuotaExceeded);
            view["problem"] = json!(if full { "full" } else { "unsaved" });
        }
        Ok(view)
    })
}

/// Folder grants of earlier versions are discarded, not taken over.
pub fn discard_folder_grants(own: &seat::Own) {
    if let Some(folder) = &own.config {
        for name in ["folder-grants.sqlite3", "folder-grants.sqlite3-journal"] {
            let _ = std::fs::remove_file(folder.join(name));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    fn folder(name: &str) -> PathBuf {
        let folder =
            std::env::temp_dir().join(format!("lumen-computer-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&folder);
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(&folder)
            .unwrap();
        folder
    }

    fn private(path: &Path, content: &str) {
        std::fs::write(path, content).unwrap();
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600)).unwrap();
    }

    fn transfer_computer(label: &str) -> (Computer, seat::Link, PathBuf) {
        let root = PathBuf::from(std::env::var_os("HOME").unwrap())
            .join(format!("transfer-{label}-{}", std::process::id()));
        std::fs::create_dir_all(root.join("config")).unwrap();
        let computer = Computer {
            own: seat::Own {
                config: Some(root.join("config")),
                proof: None,
            },
            jobs: root.join("jobs"),
            spare: Some(root.join("spare")),
        };
        let link = seat::Link {
            server: "https://synthetic.invalid".into(),
            device: "d".into(),
            token: "synthetic".into(),
            ca_file: String::new(),
        };
        (computer, link, root)
    }

    fn transfer_request(op: &str, path: &str, bytes: &[u8]) -> Value {
        use sha2::{Digest, Sha256};
        let sha256: String = Sha256::digest(bytes)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        json!({"op":op,"conversation":"synthetic","job":"a".repeat(32),"path":path,
            "name":"original.bin","offset":0,"data":STANDARD.encode(bytes),"size":bytes.len(),
            "sha256":sha256})
    }

    #[tokio::test]
    async fn file_transfers_obey_the_switch_without_starting_command_jobs() {
        let (computer, link, root) = transfer_computer("switch");
        let source = root.join("source.bin");
        std::fs::write(&source, b"private").unwrap();
        let take = transfer_request("take", source.to_str().unwrap(), b"");
        let target = root.join("new/folder/target.bin");
        let put = transfer_request("put", target.to_str().unwrap(), b"new");
        for request in [&take, &put] {
            assert_eq!(computer.answer(&link, request).await, json!({"error":OFF}));
        }
        assert!(!root.join("new").exists());
        assert!(!computer.jobs.exists());
        computer.switch_on(&link).unwrap();
        assert_eq!(
            computer.answer(&link, &take).await["data"],
            STANDARD.encode(b"private")
        );
        assert_eq!(computer.answer(&link, &put).await["done"], true);
        // Remove only this fixture's switch; do not ask the real user's service manager to stop jobs.
        std::fs::remove_file(computer.switch_file().unwrap()).unwrap();
        assert_eq!(computer.answer(&link, &take).await, json!({"error":OFF}));
        assert_eq!(computer.answer(&link, &put).await, json!({"error":OFF}));
        assert_eq!(std::fs::read(&target).unwrap(), b"new");
        assert_eq!(std::fs::read_dir(&computer.jobs).unwrap().count(), 0);
        assert!(!computer.spare.as_ref().unwrap().exists());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn file_paths_use_home_absolute_paths_and_directory_links() {
        let (computer, link, root) = transfer_computer("paths");
        computer.switch_on(&link).unwrap();
        let home = PathBuf::from(std::env::var_os("HOME").unwrap());
        let relative = root.strip_prefix(&home).unwrap().to_str().unwrap();
        let outside = folder("transfer-outside");
        std::os::unix::fs::symlink(&outside, root.join("linked")).unwrap();
        let cases = [
            (String::new(), home.clone()),
            ("~".into(), home.clone()),
            (relative.to_owned(), root.clone()),
            (format!("~/{relative}/new folder/"), root.join("new folder")),
            (
                format!("{relative}/nested/renamed.bin"),
                root.join("nested/renamed.bin"),
            ),
            (
                outside.join("absolute.bin").to_str().unwrap().into(),
                outside.join("absolute.bin"),
            ),
            (format!("{}/new/", outside.display()), outside.join("new")),
            (format!("{relative}/linked"), outside.clone()),
        ];
        for (index, (path, expected)) in cases.into_iter().enumerate() {
            let name = format!("transfer-{}-{index}.bin", std::process::id());
            let mut put = transfer_request("put", &path, b"file contents");
            put["name"] = json!(name);
            let answer = computer.answer(&link, &put).await;
            let expected = if expected.extension().is_some() {
                expected
            } else {
                expected.join(&name)
            };
            assert_eq!(answer, json!({"done":true,"path":expected}), "{path}");
            assert_eq!(std::fs::read(&expected).unwrap(), b"file contents");
            // Reads accept the same forms, including a directory link and an absolute path outside HOME.
            let source = if path.ends_with(".bin") {
                path
            } else if path.is_empty() {
                name.clone()
            } else {
                format!("{}/{name}", path.trim_end_matches('/'))
            };
            let take = computer
                .answer(&link, &transfer_request("take", &source, b""))
                .await;
            assert_eq!(
                take["data"],
                STANDARD.encode(b"file contents"),
                "{source}: {take}"
            );
            assert_eq!(take["size"], 13);
            std::fs::remove_file(expected).unwrap();
        }
        // Omitting path has the same meaning as an empty path. Empty files also complete.
        let mut empty = transfer_request("put", "", b"");
        empty.as_object_mut().unwrap().remove("path");
        empty["name"] = json!(format!("empty-{}.bin", std::process::id()));
        let answer = computer.answer(&link, &empty).await;
        assert_eq!(answer["done"], true);
        assert_eq!(
            std::fs::read(answer["path"].as_str().unwrap()).unwrap(),
            b""
        );
        std::fs::remove_file(answer["path"].as_str().unwrap()).unwrap();
        std::fs::remove_dir_all(root).unwrap();
        std::fs::remove_dir_all(outside).unwrap();
    }

    #[tokio::test]
    async fn files_over_one_mib_round_trip_and_existing_files_stay() {
        use sha2::{Digest, Sha256};
        let (computer, link, root) = transfer_computer("pieces");
        computer.switch_on(&link).unwrap();
        let bytes: Vec<u8> = (0..2 * computer_files::PIECE + 31)
            .map(|i| (i % 251) as u8)
            .collect();
        let target = root.join("large.bin");
        let mut put = transfer_request("put", target.to_str().unwrap(), &bytes);
        for (index, piece) in bytes.chunks(computer_files::PIECE).enumerate() {
            put["offset"] = json!(index * computer_files::PIECE);
            put["data"] = json!(STANDARD.encode(piece));
            assert!(serde_json::to_vec(&json!({"computer":put})).unwrap().len() < 1024 * 1024);
            let answer = computer.answer(&link, &put).await;
            if index < 2 {
                assert_eq!(
                    answer,
                    json!({"written": (index + 1) * computer_files::PIECE})
                );
                assert!(!target.exists());
            } else {
                assert_eq!(answer, json!({"done":true,"path":target}));
            }
        }
        assert_eq!(std::fs::read(&target).unwrap(), bytes);
        // Retrying the completed transfer returns the same full path.
        assert_eq!(
            computer.answer(&link, &put).await,
            json!({"done":true,"path":target})
        );
        let mut received = Vec::new();
        let mut take = transfer_request("take", target.to_str().unwrap(), b"");
        while received.len() < bytes.len() {
            take["offset"] = json!(received.len());
            let answer = computer.answer(&link, &take).await;
            assert_eq!(answer["size"], bytes.len());
            assert_eq!(answer["name"], "large.bin");
            assert!(
                serde_json::to_vec(&json!({"id":"a".repeat(32),"message":answer}))
                    .unwrap()
                    .len()
                    < 1024 * 1024
            );
            let piece = STANDARD.decode(answer["data"].as_str().unwrap()).unwrap();
            assert!(!piece.is_empty() && piece.len() <= computer_files::PIECE);
            received.extend(piece);
        }
        assert_eq!(Sha256::digest(&received), Sha256::digest(&bytes));
        assert_eq!(received, bytes);
        let other = transfer_request("put", target.to_str().unwrap(), b"replacement");
        assert!(
            computer.answer(&link, &other).await["error"]
                .as_str()
                .unwrap()
                .contains("ersetzt")
        );
        assert_eq!(std::fs::read(&target).unwrap(), bytes);
        std::os::unix::fs::symlink(&target, root.join("link.bin")).unwrap();
        for path in [root.join("link.bin"), root.clone()] {
            assert!(
                computer
                    .answer(
                        &link,
                        &transfer_request("take", path.to_str().unwrap(), b"")
                    )
                    .await["error"]
                    .is_string()
            );
        }
        let mut broken =
            transfer_request("put", root.join("broken.bin").to_str().unwrap(), b"bytes");
        broken["sha256"] = json!("0".repeat(64));
        assert!(computer.answer(&link, &broken).await["error"].is_string());
        assert!(!root.join("broken.bin").exists());
        assert!(
            !root
                .join(format!(".lumen-{}.part", "a".repeat(32)))
                .exists()
        );
        assert_eq!(std::fs::read_dir(&computer.jobs).unwrap().count(), 0);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn the_switch_is_off_until_the_window_turns_it_on_for_this_pairing() {
        let folder = folder("switch");
        let computer = Computer {
            own: seat::Own {
                config: Some(folder.clone()),
                proof: None,
            },
            jobs: folder.join("jobs"),
            spare: None,
        };
        let link = |server: &str| seat::Link {
            server: server.into(),
            device: "d".into(),
            token: "t".into(),
            ca_file: String::new(),
        };
        assert!(!computer.enabled(&link("https://a")));
        computer.switch_on(&link("https://a")).unwrap();
        assert!(computer.enabled(&link("https://a")));
        assert!(!computer.enabled(&link("https://b")));
        // A file others can write or read counts for nothing.
        std::fs::set_permissions(
            folder.join("computer.json"),
            std::fs::Permissions::from_mode(0o644),
        )
        .unwrap();
        assert!(!computer.enabled(&link("https://a")));
        // The service socket cannot turn it on.
        let mut memory = crate::memory::Memory::new();
        for op in ["computer", "computer.on", "computer.enable"] {
            let (answer, _) = crate::respond(&mut memory, "test", Some(json!({"v": 1, "op": op})));
            assert_eq!(answer["error"], "unknown_op");
        }
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn stopped_or_without_a_receipt_is_never_a_success() {
        let folder = folder("ending");
        assert_eq!(ending(&folder, true), (None, None));
        assert_eq!(ending(&folder, false), (None, Some(MISSING)));
        private(&folder.join("stop"), "switch");
        assert_eq!(ending(&folder, false), (None, Some(stopped_by("switch"))));
        private(
            &folder.join("end.json"),
            r#"{"exit_code":0,"stopped":true}"#,
        );
        assert_eq!(ending(&folder, false), (None, Some(stopped_by("switch"))));
        private(
            &folder.join("end.json"),
            r#"{"exit_code":-15,"stopped":true}"#,
        );
        assert_eq!(ending(&folder, false).0, Some(-15));
        // A receipt that does not say "not stopped" is not a success either.
        private(&folder.join("end.json"), r#"{"exit_code":0}"#);
        assert_eq!(ending(&folder, false).0, None);
        // Ended by itself: the receipt counts, also when something stopped the rest later.
        private(
            &folder.join("end.json"),
            r#"{"exit_code":0,"stopped":false}"#,
        );
        assert_eq!(ending(&folder, true), (Some(0), None));
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn an_answer_shows_at_most_a_window_of_the_output_and_cuts_no_character() {
        let folder = folder("output");
        let job = "0".repeat(32);
        let text = "ä".repeat(10_000);
        private(&folder.join("output"), &format!("x{text}"));
        let end = shown(&folder, &job, false, None);
        assert_eq!(end["earlier_bytes_not_shown"], 20_001 - WINDOW);
        assert_eq!(end["output"], "ä".repeat(6000));
        assert_eq!(end["offset"], 20_001);
        assert_eq!(end["more"], false);
        let mut read = String::new();
        let mut offset = 0;
        loop {
            let part = shown(&folder, &job, false, Some(offset));
            assert!(part["output"].as_str().unwrap().len() <= WINDOW as usize);
            assert!(part.get("earlier_bytes_not_shown").is_none());
            read.push_str(part["output"].as_str().unwrap());
            offset = part["offset"].as_u64().unwrap();
            if part["more"] == false {
                break;
            }
        }
        assert_eq!(read, format!("x{text}"));
        // An offset in the middle of a character starts at the next one.
        assert_eq!(
            shown(&folder, &job, false, Some(2))["output"],
            "ä".repeat(5999)
        );
        // Half a character at the end of a running command stays for later.
        std::fs::write(folder.join("output"), b"a\xc3").unwrap();
        let part = shown(&folder, &job, true, Some(0));
        assert_eq!(
            (part["output"].as_str(), part["offset"].as_u64()),
            (Some("a"), Some(1))
        );
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn only_old_finished_command_folders_are_removed() {
        use std::os::unix::fs::symlink;
        let folder = folder("sweep");
        let (root, outside) = (folder.join("computer"), folder.join("outside"));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::create_dir_all(outside.join("deeper")).unwrap();
        std::fs::write(outside.join("deeper/precious"), "mine").unwrap();
        let now = SystemTime::now();
        let age = |path: &Path, days: u64| {
            File::open(path)
                .unwrap()
                .set_modified(now - Duration::from_secs(days * 24 * 60 * 60))
                .unwrap();
        };
        // A command folder with its files, everything last changed `days` ago.
        let command = |name: &str, days: u64| {
            let job = root.join(name);
            std::fs::create_dir(&job).unwrap();
            for file in ["job.json", "command", "output", "end.json"] {
                std::fs::write(job.join(file), "x").unwrap();
                age(&job.join(file), days);
            }
            age(&job, days);
            job
        };
        let name = |digit: char| digit.to_string().repeat(32);
        let old = command(&name('1'), 31);
        // A link inside an old folder goes with it; what it points at stays.
        symlink(&outside, old.join("link")).unwrap();
        // (The link itself and the folder are as old as the rest.)
        let stamp = rustix::fs::Timespec {
            tv_sec: (now - Duration::from_secs(31 * 24 * 60 * 60))
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_secs() as i64,
            tv_nsec: 0,
        };
        rustix::fs::utimensat(
            rustix::fs::CWD,
            old.join("link"),
            &rustix::fs::Timestamps {
                last_access: stamp,
                last_modification: stamp,
            },
            rustix::fs::AtFlags::SYMLINK_NOFOLLOW,
        )
        .unwrap();
        age(&old, 31);
        let recent = command(&name('2'), 29);
        let running = command(&name('3'), 400);
        // Begun long ago, ended yesterday.
        let long = command(&name('4'), 400);
        age(&long.join("end.json"), 1);
        // Not Lumen's: another name, a file under a job's name, a link under a job's name.
        let other = command("notes", 400);
        let upper = command(&"A".repeat(32), 400);
        let mark = root.join(name('5'));
        std::fs::write(&mark, "").unwrap();
        age(&mark, 400);
        symlink(&outside, root.join(name('6'))).unwrap();
        age(&outside.join("deeper/precious"), 400);
        age(&outside.join("deeper"), 400);
        age(&outside, 400);

        sweep(&root, &HashSet::from([name('3')]), now);

        assert!(!old.exists());
        for kept in [&recent, &running, &long, &other, &upper, &mark] {
            assert!(kept.exists(), "{}", kept.display());
        }
        assert!(long.join("output").exists() && running.join("output").exists());
        assert!(
            root.join(name('6'))
                .symlink_metadata()
                .unwrap()
                .is_symlink()
        );
        assert_eq!(
            std::fs::read_to_string(outside.join("deeper/precious")).unwrap(),
            "mine"
        );
        // A missing root is nothing to do.
        sweep(&folder.join("none"), &HashSet::new(), now);
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_login_shell_is_only_one_that_understands_the_start() {
        assert_eq!(login_shell(None), Path::new("/bin/bash"));
        assert_eq!(
            login_shell(Some("/bin/bash".into())),
            Path::new("/bin/bash")
        );
        assert_eq!(
            login_shell(Some("/usr/bin/nologin".into())),
            Path::new("/bin/bash")
        );
        assert_eq!(login_shell(Some("fish".into())), Path::new("/bin/bash"));
        assert!(valid(&"0af".repeat(32)[..32]));
        assert!(!valid("../x"));
        assert!(!valid(&"A".repeat(32)));
    }
}
