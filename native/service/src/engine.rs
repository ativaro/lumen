//! The OpenCode engines of the desktop's conversations: the service starts, supervises and ends
//! them. One engine serves one profile (the view's environment, directory and options); a profile
//! asked for again reuses its engine while it answers. A conversation ends only its own work; an
//! engine ends once no turn holds it and nothing runs in it: when a view or a turn is done with it,
//! else after ten minutes of rest. A changed server binding, `quit` and the service's end end it at
//! once. Each leads its own process group, which is ended with it, and is told to end should the
//! service die first.
use crate::texts::Texts;
use lumen_engine::{Client, python};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, HashMap};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::rc::{Rc, Weak};
use std::time::Duration;
use tokio::io::AsyncReadExt;
use tokio::process::{Child, Command};
use tokio::time::Instant;

/// How much of an engine's output is kept for the startup diagnosis.
const LOG: usize = 8000;
/// The largest engine answer the desktop reads: a conversation's newest hundred messages with their
/// tool output.
const ANSWER: usize = 16 * 1024 * 1024;
const IDLE: Duration = Duration::from_secs(600);
/// How long an engine may take to say what runs in it: one that hangs holds nobody else up.
pub const LOOK: Duration = Duration::from_secs(2);

pub type Env = BTreeMap<String, String>;

/// The provider id of the person's own model program (`policy.local_server`).
pub const LOCAL: &str = "lumen-local";

/// A refusal in the request's language; `reset` when the conversation must start anew, `facts`
/// for the diagnosis (the engine's startup, an answer's summary). An empty message is a request the
/// service cannot read.
#[derive(Debug)]
pub struct Failure {
    pub message: String,
    pub reset: bool,
    pub facts: Value,
}

impl Failure {
    pub fn new(message: String) -> Self {
        Self {
            message,
            reset: false,
            facts: Value::Null,
        }
    }
    fn reset(message: String) -> Self {
        Self {
            reset: true,
            ..Self::new(message)
        }
    }
    pub fn invalid() -> Self {
        Self::new(String::new())
    }
    /// Lumen's own engine is not installed yet; the view offers Lumen Updater.
    fn setup(message: String) -> Self {
        Self {
            facts: json!({"engine_setup_required": true}),
            ..Self::new(message)
        }
    }
    /// The answer to the view: `{"failed": …, "reset": …}`, or `invalid_request`.
    pub fn answer(self) -> Value {
        if self.message.is_empty() {
            return json!({"error": "invalid_request"});
        }
        let mut answer = json!({"failed": self.message, "reset": self.reset});
        if let Value::Object(facts) = self.facts {
            for (key, value) in facts {
                answer[key] = value;
            }
        }
        answer
    }
}

/// Why the server binding of an engine no longer holds: the pairing or the inherited
/// configuration broke, or the pairing changed since the engine started.
fn unbound(t: &Texts, now: Option<&String>, then: Option<&String>) -> Option<Failure> {
    match now {
        None => Some(Failure::reset(t.tr("Die private Server-Werkzeugkonfiguration ist ungültig. Bitte die Serververbindung prüfen."))),
        Some(now) if then.is_some_and(|then| then != now) => Some(Failure::reset(t.tr(
            "Die Serververbindung wurde geändert. Bitte die Nachricht in einem neuen Gespräch erneut senden.",
        ))),
        Some(_) => None,
    }
}

/// Which engine a request means: one the service manages for the view's profile, or one the caller
/// started itself (`url` and `password`), which is used as it is.
pub enum Spec {
    Managed {
        key: String,
        directory: String,
        env: Env,
        /// The view's own environment: the engine program and its database are the view's also
        /// for a learning engine, whose profile has folders of its own.
        view: Env,
        project_config: bool,
        research: bool,
        local: String,
        /// The person's own model program: `{"url", "models"}`, or null.
        server: Value,
    },
    Attached {
        url: String,
        password: String,
        directory: String,
    },
}

pub fn strings(value: &Value) -> Option<Env> {
    value
        .as_object()?
        .iter()
        .map(|(k, v)| Some((k.clone(), v.as_str()?.to_owned())))
        .collect()
}

impl Spec {
    /// `"engine": {"directory", "env", "project_config", "research", "environment"}` or
    /// `{"url", "password", "directory"}`, with the model policy that may pin a local model.
    pub fn of(request: &Value, t: &Texts) -> Result<Self, Failure> {
        let engine = &request["engine"];
        let invalid = Failure::invalid;
        let directory = engine["directory"]
            .as_str()
            .filter(|d| d.starts_with('/'))
            .ok_or_else(invalid)?
            .to_owned();
        if let Some(url) = engine["url"].as_str() {
            return Ok(Self::Attached {
                url: url.into(),
                password: engine["password"].as_str().ok_or_else(invalid)?.into(),
                directory,
            });
        }
        let view = strings(&engine["env"]).ok_or_else(invalid)?;
        let mut env = view.clone();
        // A learning engine's own profile: its folders, configuration and tools only.
        env.extend(strings(&engine["environment"]).unwrap_or_default());
        let policy = &request["policy"];
        let local = if policy["privacy"] == "local" {
            let model = policy["local_model"].as_str().unwrap_or_default();
            if !model.contains('/') {
                return Err(Failure::new(t.tr(
                    "Für lokale Verarbeitung zuerst ein lokales Modell auswählen.",
                )));
            }
            model.to_owned()
        } else {
            String::new()
        };
        let project_config = engine["project_config"] != false;
        let research = engine["research"] == true;
        let server = policy["local_server"].clone();
        let identity = json!({"directory": directory, "env": env, "project_config": project_config,
            "research": research, "local": local, "server": server});
        Ok(Self::Managed {
            key: hex(&Sha256::digest(identity.to_string())),
            directory,
            env,
            view,
            project_config,
            research,
            local,
            server,
        })
    }
}

/// The engine's name for the program at `url`. One name per address: a key saved for one program
/// is never sent to another one.
pub fn local_id(url: &str) -> String {
    format!("{LOCAL}-{}", &hex(&Sha256::digest(url))[..8])
}

/// The provider entry of the person's own model program, in the engine's configuration.
fn add_local_server(config: &mut Map<String, Value>, server: &Value) -> Option<()> {
    let url = server["url"].as_str()?;
    let models: Map<String, Value> = server["models"]
        .as_array()?
        .iter()
        .filter_map(|id| {
            let tools = json!({"tools": true, "input": ["text"], "output": ["text"]});
            Some((id.as_str()?.to_owned(), json!({"capabilities": tools})))
        })
        .collect();
    config
        .entry("providers")
        .or_insert_with(|| json!({}))
        .as_object_mut()?
        .insert(
            local_id(url),
            json!({"name": "Lokales Programm",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": url}, "models": models}),
        );
    Some(())
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub(crate) fn data_home(env: &Env) -> PathBuf {
    match env.get("XDG_DATA_HOME").filter(|v| !v.is_empty()) {
        Some(path) => PathBuf::from(path),
        None => Path::new(env.get("HOME").map_or("", String::as_str)).join(".local/share"),
    }
}

/// The engine Lumen installs for itself (`lumen_setup.install_engine`).
pub fn managed(env: &Env) -> PathBuf {
    data_home(env)
        .join("lumen/engine")
        .join(lumen_engine::VERSION)
        .join("opencode")
}

pub fn managed_v2(env: &Env) -> PathBuf {
    data_home(env)
        .join("lumen/engine")
        .join(lumen_engine::V2_VERSION)
        .join("opencode")
}

/// The archive and executable belong to the same reviewed release. Checking the
/// package must not start an engine or replace a running desktop service.
const V2_FILE_BYTES: u64 = 271_288_496;
const V2_FILE_SHA256: &str = "e92f7128630d206bd32ae5a8e9adfed106b1c97082ffdc591e742ae6a396d34f";
const V2_ARCHIVE_BYTES: u64 = 129_773_307;
const V2_ARCHIVE_SHA256: &str = "528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217";

pub fn valid_v2(path: &Path) -> bool {
    if !cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        return false;
    }
    let Ok(mut file) = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    else {
        return false;
    };
    if !file
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() == V2_FILE_BYTES && m.mode() & 0o100 != 0)
    {
        return false;
    }
    let mut digest = ring::digest::Context::new(&ring::digest::SHA256);
    let mut block = vec![0; 128 * 1024];
    loop {
        match std::io::Read::read(&mut file, &mut block) {
            Ok(0) => break,
            Ok(n) => digest.update(&block[..n]),
            Err(_) => return false,
        }
    }
    hex(digest.finish().as_ref()) == V2_FILE_SHA256
}

async fn verify_v2(path: PathBuf) -> bool {
    tokio::task::spawn_blocking(move || valid_v2(&path))
        .await
        .unwrap_or(false)
}

pub fn selected_install(env: &Env, binary: &str) -> (&'static str, PathBuf) {
    let path = managed_v2(env);
    if Path::new(binary) == path {
        (lumen_engine::V2_VERSION, path)
    } else {
        (lumen_engine::VERSION, managed(env))
    }
}

pub fn package(env: &Env) -> Value {
    // The offer depends on the qualified release, not on whether the user
    // already has its executable or has opened a conversation with it.
    let running = binary(env);
    if (!cfg!(all(target_os = "linux", target_arch = "x86_64"))
        || env.get("LUMEN_OPENCODE_BIN").is_some_and(|v| !v.is_empty()))
        && Path::new(&running) != managed_v2(env)
    {
        let (version, path) = selected_install(env, &running);
        return json!({"version":version,"managed":path,"repair":false});
    }
    let path = managed_v2(env);
    let mut assets = json!({});
    if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        assets["x86_64"] = json!(["x64-baseline", V2_ARCHIVE_BYTES, V2_ARCHIVE_SHA256]);
    }
    json!({"version":lumen_engine::V2_VERSION, "managed":path, "repair":!valid_v2(&path),
           "assets":assets})
}

