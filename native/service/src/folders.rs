//! Local directory grants for a paired desktop. Only the interactive chooser can add one.
use crate::seat;
use rusqlite::{Connection, OptionalExtension, params};
use rustix::fs::{CWD, Dir, FileType, Mode, OFlags, ResolveFlags, openat2};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Component, Path};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const DENIED: &str = "Ordnerfreigabe am Rechner prüfen.";
const FLAGS: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::CLOEXEC);
type Result<T> = std::result::Result<T, String>;

pub(crate) fn scope(own: &seat::Own) -> Result<String> {
    let link = seat::link(own).ok_or(DENIED)?;
    let mut hash = Sha256::new();
    for field in [&link.server, &link.device, &link.token] {
        hash.update(field.as_bytes());
        hash.update([0]);
    }
    Ok(hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

pub(crate) fn store(own: &seat::Own) -> Result<Connection> {
    let root = own.config.as_deref().ok_or(DENIED)?;
    crate::private(root, crate::sys::uid())?;
    let path = root.join("folder-grants.sqlite3");
    OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(&path)
        .map_err(|_| DENIED)?;
    let db = Connection::open_with_flags(
        path,
        rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE | rusqlite::OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| DENIED)?;
    db.busy_timeout(Duration::from_secs(2))
        .map_err(|_| DENIED)?;
    db.execute_batch("CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY, scope TEXT NOT NULL, path TEXT NOT NULL, identity BLOB NOT NULL, UNIQUE(scope,path))").map_err(|_| DENIED)?;
    Ok(db)
}

pub(crate) fn open_root(path: &Path) -> Result<OwnedFd> {
    if !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(DENIED.into());
    }
    openat2(CWD, path, FLAGS, Mode::empty(), ResolveFlags::NO_SYMLINKS).map_err(|_| DENIED.into())
}

pub(crate) fn identity(fd: &OwnedFd) -> Result<Vec<u8>> {
    crate::sys::folder_identity(fd)
        .map_err(|_| "Das Dateisystem liefert keine dauerhafte Ordnerkennung.".into())
}

fn roots(db: &Connection, scope: &str, local: bool) -> Result<Value> {
    let mut stmt = db
        .prepare("SELECT id,path,identity FROM grants WHERE scope=? ORDER BY path")
        .map_err(|_| DENIED)?;
    let rows = stmt
        .query_map([scope], |row| {
            let id: String = row.get(0)?;
            let path: String = row.get(1)?;
            let label = Path::new(&path)
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("/");
            Ok(if local {
                Some(json!({"id":id,"path":path}))
            } else {
                let key: Vec<u8> = row.get(2)?;
                open_root(Path::new(&path))
                    .and_then(|fd| identity(&fd))
                    .ok()
                    .filter(|found| found == &key)
                    .map(|_| json!({"id":id,"name":label}))
            })
        })
        .map_err(|_| DENIED)?;
    let roots: rusqlite::Result<Vec<Option<Value>>> = rows.collect();
    Ok(json!(
        roots
            .map_err(|_| DENIED)?
            .into_iter()
            .flatten()
            .collect::<Vec<_>>()
    ))
}

fn grant(db: &Connection, scope: &str, path: &str, key: Vec<u8>) -> Result<()> {
    if identity(&open_root(Path::new(path))?)? != key {
        return Err(DENIED.into());
    }
    let mut id = [0u8; 16];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut id))
        .map_err(|_| DENIED)?;
    let id = id.iter().map(|b| format!("{b:02x}")).collect::<String>();
    db.execute("INSERT INTO grants VALUES(?1,?2,?3,?4) ON CONFLICT(scope,path) DO UPDATE SET id=excluded.id,identity=excluded.identity WHERE grants.identity!=excluded.identity", params![id,scope,path,key]).map_err(|_| DENIED)?;
    Ok(())
}

