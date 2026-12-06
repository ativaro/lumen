//! This worker is exec'd inside a fresh, bounded systemd scope. It has no device API.
//! Only sealed files and a script are passed to the inner mount namespace.
use rustix::fs::{MemfdFlags, SealFlags, fcntl_add_seals, memfd_create};
use rustix::io::{FdFlags, fcntl_setfd};
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::{self, Read, Seek, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
use std::os::unix::process::CommandExt;
use std::path::{Component, Path};
use std::process::{Command, Stdio};

pub const OUTPUT_CHARS: usize = 16_000;
pub const OUTPUT_BYTES: usize = OUTPUT_CHARS * 4;
pub const MEMORY_BYTES: u64 = 1 << 30;
pub const PROCESSES: u64 = 256;
const SCRIPT_BYTES: usize = 16_000;
const INPUT_BYTES: usize = crate::MAX_INPUT as usize;
const BINS: &[&str] = &["bash", "cat", "wc", "head", "ls", "sort", "sleep", "true"];
const LIBS: &[&str] = &[
    "libc.so.6",
    "libreadline.so.8",
    "libncursesw.so.6",
    "libcap.so.2",
];

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Input {
    pub name: String,
    pub data: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Script {
    pub command: String,
    pub inputs: Vec<Input>,
}

/// The child accepts a bounded JSON message including the base64-encoded inputs.
/// Check its exact wire size while preparing the decision, before reserving a start.
pub(crate) fn fits(command: &str, files: &[(String, Vec<u8>)]) -> bool {
    let empty = Script {
        command: command.to_owned(),
        inputs: files
            .iter()
            .map(|(name, _)| Input {
                name: name.clone(),
                data: String::new(),
            })
            .collect(),
    };
    let encoded: usize = files
        .iter()
        .map(|(_, bytes)| bytes.len().div_ceil(3) * 4)
        .sum();
    serde_json::to_vec(&empty).is_ok_and(|json| json.len() + encoded <= INPUT_BYTES)
}

fn denied() -> io::Error {
    io::Error::other("Die abgesicherte Befehlsumgebung ist nicht verfügbar.")
}
fn trusted_path(path: &Path) -> io::Result<()> {
    let real = fs::canonicalize(path)?;
    if !real.starts_with("/usr") && !real.starts_with("/lib64") {
        return Err(denied());
    }
    for ancestor in real.ancestors() {
        let meta = fs::symlink_metadata(ancestor)?;
        if meta.uid() != 0 || meta.mode() & 0o022 != 0 {
            return Err(denied());
        }
    }
    if !fs::metadata(real)?.is_file() {
        return Err(denied());
    }
    Ok(())
}
pub(crate) fn available() -> bool {
    ["/usr/bin/bwrap", "/usr/bin/systemd-run"]
        .iter()
        .all(|path| trusted_path(Path::new(path)).is_ok())
        && Path::new("/sys/fs/cgroup/cgroup.controllers").is_file()
}

fn bounded(cgroup: &Path, setting: &str, maximum: u64, zero: bool) -> io::Result<()> {
    let value = fs::read_to_string(cgroup.join(setting))?;
    if value
        .trim()
        .parse::<u64>()
        .is_ok_and(|v| v <= maximum && (v > 0 || zero))
    {
        Ok(())
    } else {
        Err(denied())
    }
}
fn verify_scope(id: &str) -> io::Result<()> {
    if id.len() != 36 || !id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
        return Err(denied());
    }
    let tree = fs::read_to_string("/proc/self/cgroup")?;
    let path = Path::new(tree.trim().strip_prefix("0::/").ok_or_else(denied)?);
    if path.file_name().and_then(|s| s.to_str()) != Some(&format!("lumen-action-{id}.scope"))
        || !path.components().all(|c| matches!(c, Component::Normal(_)))
    {
        return Err(denied());
    }
    let group = Path::new("/sys/fs/cgroup").join(path);
    bounded(&group, "pids.max", PROCESSES, false)?;
    bounded(&group, "memory.max", MEMORY_BYTES, false)?;
    bounded(&group, "memory.swap.max", 0, true)
}
pub(crate) fn sealed(contents: &[u8]) -> io::Result<File> {
    let mut file = File::from(memfd_create(
        "lumen-input",
        MemfdFlags::CLOEXEC | MemfdFlags::ALLOW_SEALING,
    )?);
    file.write_all(contents)?;
    file.rewind()?;
    fcntl_add_seals(
        &file,
        SealFlags::WRITE | SealFlags::GROW | SealFlags::SHRINK | SealFlags::SEAL,
    )?;
    Ok(file)
}

pub fn worker(id: &str) -> io::Result<()> {
    use base64::Engine;
    verify_scope(id)?;
    let mut bytes = Vec::new();
    io::stdin()
        .take(crate::MAX_INPUT + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() > INPUT_BYTES {
        return Err(denied());
    }
    let script: Script = serde_json::from_slice(&bytes).map_err(|_| denied())?;
    if script.command.is_empty()
        || script.command.contains('\0')
        || script.command.len() > SCRIPT_BYTES
    {
        return Err(denied());
    }
    trusted_path(Path::new("/usr/bin/bwrap"))?;
    let mut cmd = Command::new("/usr/bin/bwrap");
    cmd.env_clear().args([
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--dir",
        "/usr/bin",
        "--dir",
        "/usr/lib",
        "--dir",
        "/lib64",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "268435456",
        "--tmpfs",
        "/tmp",
        "--size",
        "268435456",
        "--tmpfs",
        "/work",
        "--chdir",
        "/work",
        "--setenv",
        "PATH",
        "/usr/bin",
        "--setenv",
        "HOME",
        "/tmp",
    ]);
    for (dir, list) in [
        ("/usr/bin", BINS),
        ("/usr/lib", LIBS),
        ("/lib64", &["ld-linux-x86-64.so.2"][..]),
    ] {
        for name in list {
            let path = Path::new(dir).join(name);
            trusted_path(&path)?;
            cmd.arg("--ro-bind").arg(&path).arg(&path);
        }
    }
    let mut files = Vec::new();
    let mut names = std::collections::BTreeSet::new();
    for input in script.inputs {
        let name = Path::new(&input.name);
        if name.file_name().and_then(|v| v.to_str()) != Some(&input.name)
            || input.name.is_empty()
            || input.name.starts_with('.')
            || !names.insert(input.name.clone())
        {
            return Err(denied());
        }
        let raw = base64::engine::general_purpose::STANDARD
            .decode(input.data)
            .map_err(|_| denied())?;
        let file = sealed(&raw)?;
        cmd.arg("--ro-bind-data")
            .arg(file.as_raw_fd().to_string())
            .arg(Path::new("/work").join(name));
        files.push(file);
    }
    // This helper is single-threaded and immediately execs. Only the material listed in
    // the signed-off preview becomes a file of the command. No host path is handed through.
    crate::sys::private_exec_fds()?;
    for file in &files {
        fcntl_setfd(file, FdFlags::empty())?;
    }
    cmd.args([
        "--remount-ro",
        "/",
        "--",
        "/usr/bin/bash",
        "--noprofile",
        "--norc",
        "-s",
    ])
    .stdin(Stdio::from(sealed(script.command.as_bytes())?));
    Err(cmd.exec())
}

#[derive(Default)]
struct Capture {
    stdout: Vec<u8>,
    stderr: Vec<u8>,
    truncated: bool,
}
fn drain(mut pipe: impl Read, capture: &std::sync::Mutex<Capture>, stderr: bool) -> io::Result<()> {
    let mut buf = [0; 4096];
    loop {
        let n = pipe.read(&mut buf)?;
        if n == 0 {
            return Ok(());
        }
        let mut c = capture.lock().map_err(|_| denied())?;
        let remaining = OUTPUT_BYTES - c.stdout.len() - c.stderr.len();
        let take = n.min(remaining);
        if stderr {
            c.stderr.extend_from_slice(&buf[..take]);
        } else {
            c.stdout.extend_from_slice(&buf[..take]);
        }
        c.truncated |= take != n;
    }
}

pub fn run(id: &str, script: &Script) -> io::Result<serde_json::Value> {
    let bytes = serde_json::to_vec(script)?;
    if bytes.len() > INPUT_BYTES {
        return Err(denied());
    }
    trusted_path(Path::new("/usr/bin/systemd-run"))?;
    let mut command = Command::new("/usr/bin/systemd-run");
    command
        .args(["--user", "--scope", "--quiet", "--collect"])
        .arg(format!("--unit=lumen-action-{id}.scope"));
    for p in [
        "RuntimeMaxSec=30s",
        "TimeoutStopSec=2s",
        "TasksMax=256",
        "MemoryMax=1073741824",
        "MemorySwapMax=0",
    ] {
        command.arg("--property").arg(p);
    }
    command
        .arg("--")
        .arg(std::env::current_exe()?)
        .arg("isolated-device-command")
        .arg(id)
        .stdin(Stdio::from(sealed(&bytes)?))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    crate::sys::end_with_parent(&mut command);
    let mut child = command.spawn()?;
    let out = child.stdout.take().ok_or_else(denied)?;
    let err = child.stderr.take().ok_or_else(denied)?;
    let capture = std::sync::Mutex::new(Capture::default());
    let status = std::thread::scope(|scope| -> io::Result<_> {
        let a = scope.spawn(|| drain(out, &capture, false));
        let b = scope.spawn(|| drain(err, &capture, true));
        let status = child.wait()?;
        a.join().map_err(|_| denied())??;
        b.join().map_err(|_| denied())??;
        Ok(status)
    })?;
    let capture = capture.into_inner().map_err(|_| denied())?;
    let out = String::from_utf8_lossy(&capture.stdout);
    let err = String::from_utf8_lossy(&capture.stderr);
    let stdout: String = out.chars().take(OUTPUT_CHARS).collect();
    let stderr: String = err
        .chars()
        .take(OUTPUT_CHARS - stdout.chars().count())
        .collect();
    let truncated = capture.truncated || stdout.len() != out.len() || stderr.len() != err.len();
    let state = if status.success() {
        "completed"
    } else {
        "failed"
    };
    Ok(serde_json::json!({"state":state,"stdout":stdout,"stderr":stderr,"truncated":truncated}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn the_worker_refuses_an_unscoped_process_before_reading_a_script() {
        assert!(worker("00000000-0000-0000-0000-000000000001").is_err());
    }
}