/// The installer and this short-lived command share one open file description.
/// On Linux its flock survives the command and is released even on SIGKILL.
/// Only publish the owner marker once locked, before receiving any bytes.
pub fn stage_install(
    env: &Env,
    folder: &Path,
    owner: impl std::os::fd::AsFd,
) -> std::io::Result<()> {
    use std::fs::{self, File};
    use std::io::Error;

    fn is_stage(path: &Path) -> bool {
        path.file_name()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.starts_with(".lumen-install-"))
            && path.symlink_metadata().is_ok_and(|m| m.is_dir())
    }

    const OWNER: &str = ".lumen-download-owner";
    let parent = folder
        .parent()
        .ok_or_else(|| Error::other("missing install root"))?;
    if ![managed(env), managed_v2(env)]
        .iter()
        .any(|path| path.parent() == Some(parent))
    {
        return Err(Error::other("unknown install root"));
    }
    let pending = folder.join("pending");
    let actual = rustix::fs::fstat(&owner)?;
    let expected = pending.symlink_metadata()?;
    if !is_stage(folder)
        || !expected.is_file()
        || expected.nlink() != 1
        || (expected.dev(), expected.ino()) != (actual.st_dev, actual.st_ino)
    {
        return Err(Error::other("invalid install directory"));
    }
    rustix::fs::flock(&owner, rustix::fs::FlockOperation::NonBlockingLockExclusive)?;
    fs::rename(pending, folder.join(OWNER))?;
    for entry in fs::read_dir(parent)? {
        let path = entry?.path();
        if path == folder || !is_stage(&path) {
            continue;
        }
        let Ok(lease) = File::options()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path.join(OWNER))
        else {
            continue;
        };
        if lease
            .metadata()
            .is_ok_and(|m| m.is_file() && m.nlink() == 1 && m.len() == 0)
            && lease.try_lock().is_ok()
        {
            fs::remove_dir_all(&path)?;
        }
    }
    Ok(())
}

/// Exercise the verified candidate via the regular engine lifecycle before
/// the existing installer publishes it by atomic rename. Never open the user's
/// database, pairing, project or configuration during a package check.
pub fn check_candidate(file: &Path) -> std::io::Result<()> {
    use std::io::Error;
    use std::os::unix::fs::DirBuilderExt;
    if !valid_v2(file) {
        return Err(Error::other("invalid engine"));
    }
    let root = file
        .canonicalize()?
        .parent()
        .ok_or_else(|| Error::other("no parent"))?
        .join(format!(".probe-{}", random_token()?));
    std::fs::DirBuilder::new().mode(0o700).create(&root)?;
    let result = (|| {
        let home = root
            .to_str()
            .ok_or_else(|| Error::other("invalid directory"))?;
        let mut env = Env::from([
            ("HOME".into(), home.into()),
            ("PATH".into(), "/usr/bin".into()),
        ]);
        for name in [
            "CONFIG_HOME",
            "DATA_HOME",
            "CACHE_HOME",
            "STATE_HOME",
            "RUNTIME_DIR",
        ] {
            let path = root.join(name);
            std::fs::DirBuilder::new().mode(0o700).create(&path)?;
            env.insert(format!("XDG_{name}"), path.display().to_string());
        }
        let path = managed_v2(&env);
        std::fs::create_dir_all(path.parent().unwrap())?;
        std::fs::hard_link(file, path)?;
        let t = Texts::default();
        let spec = Spec::of(
            &json!({"engine":{"directory":home,"env":env,"project_config":false}}),
            &t,
        )
        .map_err(|_| Error::other("invalid probe profile"))?;
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?;
        tokio::task::LocalSet::new().block_on(&runtime, async {
            let engines = Engines::new(plugin(&root).map_err(Error::other)?);
            let ready = engines
                .get(&spec, &t)
                .await
                .is_ok_and(|engine| engine.client.is_v2());
            engines.shutdown().await;
            ready
                .then_some(())
                .ok_or_else(|| Error::other("engine unavailable"))
        })
    })();
    std::fs::remove_dir_all(root)?;
    result
}

/// Explicit overrides take precedence over the managed install. Never search PATH.
pub fn binary(env: &Env) -> String {
    if let Some(path) = env.get("LUMEN_OPENCODE_BIN").filter(|v| !v.is_empty()) {
        return path.clone();
    }
    let candidate = managed_v2(env);
    if std::fs::symlink_metadata(&candidate).is_ok()
        || data_home(env).join("opencode/lumen-v2.db").is_file()
        || had_v2(env)
    {
        return candidate.display().to_string();
    }
    // Do not launch an unrelated installation against this profile.
    managed(env).display().to_string()
}

/// Whether Lumen installed an earlier engine of the 2 series here: then the newer one is due, and
/// the retired engine before it never takes over.
fn had_v2(env: &Env) -> bool {
    std::fs::read_dir(data_home(env).join("lumen/engine")).is_ok_and(|rows| {
        rows.flatten().any(|row| {
            row.file_name().as_encoded_bytes().starts_with(b"2.")
                && row.path().join("opencode").is_file()
        })
    })
}

/// The database the engine opens: the configured one, except that the managed engine keeps away
/// from a foreign schema in the shared folder and then keeps its own `lumen-v1.db`. Nothing is
/// written or migrated here.
pub fn database(binary: &str, configured: &str, env: &Env) -> String {
    if Path::new(binary) != managed(env) || configured == ":memory:" {
        return configured.into();
    }
    let data = data_home(env).join("opencode");
    let isolated = data.join("lumen-v1.db");
    // Reuse the chosen store after a restart, even if the shared database changes.
    if isolated.is_file() {
        return isolated.display().to_string();
    }
    let shared = data.join(if configured.is_empty() {
        "opencode.db"
    } else {
        configured
    });
    if !shared.is_file() {
        return configured.into();
    }
    let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI;
    let found = rusqlite::Connection::open_with_flags(&shared, flags).and_then(|db| {
        db.busy_timeout(Duration::from_millis(100))?;
        db.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='session'), \
             EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%')",
            [],
            |row| Ok((row.get::<_, bool>(0)?, row.get::<_, bool>(1)?)),
        )
    });
    match found {
        // Permission, corruption and locking failures need their original diagnosis.
        Ok((false, true)) => isolated.display().to_string(),
        _ => configured.into(),
    }
}

/// `str(pathlib.PurePosixPath(text))`: repeated and trailing slashes and `.` parts dropped, two
/// leading slashes kept. The binding stamp is computed over this form.
fn pure(text: &str) -> String {
    let root = if text.starts_with("//") && !text.starts_with("///") {
        "//"
    } else if text.starts_with('/') {
        "/"
    } else {
        ""
    };
    let parts: Vec<_> = text
        .split('/')
        .filter(|p| !p.is_empty() && *p != ".")
        .collect();
    let joined = format!("{root}{}", parts.join("/"));
    if joined.is_empty() {
        ".".into()
    } else {
        joined
    }
}

/// Python's `urlsplit` checks of a paired server address: `https://host[:port]` and nothing else.
fn server_address(server: &str) -> bool {
    let Some(netloc) = server.strip_prefix("https://") else {
        return false;
    };
    if netloc.contains(['/', '?', '#', '@']) || netloc.ends_with(':') {
        return false;
    }
    let (host, port) = if let Some(rest) = netloc.strip_prefix('[') {
        let Some((host, after)) = rest.split_once(']') else {
            return false;
        };
        let valid = if let Some(future) = host.strip_prefix('v') {
            future.split_once('.').is_some_and(|(version, address)| {
                !version.is_empty()
                    && version.chars().all(|c| c.is_ascii_hexdigit())
                    && !address.is_empty()
            })
        } else {
            host.parse::<std::net::Ipv6Addr>().is_ok()
        };
        if !valid || after.contains(['[', ']']) || !(after.is_empty() || after.starts_with(':')) {
            return false;
        }
        (host, after.strip_prefix(':').unwrap_or_default())
    } else {
        if netloc.contains([']']) {
            return false;
        }
        netloc.split_once(':').unwrap_or((netloc, ""))
    };
    !host.is_empty()
        && (port.is_empty()
            || port.bytes().all(|b| b.is_ascii_digit())
                && port.parse::<u32>().is_ok_and(|p| (1..=65535).contains(&p)))
}

fn pairing_valid(pairing: &Map<String, Value>) -> bool {
    let (Some(server), Some(token), Some(device)) = (
        pairing.get("server").and_then(Value::as_str),
        pairing.get("token").and_then(Value::as_str),
        pairing.get("device_id").and_then(Value::as_str),
    ) else {
        return false;
    };
    let device_ok = device.len() == 36
        && device.char_indices().all(|(i, c)| match i {
            8 | 13 | 18 | 23 => c == '-',
            _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
        });
    server.chars().count() <= 4096
        && !server
            .chars()
            .any(|c| c.is_whitespace() || (c as u32) < 32 || c as u32 == 127 || "\\%{}".contains(c))
        && server_address(server)
        && device_ok
        && !token.is_empty()
        && token.chars().count() <= 1000
        && token
            .chars()
            .all(|c| (33..=126).contains(&(c as u32)) && c != '{' && c != '}')
}

/// The binding stamp Python wrote: `sha256(json.dumps([home, root, fields], sort_keys=True))`;
/// serde_json's maps are ordered by key, as `sort_keys` orders them.
fn stamp(home: &str, root: &str, fields: Option<Map<String, Value>>) -> String {
    let text = python::python_ascii(&python::python_json(&json!([home, root, fields])));
    hex(&Sha256::digest(text.as_bytes()))
}

