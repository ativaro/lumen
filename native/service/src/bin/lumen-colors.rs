//! Discover installed schemes, preview Plasma's real palette in a disposable profile,
//! and apply only the scheme revision and accent that the user previewed.
#[path = "lumen-colors/day_night.rs"]
mod day_night;
#[path = "lumen-colors/editor.rs"]
mod editor;
#[path = "lumen-colors/effects.rs"]
mod effects;
#[path = "lumen-colors/library.rs"]
mod library;
#[path = "lumen-colors/night_light.rs"]
mod night_light;
#[path = "lumen-colors/schemes.rs"]
mod schemes;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    env, fs,
    io::{self, Read},
    os::unix::fs::DirBuilderExt,
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::{io::AsyncWriteExt, process::Command, time::timeout};

type Result<T> = std::result::Result<T, &'static str>;
const MAX_SCHEME: u64 = 1024 * 1024;
struct Scheme {
    id: String,
    title: String,
    digest: String,
    content: Vec<u8>,
}

fn field<'a>(s: &'a str, section: &str, key: &str) -> Option<&'a str> {
    let mut inside = false;
    for line in s.lines().map(str::trim) {
        if line.starts_with('[') {
            inside = line.strip_prefix('[').and_then(|s| s.strip_suffix(']')) == Some(section);
        } else if inside
            && let Some((name, value)) = line.split_once('=')
            && name.trim() == key
        {
            return Some(value.trim());
        }
    }
    None
}

fn user_schemes() -> Option<PathBuf> {
    env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|d| d.is_absolute())
        .or_else(|| {
            env::var_os("HOME")
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
                .map(|p| p.join(".local/share"))
        })
        .map(|p| p.join("color-schemes"))
}

fn roots() -> Vec<PathBuf> {
    let system = env::var_os("XDG_DATA_DIRS")
        .filter(|p| !p.is_empty())
        .unwrap_or_else(|| "/usr/local/share:/usr/share".into());
    user_schemes()
        .into_iter()
        .chain(
            env::split_paths(&system)
                .filter(|d| d.is_absolute())
                .map(|p| p.join("color-schemes")),
        )
        .collect()
}

fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 255
        && !id.contains('/')
        && !id.chars().any(char::is_control)
        && !matches!(id, "." | "..")
}
fn scheme(path: &Path, lang: &str) -> Option<Scheme> {
    let id = path.file_stem()?.to_str()?;
    if !valid_id(id) || path.extension()?.to_str()? != "colors" {
        return None;
    }
    let meta = path.metadata().ok()?;
    if !meta.is_file() || meta.len() > MAX_SCHEME {
        return None;
    }
    let mut content = Vec::new();
    fs::File::open(path)
        .ok()?
        .take(MAX_SCHEME + 1)
        .read_to_end(&mut content)
        .ok()?;
    if content.len() as u64 > MAX_SCHEME {
        return None;
    }
    let source = std::str::from_utf8(&content).ok()?;
    let title = field(source, "General", &format!("Name[{lang}]"))
        .or_else(|| field(source, "General", "Name"))
        .filter(|s| !s.is_empty())
        .unwrap_or(id);
    Some(Scheme {
        id: id.to_string(),
        title: title.to_string(),
        digest: Sha256::digest(&content)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect(),
        content,
    })
}
fn lookup(id: &str) -> Result<Scheme> {
    if !valid_id(id) {
        return Err("invalid");
    }
    let path = roots()
        .iter()
        .map(|root| root.join(format!("{id}.colors")))
        .find(|p| p.is_file())
        .ok_or("missing")?;
    scheme(&path, "en").ok_or("missing")
}
fn catalog() -> Vec<Value> {
    let mut rows = BTreeMap::new();
    let lang = env::var("LUMEN_LANGUAGE").unwrap_or_default();
    for root in roots() {
        for e in fs::read_dir(root).into_iter().flatten().flatten() {
            if let Some(s) = scheme(&e.path(), &lang) {
                rows.entry(s.id.clone())
                    .or_insert_with(|| json!({"id":s.id,"name":s.title,"file":s.digest}));
            }
        }
    }
    let mut removal = library::removable();
    rows.into_iter()
        .map(|(id, mut row)| {
            row["removal"] = json!(removal.remove(&id));
            row
        })
        .collect()
}