fn listing(db: &Connection, scope: &str, id: &str, relative: &str, limit: usize) -> Result<Value> {
    let path = Path::new(relative);
    if path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(DENIED.into());
    }
    let saved = || {
        db.query_row(
            "SELECT path,identity FROM grants WHERE id=?1 AND scope=?2",
            [id, scope],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, Vec<u8>>(1)?)),
        )
        .optional()
        .map_err(|_| DENIED)?
        .ok_or(DENIED)
    };
    let (name, key) = saved()?;
    let root = open_root(Path::new(&name))?;
    if identity(&root)? != key {
        return Err(DENIED.into());
    }
    let open = || {
        openat2(
            &root,
            if relative.is_empty() { "." } else { relative },
            FLAGS,
            Mode::empty(),
            ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_XDEV,
        )
        .map_err(|_| DENIED)
    };
    let dir = open()?;
    let subkey = identity(&dir)?;
    let mut entries = Vec::new();
    let mut bytes = json!({"entries":[],"truncated":false}).to_string().len();
    let mut truncated = false;
    for entry in Dir::read_from(&dir).map_err(|_| DENIED)? {
        let entry = entry.map_err(|_| DENIED)?;
        let name = entry.file_name();
        if matches!(name.to_bytes(), b"." | b"..") {
            continue;
        }
        let kind = match entry.file_type() {
            FileType::Directory => "directory",
            FileType::RegularFile => "file",
            FileType::Symlink => "link",
            _ => "other",
        };
        let item = json!({"name":name.to_string_lossy(),"type":kind});
        bytes += item.to_string().len() + 1;
        if bytes > limit {
            truncated = true;
            break;
        }
        entries.push(item);
    }
    if saved()?.1 != key
        || identity(&open_root(Path::new(&name))?)? != key
        || identity(&open()?)? != subkey
    {
        return Err(DENIED.into());
    }
    entries.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
    Ok(json!({"entries":entries,"truncated":truncated}))
}

pub async fn answer(request: Value) -> Value {
    // A slow mount must not hold up the service or occupy every blocking worker. A file's text takes
    // longer than a listing: it has slots of its own and waits for one within its own time.
    static READS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    static TEXTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let deadline = Instant::now() + crate::folder_read::TIME;
    let slot = if request["op"] == "folders.read" {
        tokio::time::timeout(crate::folder_read::TIME, TEXTS.acquire())
            .await
            .ok()
            .and_then(std::result::Result::ok)
    } else {
        READS.try_acquire().ok()
    };
    let Some(slot) = slot else {
        return json!({"error":"busy"});
    };
    tokio::task::spawn_blocking(move || {
        let _slot = slot;
        read(&request, deadline).unwrap_or_else(|error| json!({"error":error}))
    })
    .await
    .unwrap_or_else(|_| json!({"error":"unavailable"}))
}

/// The most bytes the answer may take, as the request names it.
fn size(request: &Value, least: u64) -> Result<u64> {
    request
        .get("limit")
        .and_then(Value::as_u64)
        .filter(|n| (least..=crate::MAX_INPUT).contains(n))
        .ok_or_else(|| DENIED.into())
}

