//! Record a single source selected through the desktop portal. The controller owns stdin.
#[path = "recording/portal.rs"]
mod portal;
#[path = "recording/region.rs"]
mod region;
use portal::{Portal, Result};
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, Read};
use std::os::fd::OwnedFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitCode, Stdio};
use std::sync::mpsc;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::time::{Duration, Instant};

const ENCODER: &str = "/usr/bin/gst-launch-1.0";
const PROBE: &str = "/usr/bin/ffprobe";

fn available(region: bool) -> bool {
    Path::new(ENCODER).is_file()
        && Path::new(PROBE).is_file()
        && [
            "pipewiresrc",
            "queue",
            "videoconvert",
            "vp8enc",
            "webmmux",
            "fdsink",
        ]
        .into_iter()
        .chain(["videocrop", "pngenc"].into_iter().filter(|_| region))
        .all(|name| {
            Command::new("/usr/bin/gst-inspect-1.0")
                .args(["--exists", name])
                .status()
                .is_ok_and(|s| s.success())
        })
}

struct Pending(PathBuf);
impl Drop for Pending {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
impl Pending {
    fn new(dest: &Path) -> Result<(Self, File)> {
        let folder = dest.parent().ok_or("missing destination")?;
        fs::create_dir_all(folder)?;
        let mut random = [0; 16];
        File::open("/dev/urandom")?.read_exact(&mut random)?;
        let path = folder.join(format!(".lumen-{:032x}.webm", u128::from_ne_bytes(random)));
        let file = OpenOptions::new()
            .create_new(true)
            .read(true)
            .write(true)
            .mode(0o600)
            .open(&path)?;
        Ok((Self(path), file))
    }