/// The home and configuration folders of `env` (`XDG_CONFIG_HOME`, else `HOME/.config`) as pathlib
/// writes them; `None` unless both are absolute.
fn folders(env: &Env) -> Option<(String, String)> {
    let home = env.get("HOME").map_or("", String::as_str);
    let root = match env.get("XDG_CONFIG_HOME").filter(|v| !v.is_empty()) {
        Some(root) => pure(root),
        None => pure(&format!("{home}/.config")),
    };
    let home = pure(home);
    (home.starts_with('/') && root.starts_with('/')).then_some((home, root))
}

/// The paired server of the view's environment (`lumen-server/connection.json` in its configuration
/// folder), read without following links and only when it is the user's own private file of at most
/// 64 KiB with a valid pairing: `Ok(None)` without one, `Err(())` when it cannot be used.
pub fn pairing(env: &Env) -> Result<Option<Map<String, Value>>, ()> {
    let (_, root) = folders(env).ok_or(())?;
    Ok(pairing_file(&Path::new(&root).join("lumen-server/connection.json"))?.map(|(p, _)| p))
}

/// `pairing.read` of `lumen_connect.read_config` (the connector's `--config-dir` profiles name
/// their own file): `{"pairing": "<the file's text>"}`, `null` without one, or `failed`.
pub fn read_pairing(request: &Map<String, Value>) -> Value {
    let path = Path::new(
        request
            .get("path")
            .and_then(Value::as_str)
            .unwrap_or_default(),
    );
    match path.is_absolute().then(|| pairing_file(path)) {
        Some(Ok(found)) => json!({"pairing": found.map(|(_, text)| text)}),
        _ => json!({"failed": "unusable"}),
    }
}

/// A pairing and the text of its file.
pub(crate) type Pairing = (Map<String, Value>, String);

/// The pairing in `path` and its text, by the rules of [`pairing`].
pub(crate) fn pairing_file(path: &Path) -> Result<Option<Pairing>, ()> {
    let mut file = match std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(()),
        Ok(file) => file,
    };
    let meta = file.metadata().map_err(|_| ())?;
    if !meta.is_file()
        || meta.uid() != crate::sys::uid()
        || meta.mode() & 0o077 != 0
        || meta.size() > 65536
    {
        return Err(());
    }
    let mut raw = Vec::new();
    std::io::Read::read_to_end(&mut std::io::Read::take(&mut file, 65537), &mut raw)
        .map_err(|_| ())?;
    match serde_json::from_slice(&raw) {
        Ok(Value::Object(pairing)) if raw.len() <= 65536 && pairing_valid(&pairing) => {
            // Valid JSON is UTF-8; the caller parses the text itself and keeps its key order.
            Ok(Some((pairing, String::from_utf8(raw).map_err(|_| ())?)))
        }
        _ => Err(()),
    }
}

/// The engine configuration for `env` with the paired server's tools (or a disabled entry that
/// masks an inherited one), and the stamp of that binding. Never writes a configuration or token
/// file. `None` when the pairing or the inherited configuration is unusable.
pub fn configuration(env: &Env) -> Option<(Map<String, Value>, String)> {
    let (home, root) = folders(env)?;
    let inherited = env
        .get("OPENCODE_CONFIG_CONTENT")
        .filter(|v| !v.is_empty())
        .map_or("{}", String::as_str);
    let Ok(Value::Object(mut config)) = serde_json::from_str(inherited) else {
        return None;
    };
    if config.get("mcp").is_some_and(|mcp| !mcp.is_object()) {
        return None;
    }
    let pairing = pairing(env).ok()?;
    let fields = pairing.as_ref().map(|p| {
        ["server", "device_id", "token", "account", "ca_file"]
            .iter()
            .map(|k| ((*k).to_owned(), p.get(*k).cloned().unwrap_or(Value::Null)))
            .collect::<Map<_, _>>()
    });
    let stamp = stamp(&home, &root, fields);
    let entry = match &pairing {
        None => json!({"enabled": false}),
        Some(p) => {
            let server = p["server"].as_str().unwrap_or_default();
            let skills = config
                .entry("skills")
                .or_insert_with(|| json!({}))
                .as_object_mut()?;
            let urls = skills.entry("urls").or_insert_with(|| json!([]));
            let urls = urls.as_array_mut()?;
            if urls.iter().any(|u| !u.is_string()) {
                return None;
            }
            let shared = json!(format!("{server}/api/skills/"));
            if !urls.contains(&shared) {
                urls.push(shared);
            }
            json!({"type": "remote", "url": format!("{server}/mcp/"),
                "headers": {"Authorization": format!("Bearer {}", p["token"].as_str().unwrap_or_default())},
                "enabled": true, "oauth": false})
        }
    };
    let mcp = config.entry("mcp").or_insert_with(|| json!({}));
    mcp.as_object_mut()?.insert("lumen-server".into(), entry);
    Some((config, stamp))
}

/// The startup failure classes the diagnosis names, without paths, configuration or log text.
pub fn startup_summary(outcome: &str, log: &[u8], elapsed: u128, code: Option<i32>) -> Value {
    let text = String::from_utf8_lossy(log).to_lowercase();
    let hints: [(&str, &[&str]); 7] = [
        (
            "invalid_config",
            &[
                "configuration is invalid",
                "is not valid json(c)",
                "configinvaliderror",
                "configjsonerror",
            ],
        ),
        (
            "permission_denied",
            &["eacces", "eperm", "permission denied"],
        ),
        ("disk_full", &["enospc", "no space left on device"]),
        (
            "database_schema",
            &["database is not empty and has no session table"],
        ),
        (
            "database",
            &[
                "sqlite_",
                "sqliteerror",
                "database is locked",
                "unable to open database",
            ],
        ),
        ("address_in_use", &["eaddrinuse", "address already in use"]),
        (
            "tls",
            &[
                "certificate_verify_failed",
                "unable_to_verify_leaf_signature",
                "unable to verify the first certificate",
            ],
        ),
    ];
    let hint = hints
        .iter()
        .find(|(_, markers)| markers.iter().any(|m| text.contains(m)))
        .map_or("unknown", |(name, _)| name);
    let mut result = json!({"outcome": outcome, "hint": hint, "elapsed_ms": elapsed as u64,
        "captured_bytes": log.len()});
    if let Some(code) = code {
        result["exit_code"] = json!(code);
    }
    if outcome == "start_error" {
        // QProcess::FailedToStart, as the earlier diagnosis named it.
        result["process_error"] = json!(0);
    }
    result
}

/// The view's message for a failed start, with the class the diagnosis found.
fn startup_message(t: &Texts, summary: &Value) -> String {
    let outcome = summary["outcome"].as_str().unwrap_or_default();
    let mut message = match summary["hint"].as_str() {
        Some("invalid_config") => t.tr("OpenCode kann seine Konfiguration nicht laden. Bitte die OpenCode-Konfiguration prüfen; eine Neuinstallation der Engine behebt das nicht."),
        Some("permission_denied") => t.tr("OpenCode fehlen Dateizugriffsrechte. Bitte die Rechte des OpenCode-Benutzerprofils prüfen."),
        Some("database" | "database_schema") => t.tr("OpenCode kann seine Datenbank nicht öffnen. Bitte Diagnose kopieren; die Datenbank nicht löschen."),
        Some("disk_full") => t.tr("OpenCode konnte wegen fehlendem Speicherplatz nicht starten."),
        _ => match outcome {
            "start_error" => t.tr("OpenCode konnte nicht gestartet werden. Installation und Pfad prüfen."),
            "timeout" => t.tr("Die Hintergrund-Engine antwortet nicht. Bitte erneut versuchen."),
            _ => t.tr("Die Hintergrund-Engine wurde beendet."),
        },
    };
    if let Some(code) = summary["exit_code"].as_i64() {
        message.push(' ');
        message.push_str(&t.tr_args(
            "Prozess beendet: Code {0} ({1}).",
            &[&code.to_string(), outcome],
        ));
    }
    message
}

/// One running engine.
pub struct Engine {
    pub client: Client,
    /// The engine's own process; `None` for an engine the caller started.
    child: RefCell<Option<Child>>,
    log: Rc<RefCell<Vec<u8>>>,
    /// The paired server binding the engine was configured with; `None` for a caller's engine.
    pub stamp: Option<String>,
    pub(crate) env: Env,
    pub facts: Value,
    turns: Cell<usize>,
    used: Cell<Instant>,
    /// Set once its process was taken to be ended.
    ended: Cell<bool>,
    /// When its process was started, in milliseconds since the epoch.
    since: i64,
}

impl Engine {
    /// Holds the engine for a turn: it is neither reaped nor stopped while one runs.
    pub fn turn(self: &Rc<Self>) -> Hold {
        self.turns.set(self.turns.get() + 1);
        Hold(self.clone())
    }

    pub fn managed(&self) -> bool {
        self.stamp.is_some()
    }

    /// How many hold the engine now.
    pub fn held(&self) -> usize {
        self.turns.get()
    }

    /// Whether the job can be of this process: nothing older than the process is its own.
    pub fn may_run(&self, job: &Value) -> bool {
        job["time"]["started"].as_i64() >= Some(self.since)
    }

    /// Whether a job listed as running runs in this process. Engines of one person share their
    /// database and list each other's work, also that of processes that have ended.
    async fn runs(&self, job: &Value) -> bool {
        if !self.may_run(job) {
            return false;
        }
        let text = |key: &str| job[key].as_str().unwrap_or_default();
        // A look that fails counts as running: nothing is ended for it.
        match job["kind"].as_str() {
            Some("shell") => self
                .client
                .runs_shell(text("sessionID"), text("shellID"))
                .await
                .unwrap_or(true),
            // An agent works in a session of its own, which only its process calls active.
            Some("subagent") => self
                .client
                .session_status()
                .await
                .and_then(|answer| answer.json())
                .map_or(true, |active| !active[text("childSessionID")].is_null()),
            _ => true,
        }
    }

