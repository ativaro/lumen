//! Select an installed GTK theme without starting another desktop's control panel.
use super::{PLATFORM, theme_library, theme_selection};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

type Result<T> = std::result::Result<T, &'static str>;
const LIMIT: u64 = 1024 * 1024;

fn valid(name: &str) -> bool {
    !name.is_empty()
        && name.trim() == name
        && name.len() <= 255
        && !name.starts_with('.')
        && !name.contains(['/', ':', '\\'])
        && !name.chars().any(char::is_control)
}

fn location(var: &str, fallback: &str) -> Result<PathBuf> {
    env::var_os(var)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| {
            env::var_os("HOME")
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
                .map(|p| p.join(fallback))
        })
        .ok_or("unavailable")
}

const LOCK: &str = "lumen-gtk-style.lock";

fn reserved(name: &str) -> bool {
    !valid(name) || matches!(name, "Adwaita" | "Default")
}

struct Catalog {
    root: PathBuf,
    legacy: Option<PathBuf>,
    installed: BTreeMap<String, PathBuf>,
    occupied: BTreeSet<String>,
    duplicates: BTreeSet<String>,
}

fn scan() -> Result<Catalog> {
    let root = location("XDG_DATA_HOME", ".local/share")?.join("themes");
    let legacy = env::var_os("HOME").map(|h| PathBuf::from(h).join(".themes"));
    let mut catalog = Catalog {
        root: root.clone(),
        legacy: legacy.clone(),
        installed: BTreeMap::from([("Adwaita".to_owned(), PathBuf::new())]),
        occupied: BTreeSet::new(),
        duplicates: BTreeSet::new(),
    };
    let mut paths = vec![root];
    paths.extend(legacy);
    let dirs = env::var_os("XDG_DATA_DIRS")
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "/usr/local/share:/usr/share".into());
    paths.extend(
        env::split_paths(&dirs)
            .filter(|p| p.is_absolute())
            .map(|p| p.join("themes")),
    );
    let mut visited = BTreeSet::new();
    for path in paths {
        if !visited.insert(path.clone()) {
            continue;
        }
        for entry in fs::read_dir(path).into_iter().flatten().flatten() {
            let Ok(name) = entry.file_name().into_string() else {
                continue;
            };
            if !valid(&name) || name == "Default" {
                continue;
            }
            if !catalog.occupied.insert(name.clone()) {
                catalog.duplicates.insert(name.clone());
            }
            // GTK ships Adwaita internally. Key-binding themes alone are not visual styles.
            if (0_u8..=24)
                .step_by(2)
                .rev()
                .any(|v| entry.path().join(format!("gtk-3.{v}/gtk.css")).is_file())
            {
                catalog
                    .installed
                    .entry(name)
                    .or_insert_with(|| entry.path());
            }
        }
    }
    Ok(catalog)
}

struct SettingsFile {
    path: PathBuf,
    original: Option<String>,
    mode: u32,
    locked: bool,
}

fn read_file(path: &Path) -> Result<SettingsFile> {
    let meta = match path.symlink_metadata() {
        Ok(m) => m,
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            return Ok(SettingsFile {
                path: path.into(),
                original: None,
                mode: 0o600,
                locked: false,
            });
        }
        _ => return Err("unavailable"),
    };
    if !meta.is_file() || meta.len() > LIMIT {
        return Err("profile");
    }
    let mut text = String::new();
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open(path)
        .map_err(|_| "profile")?;
    file.take(LIMIT + 1)
        .read_to_string(&mut text)
        .map_err(|_| "profile")?;
    if text.len() as u64 > LIMIT {
        return Err("profile");
    }
    let locked = meta.uid() != rustix::process::getuid().as_raw()
        || meta.permissions().readonly()
        || meta.nlink() != 1;
    Ok(SettingsFile {
        path: path.into(),
        original: Some(text),
        mode: meta.mode() & 0o777,
        locked,
    })
}

fn section(line: &str) -> Option<&str> {
    line.trim().strip_prefix('[')?.strip_suffix(']')
}

fn inspect(text: &str) -> (Option<&str>, bool) {
    let (mut active, mut locked, mut theme) = (false, false, None);
    for line in text.lines() {
        if let Some(group) = section(line) {
            active = group == "Settings" || group == "Settings][$i";
            locked |= matches!(group, "$i" | "Settings][$i");
        } else if active && let Some((key, value)) = line.split_once('=') {
            if key.trim() == "gtk-theme-name" {
                theme = Some(value.trim());
            }
            locked |= key.trim() == "gtk-theme-name[$i]";
        }
    }
    (theme, locked)
}

