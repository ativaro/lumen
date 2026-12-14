//! Read-only text history for a retired Desktop engine. No V1 process, credentials,
//! system instructions, tool results or pending actions are imported into V2.
use super::{Engine, Spec};
use rusqlite::{Connection, OpenFlags};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

pub const PREFIX: &str = "v1-";

use std::fs;
use std::os::unix::fs::{DirBuilderExt, MetadataExt};

struct Snapshot(PathBuf);

impl Drop for Snapshot {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn signature(path: &Path) -> Option<(u64, u64, i64, i64)> {
    let m = path.symlink_metadata().ok()?;
    m.is_file()
        .then_some((m.ino(), m.len(), m.ctime(), m.ctime_nsec()))
}

fn open(path: &Path) -> Option<(Connection, Option<Snapshot>)> {
    let name = path.file_name()?.to_str()?;
    if path.with_file_name(format!("{name}-journal")).exists() {
        return None;
    }
    let wal = path.with_file_name(format!("{name}-wal"));
    let main = signature(path)?;
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI;
    let (db, guard) = if wal.try_exists().ok()? {
        // Even mode=ro touches the WAL index. Read a private copy in the
        // service's runtime directory, never open the original sidecars in SQLite.
        let log = signature(&wal)?;
        if main.1.saturating_add(log.1) > 256 * 1024 * 1024 {
            return None;
        }
        let dir = PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR")?)
            .join("lumen")
            .join(crate::engine::random_token().ok()?);
        fs::DirBuilder::new().mode(0o700).create(&dir).ok()?;
        let guard = Snapshot(dir);
        let copy = guard.0.join("history.db");
        fs::copy(path, &copy).ok()?;
        fs::copy(&wal, guard.0.join("history.db-wal")).ok()?;
        if signature(path)? != main || signature(&wal)? != log {
            return None;
        }
        (Connection::open_with_flags(copy, flags).ok()?, Some(guard))
    } else {
        let mut uri = url::Url::from_file_path(path).ok()?;
        uri.set_query(Some("immutable=1&mode=ro"));
        (Connection::open_with_flags(uri.as_str(), flags).ok()?, None)
    };
    db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF;")
        .ok()?;
    Some((db, guard))
}

fn read(path: PathBuf, dir: String, stamp: String, id: Option<String>) -> Option<Vec<Value>> {
    let (db, _snapshot) = open(&path)?;
    // Apply the same account, directory and client boundary for both listing
    // and reopening. A title or an id alone never grants access.
    let mut stmt = db
        .prepare(
            "SELECT id,title,time_updated FROM session
        WHERE directory=?1 AND json_valid(metadata) AND json_extract(metadata,'$.client')='lumen'
        AND json_extract(metadata,'$.lumen_server_binding')=?2
        AND time_archived IS NULL AND (?3 IS NULL OR id=?3)
        ORDER BY time_updated DESC LIMIT 200",
        )
        .ok()?;
    let mut rows = stmt.query(rusqlite::params![dir, stamp, id]).ok()?;
    let mut items = vec![];
    while let Some(row) = rows.next().ok()? {
        let key: String = row.get(0).ok()?;
        if !key.starts_with("ses_") || key.len() > 196 {
            continue;
        }
        let title: String = row.get(1).ok()?;
        let updated: i64 = row.get(2).ok()?;
        items.push(json!({"id":format!("{PREFIX}{key}"),"title":format!("{title} · V1"),"time":{"updated":updated}}));
    }
    let Some(id) = id else { return Some(items) };
    if items.len() != 1 {
        return None;
    }
    let mut messages = vec![];
    let mut size = 0;
    let mut stmt=db.prepare("SELECT m.id,json_extract(m.data,'$.role'),m.time_created,json_extract(p.data,'$.text')
        FROM (SELECT * FROM message WHERE session_id=?1 ORDER BY time_created DESC,id DESC LIMIT 100) m
        JOIN part p ON p.message_id=m.id AND p.session_id=m.session_id
        WHERE json_extract(m.data,'$.role') IN ('user','assistant')
        AND json_extract(p.data,'$.type')='text' AND json_type(p.data,'$.text')='text'
        AND coalesce(json_extract(p.data,'$.synthetic'),0)=0
        AND coalesce(json_extract(p.data,'$.ignored'),0)=0
        ORDER BY m.time_created,m.id,p.time_created,p.id").ok()?;
    let mut rows = stmt.query([&id]).ok()?;
    while let Some(row) = rows.next().ok()? {
        let mid: String = row.get(0).ok()?;
        let role: String = row.get(1).ok()?;
        let time: i64 = row.get(2).ok()?;
        let text: String = row.get(3).ok()?;
        size += text.len();
        if size > 8 * 1024 * 1024 {
            return None;
        }
        if messages
            .last()
            .is_none_or(|m: &Value| m["info"]["id"] != mid)
        {
            messages.push(json!({"info":{"id":mid,"role":role,"sessionID":format!("{PREFIX}{id}"),"time":{"created":time,"completed":time}},"parts":[]}));
        }
        messages.last_mut()?["parts"]
            .as_array_mut()?
            .push(json!({"type":"text","text":text}));
    }
    Some(messages)
}

pub async fn load(engine: &Engine, spec: &Spec, id: Option<&str>) -> Option<Vec<Value>> {
    if !engine.client.is_v2() {
        return None;
    }
    let Spec::Managed {
        view, directory, ..
    } = spec
    else {
        return None;
    };
    let root = crate::engine::data_home(view).join("opencode");
    let own = root.join("lumen-v1.db");
    let path = if own.is_file() {
        own
    } else if view
        .get("OPENCODE_DB")
        .is_none_or(|d| d.is_empty() || d == "opencode.db")
    {
        root.join("opencode.db")
    } else {
        return None;
    };
    let stamp = engine.stamp.clone()?;
    let dir = directory.clone();
    let id = id.map(str::to_owned);
    tokio::task::spawn_blocking(move || read(path, dir, stamp, id))
        .await
        .ok()?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_paired_directory_can_read_prior_text() {
        let path = std::env::temp_dir().join(crate::engine::random_token().unwrap());
        let db = Connection::open(&path).unwrap();
        db.execute_batch(r#"
            CREATE TABLE session(id TEXT, title TEXT, directory TEXT, metadata TEXT,time_updated INTEGER,time_archived INTEGER);
            CREATE TABLE message(id TEXT, session_id TEXT, time_created INTEGER,data TEXT);
            CREATE TABLE part(id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER,data TEXT);
            INSERT INTO session VALUES
            ('ses_ok','mine','/test','{"client":"lumen","lumen_server_binding":"a"}',1,NULL),
            ('ses_other','other','/test','{"client":"lumen","lumen_server_binding":"b"}',2,NULL),
            ('ses_work','work','/other','{"client":"lumen","lumen_server_binding":"a"}',3,NULL),
            ('ses_app','different','/test','{"client":"other","lumen_server_binding":"a"}',4,NULL);
            INSERT INTO message VALUES ('a','ses_ok',10,'{"role":"assistant","system":"private"}');
            INSERT INTO part VALUES
            ('x','a','ses_ok',11,'{"type":"text","text":"visible"}'),
            ('y','a','ses_ok',12,'{"type":"text","text":"private","synthetic":true}'),
            ('z','a','ses_ok',13,'{"type":"tool","text":"private"}');
        "#).unwrap();
        drop(db);
        let before = fs::read(&path).unwrap();
        let load = |id: Option<&str>| {
            read(
                path.clone(),
                "/test".into(),
                "a".into(),
                id.map(str::to_owned),
            )
        };
        let listed = load(None).unwrap();
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0]["id"], "v1-ses_ok");
        for id in ["ses_other", "ses_work", "ses_app"] {
            assert!(load(Some(id)).is_none());
        }
        let messages = load(Some("ses_ok")).unwrap();
        assert_eq!(
            messages[0]["parts"],
            json!([{"type":"text","text":"visible"}])
        );
        assert!(!json!(messages).to_string().contains("private"));
        assert_eq!(fs::read(&path).unwrap(), before);
        fs::remove_file(&path).unwrap();
    }
}
