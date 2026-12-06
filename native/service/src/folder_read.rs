//! The text of one file below a folder grant: Lumen's own document reader (`lumen-document blocks`)
//! on a sealed copy of the file, one section of its text per request.
use crate::{computer_command, computer_files, seat};
use rusqlite::Connection;
use rustix::process::{Pid, Signal, kill_process_group};
use serde_json::{Value, json};
use std::io::{BufRead, BufReader};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{RecvTimeoutError, channel};
use std::time::{Duration, Instant};

/// How long one section may take from its request on; the connector waits 40 s for the answer.
pub(crate) const TIME: Duration = Duration::from_secs(25);
/// The smallest answer that still carries text: its frame and a few signs.
pub(crate) const LEAST: u64 = 128;

/// The reader's format for a file name. The ending chooses and what is unknown counts as text;
/// `None` is a kind that is not read.
fn format(name: &str) -> Option<&'static str> {
    const DOCUMENTS: [&str; 10] = [
        "pdf", "docx", "docm", "xlsx", "xlsm", "pptx", "pptm", "odt", "ods", "odp",
    ];
    const NOT_READ: &str = "doc xls ppt jpg jpeg png gif bmp tif tiff webp avif heic heif jxl ico \
        wav mp3 m4a aac flac ogg oga opus wma mp4 m4v mkv webm mov avi wmv mpg mpeg \
        zip gz tgz bz2 tbz2 xz txz zst 7z rar tar jar iso";
    let ending = Path::new(name)
        .extension()
        .and_then(|ending| ending.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if let Some(known) = DOCUMENTS.iter().find(|known| **known == ending) {
        return Some(known);
    }
    (!NOT_READ.split_whitespace().any(|kind| kind == ending)).then_some("text")
}

/// The bytes a sign takes in the answer's JSON.
fn width(sign: char) -> usize {
    match sign {
        '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
        '\0'..='\u{1f}' => 6,
        _ => sign.len_utf8(),
    }
}

/// A private folder for the reader's pictures, gone with the section.
struct Scratch(PathBuf);

