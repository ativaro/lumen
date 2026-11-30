//! Manage personal Plasma environment and sign-out registrations without running scripts.
use rustix::fs::{Access, CWD, RenameFlags, access, renameat_with};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs, io,
    os::unix::fs::{MetadataExt, symlink},
    path::{Path, PathBuf},
};

type Result<T> = std::result::Result<T, &'static str>;

#[derive(Clone, Copy)]
enum Phase {
    Environment,
    Shutdown,
}

impl Phase {
    fn folder(self) -> &'static str {
        match self {
            Self::Environment => "env",
            Self::Shutdown => "shutdown",
        }
    }
    fn accepts(self, name: &str) -> bool {
        if name.is_empty()
            || name.starts_with('.')
            || name.contains('/')
            || name.chars().any(char::is_control)
        {
            return false;
        }
        match self {
            Self::Environment => name.ends_with(".sh"),
            Self::Shutdown => {
                !name.ends_with('~')
                    && !name.ends_with(".bak")
                    && !(name.starts_with('#') && name.ends_with('#'))
                    && !(name.starts_with('%') && name.ends_with('%'))
            }
        }
    }
    fn usable(self, path: &Path) -> bool {
        let mode = match self {
            Self::Environment => Access::READ_OK,
            Self::Shutdown => Access::EXEC_OK,
        };
        path.is_file() && access(path, mode).is_ok()
    }
}

// Plasma's sourceenv helper expands the registration path as an unquoted shell word.
fn sourceenv_safe(path: &str) -> bool {
    !path
        .chars()
        .any(|c| c.is_ascii_whitespace() || matches!(c, '*' | '?' | '['))
}

fn retained(root: &Path, phase: Phase, id: &str) -> Result<PathBuf> {
    let base = root.join("lumen-retained").join(phase.folder());
    for n in 1..=1000 {
        let dir = if n == 1 {
            base.clone()
        } else {
            base.join(n.to_string())
        };
        let dst = dir.join(id);
        match dst.symlink_metadata() {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(dst),
            Err(_) => return Err("read"),
            Ok(_) => continue,
        }
    }
    Err("exists")
}

fn entry(root: &Path, phase: Phase, id: &str) -> Result<Option<Value>> {
    let path = root.join(phase.folder()).join(id);
    let meta = path.symlink_metadata().map_err(|_| "changed")?;
    if !meta.is_symlink() && !meta.is_file() {
        return Ok(None);
    }
    if meta.is_symlink() && path.metadata().is_ok_and(|target| !target.is_file()) {
        return Ok(None);
    }
    let target = if meta.is_symlink() {
        path.parent()
            .unwrap()
            .join(fs::read_link(&path).map_err(|_| "changed")?)
    } else {
        path.clone()
    };
    let keep = if meta.is_symlink() {
        None
    } else {
        Some(retained(root, phase, id)?)
    };
    let token = format!(
        "{}:{}:{}:{}",
        meta.dev(),
        meta.ino(),
        meta.ctime(),
        meta.ctime_nsec()
    );
    let name = target.file_name().and_then(|n| n.to_str()).unwrap_or(id);
    let unsupported =
        matches!(phase, Phase::Environment) && !sourceenv_safe(&path.to_string_lossy());
    Ok(Some(
        json!({"id":id, "path":target.to_string_lossy(), "name":name, "token":token, "unsupported":unsupported,
        "missing":!phase.usable(&path), "retain":keep, "canRemove":true}),
    ))
}

fn list(root: &Path, phase: Phase) -> Result<Vec<Value>> {
    let dir = match fs::read_dir(root.join(phase.folder())) {
        Ok(dir) => dir,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(vec![]),
        Err(_) => return Err("read"),
    };
    let mut rows = Vec::new();
    for item in dir {
        let name = item.map_err(|_| "read")?.file_name();
        if let Some(id) = name.to_str().filter(|id| phase.accepts(id))
            && let Some(row) = entry(root, phase, id)?
        {
            rows.push(row);
        }
    }
    rows.sort_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
    Ok(rows)
}

