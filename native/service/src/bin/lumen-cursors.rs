//! Enumerate installed pointer themes, resolve their inherited preview shapes and
//! apply a selection through KConfig. Local packages are installed separately.
#[path = "lumen-cursors/library.rs"]
mod library;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

type Result<T> = std::result::Result<T, &'static str>;
type Catalogue = BTreeMap<String, Theme>;
struct Theme {
    title: String,
    directories: Vec<PathBuf>,
    parents: Vec<String>,
    hidden: bool,
    has_cursors: bool,
}

fn platform(request: &Value) -> Result<Value> {
    let exe = env::current_exe()
        .map_err(|_| "read")?
        .with_file_name("lumen-cursor-platform");
    let mut child = Command::new(exe)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|_| "read")?;
    child
        .stdin
        .take()
        .ok_or("read")?
        .write_all(request.to_string().as_bytes())
        .map_err(|_| "read")?;
    let out = child.wait_with_output().map_err(|_| "read")?;
    if !out.status.success() {
        return Err("read");
    }
    serde_json::from_slice(&out.stdout).map_err(|_| "read")
}

fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id != "."
        && id != ".."
        && id.len() <= 255
        && !id.contains('/')
        && !id.chars().any(char::is_control)
}

fn metadata(dir: &Path) -> BTreeMap<String, String> {
    let path = dir.join("index.theme");
    let Ok(info) = path.metadata() else {
        return BTreeMap::new();
    };
    if !info.is_file() || info.len() > 1024 * 1024 {
        return BTreeMap::new();
    }
    let Ok(text) = fs::read_to_string(path) else {
        return BTreeMap::new();
    };
    let mut inside = false;
    let mut values = BTreeMap::new();
    for line in text.lines().map(str::trim) {
        if line.starts_with('[') {
            inside = line == "[Icon Theme]";
            continue;
        }
        if inside && let Some((key, val)) = line.split_once('=') {
            values.insert(key.trim().to_owned(), val.trim().to_owned());
        }
    }
    values
}

fn catalogue(path: &str, lang: &str, home: &Path) -> Catalogue {
    let mut themes = Catalogue::new();
    for item in env::split_paths(path) {
        let root = match item.strip_prefix("~") {
            Ok(tail) => home.join(tail),
            Err(_) => item,
        };
        if !root.is_absolute() {
            continue;
        }
        let Ok(entries) = root.read_dir() else {
            continue;
        };
        for e in entries.flatten() {
            let Some(id) = e.file_name().to_str().map(str::to_owned) else {
                continue;
            };
            if !valid_id(&id) {
                continue;
            }
            let dir = e.path();
            let has_cursors = dir.join("cursors").is_dir() || dir.join("cursors_scalable").is_dir();
            let m = metadata(&dir);
            if !has_cursors && m.is_empty() {
                continue;
            }
            if let Some(existing) = themes.get_mut(&id) {
                existing.directories.push(dir);
                existing.has_cursors |= has_cursors;
                continue;
            }
            let title = m
                .get(&format!("Name[{lang}]"))
                .or_else(|| m.get("Name"))
                .filter(|s| !s.is_empty())
                .unwrap_or(&id)
                .clone();
            let parents = m
                .get("Inherits")
                .into_iter()
                .flat_map(|v| v.split([',', ';']).map(str::trim))
                .filter(|s| valid_id(s))
                .map(str::to_owned)
                .collect();
            themes.insert(
                id,
                Theme {
                    title,
                    directories: vec![dir],
                    parents,
                    hidden: m
                        .get("Hidden")
                        .is_some_and(|v| v.eq_ignore_ascii_case("true")),
                    has_cursors,
                },
            );
        }
    }
    themes
}

// A partial theme may inherit cursors. Search it before its parents; guard cyclic inheritance.
fn find_shape(
    themes: &Catalogue,
    id: &str,
    names: &[&str],
    seen: &mut BTreeSet<String>,
) -> Option<Value> {
    if seen.len() >= 64 || !seen.insert(id.to_owned()) {
        return None;
    }
    let theme = themes.get(id)?;
    let mut shape = json!({});
    for (key, folder) in [("raster", "cursors"), ("svg", "cursors_scalable")] {
        for path in theme
            .directories
            .iter()
            .flat_map(|dir| names.iter().map(move |name| dir.join(folder).join(name)))
        {
            let file = if key == "svg" {
                path.join("metadata.json")
            } else {
                path.clone()
            };
            if file.is_file() {
                shape[key] = json!(path);
                break;
            }
        }
    }
    if !shape.as_object()?.is_empty() {
        return Some(shape);
    }
    theme
        .parents
        .iter()
        .find_map(|parent| find_shape(themes, parent, names, seen))
}