/// The socket can report existing grants, list a directory and read a file's text. It cannot issue a
/// grant.
fn read(request: &Value, deadline: Instant) -> Result<Value> {
    let own = seat::Own::process();
    if !seat::proof_ok(
        &own,
        request.get("proof").and_then(Value::as_str).unwrap_or(""),
    ) {
        return Err(DENIED.into());
    }
    let link = seat::link(&own).ok_or(DENIED)?;
    if request.get("device").and_then(Value::as_str) != Some(&link.device)
        || request.get("server").and_then(Value::as_str) != Some(&link.server)
    {
        return Err(DENIED.into());
    }
    let bound = scope(&own)?;
    let db = store(&own)?;
    let result = match request["op"].as_str().ok_or(DENIED)? {
        "folders.inventory" => {
            json!({"folder_listing":true,"computer_effects":crate::computer_command::available()})
        }
        "effects.preview" if crate::computer_command::available() => {
            let s: crate::computer_files::Selection =
                serde_json::from_value(request["selection"].clone()).map_err(|_| DENIED)?;
            crate::computer_files::material(&db, &bound, &s, &own)?.preview
        }
        "folders.read" => {
            let text = |key: &str| request.get(key).and_then(Value::as_str).ok_or(DENIED);
            let offset = request
                .get("offset")
                .and_then(Value::as_u64)
                .ok_or(DENIED)?;
            let limit = size(request, crate::folder_read::LEAST)?;
            crate::folder_read::answer(
                &db,
                &bound,
                &own,
                text("grant")?,
                text("relative")?,
                offset,
                limit,
                deadline,
            )?
        }
        "folders.list" => {
            let relative = request
                .get("relative")
                .and_then(Value::as_str)
                .ok_or(DENIED)?;
            let limit = size(request, 1)?;
            match &request["grant"] {
                Value::Null if relative.is_empty() => {
                    let tx = db.unchecked_transaction().map_err(|_| DENIED)?;
                    let snapshot = roots(&tx, &bound, false)?;
                    let mut folders = serde_json::Map::new();
                    for root in snapshot.as_array().ok_or(DENIED)? {
                        folders.insert(
                            root["id"].as_str().ok_or(DENIED)?.to_string(),
                            root["name"].clone(),
                        );
                    }
                    let answer = json!({"folders":folders});
                    if answer.to_string().len() > limit as usize {
                        return Err("Zu viele freigegebene Ordner für einen Abruf.".into());
                    }
                    tx.commit().map_err(|_| DENIED)?;
                    answer
                }
                Value::String(id) => listing(&db, &bound, id, relative, limit as usize)?,
                _ => return Err(DENIED.into()),
            }
        }
        _ => return Err(DENIED.into()),
    };
    if scope(&own)? != bound {
        return Err(DENIED.into());
    }
    Ok(result)
}

/// The packaged Qt child owns the selection and confirmation. There is no path argument to this command.
pub fn settings() -> Result<()> {
    let own = seat::Own::process();
    let bound = scope(&own)?;
    let db = store(&own)?;
    let mut selected = None;
    chooser("folder_grant_dialog.py", roots(&db, &bound, true)?, |req| {
        if scope(&own)? != bound {
            return Err(DENIED.into());
        }
        Ok(match req["op"].as_str() {
            Some("select") => {
                let path = req["path"].as_str().ok_or(DENIED)?;
                selected = None;
                match open_root(Path::new(path)).and_then(|fd| identity(&fd)) {
                    Ok(key) => {
                        selected = Some((path.to_owned(), key));
                        json!({"ok":true})
                    }
                    Err(message) => json!({"error":message}),
                }
            }
            Some("confirm") => {
                let (path, key) = selected.take().ok_or(DENIED)?;
                grant(&db, &bound, &path, key)?;
                roots(&db, &bound, true)?
            }
            Some("revoke") => {
                db.execute(
                    "DELETE FROM grants WHERE scope=?1 AND id=?2",
                    params![bound, req["id"].as_str().ok_or(DENIED)?],
                )
                .map_err(|_| DENIED)?;
                roots(&db, &bound, true)?
            }
            _ => return Err(DENIED.into()),
        })
    })
}

