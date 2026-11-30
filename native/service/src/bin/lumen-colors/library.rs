//! Share exact palette files and retire only unused personal schemes.
use super::{Result, Scheme, field, platform, roots, user_schemes};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::{process::Command, time::timeout};

fn stamp(meta: &fs::Metadata) -> String {
    format!(
        "{}:{}:{}:{}",
        meta.dev(),
        meta.ino(),
        meta.ctime(),
        meta.ctime_nsec()
    )
}

pub(super) fn lock() -> Result<fs::File> {
    let runtime = env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .ok_or("unavailable")?;
    let file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(runtime.join("lumen-color-library.lock"))
        .map_err(|_| "unavailable")?;
    file.try_lock().map_err(|_| "busy")?;
    Ok(file)
}

pub(super) fn removable() -> BTreeMap<String, String> {
    let mut result = BTreeMap::new();
    let Some(personal) = user_schemes() else {
        return result;
    };
    if personal.canonicalize().ok().as_ref() != Some(&personal) {
        return result;
    }
    let mut protected = BTreeSet::new();
    let mut aliases = BTreeSet::new();
    for dir in roots() {
        let Some(data) = dir.parent() else { continue };
        for item in fs::read_dir(data.join("plasma/look-and-feel"))
            .into_iter()
            .flatten()
            .flatten()
        {
            let path = item.path().join("contents/defaults");
            if let Ok(mut f) = fs::OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_NONBLOCK)
                .open(path)
                && f.metadata()
                    .is_ok_and(|m| m.is_file() && m.len() <= super::MAX_SCHEME)
            {
                let mut s = String::new();
                if (&mut f)
                    .take(super::MAX_SCHEME + 1)
                    .read_to_string(&mut s)
                    .is_ok()
                    && let Some(id) = field(&s, "kdeglobals][General", "ColorScheme")
                {
                    protected.insert(id.to_owned());
                }
            }
        }
        for file in fs::read_dir(&dir).into_iter().flatten().flatten() {
            let path = file.path();
            if path.extension().and_then(|v| v.to_str()) != Some("colors") {
                continue;
            }
            let Some(id) = path.file_stem().and_then(|v| v.to_str()) else {
                continue;
            };
            if path.is_symlink()
                && let Ok(real) = path.canonicalize()
            {
                aliases.insert(real);
            }
            if dir != personal {
                protected.insert(id.into());
                continue;
            }
            if let Ok(meta) = path.symlink_metadata()
                && meta.is_file()
                && meta.uid() == rustix::process::getuid().as_raw()
                && !meta.permissions().readonly()
            {
                result.insert(id.into(), stamp(&meta));
            }
        }
    }
    result.retain(|id, _| {
        !protected.contains(id) && !aliases.contains(&personal.join(format!("{id}.colors")))
    });
    result
}

pub(super) async fn owned_path(scheme: &Scheme, req: &Value) -> Result<PathBuf> {
    let state = platform(&json!({"op":"state"})).await?;
    if state["state"]["locked"] != false {
        return Err("locked");
    }
    if state["state"]["scheme"] == scheme.id {
        return Err("protected");
    }
    let token = removable().remove(&scheme.id).ok_or("protected")?;
    if req["removal"] != token || super::lookup(&scheme.id)?.digest != scheme.digest {
        return Err("changed");
    }
    let path = user_schemes()
        .ok_or("write")?
        .join(format!("{}.colors", scheme.id));
    Ok(path)
}

pub(super) async fn trash(scheme: &Scheme, req: &Value) -> Result<Value> {
    let _lock = lock()?;
    let path = owned_path(scheme, req).await?;
    let status = timeout(
        Duration::from_secs(8),
        Command::new("/usr/bin/gio")
            .args(["trash", "--"])
            .arg(&path)
            .kill_on_drop(true)
            .output(),
    )
    .await
    .map_err(|_| "timeout")?
    .map_err(|_| "write")?;
    if !status.status.success()
        || !path
            .symlink_metadata()
            .is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
    {
        return Err("write");
    }
    Ok(json!({"removed":scheme.id}))
}

pub(super) fn export(scheme: &Scheme, req: &Value) -> Result<Value> {
    let _lock = lock()?;
    let path = Path::new(req["path"].as_str().ok_or("invalid")?);
    if !path.is_absolute() || path.extension().and_then(|v| v.to_str()) != Some("colors") {
        return Err("format");
    }
    let dir = path
        .parent()
        .ok_or("write")?
        .canonicalize()
        .map_err(|_| "write")?;
    if roots()
        .into_iter()
        .filter_map(|d| d.canonicalize().ok())
        .any(|d| dir.starts_with(d))
    {
        return Err("library-path");
    }
    let target = dir.join(path.file_name().ok_or("invalid")?);
    let expected = req["overwrite"].as_str();
    write_at(&target, expected, &scheme.content, &scheme.id)
}

pub(super) fn write_at(
    target: &Path,
    expected: Option<&str>,
    content: &[u8],
    id: &str,
) -> Result<Value> {
    let dir = target.parent().ok_or("write")?;
    let previous = match target.symlink_metadata() {
        Ok(meta)
            if meta.is_file()
                && !meta.permissions().readonly()
                && meta.uid() == rustix::process::getuid().as_raw() =>
        {
            let version = stamp(&meta);
            if expected.is_none() {
                return Ok(json!({"overwrite":version}));
            }
            if expected != Some(version.as_str()) {
                return Err("destination-changed");
            }
            Some(meta.permissions())
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound && expected.is_none() => None,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Err("destination-changed"),
        _ => return Err("write"),
    };
    let tmp = dir.join(format!(".lumen-{}-export.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)
        .map_err(|_| "write")?;
    let result = (|| {
        file.write_all(content).map_err(|_| "write")?;
        if let Some(perms) = &previous {
            file.set_permissions(perms.clone()).map_err(|_| "write")?;
        }
        file.sync_all().map_err(|_| "write")?;
        if previous.is_some() {
            let meta = target
                .symlink_metadata()
                .map_err(|_| "destination-changed")?;
            if expected != Some(stamp(&meta).as_str()) {
                return Err("destination-changed");
            }
            fs::rename(&tmp, target).map_err(|_| "write")?;
        } else {
            fs::hard_link(&tmp, target).map_err(|e| {
                if e.kind() == io::ErrorKind::AlreadyExists {
                    "destination-changed"
                } else {
                    "write"
                }
            })?;
        }
        Ok(json!({"exported":id}))
    })();
    let _ = fs::remove_file(tmp);
    result
}