fn run() -> Result<Value> {
    let command = env::args().nth(1).ok_or("invalid")?;
    let _guard = matches!(command.as_str(), "--install" | "--remove" | "--apply")
        .then(library::lock)
        .transpose()?;
    let data = platform(&json!({"op":"read"}))?;
    let state = data.get("state").ok_or("read")?;
    let active = state["theme"].as_str().ok_or("read")?;
    let lang = env::var("LUMEN_LANGUAGE")
        .or_else(|_| env::var("LANGUAGE"))
        .unwrap_or_default();
    let lang = lang.split([':', '_', '-', '.']).next().unwrap_or("");
    let home = PathBuf::from(env::var_os("HOME").ok_or("read")?);
    let path = data["path"].as_str().ok_or("read")?;
    let root = library::user_root(path, &home);
    let mut themes = catalogue(path, lang, &home);
    themes.entry("default".to_owned()).or_insert_with(|| Theme {
        title: "default".to_owned(),
        directories: Vec::new(),
        parents: Vec::new(),
        hidden: false,
        has_cursors: false,
    });
    let selectable =
        |id: &str, t: &Theme| (t.has_cursors && !t.hidden) || id == "default" || id == active;
    if command == "--list" {
        let rows: Vec<_> = themes
            .iter()
            .filter(|(id, t)| selectable(id, t))
            .map(|(id, t)| json!({"id":id,"name":t.title,"removal":root.as_ref().and_then(|r|library::removal_token(r,id,active,&themes))}))
            .collect();
        return Ok(json!({"state":state,"themes":rows,"canInstall":root.is_some()}));
    }
    let mut bytes = Vec::new();
    io::stdin()
        .take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| "invalid")?;
    if bytes.len() > 65536 {
        return Err("invalid");
    }
    let req: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid")?;
    if matches!(command.as_str(), "--install" | "--remove") {
        if state["themeLocked"] == true {
            return Err("locked");
        }
        let root = root.ok_or("write")?;
        if command == "--install" {
            return library::install(&root, path, &home, active, &req);
        }
        let id = req["theme"].as_str().ok_or("invalid")?;
        let token = library::removal_token(&root, id, active, &themes).ok_or("protected")?;
        if req["token"].as_str() != Some(&token) {
            return Err("changed");
        }
        let status = Command::new("/usr/bin/gio")
            .args(["trash", "--"])
            .arg(root.join(id))
            .status()
            .map_err(|_| "write")?;
        return if status.success() {
            Ok(json!({"removed":true}))
        } else {
            Err("write")
        };
    }
    let id = req["theme"].as_str().ok_or("invalid")?;
    let size = req["size"].as_i64().ok_or("invalid")?;
    if !valid_id(id) {
        return Err("invalid");
    }
    if command == "--apply" && req.get("before") != Some(state) {
        return Err("changed");
    }
    let inherited_theme = req["inheritTheme"].as_bool().unwrap_or(false);
    let inherited_size = req["inheritSize"].as_bool().unwrap_or(false);
    let retain_theme = command == "--apply" && (inherited_theme || id == active);
    if !retain_theme && !themes.get(id).is_some_and(|t| selectable(id, t)) {
        return Err("missing");
    }
    if !inherited_size && !(0..=512).contains(&size) && Some(size) != state["size"].as_i64() {
        return Err("invalid");
    }
    match command.as_str() {
        "--preview" => {
            let mut shapes = vec![];
            for aliases in [
                ["left_ptr", "default"],
                ["xterm", "text"],
                ["hand2", "pointer"],
            ] {
                shapes.push(
                    find_shape(&themes, id, &aliases, &mut BTreeSet::new())
                        .unwrap_or_else(|| json!({})),
                );
            }
            let preview_size = if size <= 0 { 24 } else { size.min(128) };
            platform(&json!({"op":"preview","size":preview_size,"shapes":shapes}))
        }
        "--apply" => platform(&json!({"op":"apply","before":state,"theme":id,"size":size,
                "inheritTheme":inherited_theme,"inheritSize":inherited_size})),
        _ => Err("invalid"),
    }
}
fn main() {
    println!("{}", run().unwrap_or_else(|e| json!({"error":e})));
}
