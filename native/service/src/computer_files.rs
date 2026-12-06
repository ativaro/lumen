//! Resolve selected inputs, and a file a conversation reads, against the local grant afresh. No request
//! supplies a host root.
use crate::{folders, seat};
use rusqlite::{Connection, OptionalExtension};
use rustix::fs::{Mode, OFlags, ResolveFlags, openat2};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs::{File, Metadata};
use std::io::Read;
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

const DENIED: &str = "Der ausgewählte Pfad ist nicht als Eingabe freigegeben.";
const FILE_LIMIT: usize = crate::MAX_INPUT as usize;
const RESOLVE: ResolveFlags = ResolveFlags::BENEATH
    .union(ResolveFlags::NO_SYMLINKS)
    .union(ResolveFlags::NO_XDEV);
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub grant: String,
    #[serde(default)]
    pub relative: String,
    pub action: Action,
}
#[derive(Deserialize, Serialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action {
    Command {
        command: String,
        #[serde(default)]
        inputs: Vec<String>,
    },
}
pub struct Material {
    pub preview: Value,
    pub files: Vec<(String, Vec<u8>)>,
}

/// Why a file below a grant is not taken: refused, or larger than allowed.
#[derive(Debug, PartialEq)]
pub(crate) enum Refused {
    Denied,
    TooLarge,
}

fn safe_relative(s: &str, empty: bool) -> bool {
    (s.is_empty() && empty)
        || (!s.is_empty()
            && !s.contains('\0')
            && s.split('/').all(|c| !c.is_empty() && c != "." && c != "..")
            && Path::new(s)
                .components()
                .all(|c| matches!(c, Component::Normal(_))))
}
fn env_path(key: &str) -> Option<PathBuf> {
    std::env::var_os(key)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
}
fn protected(path: &Path, own: &seat::Own) -> bool {
    if path
        .components()
        .any(|c| matches!(c,Component::Normal(name) if name.as_encoded_bytes().starts_with(b".")))
    {
        return true;
    }
    let mut roots = vec![
        PathBuf::from("/proc"),
        PathBuf::from("/dev"),
        PathBuf::from("/sys"),
        PathBuf::from("/etc"),
        PathBuf::from("/run"),
        PathBuf::from("/usr"),
    ];
    if let Some(p) = &own.config {
        roots.push(p.clone());
    }
    if let Some(home) = env_path("HOME") {
        for child in [
            ".ssh",
            ".gnupg",
            ".pki",
            ".config",
            ".local/share/keyrings",
            ".local/share/lumen",
            ".local/state/lumen",
            ".cache/lumen",
            ".password-store",
        ] {
            roots.push(home.join(child));
        }
    }
    for key in [
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "GNUPGHOME",
        "LUMEN_DATA",
    ] {
        roots.extend(env_path(key));
    }
    for key in ["XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"] {
        if let Some(base) = env_path(key) {
            roots.push(base.join("lumen"));
            roots.push(base.join("keyrings"));
        }
    }
    if let Ok(exe) = std::env::current_exe()
        && let Some(bin) = exe.parent()
        && let Some(package) = bin.parent()
        && bin.ends_with("bin")
    {
        roots.push(package.to_path_buf());
    }
    within(path, &roots)
}

/// Whether `path` lies in one of `roots`, by its name or through the same folder under another name.
fn within(path: &Path, roots: &[PathBuf]) -> bool {
    let ancestors: Vec<_> = path
        .ancestors()
        .filter_map(|p| p.symlink_metadata().ok().map(|m| (m.dev(), m.ino())))
        .collect();
    roots.iter().any(|r| {
        path.starts_with(r)
            || std::fs::metadata(r).is_ok_and(|m| ancestors.contains(&(m.dev(), m.ino())))
    })
}