    /// The subagents and shell commands that run in it, of one conversation or of all.
    pub async fn jobs(&self, session: Option<&str>) -> Result<Vec<Value>, lumen_engine::Error> {
        let mut own = Vec::new();
        for job in self.client.jobs(session).await? {
            if self.runs(&job).await {
                own.push(job);
            }
        }
        Ok(own)
    }

    /// Whether anything runs in it without a turn: a command or an agent in the background, or the
    /// run the engine woke for one.
    async fn working(&self) -> bool {
        let client = &self.client;
        client.is_v2()
            && (self.jobs(None).await.is_ok_and(|jobs| !jobs.is_empty())
                || client
                    .session_status()
                    .await
                    .and_then(|answer| answer.json())
                    .is_ok_and(|rows| rows.as_object().is_some_and(|rows| !rows.is_empty())))
    }

    /// Whether the engine's server binding still holds; a changed or broken pairing ends its turn.
    pub fn binding(&self, t: &Texts) -> Result<(), Failure> {
        if self.stamp.is_none() {
            return Ok(());
        }
        let now = configuration(&self.env).map(|(_, stamp)| stamp);
        unbound(t, now.as_ref(), self.stamp.as_ref()).map_or(Ok(()), Err)
    }

    pub fn exited(&self) -> bool {
        self.ended.get()
            || self
                .child
                .borrow_mut()
                .as_mut()
                .is_some_and(|child| !matches!(child.try_wait(), Ok(None)))
    }

    /// Why the engine stopped answering, when its process has ended.
    pub fn failure(&self, t: &Texts) -> Option<String> {
        let mut child = self.child.borrow_mut();
        let status = child.as_mut()?.try_wait().ok()??;
        use std::os::unix::process::ExitStatusExt;
        let (outcome, code) = match status.signal() {
            Some(signal) => ("crashed", signal),
            None => ("exited", status.code().unwrap_or_default()),
        };
        let summary = startup_summary(outcome, &self.log.borrow(), 0, Some(code));
        Some(startup_message(t, &summary))
    }
}

#[cfg(test)]
impl Engine {
    /// The engine's own process.
    pub fn pid(&self) -> u32 {
        self.child
            .borrow()
            .as_ref()
            .and_then(Child::id)
            .unwrap_or_default()
    }

    /// As if nobody had asked for it for longer than it may rest.
    pub fn rest(&self) {
        self.used.set(Instant::now() - IDLE);
    }

    /// An engine around a stand-in's client, for the conversation tests of `turn.rs`.
    pub fn stand_in(client: Client, env: Env) -> Rc<Self> {
        Rc::new(Self {
            client,
            child: RefCell::new(None),
            log: Rc::default(),
            stamp: configuration(&env).map(|(_, stamp)| stamp),
            env,
            facts: Value::Null,
            turns: Cell::new(0),
            used: Cell::new(Instant::now()),
            ended: Cell::default(),
            since: 0,
        })
    }
}

pub struct Hold(Rc<Engine>);

impl Drop for Hold {
    fn drop(&mut self) {
        self.0.turns.set(self.0.turns.get() - 1);
        self.0.used.set(Instant::now());
    }
}

/// Keeps the newest output of the engine for the diagnosis, and keeps its pipes from filling.
fn drain(stream: impl tokio::io::AsyncRead + Unpin + 'static, log: Rc<RefCell<Vec<u8>>>) {
    tokio::task::spawn_local(async move {
        let mut stream = stream;
        let mut buffer = [0; 8192];
        while let Ok(n) = stream.read(&mut buffer).await {
            if n == 0 {
                break;
            }
            let mut log = log.borrow_mut();
            log.extend_from_slice(&buffer[..n]);
            let excess = log.len().saturating_sub(LOG);
            log.drain(..excess);
        }
    });
}

/// The port of `http://127.0.0.1:<port>` in the engine's output.
fn listening(log: &[u8]) -> Option<u16> {
    let marker = b"http://127.0.0.1:";
    let at = log.windows(marker.len()).position(|w| w == marker)? + marker.len();
    let digits: Vec<u8> = log[at..]
        .iter()
        .copied()
        .take_while(u8::is_ascii_digit)
        .collect();
    // The line may still be arriving: wait for the character after the number.
    if at + digits.len() >= log.len() {
        return None;
    }
    std::str::from_utf8(&digits).ok()?.parse().ok()
}

pub(crate) fn random_token() -> Result<String, std::io::Error> {
    let mut bytes = [0; 32];
    std::io::Read::read_exact(&mut std::fs::File::open("/dev/urandom")?, &mut bytes)?;
    Ok(hex(&bytes))
}

/// The engines of all views, by profile.
pub struct Engines {
    current: RefCell<HashMap<String, Rc<Engine>>>,
    /// Stopped or replaced engines that still carry a turn; reaped once it ends.
    retiring: RefCell<Vec<Rc<Engine>>>,
    /// The conversations turns run in, each with the turn's flag that says its view is gone.
    attended: RefCell<Vec<(String, Weak<Cell<bool>>)>>,
    plugin: String,
    starting: tokio::sync::Mutex<()>,
    /// What finished turns left to learn from, and each view's learning queue.
    pub learning: crate::learning::Learning,
    pub active_turns: crate::self_info::ActiveTurns,
}

/// The hooks only the legacy engine needs, behind the crate's in the one file it loads.
pub(crate) const LONG_RUNS: &str = include_str!("lumen-long-runs.mjs");

/// Both engine versions load the same compaction guidance from the private
/// service directory. OpenCode 2 loads a directory with a default export.
pub fn plugin(folder: &Path) -> Result<String, String> {
    use std::os::unix::fs::DirBuilderExt;
    let current = folder.join("continuity");
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&current)
        .map_err(|e| e.to_string())?;
    for (path, contents) in [
        (
            folder.join("lumen-continuity.mjs"),
            format!("{}\n{LONG_RUNS}", lumen_engine::PLUGIN),
        ),
        (current.join("index.mjs"), lumen_engine::PLUGIN_V2.into()),
    ] {
        write_private(&path, contents.as_bytes()).map_err(|e| e.to_string())?;
    }
    Ok(format!("file://{}/", folder.display()))
}

/// What the managed engine gets as `NODE_EXTRA_CA_CERTS` for a connection with a certificate of its own, `ca`: that
/// file. Where the session names a readable one already (a company proxy), the engine needs both: one file in the
/// service's private `folder`, named by its content, the connection's certificate first. Where that file cannot be
/// put together, the session's variable stays as it is.
fn engine_certificates(env: &Env, directory: &str, ca: &str, folder: &Path) -> String {
    let both = || {
        let named = env
            .get("NODE_EXTRA_CA_CERTS")
            .filter(|named| !named.is_empty())?;
        // As the engine reads it: a relative name from its own folder.
        let own = Path::new(directory).join(named);
        if own == Path::new(ca) {
            return None;
        }
        let theirs = std::fs::read(own).ok()?;
        let joined = std::fs::read(ca).ok().and_then(|mut pem| {
            pem.push(b'\n');
            pem.extend(theirs);
            let path = folder.join(format!("ca-{}.pem", &hex(&Sha256::digest(&pem))[..16]));
            write_private(&path, &pem).ok()?;
            path.to_str().map(str::to_owned)
        });
        Some(joined.unwrap_or_else(|| named.clone()))
    };
    both().unwrap_or_else(|| ca.to_owned())
}

/// `contents` as the file `path`: the user's own, and there only whole.
fn write_private(path: &Path, contents: &[u8]) -> std::io::Result<()> {
    let partial = path.with_extension("partial");
    std::fs::write(&partial, contents)?;
    std::fs::set_permissions(&partial, std::fs::Permissions::from_mode(0o600))?;
    std::fs::rename(&partial, path)
}

impl Engines {
    pub fn new(plugin: String) -> Self {
        Self {
            current: RefCell::default(),
            retiring: RefCell::default(),
            attended: RefCell::default(),
            plugin,
            starting: tokio::sync::Mutex::new(()),
            learning: crate::learning::Learning::default(),
            active_turns: Default::default(),
        }
    }