    fn publish(&self, file: &File, dest: &Path) -> Result<()> {
        file.sync_all()?;
        let result = Command::new(PROBE)
            .args([
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-read_intervals",
                "%+#1",
                "-show_entries",
                "packet=size",
                "-of",
                "csv=p=0",
            ])
            .arg(&self.0)
            .stdin(Stdio::null())
            .output()?;
        if !result.status.success()
            || !String::from_utf8_lossy(&result.stdout)
                .trim()
                .parse::<u64>()
                .is_ok_and(|n| n > 0)
        {
            return Err("no readable video packet".into());
        }
        rustix::fs::renameat_with(
            rustix::fs::CWD,
            &self.0,
            rustix::fs::CWD,
            dest,
            rustix::fs::RenameFlags::NOREPLACE,
        )?;
        Ok(())
    }
}

struct Encoder(Child);
impl Drop for Encoder {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn pipeline(remote: OwnedFd, node: u32, file: &File) -> Result<Command> {
    let mut cmd = Command::new("/usr/bin/setpriv");
    cmd.args([
        "--pdeathsig",
        "TERM",
        "--",
        ENCODER,
        "-eq",
        "pipewiresrc",
        "fd=0",
        &format!("path={node}"),
    ])
    .stdin(Stdio::from(remote))
    .stdout(Stdio::from(file.try_clone()?));
    Ok(cmd)
}

fn encoder(remote: OwnedFd, node: u32, file: &File, crop: Option<region::Crop>) -> Result<Encoder> {
    let mut cmd = pipeline(remote, node, file)?;
    cmd.args(["!", "queue"]);
    if let Some(crop) = crop {
        crop.add_filters(&mut cmd);
    }
    cmd.args([
        "!",
        "videoconvert",
        "!",
        "video/x-raw,format=I420",
        "!",
        "vp8enc",
        "deadline=1",
        "cpu-used=8",
        "threads=4",
        "target-bitrate=4000000",
        "!",
        "webmmux",
        "!",
        "fdsink",
        "fd=1",
    ]);
    Ok(Encoder(cmd.spawn()?))
}

fn crop_command(line: &str) -> Option<[u32; 4]> {
    let mut fields = line.split_whitespace();
    if fields.next()? != "crop" {
        return None;
    }
    let mut rect = [0; 4];
    for value in &mut rect {
        *value = fields.next()?.parse().ok()?;
    }
    fields.next().is_none().then_some(rect)
}

fn record(kind: u32, region: bool, destination: &Path) -> Result<()> {
    let stop = Arc::new(AtomicBool::new(false));
    let input = stop.clone();
    let (tx, selection) = mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let mut stdin = io::stdin().lock();
        if region {
            let mut line = String::new();
            if (&mut stdin).take(80).read_line(&mut line).is_ok()
                && line.ends_with('\n')
                && let Some(rect) = crop_command(&line)
                && tx.send(rect).is_ok()
            {
                let _ = stdin.read(&mut [0u8]);
            }
        } else {
            let _ = stdin.read(&mut [0u8]);
        }
        input.store(true, Ordering::Release);
    });
    let portal = Portal::connect()?;
    let Some(node) = portal.select(kind, &stop)? else {
        println!("cancelled");
        return Ok(());
    };
    let crop = if region {
        let Some(crop) = region::choose(&portal, node, &stop, &selection)? else {
            println!("cancelled");
            return Ok(());
        };
        Some(crop)
    } else {
        None
    };
    if stop.load(Ordering::Acquire) || portal.closed.load(Ordering::Acquire) {
        println!("cancelled");
        return Ok(());
    }
    let remote = portal.remote()?;
    let (pending, file) = Pending::new(destination)?;
    let mut enc = encoder(remote, node, &file, crop)?;
    let mut stopping = None;
    let mut announced = false;
    loop {
        if let Some(status) = enc.0.try_wait()? {
            if !status.success() {
                return Err("encoder failed".into());
            }
            break;
        }
        if !announced && file.metadata()?.len() > 0 {
            announced = true;
            println!("recording");
        }
        if stopping.is_none()
            && (stop.load(Ordering::Acquire) || portal.closed.load(Ordering::Acquire))
        {
            // gst-launch -e flushes the muxer on SIGINT before it exits.
            let _ = rustix::process::kill_process(
                rustix::process::Pid::from_child(&enc.0),
                rustix::process::Signal::INT,
            );
            stopping = Some(Instant::now());
        }
        if stopping.is_some_and(|t| t.elapsed() > Duration::from_secs(10)) {
            return Err("encoder did not finish".into());
        }
        portal.poll()?;
    }
    drop(portal);
    pending.publish(&file, destination)?;
    println!("saved");
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 1 && (args[0] == "--available" || args[0] == "--available-region") {
        return ExitCode::from(u8::from(!available(args[0] == "--available-region")));
    }
    if let [source, dest] = args.as_slice() {
        let kind = match source.to_str() {
            Some("--screen" | "--region") => 1,
            Some("--window") => 2,
            _ => return ExitCode::from(2),
        };
        if !Path::new(dest).is_absolute() {
            return ExitCode::from(2);
        }
        let region = source == "--region";
        if !available(region) {
            return ExitCode::from(3);
        }
        return match record(kind, region, Path::new(dest)) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("{e}");
                ExitCode::FAILURE
            }
        };
    }
    ExitCode::from(2)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn unreadable_or_empty_video_never_replaces_an_existing_file() {
        let folder = std::env::temp_dir().join(format!("lumen-record-test-{}", std::process::id()));
        fs::create_dir(&folder).unwrap();
        let dest = folder.join("original.webm");
        fs::write(&dest, b"keep").unwrap();
        let temp;
        {
            let (pending, mut file) = Pending::new(&dest).unwrap();
            temp = pending.0.clone();
            assert_eq!(file.metadata().unwrap().permissions().mode() & 0o777, 0o600);
            file.write_all(b"not a video").unwrap();
            assert!(pending.publish(&file, &dest).is_err());
        }
        assert!(!temp.exists());
        assert_eq!(fs::read(&dest).unwrap(), b"keep");
        fs::remove_file(dest).unwrap();
        fs::remove_dir(folder).unwrap();
    }
}