/// Lumen's own key and data folders, wherever this session keeps them: its own, and the data folder
/// of the engine it runs (`opencode`: the model providers' keys and the engine's sessions). A
/// conversation reads everything else below a grant, hidden entries too.
fn lumens(own: &seat::Own) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = own.config.iter().cloned().collect();
    let home = env_path("HOME");
    for (key, usual, names) in [
        (
            "XDG_CONFIG_HOME",
            ".config",
            &["lumen-server", "lumen", "Lumen"][..],
        ),
        (
            "XDG_DATA_HOME",
            ".local/share",
            &[
                "lumen",
                "lumen-tools",
                "lumen-drive",
                "Lumen Files",
                "opencode",
            ],
        ),
        ("XDG_STATE_HOME", ".local/state", &["lumen"]),
        (
            "XDG_CACHE_HOME",
            ".cache",
            &["lumen", "lumen-drive-open", "lumen-drive-handoffs"],
        ),
    ] {
        let usual = home.as_ref().map(|home| home.join(usual));
        for base in env_path(key).into_iter().chain(usual) {
            roots.extend(names.iter().map(|name| base.join(name)));
        }
    }
    roots.extend(env_path("XDG_RUNTIME_DIR").map(|path| path.join("lumen")));
    roots.extend(env_path("LUMEN_DATA"));
    roots.extend(env_path("LUMEN_TOOLS_DATA"));
    roots
}

