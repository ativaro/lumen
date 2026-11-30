//! Local, unprivileged actions on the exact process selected in Lumen System.
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::process::{
    Pid, PidfdFlags, Signal, geteuid, getpid, getppid, getuid, pidfd_open, pidfd_send_signal,
};
use std::{env, fs, io, path::PathBuf};

fn start_ticks(stat: &[u8]) -> Option<u64> {
    // comm can contain parentheses, newlines and non-UTF-8 bytes.
    let end = stat.iter().rposition(|&byte| byte == b')')?;
    let field = stat[end + 1..]
        .split(|byte| byte.is_ascii_whitespace())
        .filter(|field| !field.is_empty())
        .nth(19)?;
    std::str::from_utf8(field).ok()?.parse().ok()
}

fn same_user(status: &str, uid: u32) -> bool {
    let Some(line) = status.lines().find_map(|line| line.strip_prefix("Uid:")) else {
        return false;
    };
    line.split_whitespace()
        .map(|field| field.parse::<u32>().ok())
        .eq([Some(uid); 4])
}

fn failure(error: io::Error) -> &'static str {
    match error.raw_os_error() {
        Some(libc::ESRCH | libc::ENOENT) => "gone",
        Some(libc::EPERM | libc::EACCES) => "denied",
        _ => "unavailable",
    }
}

fn act(pid: Pid, expected: u64, signal: Signal) -> Result<&'static str, io::Error> {
    let uid = getuid();
    if uid.is_root()
        || uid != geteuid()
        || pid.as_raw_nonzero().get() <= 1
        || pid == getpid()
        || Some(pid) == getppid()
    {
        return Ok("denied");
    }
    // Pin first. If the process exits during verification, the old descriptor
    // cannot deliver a signal to a replacement process with the same PID.
    let fd = pidfd_open(pid, PidfdFlags::empty())?;
    let dir = PathBuf::from(format!("/proc/{}", pid.as_raw_nonzero()));
    if !same_user(
        &String::from_utf8_lossy(&fs::read(dir.join("status"))?),
        uid.as_raw(),
    ) {
        return Ok("denied");
    }
    let actual = start_ticks(&fs::read(dir.join("stat"))?);
    if actual.is_none() {
        return Ok("unavailable");
    }
    if actual != Some(expected) {
        return Ok("gone");
    }
    pidfd_send_signal(&fd, signal)?;
    let mut fds = [PollFd::new(&fd, PollFlags::IN)];
    let timeout = Timespec {
        tv_sec: 2,
        tv_nsec: 0,
    };
    if poll(&mut fds, Some(&timeout))? > 0 && fds[0].revents().contains(PollFlags::IN) {
        Ok("exited")
    } else {
        Ok("pending")
    }
}

fn request(args: &[String]) -> &'static str {
    let [action, pid, ticks] = args else {
        return "invalid";
    };
    let signal = match action.as_str() {
        "--terminate" => Signal::TERM,
        "--force" => Signal::KILL,
        _ => return "invalid",
    };
    let Some(pid) = pid
        .parse::<i32>()
        .ok()
        .filter(|value| *value > 1)
        .and_then(Pid::from_raw)
    else {
        return "invalid";
    };
    let Ok(ticks) = ticks.parse::<u64>() else {
        return "invalid";
    };
    act(pid, ticks, signal).unwrap_or_else(failure)
}

fn main() {
    println!(
        "{}",
        serde_json::json!({"status": request(&env::args().skip(1).collect::<Vec<_>>())})
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_start_time_with_unusual_process_name() {
        let mut stat = b"32 (a )\n\xff) S".to_vec();
        stat.extend_from_slice(b" 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 131072 23");
        assert_eq!(start_ticks(&stat), Some(131072));
        assert_eq!(start_ticks(b"22 (unfinished"), None);
    }

    #[test]
    fn signals_only_the_selected_child_and_reports_its_exit() {
        use std::io::Read;
        use std::os::unix::process::ExitStatusExt;
        use std::process::{Child, Command, Stdio};

        struct TestChild(Child);
        impl Drop for TestChild {
            fn drop(&mut self) {
                let _ = self.0.kill();
                let _ = self.0.wait();
            }
        }

        for ignores_term in [false, true] {
            let script = if ignores_term {
                "trap '' TERM; printf x; exec sleep 60"
            } else {
                "printf x; exec sleep 60"
            };
            let mut child = TestChild(
                Command::new("sh")
                    .args(["-c", script])
                    .stdout(Stdio::piped())
                    .spawn()
                    .unwrap(),
            );
            child
                .0
                .stdout
                .take()
                .unwrap()
                .read_exact(&mut [0; 1])
                .unwrap();
            let pid = Pid::from_child(&child.0);
            let start =
                start_ticks(&fs::read(format!("/proc/{}/stat", child.0.id())).unwrap()).unwrap();
            if getuid().is_root() {
                assert_eq!(act(pid, start, Signal::TERM).unwrap(), "denied");
                continue;
            }
            assert_eq!(act(pid, start + 1, Signal::TERM).unwrap(), "gone");
            assert!(child.0.try_wait().unwrap().is_none());
            let result = act(pid, start, Signal::TERM).unwrap();
            let expected = if ignores_term {
                assert_eq!(result, "pending");
                assert!(child.0.try_wait().unwrap().is_none());
                assert_eq!(act(pid, start, Signal::KILL).unwrap(), "exited");
                libc::SIGKILL
            } else {
                assert_eq!(result, "exited");
                libc::SIGTERM
            };
            assert_eq!(child.0.wait().unwrap().signal(), Some(expected));
        }
    }

    #[test]
    fn requires_all_four_user_ids_and_valid_target() {
        assert!(same_user("Uid:\t1001\t1001\t1001\t1001\n", 1001));
        for other in [
            "Uid: 1001 1002 1001 1001",
            "Uid: 1001",
            "Name: Uid: 1001 1001 1001 1001",
        ] {
            assert!(!same_user(other, 1001));
        }
        for args in [
            ["--force", "-1", "12"],
            ["--force", "1", "12"],
            ["--force", "200", "-1"],
            ["--signal", "2", "9"],
        ] {
            assert_eq!(request(&args.map(String::from)), "invalid");
        }
    }
}