fn change_text(source: &str, theme: &str) -> String {
    let end = if source.contains("\r\n") {
        "\r\n"
    } else {
        "\n"
    };
    let mut out = String::with_capacity(source.len() + 48);
    let (mut active, mut seen, mut header) = (false, false, None);
    for line in source.split_inclusive('\n') {
        if let Some(group) = section(line) {
            active = group == "Settings";
            out.push_str(line);
            if active {
                header = Some(out.len());
            }
        } else if active
            && line
                .split_once('=')
                .is_some_and(|(key, _)| key.trim() == "gtk-theme-name")
        {
            out.push_str(&format!("gtk-theme-name={theme}"));
            if line.ends_with('\n') {
                out.push_str(end);
            }
            seen = true;
        } else {
            out.push_str(line);
        }
    }
    if !seen {
        let pos = header.unwrap_or(out.len());
        let mut patch = String::new();
        if pos > 0 && !out[..pos].ends_with('\n') {
            patch.push_str(end);
        }
        if header.is_none() {
            patch.push_str("[Settings]");
            patch.push_str(end);
        }
        patch.push_str(&format!("gtk-theme-name={theme}{end}"));
        out.insert_str(pos, &patch);
    }
    out
}

impl SettingsFile {
    fn entry(&self) -> Value {
        let (name, policy) = inspect(self.original.as_deref().unwrap_or_default());
        json!({"value":name,"locked":self.locked||policy})
    }
    fn replace(&self, expected: Option<&str>, next: Option<&str>) -> Result<()> {
        let snapshot = read_file(&self.path)?;
        if snapshot.original.as_deref() != expected || snapshot.mode != self.mode || snapshot.locked
        {
            return Err("changed");
        }
        if expected == next {
            return Ok(());
        }
        let Some(content) = next else {
            return fs::remove_file(&self.path).map_err(|_| "write");
        };
        if content.len() as u64 > LIMIT {
            return Err("profile");
        }
        let dir = self.path.parent().ok_or("profile")?;
        fs::create_dir_all(dir).map_err(|_| "write")?;
        let temp = dir.join(format!(".lumen-gtk-{}.tmp", std::process::id()));
        let mut file = fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&temp)
            .map_err(|_| "write")?;
        let result = (|| {
            use std::os::unix::fs::PermissionsExt;
            file.write_all(content.as_bytes())
                .and_then(|()| file.set_permissions(fs::Permissions::from_mode(self.mode)))
                .and_then(|()| file.sync_all())
                .map_err(|_| "write")?;
            if read_file(&self.path)?.original.as_deref() != expected {
                return Err("changed");
            }
            if expected.is_some() {
                fs::rename(&temp, &self.path)
            } else {
                fs::hard_link(&temp, &self.path)
            }
            .map_err(|_| "write")
        })();
        let _ = fs::remove_file(temp);
        result
    }
}

fn files() -> Result<Vec<SettingsFile>> {
    let config = location("XDG_CONFIG_HOME", ".config")?;
    ["gtk-3.0", "gtk-4.0"]
        .iter()
        .map(|dir| read_file(&config.join(dir).join("settings.ini")))
        .collect()
}

async fn state(files: &[SettingsFile]) -> Result<Value> {
    let live = theme_selection::platform(PLATFORM, &["--gtk-state"]).await?;
    let theme = live["theme"].as_str().ok_or("unavailable")?;
    let entries: Vec<_> = files.iter().map(SettingsFile::entry).collect();
    let repair = entries
        .iter()
        .any(|e| e["value"].as_str().is_some_and(|v| v != theme));
    Ok(
        json!({"theme":theme,"userSet":live["userSet"].as_bool().ok_or("unavailable")?,
             "locked":live["locked"]!=false || entries.iter().any(|e| e["locked"]==true),
             "entries":entries,"outOfSync":repair}),
    )
}

// Some packs keep images or imported stylesheets outside gtk-3.x under their own names.
fn artwork(path: PathBuf, remaining: &mut usize) -> bool {
    let mut pending = vec![path];
    while let Some(path) = pending.pop() {
        if *remaining == 0 {
            return false;
        }
        *remaining -= 1;
        let Ok(meta) = path.symlink_metadata() else {
            return false;
        };
        if meta.is_dir() {
            let Ok(entries) = path.read_dir() else {
                return false;
            };
            for entry in entries {
                let Ok(entry) = entry else { return false };
                if pending.len() >= *remaining
                    || entry.file_name().as_encoded_bytes().starts_with(b".")
                {
                    return false;
                }
                pending.push(entry.path());
            }
        } else if (!meta.is_file() && !meta.is_symlink())
            || !path.extension().and_then(|e| e.to_str()).is_some_and(|e| {
                matches!(
                    e.to_ascii_lowercase().as_str(),
                    "css" | "png" | "svg" | "svgz" | "jpg" | "jpeg" | "webp" | "xpm" | "gresource"
                )
            })
        {
            return false;
        }
    }
    true
}

// A directory shared with a window manager or used as a source checkout is not solely a GTK style.
fn standalone(path: &Path) -> bool {
    let Ok(mut entries) = path.read_dir() else {
        return false;
    };
    let mut remaining = 32768;
    entries.all(|entry| {
        let Ok(entry) = entry else { return false };
        let name = entry.file_name();
        let Some(name) = name.to_str() else {
            return false;
        };
        let lower = name.to_ascii_lowercase();
        if name.starts_with('.')
            || matches!(
                name,
                "gtk-2.0"
                    | "gnome-shell"
                    | "cinnamon"
                    | "xfwm4"
                    | "metacity-1"
                    | "openbox-3"
                    | "unity"
            )
        {
            return false;
        }
        let stem = lower.split(['.', '-', '_']).next().unwrap_or("");
        matches!(
            stem,
            "readme" | "authors" | "licence" | "license" | "licenses" | "copying"
        ) || matches!(name, "assets" | "index.theme" | "settings.ini")
            || lower.ends_with(".css")
            || name.strip_prefix("gtk-").is_some_and(|v| {
                v.split_once('.').is_some_and(|(major, minor)| {
                    matches!(major, "3" | "4") && minor.parse::<u8>().is_ok()
                })
            })
            || artwork(entry.path(), &mut remaining)
    })
}