fn add(root: &Path, phase: Phase, source: &str) -> Result<Value> {
    let src = Path::new(source);
    let id = src
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|id| phase.accepts(id))
        .ok_or("name")?;
    if !src.is_absolute() || !phase.usable(src) {
        return Err("executable");
    }
    let resolved = src.canonicalize().map_err(|_| "changed")?;
    let dir = root.join(phase.folder());
    for row in list(root, phase)? {
        if dir
            .join(row["id"].as_str().unwrap())
            .canonicalize()
            .ok()
            .as_ref()
            == Some(&resolved)
        {
            return Err("exists");
        }
    }
    let mut registration = id.to_owned();
    if matches!(phase, Phase::Environment) {
        if !sourceenv_safe(&dir.to_string_lossy()) {
            return Err("config-path");
        }
        if !sourceenv_safe(id) {
            let digest: String = Sha256::digest(id.as_bytes())[..12]
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect();
            registration = format!("lumen-{digest}.sh");
        }
    }
    symlink(src, dir.join(&registration)).map_err(|e| {
        if e.kind() == io::ErrorKind::AlreadyExists {
            "exists"
        } else {
            "write"
        }
    })?;
    Ok(json!({"saved":true,"id":registration}))
}

fn unregister(
    root: &Path,
    phase: Phase,
    id: &str,
    token: &str,
    expected_dest: &str,
) -> Result<Value> {
    if !phase.accepts(id) {
        return Err("invalid");
    }
    let row = entry(root, phase, id)?.ok_or("changed")?;
    if row["token"] != token || row["retain"].as_str().unwrap_or("") != expected_dest {
        return Err("changed");
    }
    let src = root.join(phase.folder()).join(id);
    let dst = retained(root, phase, id)?;
    // Move first. A file replacing a link concurrently must never be unlinked.
    let mut parent = root.to_path_buf();
    for part in dst
        .parent()
        .unwrap()
        .strip_prefix(root)
        .map_err(|_| "invalid")?
    {
        parent.push(part);
        if parent.is_symlink() {
            return Err("write");
        }
        match fs::create_dir(&parent) {
            Err(e) if e.kind() != io::ErrorKind::AlreadyExists => return Err("write"),
            _ => {}
        }
    }
    renameat_with(CWD, &src, CWD, &dst, RenameFlags::NOREPLACE).map_err(|_| "changed")?;
    if dst.is_symlink() && row["retain"].is_null() {
        fs::remove_file(&dst).map_err(|_| "write")?;
        Ok(json!({"saved":true}))
    } else {
        Ok(json!({"saved":true, "retained":dst}))
    }
}

fn run(args: &[String]) -> Result<Value> {
    let phase = match args.get(1).map(String::as_str) {
        Some("env") => Phase::Environment,
        Some("shutdown") => Phase::Shutdown,
        _ => return Err("invalid"),
    };
    let config = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| {
            env::var_os("HOME")
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
                .map(|p| p.join(".config"))
        })
        .ok_or("read")?;
    let root = config.join("plasma-workspace");
    if args.len() == 2 && args[0] == "--list" {
        return Ok(json!({"entries":list(&root,phase)?}));
    }
    let dir = root.join(phase.folder());
    if args.len() == 3 && args[0] == "--add" {
        fs::create_dir_all(&dir).map_err(|_| "write")?;
    }
    let lock = fs::File::open(&dir).map_err(|_| "changed")?;
    lock.try_lock().map_err(|_| "busy")?;
    match args {
        [op, _, src] if op == "--add" => add(&root, phase, src),
        [op, _, id, token, dst] if op == "--remove" => unregister(&root, phase, id, token, dst),
        _ => Err("invalid"),
    }
}

fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    println!(
        "{}",
        run(&args).unwrap_or_else(|error| json!({"error":error}))
    );
}