struct Profile(PathBuf);
impl Profile {
    fn new() -> Result<Self> {
        let root = env::var_os("XDG_RUNTIME_DIR")
            .map(PathBuf::from)
            .filter(|r| r.is_absolute())
            .ok_or("preview")?;
        let mut bytes = [0_u8; 16];
        fs::File::open("/dev/urandom")
            .and_then(|mut f| f.read_exact(&mut bytes))
            .map_err(|_| "preview")?;
        let dir = root.join(format!("lumen-palette-{:032x}", u128::from_ne_bytes(bytes)));
        fs::DirBuilder::new()
            .mode(0o700)
            .create(&dir)
            .map_err(|_| "preview")?;
        Ok(Self(dir))
    }
}
impl Drop for Profile {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn hex(color: &str) -> bool {
    color.len() == 7
        && color.starts_with('#')
        && color.as_bytes()[1..].iter().all(u8::is_ascii_hexdigit)
}

async fn preview(scheme: &Scheme, accent: &str) -> Result<Value> {
    let profile = Profile::new()?;
    let dir = &profile.0;
    let data = dir.join("data");
    fs::create_dir_all(data.join("color-schemes")).map_err(|_| "preview")?;
    fs::write(
        data.join("color-schemes/LumenSample.colors"),
        &scheme.content,
    )
    .map_err(|_| "preview")?;
    fs::write(
        dir.join("kdeglobals"),
        "[General]\nColorScheme=LumenSample\n",
    )
    .map_err(|_| "preview")?;
    // Palette generation must not send PaletteChanged or a KWin animation request to the user's session.
    let result = timeout(
        Duration::from_secs(4),
        Command::new("/usr/bin/plasma-apply-colorscheme")
            .args(["--accent-color", accent])
            .env("HOME", dir)
            .env("XDG_CONFIG_HOME", dir)
            .env("XDG_CONFIG_DIRS", dir)
            .env("XDG_CACHE_HOME", dir)
            .env("XDG_DATA_HOME", &data)
            .env("XDG_DATA_DIRS", &data)
            .env("XDG_RUNTIME_DIR", dir)
            .env("XDG_STATE_HOME", dir)
            .env("QT_QPA_PLATFORM", "offscreen")
            .env("DBUS_SESSION_BUS_ADDRESS", "unix:path=/dev/null")
            .env("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=/dev/null")
            .env_remove("WAYLAND_DISPLAY")
            .env_remove("DISPLAY")
            .kill_on_drop(true)
            .output(),
    )
    .await
    .map_err(|_| "preview")?
    .map_err(|_| "unavailable")?;
    if !result.status.success() {
        return Err("preview");
    }
    let mut sample = platform(&json!({"op":"sample","path":dir.join("kdeglobals")})).await?;
    sample["file"] = json!(scheme.digest);
    Ok(sample)
}
async fn platform(request: &Value) -> Result<Value> {
    platform_input(&[], request.to_string().as_bytes()).await
}
async fn platform_input(args: &[&str], data: &[u8]) -> Result<Value> {
    let exe = env::current_exe()
        .map_err(|_| "unavailable")?
        .with_file_name("lumen-color-platform");
    let mut child = Command::new(exe)
        .env("QT_QPA_PLATFORM", "offscreen")
        .kill_on_drop(true)
        .stdout(Stdio::piped())
        .args(args)
        .stdin(Stdio::piped())
        .spawn()
        .map_err(|_| "unavailable")?;
    child
        .stdin
        .take()
        .ok_or("unavailable")?
        .write_all(data)
        .await
        .map_err(|_| "unavailable")?;
    let result = timeout(Duration::from_secs(8), child.wait_with_output())
        .await
        .map_err(|_| "timeout")?
        .map_err(|_| "unavailable")?;
    if !result.status.success() {
        return Err("unavailable");
    }
    serde_json::from_slice(&result.stdout).map_err(|_| "unavailable")
}
async fn run(op: &str) -> Result<Value> {
    if op == "--effects" {
        return effects::control(None).await;
    }
    if op == "--day-night-forecast" {
        return day_night::forecast();
    }
    if op == "--day-night" {
        return day_night::control(None).await;
    }
    if matches!(op, "--night-light" | "--night-stop") {
        return night_light::control(op, &Value::Null).await;
    }
    if op == "--list" {
        let mut value = platform(&json!({"op":"state"})).await?;
        value["schemes"] = json!(catalog());
        return Ok(value);
    }
    if !matches!(
        op,
        "--preview"
            | "--apply"
            | "--night-preview"
            | "--night-apply"
            | "--day-night-apply"
            | "--effect-apply"
            | "--scheme-export"
            | "--scheme-remove"
            | "--scheme-import"
            | "--scheme-palette"
            | "--scheme-edit-preview"
            | "--scheme-details"
            | "--scheme-edit"
            | "--scheme-variant"
    ) {
        return Err("invalid");
    }
    let mut input = Vec::new();
    io::stdin()
        .take(16385)
        .read_to_end(&mut input)
        .map_err(|_| "invalid")?;
    if input.len() > 16384 {
        return Err("invalid");
    }
    let mut req: Value = serde_json::from_slice(&input).map_err(|_| "invalid")?;
    if matches!(
        op,
        "--scheme-import"
            | "--scheme-palette"
            | "--scheme-edit-preview"
            | "--scheme-details"
            | "--scheme-edit"
            | "--scheme-variant"
            | "--scheme-export"
            | "--scheme-remove"
    ) {
        return schemes::control(op, &req).await;
    }
    if op == "--effect-apply" {
        return effects::control(Some(req)).await;
    }
    if op == "--day-night-apply" {
        return day_night::control(Some(req)).await;
    }
    if matches!(op, "--night-preview" | "--night-apply") {
        return night_light::control(op, &req).await;
    }
    let s = lookup(req["scheme"].as_str().ok_or("invalid")?)?;
    if req["file"] != s.digest {
        return Err("changed");
    }
    let accent = match req["mode"].as_str() {
        Some("scheme") => "transparent",
        Some("custom" | "wallpaper") => {
            req["color"].as_str().filter(|v| hex(v)).ok_or("invalid")?
        }
        _ => return Err("invalid"),
    };
    if op == "--preview" {
        return preview(&s, accent).await;
    }
    let _lock = library::lock()?;
    req["op"] = json!("apply");
    platform(&req).await
}
#[tokio::main(flavor = "current_thread")]
async fn main() {
    let result = run(&env::args().nth(1).unwrap_or_default()).await;
    println!("{}", result.unwrap_or_else(|error| json!({"error":error})));
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn boundaries_and_color_values() {
        assert!(valid_id("Breeze Light"));
        assert!(!valid_id("../BreezeLight"));
        assert!(!valid_id("a\nb"));
        assert!(hex("#00aAfF"));
        assert!(!hex("#abcd"));
        assert!(!hex("red;cmd"));
    }
    #[test]
    fn localized_name_and_exact_group() {
        let data = "[Colors:Window][Inactive]\nForegroundNormal=wrong\n[Colors:Window]\nForegroundNormal=0,0,0\n[General]\nName[de]=Eigene Farben\n";
        assert_eq!(field(data, "General", "Name[de]"), Some("Eigene Farben"));
        assert_eq!(
            field(data, "Colors:Window", "ForegroundNormal"),
            Some("0,0,0")
        );
    }
}