async fn library_catalog() -> Result<Value> {
    let mut catalog = scan()?;
    let state = state(&files()?).await?;
    let configured: BTreeSet<_> = state["entries"]
        .as_array()
        .ok_or("unavailable")?
        .iter()
        .filter_map(|e| e["value"].as_str())
        .collect();
    catalog
        .occupied
        .extend(configured.iter().map(|s| s.to_string()));
    let themes: Vec<_> = catalog.installed.iter().map(|(name, path)| {
        let root = path.parent();
        let personal = root == Some(catalog.root.as_path())
            || (root.is_some() && root == catalog.legacy.as_deref());
        let protected = !personal || catalog.duplicates.contains(name) || !standalone(path);
        json!({"id":name,"name":name,"directory":path,"personalRoot":root,"protected":protected})
    }).collect();
    Ok(
        json!({"userRoot":catalog.root,"occupied":catalog.occupied,"themes":themes,
              "inUse":configured,"state":state}),
    )
}

pub(super) async fn handle(op: &str) -> Result<Value> {
    let library_op = match op {
        "--gtk-list" => Some("--list"),
        "--gtk-install" => Some("--install"),
        "--gtk-remove" => Some("--remove"),
        _ => None,
    };
    if let Some(op) = library_op {
        return theme_library::library(PLATFORM, LOCK, reserved, op, library_catalog).await;
    }
    let req = theme_selection::read_request()?;
    let theme = req["theme"]
        .as_str()
        .filter(|s| valid(s))
        .ok_or("invalid")?;
    let _lock = (op == "--gtk-apply")
        .then(|| theme_selection::session_lock(LOCK))
        .transpose()?;
    if !scan()?.installed.contains_key(theme) {
        return Err("missing");
    }
    let sample = theme_selection::sample(PLATFORM, "--gtk-preview", theme).await?;
    if op == "--gtk-preview" {
        return Ok(sample);
    }
    let files = files()?;
    let before = state(&files).await?;
    if before["locked"] != false {
        return Err("locked");
    }
    if req["before"] != before || req["stamp"] != sample["stamp"] {
        return Err("changed");
    }
    let changes: Vec<_> = files
        .iter()
        .map(|f| change_text(f.original.as_deref().unwrap_or_default(), theme))
        .collect();
    let mut written = 0;
    let mut live_changed = false;
    let previous = before["theme"].as_str().ok_or("invalid")?;
    let explicit = before["userSet"] == true;
    let result = async {
        for (file, text) in files.iter().zip(&changes) {
            file.replace(file.original.as_deref(), Some(text))?;
            written += 1;
        }
        if previous != theme {
            let origin = if explicit { "explicit" } else { "default" };
            theme_selection::platform(PLATFORM, &["--gtk-set", previous, theme, origin]).await?;
            live_changed = true;
        }
        let current = state(&self::files()?).await?;
        if current["theme"] != theme
            || !current["entries"]
                .as_array()
                .is_some_and(|entries| entries.iter().all(|entry| entry["value"] == theme))
        {
            return Err("write");
        }
        Ok(json!({"state":current}))
    }
    .await;
    if result.is_err() {
        let mut recovered = true;
        if live_changed {
            let restore = if explicit {
                vec!["--gtk-set", theme, previous, "explicit"]
            } else {
                vec!["--gtk-reset", theme]
            };
            recovered = theme_selection::platform(PLATFORM, &restore).await.is_ok();
        }
        for i in (0..written).rev() {
            recovered &= files[i]
                .replace(Some(&changes[i]), files[i].original.as_deref())
                .is_ok();
        }
        if !recovered {
            return Err("changed");
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn theme_ids_are_single_names_without_gtk_variant_or_path() {
        assert!(valid("Breeze Dark"));
        for name in ["", ".", "../Breeze", "A:B", "Breeze\n", "A\\B"] {
            assert!(!valid(name));
        }
    }

    #[test]
    fn gtk_only_updates_its_key_in_settings() {
        let input = "[Other]\r\ngtk-theme-name=Other\r\n[Settings]\r\n# note\r\ngtk-theme-name=Old";
        assert_eq!(change_text(input, "New"), input.replace("=Old", "=New"));
        assert_eq!(
            change_text("[Settings]", "New"),
            "[Settings]\ngtk-theme-name=New\n"
        );
        assert!(inspect("[Settings][$i]\ngtk-theme-name=A").1);
        assert!(inspect("[Settings]\ngtk-theme-name[$i]=A").1);
    }
}
