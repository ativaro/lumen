//! Install and retire personal artwork packages independently of theme selection.
use crate::theme_selection;
use rustix::fs::{CWD, RenameFlags, renameat_with};
use serde_json::{Value, json};
use std::{
    fs, io,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::{process::Command, time::timeout};

type Result<T> = std::result::Result<T, &'static str>;

pub fn valid_name(id: &str) -> bool {
    !id.is_empty()
        && id != ".."
        && !id.starts_with('.')
        && !id.contains('/')
        && !id.chars().any(char::is_control)
}

fn removal(root: &Path, row: &Value, rows: &[Value], reserved: fn(&str) -> bool) -> Option<String> {
    let id = row["id"].as_str()?;
    if !valid_name(id) || reserved(id) || row["protected"] == true {
        return None;
    }
    let root = row["personalRoot"].as_str().map(Path::new).unwrap_or(root);
    let path = root.join(id);
    if Path::new(row["directory"].as_str()?) != path || root.is_symlink() {
        return None;
    }
    let stat = path.symlink_metadata().ok()?;
    if !stat.is_dir() || stat.uid() != rustix::process::getuid().as_raw() {
        return None;
    }
    let resolved = path.canonicalize().ok()?;
    for other in rows.iter().filter(|r| r["id"] != id) {
        if other["fallback"] == id {
            return None;
        }
        let dir = Path::new(other["directory"].as_str()?);
        if dir.is_symlink() && dir.canonicalize().ok().as_ref() == Some(&resolved) {
            return None;
        }
    }
    Some(format!(
        "{}:{}:{}:{}",
        stat.dev(),
        stat.ino(),
        stat.ctime(),
        stat.ctime_nsec()
    ))
}

struct Staging(PathBuf);
impl Drop for Staging {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

async fn install(
    helper: &str,
    root: &Path,
    req: &Value,
    catalog: &Value,
    reserved: fn(&str) -> bool,
) -> Result<Value> {
    let path = req["path"]
        .as_str()
        .filter(|p| Path::new(p).is_absolute())
        .ok_or("invalid")?;
    fs::create_dir_all(root).map_err(|_| "write")?;
    // Keep partial packages outside the desktop's theme search path, on the same filesystem.
    let parent = root.parent().ok_or("write")?;
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "write")?
        .as_nanos();
    let dir = parent.join(format!(".lumen-style-{}-{nonce}", std::process::id()));
    fs::DirBuilder::new()
        .mode(0o700)
        .create(&dir)
        .map_err(|_| "write")?;
    let stage = Staging(dir);
    let dest = stage.0.to_str().ok_or("write")?;
    let mut args = vec!["--unpack", path, dest];
    if let (Some(choice), Some(digest)) = (req["choice"].as_str(), req["digest"].as_str()) {
        args.extend([choice, digest]);
    }
    let pkg = theme_selection::platform(helper, &args).await?;
    if pkg["choices"].is_array() {
        return Ok(pkg);
    }
    let id = pkg["id"]
        .as_str()
        .filter(|id| valid_name(id))
        .ok_or("invalid-package")?;
    if reserved(id)
        || catalog["state"]["theme"] == id
        || catalog["themes"]
            .as_array()
            .is_some_and(|rows| rows.iter().any(|r| r["id"] == id))
        || catalog["occupied"]
            .as_array()
            .is_some_and(|ids| ids.iter().any(|other| other == id))
    {
        return Err("exists");
    }
    renameat_with(CWD, &stage.0, CWD, root.join(id), RenameFlags::NOREPLACE).map_err(|e| {
        if e == rustix::io::Errno::EXIST {
            "exists"
        } else {
            "write"
        }
    })?;
    Ok(json!({"installed":id}))
}

pub async fn library<F: Future<Output = Result<Value>>>(
    helper: &str,
    lock: &str,
    reserved: fn(&str) -> bool,
    op: &str,
    catalog: impl FnOnce() -> F,
) -> Result<Value> {
    let command = if op == "--list" {
        None
    } else {
        // Read the complete request before locking or observing the current theme.
        Some((
            theme_selection::read_request()?,
            theme_selection::session_lock(lock)?,
        ))
    };
    let catalog = catalog().await?;
    let state = &catalog["state"];
    let rows = catalog["themes"].as_array().ok_or("unavailable")?;
    let root = Path::new(catalog["userRoot"].as_str().ok_or("unavailable")?);
    let can_manage =
        root.is_absolute() && !root.is_symlink() && root.parent().is_some_and(|p| !p.is_symlink());
    let Some((req, _lock)) = command else {
        let themes: Vec<_> = rows
            .iter()
            .filter(|r| r["hidden"] != true)
            .map(|r| json!({"id":r["id"], "name":r["name"], "removal":removal(root,r,rows,reserved)}))
            .collect();
        return Ok(json!({"themes":themes, "state":state, "canManage":can_manage}));
    };
    if !can_manage {
        return Err("write");
    }
    if state["locked"] != false {
        return Err("locked");
    }
    if op == "--install" {
        return install(helper, root, &req, &catalog, reserved).await;
    }
    let id = req["theme"].as_str().ok_or("invalid")?;
    let row = rows.iter().find(|r| r["id"] == id).ok_or("changed")?;
    if state["theme"] == id
        || catalog["inUse"]
            .as_array()
            .is_some_and(|ids| ids.iter().any(|v| v == id))
    {
        return Err("protected");
    }
    let token = removal(root, row, rows, reserved).ok_or("protected")?;
    if req["token"] != token {
        return Err("changed");
    }
    let root = row["personalRoot"].as_str().map(Path::new).unwrap_or(root);
    let result = timeout(
        Duration::from_secs(8),
        Command::new("/usr/bin/gio")
            .args(["trash", "--"])
            .arg(root.join(id))
            .kill_on_drop(true)
            .output(),
    )
    .await
    .map_err(|_| "timeout")?
    .map_err(|_| "write")?;
    if !result.status.success()
        || !fs::symlink_metadata(root.join(id)).is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
    {
        return Err("write");
    }
    Ok(json!({"removed":id}))
}