    /// The engine for `spec`: the running one when it still answers and its binding still holds,
    /// else a new one. A changed or broken server binding is refused and its engine stopped.
    pub async fn get(&self, spec: &Spec, t: &Texts) -> Result<Rc<Engine>, Failure> {
        let _starting = self.starting.lock().await;
        let (key, directory, env, view, project_config, research, local, server) = match spec {
            Spec::Attached {
                url,
                password,
                directory,
            } => {
                let client = Client::attached(url, password)
                    .map_err(|_| {
                        Failure::new(t.tr("Die Engine muss auf dem lokalen Rechner laufen."))
                    })?
                    .directory(directory)
                    .limit(ANSWER)
                    .page(100);
                return Ok(Rc::new(Engine {
                    client,
                    child: RefCell::new(None),
                    log: Rc::default(),
                    stamp: None,
                    env: Env::new(),
                    facts: json!({"database": "default", "startup": {"outcome": "attached"}}),
                    turns: Cell::new(0),
                    used: Cell::new(Instant::now()),
                    ended: Cell::default(),
                    since: 0,
                }));
            }
            Spec::Managed {
                key,
                directory,
                env,
                view,
                project_config,
                research,
                local,
                server,
            } => (
                key,
                directory,
                env,
                view,
                *project_config,
                *research,
                local,
                server,
            ),
        };
        let configured = configuration(env);
        let stamp = configured.as_ref().map(|(_, stamp)| stamp.clone());
        let invalid = || unbound(t, None, None).expect("a broken binding is refused");
        let running = self.current.borrow().get(key).cloned();
        if let Some(engine) = running {
            if let Some(failure) = unbound(t, stamp.as_ref(), engine.stamp.as_ref()) {
                self.retire(&engine);
                return Err(failure);
            }
            // A newly published engine takes over on the first idle request.
            // Replies to an active turn still belong to the previous process.
            if (engine.turns.get() > 0 || engine.facts["binary"] == binary(view))
                && !engine.exited()
                && engine.client.health(Duration::from_secs(2)).await
                // Not one that was taken out of use while it was asked.
                && self.current.borrow().contains_key(key)
            {
                engine.used.set(Instant::now());
                return Ok(engine);
            }
            self.retire(&engine);
        }
        let (mut config, stamp) = configured.ok_or_else(invalid)?;
        let started = Instant::now();
        let binary = binary(view);
        let v2 = Path::new(&binary) == managed_v2(view);
        let missing = if v2 {
            !verify_v2(PathBuf::from(&binary)).await
        } else {
            Path::new(&binary) == managed(view) && !Path::new(&binary).is_file()
        };
        if missing && cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            // Nothing else takes its place, and the conversations stay in their database until
            // Lumen Updater has installed it.
            return Err(Failure::setup(t.tr("Lumen braucht zuerst die passende KI-Engine – bitte im Lumen Updater installieren, deine Gespräche bleiben erhalten.")));
        }
        if missing && v2 {
            return Err(Failure::new(t.tr("Die Engine liefert keine gültigen API-Daten. Bitte im Einrichtungsassistenten die kompatible Engine einrichten.")));
        }
        let plugin = format!(
            "{}{}",
            self.plugin,
            if v2 {
                "continuity/"
            } else {
                "lumen-continuity.mjs"
            }
        );
        // Only the reviewed engine takes this shape; a configuration that does not is left alone.
        if v2 {
            add_local_server(&mut config, server);
        }
        let field = if v2 && config.contains_key("plugins") {
            "plugins"
        } else {
            "plugin"
        };
        let plugins = config.entry(field).or_insert_with(|| json!([]));
        let plugins = plugins.as_array_mut().ok_or_else(invalid)?;
        // OpenCode 2.6 caps Claude's context at 432,000 tokens; Lumen keeps the limit it had. The OpenAI
        // caps stay on: they are what holds a ChatGPT sign-in to its window. A session the model opens by itself has no
        // parent: nobody here would see its work or answer its questions.
        if v2 {
            plugins.push(json!("-opencode.provider.claude-context-caps"));
            plugins.push(json!("-opencode.tool.cross-session"));
        }
        if !plugins
            .iter()
            .any(|row| row == plugin.as_str() || row[0] == plugin.as_str())
        {
            plugins.push(json!(plugin));
        }
        let mut env = env.clone();
        let binding_env = env.clone();
        for key in ["OPENCODE", "OPENCODE_PID"] {
            env.remove(key);
        }
        // The engine speaks to the paired server itself (`/mcp/`, `/api/skills/`): where the connection has a
        // certificate of its own, it counts there too, besides the engine's built-in ones and the session's.
        if let Some(ca) = pairing(&env)
            .ok()
            .flatten()
            .as_ref()
            .and_then(|p| p.get("ca_file")?.as_str())
            .filter(|ca| !ca.is_empty())
        {
            let folder = Path::new(self.plugin.strip_prefix("file://").unwrap_or_default());
            let named = engine_certificates(&env, directory, ca, folder);
            env.insert("NODE_EXTRA_CA_CERTS".into(), named);
        }
        // As the earlier view chose them: from its own environment, not a learning profile's.
        let configured = view.get("OPENCODE_DB").cloned().unwrap_or_default();
        let chosen = if v2 {
            env.insert("OPENCODE_DISABLE_AUTOUPDATE".into(), "true".into());
            env.insert("OPENCODE_DISABLE_MODELS_FETCH".into(), "true".into());
            data_home(view)
                .join("opencode/lumen-v2.db")
                .to_str()
                .ok_or_else(invalid)?
                .to_owned()
        } else {
            database(&binary, &configured, view)
        };
        let source = if chosen != configured {
            "lumen"
        } else if configured.is_empty() {
            "default"
        } else {
            "inherited"
        };
        if !chosen.is_empty() {
            env.insert("OPENCODE_DB".into(), chosen);
        }
        let password = random_token().map_err(|_| invalid())?;
        env.insert("OPENCODE_SERVER_PASSWORD".into(), password.clone());
        env.insert("OPENCODE_SERVER_USERNAME".into(), "opencode".into());
        if research && !env.contains_key("OPENCODE_ENABLE_PARALLEL") {
            env.insert("OPENCODE_ENABLE_EXA".into(), "true".into());
        }
        if !project_config || !local.is_empty() {
            env.insert("OPENCODE_DISABLE_PROJECT_CONFIG".into(), "true".into());
        }
        if let Some((provider, _)) = local.split_once('/') {
            config.insert("model".into(), json!(local));
            config.insert("small_model".into(), json!(local));
            config.insert("enabled_providers".into(), json!([provider]));
        }
        env.insert(
            "OPENCODE_CONFIG_CONTENT".into(),
            Value::Object(config).to_string(),
        );
        let since = crate::turn::now_ms();
        let mut command = Command::new(&binary);
        command
            .args(["serve", "--hostname", "127.0.0.1", "--port", "0"])
            .env_clear()
            .envs(&env)
            .current_dir(directory)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped())
            .process_group(0);
        crate::sys::end_with_service(&mut command);
        let log: Rc<RefCell<Vec<u8>>> = Rc::default();
        let elapsed = || started.elapsed().as_millis();
        let fail = |summary: Value| Failure {
            message: startup_message(t, &summary),
            reset: false,
            facts: json!({"engine": {"database": source, "binary": binary, "startup": summary}}),
        };
        let mut child = command
            .spawn()
            .map_err(|_| fail(startup_summary("start_error", &[], elapsed(), None)))?;
        if let Some(out) = child.stdout.take() {
            drain(out, log.clone());
        }
        if let Some(err) = child.stderr.take() {
            drain(err, log.clone());
        }
        let deadline = started + Duration::from_secs(25);
        let port = loop {
            if let Some(port) = listening(&log.borrow()) {
                break port;
            }
            if let Ok(Some(status)) = child.try_wait() {
                // The last output may still be in the pipe.
                tokio::time::sleep(Duration::from_millis(50)).await;
                use std::os::unix::process::ExitStatusExt;
                let (outcome, code) = match status.signal() {
                    Some(signal) => ("crashed", signal),
                    None => ("exited", status.code().unwrap_or_default()),
                };
                lumen_engine::reap(&mut child, true).await;
                return Err(fail(startup_summary(
                    outcome,
                    &log.borrow(),
                    elapsed(),
                    Some(code),
                )));
            }
            if Instant::now() >= deadline {
                lumen_engine::reap(&mut child, true).await;
                return Err(fail(startup_summary(
                    "timeout",
                    &log.borrow(),
                    elapsed(),
                    None,
                )));
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        };
        let client = Client::attached(&format!("http://127.0.0.1:{port}/"), &password)
            .map_err(|_| invalid())?
            .directory(directory)
            .limit(ANSWER)
            .page(100);
        let client = if v2 {
            let client = client.into_v2();
            if !client.ready_v2(&plugin).await {
                lumen_engine::reap(&mut child, true).await;
                return Err(fail(startup_summary("start_error", &[], elapsed(), None)));
            }
            crate::learning::session::recover(&client, view).await;
            crate::connect::recover(&client, view).await;
            client
        } else {
            client
        };
        let engine = Rc::new(Engine {
            client,
            child: RefCell::new(Some(child)),
            log,
            stamp: Some(stamp),
            env: binding_env,
            facts: json!({"database": source, "binary": binary, "account_actions": v2,
                "version": if v2 {lumen_engine::V2_VERSION}else{lumen_engine::VERSION},
                "startup": {"outcome": "ready", "elapsed_ms": elapsed() as u64}}),
            turns: Cell::new(0),
            used: Cell::new(Instant::now()),
            ended: Cell::default(),
            since,
        });
        self.current
            .borrow_mut()
            .insert(key.clone(), engine.clone());
        Ok(engine)
    }

    /// No new request reaches the engine; it ends once no turn uses it.
    pub fn retire(&self, engine: &Rc<Engine>) {
        self.current
            .borrow_mut()
            .retain(|_, e| !Rc::ptr_eq(e, engine));
        let mut retiring = self.retiring.borrow_mut();
        if engine.child.borrow().is_some() && !retiring.iter().any(|e| Rc::ptr_eq(e, engine)) {
            retiring.push(engine.clone());
        }
    }

    /// Every engine that runs now is replaced at its next request: what it read at its start changed.
    pub fn retire_all(&self) {
        let all: Vec<_> = self.current.borrow().values().cloned().collect();
        for engine in &all {
            self.retire(engine);
        }
    }

    /// The running engine of `spec`, without starting one.
    pub fn current(&self, spec: &Spec) -> Option<Rc<Engine>> {
        match spec {
            Spec::Managed { key, .. } => self.current.borrow().get(key).cloned(),
            Spec::Attached { .. } => None,
        }
    }

    /// The running engine of `spec` for a request that only looks at it or answers it. It is taken
    /// as it is: replacing one that is slow to answer would end what runs in it.
    pub fn running(&self, spec: &Spec, t: &Texts) -> Option<Rc<Engine>> {
        let engine = self.current(spec)?;
        (!engine.exited() && engine.binding(t).is_ok()).then(|| {
            engine.used.set(Instant::now());
            engine
        })
    }

    /// A turn begins in a conversation. It counts until it lets go of `lost`, which says that its view
    /// is gone.
    pub fn attend(&self, session: &str, lost: &Rc<Cell<bool>>) {
        let mut attended = self.attended.borrow_mut();
        attended.retain(|(_, lost)| lost.strong_count() > 0);
        attended.push((session.to_owned(), Rc::downgrade(lost)));
    }

    /// The turns that run in the conversation now, of views that are still there.
    pub fn waiting(&self, session: &str) -> Vec<Weak<Cell<bool>>> {
        let here = |lost: &Weak<Cell<bool>>| lost.upgrade().is_some_and(|lost| !lost.get());
        let attended = self.attended.borrow();
        let turns = attended
            .iter()
            .filter(|(of, lost)| of == session && here(lost));
        turns.map(|(_, lost)| lost.clone()).collect()
    }

    /// Whether a turn runs in the conversation whose view is still there.
    pub fn attended(&self, session: &str) -> bool {
        !self.waiting(session).is_empty()
    }

    /// The engines in use, whatever a request would start today: what runs in them goes on.
    pub fn kept(&self, t: &Texts) -> Vec<Rc<Engine>> {
        self.current
            .borrow()
            .values()
            .filter(|engine| !engine.exited() && engine.binding(t).is_ok())
            .cloned()
            .collect()
    }

    /// Stops the engine of `spec`, if one runs.
    pub fn stop(&self, spec: &Spec) {
        if let Some(engine) = self.current(spec) {
            self.retire(&engine);
        }
    }

    /// Ends retired engines without a turn and engines idle for ten minutes in which nothing runs.
    /// One whose server binding no longer holds goes at once: a disconnected desktop keeps no running
    /// engine with the server's entry and certificate until its next request.
    pub async fn tidy(&self) {
        let unbound: Vec<_> = self
            .current
            .borrow()
            .values()
            .filter(|e| e.binding(&Texts::default()).is_err())
            .cloned()
            .collect();
        for engine in &unbound {
            self.retire(engine);
        }
        let idle: Vec<_> = self
            .current
            .borrow()
            .values()
            .filter(|e| e.turns.get() == 0 && e.used.get().elapsed() >= IDLE)
            .cloned()
            .collect();
        for engine in &idle {
            // Work in the background would end unfinished; it is looked at again ten minutes on.
            let working = tokio::time::timeout(LOOK, engine.working()).await;
            if matches!(working, Ok(true)) {
                engine.used.set(Instant::now());
            } else if engine.turns.get() == 0 && engine.used.get().elapsed() >= IDLE {
                self.retire(engine);
            }
        }
        let done: Vec<_> = {
            let mut retiring = self.retiring.borrow_mut();
            let (done, keep) = retiring.drain(..).partition(|e| e.turns.get() == 0);
            *retiring = keep;
            done
        };
        end(done).await;
    }

    /// Ends every engine, also those with a turn.
    pub async fn shutdown(&self) {
        let all: Vec<_> = self.current.borrow_mut().drain().map(|(_, e)| e).collect();
        let mut all = all;
        all.append(&mut self.retiring.borrow_mut());
        end(all).await;
    }
}

