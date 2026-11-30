//! Publish a checked Xcursor package in the user's library, separately from activation.
use super::{Catalogue, Result, platform, valid_id};
use rustix::fs::{CWD, RenameFlags, renameat_with};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    env, fs,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MARKER: &str = ".lumen-cursor";
const STAGING: &str = ".lumen-cursor-imports";

pub fn user_root(path: &str, home: &Path) -> Option<PathBuf> {
    let mut allowed = vec![home.join(".local/share/icons"), home.join(".icons")];
    if let Some(data) = env::var_os("XDG_DATA_HOME").map(PathBuf::from)
        && data.is_absolute()
    {
        allowed.push(data.join("icons"));
    }
    env::split_paths(path)
        .map(|p| {
            p.strip_prefix("~")
                .map_or_else(|_| p.clone(), |tail| home.join(tail))
        })
        .find(|p| allowed.contains(p))
}

pub fn lock() -> Result<fs::File> {
    let runtime = PathBuf::from(env::var_os("XDG_RUNTIME_DIR").ok_or("write")?);
    let f = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(runtime.join("lumen-cursor-library.lock"))
        .map_err(|_| "write")?;
    f.try_lock().map_err(|_| "busy")?;
    Ok(f)
}

// Bind the user's confirmation to this particular installed directory.
pub fn removal_token(root: &Path, id: &str, active: &str, catalogue: &Catalogue) -> Option<String> {
    if !valid_id(id) || id == active || id == "default" {
        return None;
    }
    let path = root.join(id);
    let dir = path.symlink_metadata().ok()?;
    let marker = path.join(MARKER);
    if !dir.is_dir()
        || !marker
            .symlink_metadata()
            .ok()
            .is_some_and(|m| m.is_file() && m.len() <= 255)
        || fs::read_to_string(marker).ok()? != id
    {
        return None;
    }
    let canonical = path.canonicalize().ok()?;
    if catalogue.iter().any(|(other, t)| {
        other != id
            && (t.parents.iter().any(|parent| parent == id)
                || t.directories
                    .iter()
                    .any(|p| p.is_symlink() && p.canonicalize().ok().as_ref() == Some(&canonical)))
    }) {
        return None;
    }
    Some(format!("{}:{}", dir.dev(), dir.ino()))
}

struct Stage(PathBuf);
impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn stage(root: &Path) -> Result<Stage> {
    fs::create_dir_all(root).map_err(|_| "write")?;
    if root.is_symlink() {
        return Err("write");
    }
    let parent = root.join(STAGING);
    let mut builder = fs::DirBuilder::new();
    builder.mode(0o700);
    match builder.create(&parent) {
        Err(e) if e.kind() != std::io::ErrorKind::AlreadyExists => return Err("write"),
        _ => (),
    }
    if !parent.symlink_metadata().is_ok_and(|m| m.is_dir()) {
        return Err("write");
    }
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "write")?
        .as_nanos();
    let path = parent.join(format!("{}-{nonce}", std::process::id()));
    builder.create(&path).map_err(|_| "write")?;
    Ok(Stage(path))
}

// Validate the complete raster frame table before giving the file to the desktop decoder.
fn valid_cursor(bytes: &[u8]) -> bool {
    fn word(bytes: &[u8], offset: usize) -> Option<usize> {
        Some(u32::from_le_bytes(bytes.get(offset..offset + 4)?.try_into().ok()?) as usize)
    }
    let header = word(bytes, 4).unwrap_or_default();
    let count = word(bytes, 12).unwrap_or_default();
    if !bytes.starts_with(b"Xcur")
        || header < 16
        || count == 0
        || count > 8192
        || header + count * 12 > bytes.len()
    {
        return false;
    }
    let mut images = 0;
    let mut pixel_bytes = 0;
    for toc in (header..header + count * 12).step_by(12) {
        if word(bytes, toc) != Some(0xfffd0002) {
            continue;
        }
        let pos = word(bytes, toc + 8).unwrap_or_default();
        let chunk = word(bytes, pos).unwrap_or_default();
        let width = word(bytes, pos + 16).unwrap_or_default();
        let height = word(bytes, pos + 20).unwrap_or_default();
        if pos < header + count * 12
            || chunk < 36
            || !(1..=2048).contains(&width)
            || !(1..=2048).contains(&height)
            || word(bytes, toc + 4) == Some(0)
            || word(bytes, toc) != word(bytes, pos + 4)
            || word(bytes, toc + 4) != word(bytes, pos + 8)
            || word(bytes, pos + 24).is_none_or(|x| x >= width)
            || word(bytes, pos + 28).is_none_or(|y| y >= height)
            || pos + chunk + width * height * 4 > bytes.len()
        {
            return false;
        }
        pixel_bytes += width * height * 4;
        if pixel_bytes > 64 * 1024 * 1024 {
            return false;
        }
        images += 1;
    }
    images > 0
}

pub fn install(root: &Path, path: &str, home: &Path, active: &str, req: &Value) -> Result<Value> {
    let mut request = json!({"op":"package", "path":req["path"].as_str().ok_or("invalid")?});
    if let (Some(token), Some(key)) = (req["token"].as_str(), req["key"].as_str()) {
        request["token"] = json!(token);
        request["key"] = json!(key);
    } else {
        let list = platform(&request)?;
        let Some(choices) = list["themes"].as_array() else {
            return Ok(list);
        };
        if choices.len() != 1 {
            return Ok(list);
        }
        request["token"] = list["token"].clone();
        request["key"] = choices[0]["key"].clone();
    }
    let dir = stage(root)?;
    request["stage"] = json!(dir.0);
    let reply = platform(&request)?;
    let Some(id) = reply["id"].as_str() else {
        return Ok(reply);
    };
    if !valid_id(id) || id.starts_with('.') || id == "default" || id == active {
        return Err("exists");
    }
    for location in env::split_paths(path) {
        let location = location
            .strip_prefix("~")
            .map_or_else(|_| location.clone(), |tail| home.join(tail));
        if location.is_absolute() && location.join(id).symlink_metadata().is_ok() {
            return Err("exists");
        }
    }
    let mut seen = BTreeSet::new();
    for entry in fs::read_dir(dir.0.join("cursors")).map_err(|_| "invalid-package")? {
        let entry = entry.map_err(|_| "invalid-package")?;
        let info = entry.metadata().map_err(|_| "invalid-package")?;
        if seen.insert((info.dev(), info.ino()))
            && !valid_cursor(&fs::read(entry.path()).map_err(|_| "read")?)
        {
            return Err("invalid-package");
        }
    }
    if seen.is_empty() {
        return Err("invalid-package");
    }
    fs::write(dir.0.join(MARKER), id).map_err(|_| "write")?;
    renameat_with(CWD, &dir.0, CWD, root.join(id), RenameFlags::NOREPLACE).map_err(|e| {
        if e == rustix::io::Errno::EXIST {
            "exists"
        } else {
            "write"
        }
    })?;
    Ok(json!({"installed":id}))
}