impl Scratch {
    fn new(parent: &Path) -> std::io::Result<Self> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let number = NEXT.fetch_add(1, Ordering::Relaxed);
        let folder = parent.join(format!("read-{}-{number}", std::process::id()));
        std::fs::DirBuilder::new().mode(0o700).create(&folder)?;
        Ok(Self(folder))
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// What the reader's lines give for one section.
#[derive(Default)]
struct Found {
    /// Signs of the file's text up to the end of the section.
    signs: u64,
    text: String,
    /// Text follows the section.
    more: bool,
    /// A page could not be read.
    holes: bool,
    error: Option<String>,
}

/// Takes the reader's lines until the section from `offset` fills `budget` bytes, or until they end.
fn collect(lines: impl BufRead, offset: u64, mut budget: usize) -> Found {
    let mut found = Found::default();
    for line in lines.lines() {
        let Some(row) = line
            .ok()
            .and_then(|line| serde_json::from_str::<Value>(&line).ok())
        else {
            break;
        };
        if let Some(text) = row["text"].as_str() {
            for sign in text.chars() {
                if found.signs >= offset {
                    let Some(rest) = budget.checked_sub(width(sign)) else {
                        found.more = true;
                        return found;
                    };
                    budget = rest;
                    found.text.push(sign);
                }
                found.signs += 1;
            }
        } else if let Some(code) = row["error"].as_str() {
            found.error = Some(code.to_owned());
        } else {
            found.holes |= row.get("unread").is_some();
        }
    }
    found
}

fn unread(reason: &str) -> Value {
    json!({"unread": reason})
}

/// `{text, next_offset, incomplete}`: the file's text from the sign `offset` on, as much as fits
/// into an answer of `limit` bytes; `next_offset` is where the rest begins and `incomplete` says
/// that the reader could not read all of the file. `{unread}` says why a file gave no text at all.
fn section(
    mut reader: Command,
    scratch: &Path,
    name: &str,
    bytes: &[u8],
    offset: u64,
    limit: u64,
    deadline: Instant,
) -> std::io::Result<Value> {
    let Some(format) = format(name) else {
        return Ok(unread("unsupported"));
    };
    let wide = bytes.starts_with(b"\xff\xfe") || bytes.starts_with(b"\xfe\xff");
    if format == "text" && !wide && bytes.contains(&0) {
        return Ok(unread("not_text"));
    }
    let folder = Scratch::new(scratch)?;
    reader
        .args(["blocks", format])
        .arg(&folder.0)
        .current_dir(&folder.0)
        .stdin(Stdio::from(computer_command::sealed(bytes)?))
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        // The reader and the tools it starts end together.
        .process_group(0);
    crate::sys::end_with_parent(&mut reader);
    let Ok(mut child) = reader.spawn() else {
        return Ok(unread("reader_missing"));
    };
    let group = Pid::from_child(&child);
    let (done, ended) = channel::<()>();
    let left = deadline.saturating_duration_since(Instant::now());
    let watch = std::thread::spawn(move || {
        let late = ended.recv_timeout(left) == Err(RecvTimeoutError::Timeout);
        if late {
            let _ = kill_process_group(group, Signal::KILL);
        }
        late
    });
    let frame = json!({"text": "", "next_offset": u64::MAX, "incomplete": false});
    let budget = (limit as usize).saturating_sub(frame.to_string().len());
    let found = match child.stdout.take() {
        Some(lines) => collect(BufReader::new(lines), offset, budget),
        None => Found::default(),
    };
    drop(done);
    let late = watch.join().unwrap_or(true);
    // A full section leaves the reader running; it has not been waited for, so the group is its own.
    let _ = kill_process_group(group, Signal::KILL);
    let status = child.wait()?;
    if found.more {
        return Ok(
            json!({"text": found.text, "next_offset": found.signs, "incomplete": found.holes}),
        );
    }
    let failure = match found.error.as_deref() {
        Some("password_required") => Some("password"),
        Some("parser_unavailable") => Some("reader_missing"),
        Some("resource_limit") => Some("timeout"),
        Some("parse_failed") if format == "text" => Some("not_text"),
        Some(_) => Some("unreadable"),
        None if late => Some("timeout"),
        None => (!status.success()).then_some("unreadable"),
    };
    if found.signs == 0
        && let Some(reason) = failure.or(found.holes.then_some("unreadable"))
    {
        return Ok(unread(reason));
    }
    let incomplete = found.holes || failure.is_some();
    Ok(json!({"text": found.text, "next_offset": null, "incomplete": incomplete}))
}

/// `folders.read`: a section of a file below a live grant. The grant is looked at again once the
/// text is there: a removed or replaced grant gives nothing.
#[allow(clippy::too_many_arguments)]
pub(crate) fn answer(
    db: &Connection,
    scope: &str,
    own: &seat::Own,
    grant: &str,
    relative: &str,
    offset: u64,
    limit: u64,
    deadline: Instant,
) -> Result<Value, String> {
    const DENIED: &str = "Ordnerfreigabe am Rechner prüfen.";
    let (bytes, key) = match computer_files::shared(db, scope, grant, relative, own) {
        Ok(taken) => taken,
        Err(computer_files::Refused::TooLarge) => return Ok(unread("too_large")),
        Err(computer_files::Refused::Denied) => return Err(DENIED.into()),
    };
    let beside = std::env::current_exe()
        .map_err(|_| "unavailable")?
        .with_file_name("lumen-document");
    let runtime = std::env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
    let scratch = Path::new(&runtime).join("lumen");
    let answer = section(
        Command::new(beside),
        &scratch,
        relative,
        &bytes,
        offset,
        limit,
        deadline,
    )
    .map_err(|_| "unavailable")?;
    if !computer_files::still(db, scope, grant, &key) {
        return Err(DENIED.into());
    }
    Ok(answer)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A stand-in reader: a shell script that gets the reader's arguments.
    fn stand_in(script: &str, input: &[u8], offset: u64, limit: u64, seconds: u64) -> Value {
        let mut reader = Command::new("/bin/sh");
        reader.args(["-c", script, "reader"]);
        let deadline = Instant::now() + Duration::from_secs(seconds);
        section(
            reader,
            &std::env::temp_dir(),
            "file.pdf",
            input,
            offset,
            limit,
            deadline,
        )
        .unwrap()
    }

    const ABC: &str = r#"printf '%s\n' '{"info": {"pages": 2}}' '{"text": "abc", "location": {}}'"#;

    #[test]
    fn a_reader_that_stops_keeps_the_text_it_gave() {
        let whole = json!({"text": "abc", "next_offset": null, "incomplete": false});
        assert_eq!(stand_in(ABC, b"", 0, 500, 20), whole);
        let cut = json!({"text": "bc", "next_offset": null, "incomplete": true});
        for end in [
            r#"printf '%s\n' '{"error": "resource_limit", "detail": ""}'; exit 1"#,
            r#"printf '%s\n' '{"unread": 2, "detail": ""}'"#,
            "printf '{\"text\": \"half'; exit 3",
        ] {
            assert_eq!(
                stand_in(&format!("{ABC}; {end}"), b"", 1, 500, 20),
                cut,
                "{end}"
            );
        }
        for (script, reason) in [
            ("exit 3", "unreadable"),
            (
                r#"printf '%s\n' '{"unread": 1, "detail": ""}'"#,
                "unreadable",
            ),
            (
                r#"echo '{"error": "password_required"}'; exit 1"#,
                "password",
            ),
            (
                r#"echo '{"error": "parser_unavailable"}'; exit 1"#,
                "reader_missing",
            ),
        ] {
            assert_eq!(
                stand_in(script, b"", 0, 500, 20),
                unread(reason),
                "{script}"
            );
        }
        assert_eq!(stand_in("sleep 30", b"", 0, 500, 1), unread("timeout"));
    }

    #[test]
    fn the_time_limit_and_a_full_section_end_the_reader_and_its_tools() {
        let note = std::env::temp_dir().join(format!("lumen-read-tool-{}", std::process::id()));
        // A reader with a tool of its own, which holds the output open for as long as it runs.
        let script =
            r#"read -r note; sleep 30 & echo $! > "$note"; printf '{"text": "%0200d"}\n' 0; wait"#;
        let input = format!("{}\n", note.display());
        let frame = json!({"text": "", "next_offset": u64::MAX, "incomplete": false});
        let fits = LEAST as usize - frame.to_string().len();
        assert!(fits >= 6, "{fits}");
        for (limit, seconds, expected) in [
            (
                500,
                1,
                json!({"text": "0".repeat(200), "next_offset": null, "incomplete": true}),
            ),
            (
                LEAST,
                20,
                json!({"text": "0".repeat(fits), "next_offset": fits, "incomplete": false}),
            ),
        ] {
            let started = Instant::now();
            let answer = stand_in(script, input.as_bytes(), 0, limit, seconds);
            assert_eq!(answer, expected);
            assert!(answer.to_string().len() <= limit as usize);
            let tool = std::fs::read_to_string(&note).unwrap();
            let gone = || {
                std::fs::read_to_string(format!("/proc/{}/stat", tool.trim()))
                    .map_or(true, |stat| {
                        stat.rsplit(')').next().unwrap().starts_with(" Z")
                    })
            };
            while !gone() {
                assert!(
                    started.elapsed() < Duration::from_secs(10),
                    "{tool} runs on"
                );
                std::thread::sleep(Duration::from_millis(10));
            }
            assert!(started.elapsed() < Duration::from_secs(10));
        }
        std::fs::remove_file(note).unwrap();
    }

    #[test]
    fn the_ending_chooses_and_a_sign_is_counted_as_the_answer_writes_it() {
        for (name, found) in [
            ("a/Vertrag.PDF", Some("pdf")),
            ("brief.docx", Some("docx")),
            ("notes.md", Some("text")),
            (".env", Some("text")),
            ("Makefile", Some("text")),
            ("old.doc", None),
            ("all.tar.gz", None),
            ("photo.jpeg", None),
        ] {
            assert_eq!(format(name), found, "{name}");
        }
        for sign in (0..0x100)
            .filter_map(char::from_u32)
            .chain(['€', '😀', '\u{2028}'])
        {
            let written = serde_json::to_string(&sign.to_string()).unwrap().len() - 2;
            assert_eq!(width(sign), written, "{sign:?}");
        }
    }
}