/// The live grant: the folder the person chose, opened without links and still the same one.
fn granted(
    db: &Connection,
    scope: &str,
    grant: &str,
) -> Result<(PathBuf, OwnedFd, Vec<u8>), String> {
    let (root, key): (String, Vec<u8>) = db
        .query_row(
            "SELECT path,identity FROM grants WHERE scope=?1 AND id=?2",
            [scope, grant],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()
        .map_err(|_| DENIED)?
        .ok_or(DENIED)?;
    let root = PathBuf::from(root);
    let dir = folders::open_root(&root)?;
    if folders::identity(&dir)? != key {
        return Err(DENIED.into());
    }
    Ok((root, dir, key))
}

fn selected_dir(
    db: &Connection,
    scope: &str,
    selection: &Selection,
    own: &seat::Own,
) -> Result<(PathBuf, OwnedFd), String> {
    if !safe_relative(&selection.relative, true) {
        return Err(DENIED.into());
    }
    let (root, dir, _) = granted(db, scope, &selection.grant)?;
    let path = if selection.relative.is_empty() {
        root
    } else {
        root.join(&selection.relative)
    };
    if protected(&path, own) {
        return Err(DENIED.into());
    }
    let relative = if selection.relative.is_empty() {
        "."
    } else {
        &selection.relative
    };
    let current = openat2(
        &dir,
        relative,
        OFlags::RDONLY | OFlags::CLOEXEC | OFlags::DIRECTORY,
        Mode::empty(),
        RESOLVE,
    )
    .map_err(|_| DENIED)?;
    Ok((path, current))
}

/// One regular file below an opened folder, read whole for a command's input or for a conversation:
/// no link on the way, one reference, at most `budget` bytes, and the same unchanged file from the
/// first look to the last byte.
fn take(dir: &OwnedFd, rel: &str, budget: usize) -> Result<(Vec<u8>, Metadata), Refused> {
    if !safe_relative(rel, false) {
        return Err(Refused::Denied);
    }
    // O_PATH obtains the identity without opening devices, FIFOs or sockets for I/O.
    let look = || {
        let handle = openat2(
            dir,
            rel,
            OFlags::PATH | OFlags::CLOEXEC,
            Mode::empty(),
            RESOLVE,
        )
        .map_err(|_| Refused::Denied)?;
        let meta = rustix::fs::fstat(&handle).map_err(|_| Refused::Denied)?;
        Ok::<_, Refused>((handle, meta))
    };
    let (handle, meta) = look()?;
    if rustix::fs::FileType::from_raw_mode(meta.st_mode) != rustix::fs::FileType::RegularFile
        || meta.st_nlink != 1
        || meta.st_size < 0
    {
        return Err(Refused::Denied);
    }
    if meta.st_size as u64 > budget as u64 {
        return Err(Refused::TooLarge);
    }
    let mut f =
        File::open(format!("/proc/self/fd/{}", handle.as_raw_fd())).map_err(|_| Refused::Denied)?;
    let mut bytes = Vec::new();
    (&mut f)
        .take(budget as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| Refused::Denied)?;
    let end = f.metadata().map_err(|_| Refused::Denied)?;
    let (_, path_meta) = look()?;
    if bytes.len() > budget
        || bytes.len() as u64 != end.len()
        || end.nlink() != 1
        || path_meta.st_dev != meta.st_dev
        || path_meta.st_ino != meta.st_ino
        || end.mtime() != meta.st_mtime
        || end.mtime_nsec() != meta.st_mtime_nsec as i64
        || end.ctime() != meta.st_ctime
        || end.ctime_nsec() != meta.st_ctime_nsec as i64
    {
        return Err(Refused::Denied);
    }
    Ok((bytes, end))
}

/// A file below a live grant for a conversation, with the grant's identity to check it against once
/// the file's text is read.
pub(crate) fn shared(
    db: &Connection,
    scope: &str,
    grant: &str,
    relative: &str,
    own: &seat::Own,
) -> Result<(Vec<u8>, Vec<u8>), Refused> {
    let (root, dir, key) = granted(db, scope, grant).map_err(|_| Refused::Denied)?;
    if within(&root.join(relative), &lumens(own)) {
        return Err(Refused::Denied);
    }
    let (bytes, _) = take(&dir, relative, FILE_LIMIT)?;
    Ok((bytes, key))
}

/// Whether the grant a file was taken under is still the person's, for the same folder.
pub(crate) fn still(db: &Connection, scope: &str, grant: &str, key: &[u8]) -> bool {
    granted(db, scope, grant).is_ok_and(|(_, _, found)| found == key)
}

pub fn material(
    db: &Connection,
    scope: &str,
    s: &Selection,
    own: &seat::Own,
) -> Result<Material, String> {
    let (root, dir) = selected_dir(db, scope, s, own)?;
    let identity = folders::identity(&dir)?;
    let mut sources = Vec::new();
    let mut data = Vec::new();
    let mut identities = Vec::new();
    let mut budget = FILE_LIMIT;
    let mut names = std::collections::BTreeSet::new();
    let Action::Command { command, inputs } = &s.action;
    if command.trim().is_empty()
        || command.contains('\0')
        || command.len() > 16_000
        || inputs.len() > 32
    {
        return Err(DENIED.into());
    }
    for rel in inputs {
        if !safe_relative(rel, false) || protected(&root.join(rel), own) {
            return Err(DENIED.into());
        }
        let name = Path::new(rel)
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or(DENIED)?;
        if name.starts_with('.') || !names.insert(name) {
            return Err(DENIED.into());
        }
        let (bytes, end) = take(&dir, rel, budget).map_err(|_| DENIED)?;
        let sha256 = Sha256::digest(&bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        identities.push((end.dev(), end.ino(), end.ctime(), end.ctime_nsec()));
        sources
            .push(json!({"path":root.join(rel),"name":name,"sha256":sha256,"bytes":bytes.len()}));
        budget -= bytes.len();
        data.push((name.to_owned(), bytes));
    }
    if !crate::computer_command::fits(command, &data) {
        return Err("Die ausgewählten Dateien sind zusammen zu groß für diesen Befehl.".into());
    }
    let (path, current) = selected_dir(db, scope, s, own)?;
    if root != path || folders::identity(&current)? != identity {
        return Err(DENIED.into());
    }
    let sealed = json!([scope, s, root, identity, identities, sources]);
    let fingerprint = Sha256::digest(sealed.to_string().as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    Ok(Material {
        preview: json!({"directory":root,"fingerprint":fingerprint,"files":sources}),
        files: data,
    })
}