/// A packaged local chooser and the store it asks, through the child's own pipes: the child gets
/// `first`, and one answer for each request line it writes.
pub(crate) fn chooser(
    script: &str,
    first: Value,
    mut answer: impl FnMut(&Value) -> Result<Value>,
) -> Result<()> {
    use std::io::{BufRead, BufReader};
    let exe = std::env::current_exe().map_err(|_| DENIED)?;
    let prefix = exe.parent().and_then(Path::parent).ok_or(DENIED)?;
    let files = if prefix == Path::new("/usr") {
        prefix.join("share/lumen/files")
    } else {
        prefix.join("files")
    };
    let mut child = Command::new(exe.with_file_name("lumen-python"))
        .arg(files.join(script))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|_| DENIED)?;
    let mut send = child.stdin.take().ok_or(DENIED)?;
    let mut input = BufReader::new(child.stdout.take().ok_or(DENIED)?);
    let result = (|| -> Result<()> {
        writeln!(send, "{first}").map_err(|_| DENIED)?;
        for line in (&mut input).lines() {
            let request: Value =
                serde_json::from_str(&line.map_err(|_| DENIED)?).map_err(|_| DENIED)?;
            writeln!(send, "{}", answer(&request)?).map_err(|_| DENIED)?;
        }
        Ok(())
    })();
    drop(send);
    if result.is_err() {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| DENIED)?;
    result?;
    if !status.success() {
        return Err(DENIED.into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::Permissions;
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt, symlink};

    /// The actual filesystem identity is tested on a mounted test volume, not an overlay root.
    #[test]
    #[ignore = "requires a persistent test filesystem; set LUMEN_TEST_FOLDER_VOLUME"]
    fn walks_one_level_within_a_live_grant() {
        let test_root =
            std::env::var_os("LUMEN_TEST_FOLDER_VOLUME").expect("dedicated test directory");
        let dir = Path::new(&test_root).join(format!("folder-grant-{}", std::process::id()));
        std::fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let own = seat::Own {
            config: Some(dir.clone()),
            proof: None,
        };
        let db = store(&own).unwrap();
        let chosen = dir.join("Unterlagen");
        std::fs::create_dir_all(chosen.join("2025")).unwrap();
        std::fs::write(chosen.join("2025/vertrag"), "PRIVATE-CONTENTS").unwrap();
        std::fs::write(chosen.join(".hidden"), "PRIVATE-CONTENTS").unwrap();
        symlink(&dir, chosen.join("link")).unwrap();
        assert_eq!(roots(&db, "A", false).unwrap(), json!([]));
        let key = identity(&open_root(&chosen).unwrap()).unwrap();
        grant(&db, "A", chosen.to_str().unwrap(), key).unwrap();
        let choices = roots(&db, "A", false).unwrap();
        let id = choices[0]["id"].as_str().unwrap();
        assert_eq!(choices[0]["name"], "Unterlagen");
        assert!(!choices.to_string().contains(dir.to_str().unwrap()));
        assert_eq!(
            listing(&db, "A", id, "", 1024).unwrap(),
            json!({"entries":[{"name":".hidden","type":"file"},{"name":"2025","type":"directory"},{"name":"link","type":"link"}],"truncated":false})
        );
        assert_eq!(
            listing(&db, "A", id, "2025", 1024).unwrap(),
            json!({"entries":[{"name":"vertrag","type":"file"}],"truncated":false})
        );
        assert_eq!(listing(&db, "A", id, "", 32).unwrap()["truncated"], true);
        for path in ["..", "2025/../2025", "/etc", "link", ".hidden"] {
            assert!(listing(&db, "A", id, path, 1024).is_err(), "{path}");
        }
        assert!(listing(&db, "B", id, "", 1024).is_err());
        assert!(listing(&db, "A", "unknown", "", 1024).is_err());
        std::fs::rename(&chosen, dir.join("old")).unwrap();
        std::fs::create_dir(&chosen).unwrap();
        assert!(listing(&db, "A", id, "", 1024).is_err());
        assert_eq!(roots(&db, "A", false).unwrap(), json!([]));
        std::fs::remove_dir(&chosen).unwrap();
        symlink(dir.join("old"), &chosen).unwrap();
        assert!(listing(&db, "A", id, "", 1024).is_err());
        std::fs::remove_file(&chosen).unwrap();
        std::fs::rename(dir.join("old"), &chosen).unwrap();
        db.execute("DELETE FROM grants WHERE id=?", [id]).unwrap();
        assert!(listing(&db, "A", id, "", 1024).is_err());
        drop(db);
        std::fs::remove_dir_all(dir).unwrap();
    }

    /// What a conversation may take as one file: everything below a live grant, hidden entries too,
    /// and nothing of Lumen's own folders.
    #[test]
    #[ignore = "requires a persistent test filesystem; set LUMEN_TEST_FOLDER_VOLUME"]
    fn a_conversation_takes_one_file_below_a_live_grant() {
        use crate::computer_files::{Refused, shared, still};
        let test_root =
            std::env::var_os("LUMEN_TEST_FOLDER_VOLUME").expect("dedicated test directory");
        let dir = Path::new(&test_root).join(format!("folder-file-{}", std::process::id()));
        std::fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let chosen = dir.join("Unterlagen");
        std::fs::create_dir_all(chosen.join(".ssh")).unwrap();
        std::fs::create_dir_all(chosen.join("lumen-server")).unwrap();
        std::fs::set_permissions(chosen.join("lumen-server"), Permissions::from_mode(0o700))
            .unwrap();
        let own = seat::Own {
            config: Some(chosen.join("lumen-server")),
            proof: None,
        };
        let db = store(&own).unwrap();
        std::fs::write(chosen.join("lumen-server/connection.json"), "KEY").unwrap();
        std::fs::write(chosen.join("zahl.txt"), "4711").unwrap();
        std::fs::write(chosen.join(".env"), "HIDDEN").unwrap();
        std::fs::write(chosen.join(".ssh/id"), "HIDDEN").unwrap();
        std::fs::write(chosen.join("twice"), "x").unwrap();
        std::fs::hard_link(chosen.join("twice"), chosen.join("again")).unwrap();
        symlink(chosen.join("zahl.txt"), chosen.join("link")).unwrap();
        symlink(&chosen, chosen.join("round")).unwrap();
        rustix::fs::mknodat(
            CWD,
            chosen.join("pipe"),
            FileType::Fifo,
            Mode::RUSR | Mode::WUSR,
            0,
        )
        .unwrap();
        let big = File::create(chosen.join("big")).unwrap();
        big.set_len(crate::MAX_INPUT + 1).unwrap();
        let key = identity(&open_root(&chosen).unwrap()).unwrap();
        grant(&db, "A", chosen.to_str().unwrap(), key.clone()).unwrap();
        let id = roots(&db, "A", false).unwrap()[0]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let take = |scope: &str, relative: &str| shared(&db, scope, &id, relative, &own);
        for (name, content) in [
            ("zahl.txt", "4711"),
            (".env", "HIDDEN"),
            (".ssh/id", "HIDDEN"),
        ] {
            let (bytes, found) = take("A", name).unwrap();
            assert_eq!(
                (bytes.as_slice(), &found),
                (content.as_bytes(), &key),
                "{name}"
            );
        }
        for name in [
            "",
            ".",
            "..",
            "../Unterlagen/zahl.txt",
            ".ssh/../zahl.txt",
            "/etc/hostname",
            "missing",
            ".ssh",
            "link",
            "round/zahl.txt",
            "twice",
            "again",
            "pipe",
            "lumen-server/connection.json",
        ] {
            assert_eq!(take("A", name).unwrap_err(), Refused::Denied, "{name}");
        }
        assert_eq!(take("A", "big").unwrap_err(), Refused::TooLarge);
        assert_eq!(take("B", "zahl.txt").unwrap_err(), Refused::Denied);
        assert!(still(&db, "A", &id, &key));
        assert!(!still(&db, "B", &id, &key));
        std::fs::rename(&chosen, dir.join("old")).unwrap();
        std::fs::create_dir(&chosen).unwrap();
        std::fs::write(chosen.join("zahl.txt"), "OTHER").unwrap();
        assert_eq!(take("A", "zahl.txt").unwrap_err(), Refused::Denied);
        assert!(!still(&db, "A", &id, &key));
        std::fs::remove_dir_all(&chosen).unwrap();
        std::fs::rename(dir.join("old"), &chosen).unwrap();
        assert!(still(&db, "A", &id, &key));
        db.execute("DELETE FROM grants WHERE id=?", [&id]).unwrap();
        assert_eq!(take("A", "zahl.txt").unwrap_err(), Refused::Denied);
        assert!(!still(&db, "A", &id, &key));
        drop(db);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn socket_can_neither_grant_nor_expand_sharing() {
        let mut memory = crate::memory::Memory::new();
        for op in [
            "folders.add",
            "folders.grant",
            "folders.select",
            "folders.confirm",
            "folders.revoke",
        ] {
            let (answer, _) =
                crate::respond(&mut memory, "test", Some(json!({"v":1,"op":op,"path":"/"})));
            assert_eq!(answer["error"], "unknown_op");
        }
        for op in ["folders.inventory", "folders.list", "folders.read"] {
            let refused = read(&json!({"v":1,"op":op}), Instant::now()).unwrap_err();
            assert_eq!(refused, DENIED);
        }
    }
}