/// TERM to each engine's process group at once, then up to five seconds before KILL.
async fn end(engines: Vec<Rc<Engine>>) {
    let reaps: Vec<_> = engines
        .iter()
        .filter_map(|e| {
            e.ended.set(true);
            e.child.borrow_mut().take()
        })
        .map(|mut child| {
            tokio::task::spawn_local(async move { lumen_engine::reap(&mut child, true).await })
        })
        .collect();
    for reap in reaps {
        let _ = reap.await;
    }
}

/// OpenCode owns provider discovery, form prompts, OAuth callbacks, and switching.
/// Both launchers use the same verified program and profile as conversations.
pub fn auth(action: &str, desktop: bool) -> Result<(), String> {
    use std::os::unix::process::CommandExt;
    if !matches!(action, "login" | "list" | "switch") {
        return Err("Unknown OpenCode action".into());
    }
    let env: Env = std::env::vars_os()
        .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
        .collect();
    let home = env.get("HOME").ok_or("Missing home directory")?;
    let executable = managed_v2(&env);
    if Path::new(&binary(&env)) != executable || !valid_v2(&executable) {
        return Err("Open Lumen Update and install the verified AI engine first.".into());
    }
    let mut command = if desktop {
        // A terminal server must not substitute its own profile. Re-enter the
        // same binary in the terminal before setting the engine environment.
        let mut terminal = std::process::Command::new("konsole");
        terminal
            .args(["--separate", "-e"])
            .arg(std::env::current_exe().map_err(|_| "Unable to locate Lumen")?)
            .args(["engine-auth", action]);
        terminal
    } else {
        let mut cli = std::process::Command::new(executable);
        cli.args(["auth", action, "--standalone"])
            .env("OPENCODE_DB", "lumen-v2.db")
            .env("OPENCODE_DISABLE_PROJECT_CONFIG", "true")
            .env("OPENCODE_DISABLE_AUTOUPDATE", "true")
            .env("OPENCODE_DISABLE_MODELS_FETCH", "true")
            .env_remove("OPENCODE_CONFIG_CONTENT")
            .env_remove("OPENCODE_SERVER_PASSWORD")
            .env_remove("OPENCODE_SERVER_USERNAME");
        cli
    };
    Err(format!("OpenCode: {}", command.current_dir(home).exec()))
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paired_server_addresses_follow_pythons_urlsplit() {
        for good in [
            "https://staging.invalid",
            "https://host.invalid:8443",
            "https://[::1]:8443",
            "https://[v1.x]",
            "https://bücher.invalid",
        ] {
            assert!(server_address(good), "{good}");
        }
        for bad in [
            "http://host.invalid",
            "HTTPS://host.invalid",
            "https://user@host.invalid",
            "https://@host.invalid",
            "https://host.invalid/path",
            "https://host.invalid/",
            "https://host.invalid?",
            "https://host.invalid#",
            "https://host.invalid:0",
            "https://host.invalid:",
            "https://host.invalid:70000",
            "https://host.invalid:+1",
            "https://host.invalid:1:2",
            "https://:443",
            "https://",
            "https://[127.0.0.1]",
            "https://[::1",
            "https://::1]",
            "https://a[::1]",
            "https://[::1]x",
        ] {
            assert!(!server_address(bad), "{bad}");
        }
    }

    /// A company proxy's certificate stays beside the connection's own.
    #[test]
    fn a_certificate_the_session_names_stays_beside_the_connections_own() {
        let root = folder("certificates");
        let ca = root.join("ca.pem");
        std::fs::write(&ca, "PAIRING").unwrap();
        std::fs::write(root.join("proxy.pem"), "PROXY\n").unwrap();
        let ca = ca.to_str().unwrap();
        let named = |value: &str| {
            let env = Env::from([("NODE_EXTRA_CA_CERTS".to_owned(), value.to_owned())]);
            engine_certificates(&env, root.to_str().unwrap(), ca, &root)
        };
        let both = named(root.join("proxy.pem").to_str().unwrap());
        assert_eq!(std::fs::read_to_string(&both).unwrap(), "PAIRING\nPROXY\n");
        assert_eq!(Path::new(&both).parent(), Some(root.as_path()));
        let mode = std::fs::metadata(&both).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
        // A relative name is read from the engine's folder, as the engine would read it.
        assert_eq!(named("proxy.pem"), both);
        // Nothing named, nothing readable or the same file: the connection's own alone.
        for alone in ["", "missing.pem", ca] {
            assert_eq!(named(alone), ca, "{alone}");
        }
        // No joint file can be written, or the connection's own is gone: the session's variable stays.
        let env = Env::from([("NODE_EXTRA_CA_CERTS".to_owned(), "proxy.pem".to_owned())]);
        let stays = |folder: &Path| engine_certificates(&env, root.to_str().unwrap(), ca, folder);
        assert_eq!(
            stays(&root.join("gone")),
            "proxy.pem",
            "nothing to write into"
        );
        std::fs::remove_file(ca).unwrap();
        assert_eq!(stays(&root), "proxy.pem", "no file of the connection");
    }

    #[test]
    fn paths_are_written_as_pathlib_writes_them() {
        for (text, expected) in [
            ("/home/a/", "/home/a"),
            ("/home//a/./b", "/home/a/b"),
            ("//home", "//home"),
            ("///home", "/home"),
            ("", "."),
            ("relative/x", "relative/x"),
        ] {
            assert_eq!(pure(text), expected);
        }
    }

    fn folder(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "lumen-service-engine-{name}-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("config/lumen-server")).unwrap();
        root
    }

    fn pair(root: &Path, changes: Value) -> PathBuf {
        let mut value = json!({"server": "https://staging.invalid", "token": "synthetic-device-token",
            "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb"});
        for (k, v) in changes.as_object().unwrap() {
            value[k] = v.clone();
        }
        let path = root.join("config/lumen-server/connection.json");
        let _ = std::fs::remove_file(&path);
        std::fs::write(&path, value.to_string()).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        path
    }

    fn env(root: &Path, content: &str) -> Env {
        [
            ("HOME", root.display().to_string()),
            ("XDG_CONFIG_HOME", root.join("config").display().to_string()),
            ("OPENCODE_CONFIG_CONTENT", content.into()),
        ]
        .into_iter()
        .map(|(k, v)| (k.into(), v))
        .collect()
    }

    #[test]
    fn the_pairing_adds_the_server_tools_and_skills_and_keeps_the_rest() {
        let root = folder("pairing");
        let path = pair(&root, json!({}));
        let before = std::fs::read(&path).unwrap();
        let original = json!({"model": "provider/model", "permission": {"edit": "ask"},
            "mcp": {"other": {"type": "local", "command": ["true"]},
                "lumen-server": {"type": "remote", "url": "https://stale.invalid/mcp/", "enabled": false}},
            "skills": {"paths": ["/own/skills"], "urls": ["https://own.invalid/skills/"]}});
        let (config, stamp) = configuration(&env(&root, &original.to_string())).unwrap();
        assert_eq!(
            config["mcp"]["lumen-server"],
            json!({"type": "remote", "url": "https://staging.invalid/mcp/",
            "headers": {"Authorization": "Bearer synthetic-device-token"}, "enabled": true, "oauth": false})
        );
        assert_eq!(config["mcp"]["other"], original["mcp"]["other"]);
        assert_eq!(config["model"], "provider/model");
        assert_eq!(
            config["skills"],
            json!({"paths": ["/own/skills"],
            "urls": ["https://own.invalid/skills/", "https://staging.invalid/api/skills/"]})
        );
        assert_eq!(std::fs::read(&path).unwrap(), before);
        // python3 -c 'import hashlib,json; print(hashlib.sha256(json.dumps(["/r", "/r/config",
        //   {"server": "https://staging.invalid", "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb",
        //    "token": "synthetic-device-token", "account": None, "ca_file": None}], sort_keys=True).encode()).hexdigest())'
        // for the root "/r": the stamp covers exactly this text.
        let text = python::python_ascii(&python::python_json(&json!([
            root.display().to_string(),
            root.join("config").display().to_string(),
            {"account": null, "ca_file": null, "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb",
             "server": "https://staging.invalid", "token": "synthetic-device-token"}
        ])));
        assert_eq!(stamp, hex(&Sha256::digest(text.as_bytes())));
        // A model change keeps the binding; another token changes it.
        let (_, same) = configuration(&env(&root, r#"{"model": "another/model"}"#)).unwrap();
        assert_eq!(same, stamp);
        pair(&root, json!({"token": "replacement-token"}));
        assert_ne!(configuration(&env(&root, "{}")).unwrap().1, stamp);
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_seat_key_beside_the_pairing_never_reaches_the_engines_configuration() {
        let root = folder("seat");
        pair(&root, json!({}));
        let (_, plain) = configuration(&env(&root, "{}")).unwrap();
        let key = "synthetic-seat-key-0123456789-abcdefghijklmnop";
        let seat = root.join("config/lumen-server/seat.json");
        std::fs::write(
            &seat,
            json!({"server": "https://staging.invalid", "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb",
                "seat_token": key})
            .to_string(),
        )
        .unwrap();
        std::fs::set_permissions(&seat, std::fs::Permissions::from_mode(0o600)).unwrap();
        // Not in the configuration the engine and its MCP client get, and not in the binding's stamp either.
        let (config, stamp) = configuration(&env(&root, "{}")).unwrap();
        assert!(!Value::Object(config).to_string().contains(key));
        assert_eq!(stamp, plain);
        // Even a key written into the pairing file itself would not be copied: only named fields are.
        pair(&root, json!({"seat_token": key}));
        let (config, _) = configuration(&env(&root, "{}")).unwrap();
        assert!(!Value::Object(config).to_string().contains(key));
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_stamp_is_the_one_python_wrote() {
        let fields = json!({"server": "https://staging.invalid", "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb",
            "token": "synthetic-device-token", "account": "Änne", "ca_file": null});
        // Computed with the earlier files/server_mcp_binding.py formula.
        assert_eq!(
            stamp("/r", "/r/config", fields.as_object().cloned()),
            "2ae5605ddb8ddd3da91fa1342ad025d08596e014e69ef956617f44ad02db1f45"
        );
        assert_eq!(
            stamp("/r", "/r/config", None),
            "bd856a2328e6eaca7a5e74aa9d3772c471102412cc1829990d539f19580ee5a6"
        );
    }

    #[test]
    fn python_writes_the_stamp_text_this_way() {
        // python3 -c 'import json; print(json.dumps(["/h", "/h/.config", {"server": "s", "device_id": "d",
        //   "token": "t", "account": "ä", "ca_file": None}], sort_keys=True))'
        let text = python::python_ascii(&python::python_json(&json!(["/h", "/h/.config",
            {"server": "s", "device_id": "d", "token": "t", "account": "ä", "ca_file": null}])));
        assert_eq!(
            text,
            r#"["/h", "/h/.config", {"account": "\u00e4", "ca_file": null, "device_id": "d", "server": "s", "token": "t"}]"#
        );
    }

    #[test]
    fn without_a_pairing_an_inherited_server_entry_is_masked() {
        let root = folder("masked");
        let (config, _) = configuration(&env(
            &root,
            r#"{"model": "p/m", "mcp": {"other": {"enabled": false}, "lumen-server": {"url": "https://old.invalid/mcp/"}}}"#,
        ))
        .unwrap();
        assert_eq!(config["mcp"]["lumen-server"], json!({"enabled": false}));
        assert_eq!(config["mcp"]["other"], json!({"enabled": false}));
        assert!(config.get("skills").is_none());
        // The home fallback is the effective home, also with an empty XDG_CONFIG_HOME.
        let home = root.join("alternate");
        std::fs::create_dir_all(home.join(".config")).unwrap();
        std::fs::create_dir_all(root.join("config/lumen-server")).unwrap();
        let path = pair(&root, json!({}));
        let alternate = home.join(".config/lumen-server");
        std::fs::create_dir_all(&alternate).unwrap();
        std::fs::copy(&path, alternate.join("connection.json")).unwrap();
        let mut fallback = env(&root, "{}");
        fallback.insert("HOME".into(), home.display().to_string());
        fallback.insert("XDG_CONFIG_HOME".into(), String::new());
        let (config, _) = configuration(&fallback).unwrap();
        assert_eq!(
            config["mcp"]["lumen-server"]["url"],
            "https://staging.invalid/mcp/"
        );
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// After a disconnect no engine keeps the server's entry and certificate until its next request.
    #[test]
    fn a_disconnect_ends_the_engines_of_that_pairing() {
        let root = folder("forget");
        let path = pair(&root, json!({}));
        let engines = Engines::new(String::new());
        let client = Client::attached("http://127.0.0.1:9", "test").unwrap();
        let engine = Engine::stand_in(client, env(&root, "{}"));
        engines.current.borrow_mut().insert("view".into(), engine);
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        runtime.block_on(engines.tidy());
        assert!(engines.current.borrow().contains_key("view"));
        std::fs::remove_file(path).unwrap();
        runtime.block_on(engines.tidy());
        assert!(engines.current.borrow().is_empty());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_connector_reads_its_pairing_through_the_service() {
        let root = folder("read");
        let path = root.join("config/lumen-server/connection.json");
        let read = |path: &Path| read_pairing(json!({"path": path}).as_object().unwrap());
        assert_eq!(read(&path), json!({"pairing": null}));
        // The text as written: the connector keeps its key order when it saves the pairing again.
        let text = r#"{"token": "synthetic-device-token", "server": "https://staging.invalid", "device_id": "a5c704e4-c826-479b-bcde-41b2c8dc8efb", "system_access": {"version": 2}}"#;
        std::fs::write(&path, text).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(read(&path), json!({"pairing": text}));
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o640)).unwrap();
        assert_eq!(read(&path), json!({"failed": "unusable"}));
        pair(&root, json!({"server": "http://staging.invalid"}));
        assert_eq!(read(&path), json!({"failed": "unusable"}));
        pair(&root, json!({}));
        assert_eq!(
            read(Path::new("config/lumen-server/connection.json")),
            json!({"failed": "unusable"})
        );
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn an_invalid_pairing_or_configuration_fails_closed() {
        let root = folder("invalid");
        for changes in [
            json!({"server": "http://host.invalid"}),
            json!({"server": "https://user@host.invalid"}),
            json!({"server": "https://host.invalid/path"}),
            json!({"server": "https://host.invalid:0"}),
            json!({"server": "https://host.invalid\\@other.invalid"}),
            json!({"token": "secret\r\nHeader: no"}),
            json!({"token": "{env:SECRET}"}),
            json!({"token": ""}),
            json!({"device_id": "invalid"}),
            json!({"device_id": "A5C704E4-C826-479B-BCDE-41B2C8DC8EFB"}),
        ] {
            pair(&root, changes.clone());
            assert!(configuration(&env(&root, "{}")).is_none(), "{changes}");
        }
        let path = pair(&root, json!({}));
        for raw in ["null", "[]", r#"{"mcp": []}"#, r#"{"mcp": null}"#, "{bad"] {
            assert!(configuration(&env(&root, raw)).is_none(), "{raw}");
        }
        assert!(configuration(&env(&root, r#"{"skills": {"urls": [1]}}"#)).is_none());
        for kind in ["malformed", "oversize", "public", "symlink", "fifo"] {
            pair(&root, json!({}));
            match kind {
                "malformed" => std::fs::write(&path, "null").unwrap(),
                "oversize" => std::fs::write(&path, " ".repeat(65537)).unwrap(),
                "public" => {
                    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644)).unwrap()
                }
                "symlink" => {
                    std::fs::rename(&path, path.with_extension("target")).unwrap();
                    std::os::unix::fs::symlink(path.with_extension("target"), &path).unwrap();
                }
                _ => {
                    std::fs::remove_file(&path).unwrap();
                    let status = std::process::Command::new("mkfifo")
                        .arg("-m600")
                        .arg(&path)
                        .status()
                        .unwrap();
                    assert!(status.success());
                }
            }
            assert!(configuration(&env(&root, "{}")).is_none(), "{kind}");
            std::fs::remove_file(&path).unwrap();
        }
        let mut relative = env(&root, "{}");
        relative.insert("HOME".into(), String::new());
        relative.insert("XDG_CONFIG_HOME".into(), String::new());
        assert!(configuration(&relative).is_none());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn package_check_follows_the_selected_engine_even_when_its_file_is_missing() {
        let root = folder("check-package");
        let mut env = env(&root, "{}");
        env.insert("XDG_DATA_HOME".into(), root.display().to_string());
        let old = managed(&env);
        std::fs::create_dir_all(old.parent().unwrap()).unwrap();
        std::fs::write(&old, b"previous").unwrap();
        assert_eq!(binary(&env), old.display().to_string());
        if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            assert_eq!(package(&env)["version"], lumen_engine::V2_VERSION);
            assert_eq!(package(&env)["repair"], true);
        }
        let db = root.join("opencode/lumen-v2.db");
        std::fs::create_dir_all(db.parent().unwrap()).unwrap();
        std::fs::write(&db, b"previous history").unwrap();
        let target = managed_v2(&env);
        let info = package(&env);
        assert_eq!(info["version"], lumen_engine::V2_VERSION);
        assert_eq!(info["managed"], json!(target));
        assert_eq!(info["repair"], true);
        assert!(!target.exists());
        std::fs::create_dir_all(target.parent().unwrap()).unwrap();
        std::fs::write(&target, b"damaged").unwrap();
        assert_eq!(package(&env)["repair"], true);
        std::fs::remove_file(&target).unwrap();
        std::os::unix::fs::symlink(&old, &target).unwrap();
        assert_eq!(package(&env)["repair"], true);
        assert_eq!(std::fs::read(old).unwrap(), b"previous");
        assert_eq!(std::fs::read(db).unwrap(), b"previous history");
        std::fs::remove_dir_all(root).unwrap();
    }

    /// The next Desktop is there, the engine it needs is not: one sentence about what to do,
    /// the conversations' database is left alone and no other engine starts instead.
    #[test]
    fn a_missing_engine_says_what_to_do_and_keeps_the_conversations() {
        if !cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            return;
        }
        let root = folder("missing");
        let mut env = env(&root, "{}");
        env.insert("XDG_DATA_HOME".into(), root.display().to_string());
        let check = |env: &Env| {
            let t = Texts::default();
            let spec = Spec::of(&json!({"engine": {"directory": root, "env": env}}), &t)
                .ok()
                .unwrap();
            let runtime = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .unwrap();
            let answer = tokio::task::LocalSet::new().block_on(&runtime, async {
                let engines = Engines::new(String::new());
                let failure = engines.get(&spec, &t).await.err().expect("no engine");
                engines.shutdown().await;
                failure.answer()
            });
            assert_eq!(answer["engine_setup_required"], true, "{answer}");
            assert_eq!(answer["reset"], false);
            assert!(answer["failed"].as_str().unwrap().contains("Lumen Updater"));
        };
        // Nothing installed yet.
        check(&env);
        // An earlier engine is installed but never used, and a retired one lies beside it.
        for path in [root.join("lumen/engine/2.0.0/opencode"), managed(&env)] {
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(&path, "#!/bin/sh\n: > \"$HOME/started\"\n").unwrap();
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700)).unwrap();
        }
        check(&env);
        assert!(!root.join("started").exists(), "no other engine starts");
        // With its conversations.
        let db = root.join("opencode/lumen-v2.db");
        std::fs::create_dir_all(db.parent().unwrap()).unwrap();
        std::fs::write(&db, b"conversations").unwrap();
        check(&env);
        assert_eq!(std::fs::read(&db).unwrap(), b"conversations");
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn no_path_fallback_after_an_interrupted_update() {
        let root = folder("selection");
        let mut env = env(&root, "{}");
        env.insert("XDG_DATA_HOME".into(), root.display().to_string());
        env.insert("PATH".into(), root.display().to_string());
        let other = root.join("opencode");
        std::fs::write(&other, b"not our engine").unwrap();
        std::fs::set_permissions(&other, std::fs::Permissions::from_mode(0o700)).unwrap();
        assert_eq!(binary(&env), managed(&env).display().to_string());
        std::fs::remove_file(&other).unwrap();
        std::fs::create_dir(&other).unwrap();
        std::fs::write(other.join("lumen-v2.db"), b"").unwrap();
        assert_eq!(binary(&env), managed_v2(&env).display().to_string());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn the_managed_engine_keeps_away_from_a_foreign_database_without_changing_it() {
        let root = folder("database");
        let mut env = env(&root, "{}");
        env.insert("XDG_DATA_HOME".into(), root.display().to_string());
        let own = managed(&env);
        std::fs::create_dir_all(own.parent().unwrap()).unwrap();
        std::fs::write(&own, "#!/bin/sh\n").unwrap();
        std::fs::set_permissions(&own, std::fs::Permissions::from_mode(0o700)).unwrap();
        assert_eq!(binary(&env), own.display().to_string());
        env.insert("LUMEN_OPENCODE_BIN".into(), "/elsewhere/opencode".into());
        assert_eq!(binary(&env), "/elsewhere/opencode");
        let binary = own.display().to_string();
        let data = root.join("opencode");
        std::fs::create_dir_all(&data).unwrap();
        let foreign = data.join("opencode2.db");
        rusqlite::Connection::open(&foreign)
            .unwrap()
            .execute_batch("CREATE TABLE foreign_session (id TEXT)")
            .unwrap();
        let before = std::fs::read(&foreign).unwrap();
        assert_eq!(
            database("/other/opencode", "opencode2.db", &env),
            "opencode2.db"
        );
        assert_eq!(database(&binary, ":memory:", &env), ":memory:");
        assert_eq!(database(&binary, "missing.db", &env), "missing.db");
        let isolated = data.join("lumen-v1.db").display().to_string();
        assert_eq!(database(&binary, "opencode2.db", &env), isolated);
        assert_eq!(std::fs::read(&foreign).unwrap(), before);
        let shared = data.join("opencode.db");
        rusqlite::Connection::open(&shared)
            .unwrap()
            .execute_batch("CREATE TABLE session (id TEXT)")
            .unwrap();
        assert_eq!(database(&binary, "", &env), "");
        // An absolute configured store is inspected where it is.
        let custom = root.join("custom.db");
        rusqlite::Connection::open(&custom)
            .unwrap()
            .execute_batch("CREATE TABLE foreign_session (id TEXT)")
            .unwrap();
        let configured = custom.display().to_string();
        assert_eq!(database(&binary, &configured, &env), isolated);
        assert!(
            !data.join("lumen-v1.db").exists(),
            "only OpenCode creates its schema"
        );
        // Empty, corrupt, locked and WAL databases are never reset and keep their diagnosis.
        std::fs::remove_file(&shared).unwrap();
        std::fs::write(&shared, "").unwrap();
        assert_eq!(database(&binary, "", &env), "");
        std::fs::write(&shared, "not a database").unwrap();
        assert_eq!(database(&binary, "", &env), "");
        assert_eq!(std::fs::read(&shared).unwrap(), b"not a database");
        std::fs::remove_file(&shared).unwrap();
        let locked = rusqlite::Connection::open(&shared).unwrap();
        locked
            .execute_batch("CREATE TABLE foreign_session (id TEXT); BEGIN EXCLUSIVE; INSERT INTO foreign_session VALUES ('x')")
            .unwrap();
        let started = std::time::Instant::now();
        assert_eq!(database(&binary, "", &env), "");
        assert!(started.elapsed() < Duration::from_secs(1));
        drop(locked);
        std::fs::remove_file(&shared).unwrap();
        let wal = rusqlite::Connection::open(&shared).unwrap();
        wal.execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE foreign_session (id TEXT); CREATE TABLE session (id TEXT)")
            .unwrap();
        assert_eq!(database(&binary, "", &env), "");
        drop(wal);
        std::fs::write(data.join("lumen-v1.db"), "").unwrap();
        assert_eq!(database(&binary, "", &env), isolated);
        assert_eq!(database("/custom/opencode", "", &env), "");
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn startup_failures_are_classified_without_their_text() {
        let summary = startup_summary(
            "exited",
            b"Error: ConfigJSONError at /home/secret/opencode.json",
            12,
            Some(1),
        );
        assert_eq!(
            summary,
            json!({"outcome": "exited", "hint": "invalid_config", "elapsed_ms": 12, "captured_bytes": 52, "exit_code": 1})
        );
        assert!(!summary.to_string().contains("secret"));
        let t = Texts::default();
        assert_eq!(
            startup_message(&t, &summary),
            "OpenCode kann seine Konfiguration nicht laden. Bitte die OpenCode-Konfiguration prüfen; eine Neuinstallation der Engine behebt das nicht. Prozess beendet: Code 1 (exited)."
        );
        assert_eq!(
            startup_summary("start_error", b"", 0, None)["process_error"],
            0
        );
        assert_eq!(
            startup_message(&t, &startup_summary("timeout", b"EADDRINUSE", 0, None)),
            "Die Hintergrund-Engine antwortet nicht. Bitte erneut versuchen."
        );
        assert_eq!(
            listening(b"listening on http://127.0.0.1:4096\n"),
            Some(4096)
        );
        assert_eq!(listening(b"listening on http://127.0.0.1:40"), None);
        for (hint, raw) in [
            ("database", "SQLiteError: /private/profile"),
            (
                "database_schema",
                "Database is not empty and has no session table",
            ),
            ("permission_denied", "EACCES: private-file"),
            ("disk_full", "ENOSPC: secret"),
            ("address_in_use", "EADDRINUSE: private-host"),
            ("tls", "CERTIFICATE_VERIFY_FAILED: secret"),
            ("unknown", "some completely private output"),
        ] {
            let summary = startup_summary("exited", raw.as_bytes(), 100, Some(1));
            assert_eq!(summary["hint"], hint);
            assert!(!summary.to_string().contains(raw));
        }
    }
}
