//! Programs the person entered for Lumen on this computer: MCP servers that speak over stdio. The
//! Lumen Server shows them as ordinary connected services; this is the last stretch to them.
//!
//! * `lumen-service server-programs` is the person's list: enter (paste an entry as a guide shows
//!   it) and remove. Only its local chooser (`files/program_dialog.py`) changes it; the service
//!   socket has no operation for it. The list is `programs.json` (0600) beside the pairing and
//!   counts only for that server and device. An entry is never changed: entering a name again
//!   gives it a new id, so the Server has to be connected to it anew.
//! * `lumen-service server-programs run` is started by the server connection (`lumen_connect.py
//!   watch`) and ends when its input closes. Nothing listens: it asks the Server
//!   (`/bridge/programs/poll`) with the device token, also for this computer's commands while the
//!   person's switch is on (`computer.rs`), and answers each request
//!   (`/bridge/programs/reply`). While her switch for this computer's AI model is on, the question
//!   offers that too and carries her seat key instead (`model.rs`). One process per program, started by its first request and kept (a
//!   browser stays connected between runs); the handshake happens once and every run's
//!   `initialize` is answered from it; request ids are rewritten so that runs cannot meet each
//!   other. Of what a program asks, only `ping` is answered. Nothing is repeated.

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, HashMap};
use std::ffi::{OsStr, OsString};
use std::io::{Read, Write};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::rc::Rc;
use std::time::{Duration, Instant};

use lumen_engine::frames::LIMIT;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::sync::{mpsc, oneshot};

use crate::{bridge, computer, computer::Computer, model, seat};

/// The most programs one desktop offers (the Server's number of active connections).
const PROGRAMS: usize = 16;
/// The longest line read from a program; one that writes more is ended.
const LINE: u64 = 16 * 1024 * 1024;
/// The protocol the handshake with a program asks for.
const PROTOCOL: &str = "2025-11-25";
/// The handshake, which for `npx` may include the download.
const START: Duration = Duration::from_secs(100);
/// One request; the Server's exchange ends after as long.
const ANSWER: Duration = Duration::from_secs(120);
/// The answer to a question that offers the model: a chat request of 16 MiB, as base64.
const MODEL_QUESTION: usize = 24 * 1024 * 1024;

pub(crate) const UNPAIRED: &str = "Dieser Rechner ist nicht mit einem Lumen Server verbunden.";
const NO_CHOOSER: &str = "Das Fenster auf diesem Rechner ließ sich nicht öffnen.";
const UNREADABLE: &str = "Die Liste der Programme ist nicht lesbar.";
const UNSAVED: &str = "Die Liste der Programme konnte nicht gespeichert werden.";
const REMOVED: &str =
    "Dieses Programm ist auf dem Rechner nicht mehr eingetragen. Nichts wurde ausgeführt.";
const NOT_STARTED: &str =
    "Das Programm ließ sich auf dem Rechner nicht starten. Nichts wurde ausgeführt.";
const ENDED: &str = "Das Programm auf dem Rechner wurde beendet. Der Ausgang ist unklar.";
const SILENT: &str = "Das Programm auf dem Rechner hat nicht geantwortet. Der Ausgang ist unklar.";

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    id: String,
    name: String,
    command: String,
    args: Vec<String>,
    env: BTreeMap<String, String>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Saved {
    server: String,
    device_id: String,
    programs: Vec<Entry>,
}

fn file(own: &seat::Own) -> Result<PathBuf, String> {
    Ok(own.config.as_ref().ok_or(UNREADABLE)?.join("programs.json"))
}

/// The programs entered for this pairing. A list of another server or device counts for nothing.
fn load(own: &seat::Own, link: &seat::Link) -> Result<Vec<Entry>, String> {
    let path = file(own)?;
    if matches!(std::fs::symlink_metadata(&path), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
    {
        return Ok(Vec::new());
    }
    let saved: Saved = seat::private(&path)
        .and_then(|raw| serde_json::from_slice(&raw).ok())
        .ok_or(UNREADABLE)?;
    Ok(
        if saved.server == link.server && saved.device_id == link.device {
            saved.programs
        } else {
            Vec::new()
        },
    )
}

fn save(own: &seat::Own, link: &seat::Link, programs: Vec<Entry>) -> Result<(), String> {
    let path = file(own)?;
    crate::private(path.parent().ok_or(UNSAVED)?, crate::sys::uid())?;
    let raw = serde_json::to_vec(&Saved {
        server: link.server.clone(),
        device_id: link.device.clone(),
        programs,
    })
    .map_err(|_| UNSAVED)?;
    // What `seat::private` reads back.
    if raw.len() > 65536 {
        return Err(UNSAVED.into());
    }
    let next = path.with_extension(format!("json.{}", std::process::id()));
    let _ = std::fs::remove_file(&next);
    let written = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&next)
        .and_then(|mut out| out.write_all(&raw).and_then(|()| out.sync_all()))
        .and_then(|()| std::fs::rename(&next, &path));
    written.map_err(|_| {
        let _ = std::fs::remove_file(&next);
        UNSAVED.into()
    })
}

fn identity() -> Result<String, String> {
    let mut random = [0u8; 16];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut random))
        .map_err(|_| UNSAVED)?;
    Ok(random.iter().map(|byte| format!("{byte:02x}")).collect())
}

fn executable(path: &Path) -> bool {
    std::fs::metadata(path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

/// A pasted entry as guides show it, `{"name":{"command":…,"args":[…],"env":{…}}}`, with the
/// command as the full path found in `search` (the connection's service may have a shorter PATH).
/// `Err`: what the chooser has to say, and about what.
fn parse(text: &str, search: &OsStr) -> Result<Entry, (&'static str, String)> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Pasted {
        command: String,
        #[serde(default)]
        args: Vec<String>,
        #[serde(default)]
        env: BTreeMap<String, String>,
    }
    let format = || ("format", String::new());
    let mut pasted: BTreeMap<String, Pasted> =
        serde_json::from_str(text.trim()).map_err(|_| format())?;
    if pasted.len() != 1 {
        return Err(format());
    }
    let (name, program) = pasted.pop_first().ok_or_else(format)?;
    if name.trim() != name
        || !(1..=64).contains(&name.chars().count())
        || name.chars().any(char::is_control)
    {
        return Err(("name", String::new()));
    }
    let plain = |s: &String| s.len() <= 8192 && !s.contains('\0');
    let variable = |s: &String| {
        s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            && s.bytes().next().is_some_and(|b| !b.is_ascii_digit())
    };
    if program.args.len() > 64
        || program.env.len() > 64
        || !program.args.iter().all(plain)
        || !program.env.iter().all(|(k, v)| variable(k) && plain(v))
    {
        return Err(format());
    }
    let given = Path::new(&program.command);
    let found = if program.command.contains('/') {
        Some(given.to_owned()).filter(|p| p.is_absolute() && executable(p))
    } else if program.command.is_empty() {
        None
    } else {
        std::env::split_paths(search)
            .filter(|folder| folder.is_absolute())
            .map(|folder| folder.join(given))
            .find(|p| executable(p))
    };
    let command = found
        .and_then(|p| p.into_os_string().into_string().ok())
        .ok_or_else(|| ("command", program.command.clone()))?;
    Ok(Entry {
        id: identity().map_err(|_| format())?,
        name,
        command,
        args: program.args,
        env: program.env,
    })
}

/// What the chooser shows: everything but the values of the environment, which may be secrets.
fn shown(entry: &Entry) -> Value {
    json!({"id": entry.id, "name": entry.name, "command": entry.command, "args": entry.args,
        "env": entry.env.keys().collect::<Vec<_>>()})
}

fn list(programs: &[Entry]) -> Value {
    json!({"programs": programs.iter().map(shown).collect::<Vec<_>>()})
}

/// One request of the chooser. `pending` is the entry shown for confirmation.
fn choose(
    own: &seat::Own,
    link: &seat::Link,
    pending: &mut Option<Entry>,
    search: &OsStr,
    request: &Value,
) -> Result<Value, String> {
    let same = seat::link(own).is_some_and(|now| same_pairing(&now, link));
    if !same {
        return Err(UNPAIRED.into());
    }
    let mut programs = load(own, link)?;
    match request["op"].as_str() {
        Some("preview") => {
            *pending = None;
            Ok(
                match parse(request["text"].as_str().unwrap_or_default(), search) {
                    Ok(entry) => {
                        let replaces = programs.iter().any(|p| p.name == entry.name);
                        if !replaces && programs.len() >= PROGRAMS {
                            return Ok(json!({"error": "limit", "detail": ""}));
                        }
                        let answer = json!({"program": shown(&entry), "replaces": replaces});
                        *pending = Some(entry);
                        answer
                    }
                    Err((error, detail)) => json!({"error": error, "detail": detail}),
                },
            )
        }
        Some("confirm") => {
            let entry = pending.take().ok_or(UNSAVED)?;
            programs.retain(|p| p.name != entry.name);
            programs.push(entry);
            save(own, link, programs.clone())?;
            Ok(list(&programs))
        }
        Some("remove") => {
            let id = request["id"].as_str().ok_or(UNSAVED)?;
            programs.retain(|p| p.id != id);
            save(own, link, programs.clone())?;
            Ok(list(&programs))
        }
        _ => Err(UNSAVED.into()),
    }
}

pub(crate) fn same_pairing(a: &seat::Link, b: &seat::Link) -> bool {
    a.server == b.server && a.device == b.device
}

/// `server-programs`: the person's list, in its packaged chooser.
pub fn settings() -> Result<(), String> {
    let own = seat::Own::process();
    let link = seat::link(&own).ok_or(UNPAIRED)?;
    let search = std::env::var_os("PATH").unwrap_or_default();
    let mut pending = None;
    chooser("program_dialog.py", list(&load(&own, &link)?), |request| {
        choose(&own, &link, &mut pending, &search, request)
    })
}

/// A packaged local window and the store it asks, through the child's own pipes: the child gets
/// `first`, and one answer for each request line it writes.
pub(crate) fn chooser(
    script: &str,
    first: Value,
    mut answer: impl FnMut(&Value) -> Result<Value, String>,
) -> Result<(), String> {
    use std::io::{BufRead, BufReader};
    let exe = std::env::current_exe().map_err(|_| NO_CHOOSER)?;
    let prefix = exe.parent().and_then(Path::parent).ok_or(NO_CHOOSER)?;
    let files = if prefix == Path::new("/usr") {
        prefix.join("share/lumen/files")
    } else {
        prefix.join("files")
    };
    let mut child = Command::new(exe.with_file_name("lumen-python"))
        .arg(files.join(script))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|_| NO_CHOOSER)?;
    let mut send = child.stdin.take().ok_or(NO_CHOOSER)?;
    let mut input = BufReader::new(child.stdout.take().ok_or(NO_CHOOSER)?);
    let result = (|| -> Result<(), String> {
        writeln!(send, "{first}").map_err(|_| NO_CHOOSER)?;
        for line in (&mut input).lines() {
            let request: Value =
                serde_json::from_str(&line.map_err(|_| NO_CHOOSER)?).map_err(|_| NO_CHOOSER)?;
            writeln!(send, "{}", answer(&request)?).map_err(|_| NO_CHOOSER)?;
        }
        Ok(())
    })();
    drop(send);
    if result.is_err() {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| NO_CHOOSER)?;
    result?;
    if !status.success() {
        return Err(NO_CHOOSER.into());
    }
    Ok(())
}

type Waiting = Rc<RefCell<Option<HashMap<u64, oneshot::Sender<Value>>>>>;

/// One running program after its handshake.
struct Program {
    send: mpsc::UnboundedSender<String>,
    /// Who waits for which of our request ids; `None` once the program has ended.
    waiting: Waiting,
    next: Cell<u64>,
    greeting: RefCell<Value>,
    child: tokio::process::Child,
}

impl Drop for Program {
    fn drop(&mut self) {
        // The whole group: `npx` leaves the program itself to a child of its own. The child is not
        // reaped before, so its number names no other group.
        if let Some(group) = self
            .child
            .id()
            .and_then(|id| rustix::process::Pid::from_raw(id as i32))
        {
            let _ = rustix::process::kill_process_group(group, rustix::process::Signal::TERM);
        }
    }
}

/// The command's folder before the rest: a script like `npx` finds its interpreter beside itself.
fn path_for(command: &str, rest: &OsStr) -> OsString {
    let folders = Path::new(command)
        .parent()
        .map(Path::to_owned)
        .into_iter()
        .chain(std::env::split_paths(rest));
    std::env::join_paths(folders).unwrap_or_else(|_| rest.to_owned())
}

impl Program {
    async fn start(entry: &Entry) -> Result<Rc<Program>, String> {
        let rest = match entry.env.get("PATH") {
            Some(path) => path.into(),
            None => std::env::var_os("PATH").unwrap_or_default(),
        };
        let mut command = tokio::process::Command::new(&entry.command);
        command
            .args(&entry.args)
            .envs(&entry.env)
            .env("PATH", path_for(&entry.command, &rest))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            // The program's own messages go to the connection's journal.
            .stderr(Stdio::inherit())
            .process_group(0)
            .kill_on_drop(true);
        if let Some(home) = std::env::var_os("HOME") {
            command.current_dir(home);
        }
        crate::sys::end_with_service(&mut command);
        let mut child = command.spawn().map_err(|e| e.to_string())?;
        let mut input = child.stdin.take().ok_or(ENDED)?;
        let output = child.stdout.take().ok_or(ENDED)?;
        let (send, mut lines) = mpsc::unbounded_channel::<String>();
        tokio::task::spawn_local(async move {
            while let Some(line) = lines.recv().await {
                if input.write_all(line.as_bytes()).await.is_err() {
                    break;
                }
            }
        });
        let waiting: Waiting = Rc::new(RefCell::new(Some(HashMap::new())));
        tokio::task::spawn_local(receive(output, send.clone(), waiting.clone()));
        let program = Rc::new(Program {
            send,
            waiting,
            next: Cell::new(0),
            greeting: RefCell::new(Value::Null),
            child,
        });
        let hello = json!({"jsonrpc": "2.0", "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "Lumen Desktop", "version": "1"}}});
        let mut answer = program.ask(hello, START).await?;
        let greeting = answer["result"].take();
        if !greeting["protocolVersion"].is_string() || !greeting["capabilities"].is_object() {
            return Err("no MCP handshake".into());
        }
        *program.greeting.borrow_mut() = greeting;
        program.tell(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"}));
        Ok(program)
    }

    fn alive(&self) -> bool {
        self.waiting.borrow().is_some()
    }

    fn tell(&self, message: &Value) {
        let _ = self.send.send(format!("{message}\n"));
    }

    /// Sends the request under an id of our own and waits for its answer.
    async fn ask(&self, mut message: Value, wait: Duration) -> Result<Value, &'static str> {
        let id = self.next.get() + 1;
        self.next.set(id);
        message["id"] = json!(id);
        let (answer, answered) = oneshot::channel();
        self.waiting
            .borrow_mut()
            .as_mut()
            .ok_or(ENDED)?
            .insert(id, answer);
        self.tell(&message);
        match tokio::time::timeout(wait, answered).await {
            Ok(answer) => answer.map_err(|_| ENDED),
            Err(_) => {
                if let Some(waiting) = self.waiting.borrow_mut().as_mut() {
                    waiting.remove(&id);
                }
                self.tell(
                    &json!({"jsonrpc": "2.0", "method": "notifications/cancelled",
                    "params": {"requestId": id}}),
                );
                Err(SILENT)
            }
        }
    }
}

/// Everything a program writes: answers go to who waits, its own requests are refused but `ping`,
/// its notifications stay here.
async fn receive(
    output: tokio::process::ChildStdout,
    send: mpsc::UnboundedSender<String>,
    waiting: Waiting,
) {
    let mut output = BufReader::new(output);
    let mut line = Vec::new();
    loop {
        line.clear();
        match (&mut output)
            .take(LINE + 1)
            .read_until(b'\n', &mut line)
            .await
        {
            Ok(n) if n > 0 && n as u64 <= LINE => {}
            _ => break,
        }
        let Ok(mut message) = serde_json::from_slice::<Value>(&line) else {
            continue;
        };
        if let Some(method) = message["method"].as_str() {
            if let Some(id) = message.get("id") {
                let mut answer = json!({"jsonrpc": "2.0", "id": id});
                if method == "ping" {
                    answer["result"] = json!({});
                } else {
                    answer["error"] = json!({"code": -32601, "message": "Method not supported"});
                }
                let _ = send.send(format!("{answer}\n"));
            }
        } else if let Some(id) = message["id"].as_u64() {
            let answer = waiting
                .borrow_mut()
                .as_mut()
                .and_then(|waiting| waiting.remove(&id));
            if let Some(answer) = answer {
                let _ = answer.send(message.take());
            }
        }
    }
    *waiting.borrow_mut() = None;
}

type Slot = Rc<tokio::sync::Mutex<Option<Rc<Program>>>>;

/// The programs that run, by the id of their entry.
#[derive(Default)]
struct Running(RefCell<HashMap<String, Slot>>);

impl Running {
    /// Programs whose entry is gone end.
    fn keep(&self, entries: &[Entry]) {
        self.0
            .borrow_mut()
            .retain(|id, _| entries.iter().any(|e| e.id == *id));
    }

    /// The running program of `entry`, started now if none runs.
    async fn program(&self, entry: &Entry) -> Result<Rc<Program>, String> {
        let slot = self
            .0
            .borrow_mut()
            .entry(entry.id.clone())
            .or_default()
            .clone();
        let mut slot = slot.lock().await;
        if let Some(program) = slot.as_ref().filter(|p| p.alive()) {
            return Ok(program.clone());
        }
        *slot = None;
        let program = Program::start(entry).await?;
        *slot = Some(program.clone());
        Ok(program)
    }

    /// The JSON-RPC answer to one request of a run, under the run's own id.
    async fn answer(&self, entry: Option<&Entry>, message: Value) -> Value {
        let id = message["id"].clone();
        let refused = |code: i64, text: &str| json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": text}});
        let Some(method) = message["method"]
            .as_str()
            .filter(|_| id.is_string() || id.is_number())
            .map(str::to_owned)
        else {
            return refused(-32600, "Invalid request");
        };
        // -32600: nothing reached the program. -32000: the outcome is unclear.
        let Some(entry) = entry else {
            return refused(-32600, REMOVED);
        };
        let program = match self.program(entry).await {
            Ok(program) => program,
            Err(error) => {
                eprintln!("lumen-service server-programs: {}: {error}", entry.name);
                return refused(-32600, NOT_STARTED);
            }
        };
        let mut answer = if method == "initialize" {
            json!({"jsonrpc": "2.0", "result": program.greeting.borrow().clone()})
        } else {
            match program.ask(message, ANSWER).await {
                Ok(answer) => answer,
                Err(error) => return refused(-32000, error),
            }
        };
        answer["id"] = id.clone();
        let size = answer.to_string().len();
        if size <= LIMIT {
            return answer;
        }
        let text = format!(
            "Die Antwort des Programms ist mit {size} Bytes größer als 1 MiB und wurde nicht übertragen. \
             Der Aufruf selbst wurde ausgeführt. Verlange weniger, etwa ein kleineres Bildschirmfoto."
        );
        if method == "tools/call" {
            json!({"jsonrpc": "2.0", "id": id,
                "result": {"resultType": "complete", "content": [{"type": "text", "text": text}], "isError": true}})
        } else {
            refused(-32000, &text)
        }
    }
}

/// The paired server as this process reaches it, with `token` as the bearer.
pub(crate) fn connection(link: &seat::Link, token: &str) -> bridge::Connection {
    bridge::Connection {
        server: link.server.clone(),
        token: token.to_owned(),
        ca_file: link.ca_file.clone(),
        home: std::env::var_os("HOME").map(Into::into),
        language: String::new(),
    }
}

/// A JSON request to the paired server, its answer up to `limit` bytes. `Err`: the status, 0 without one.
async fn post(
    connection: &bridge::Connection,
    path: &str,
    body: &Value,
    wait: Duration,
    limit: usize,
) -> Result<Value, u16> {
    let body = Some(body.to_string().into_bytes());
    let reply = bridge::request_up_to(connection, path, body, wait, limit)
        .await
        .map_err(|_| 0u16)?;
    if !(200..300).contains(&reply.status) {
        return Err(reply.status);
    }
    serde_json::from_slice(&reply.body).map_err(|_| 0)
}

/// One request the Server handed out: answered by its program or by this computer, and the answer
/// sent back once; the answer of this computer's model goes back in parts (`model.rs`).
async fn handle(
    computer: Rc<Computer>,
    link: seat::Link,
    running: Rc<Running>,
    mut request: Value,
) {
    let own = &computer.own;
    if request["model"].is_object() {
        return model::relay(own, &link, request).await;
    }
    let paired = seat::link(own).filter(|now| same_pairing(now, &link));
    let message = if request["computer"].is_object() {
        match &paired {
            Some(now) => computer.answer(now, &request["computer"]).await,
            None => json!({"error": UNPAIRED}),
        }
    } else {
        let programs = match paired {
            Some(_) => load(own, &link).unwrap_or_default(),
            None => Vec::new(),
        };
        let entry = programs
            .iter()
            .find(|e| request["program"].as_str() == Some(e.id.as_str()));
        running.answer(entry, request["message"].take()).await
    };
    let body = json!({"id": request["id"], "message": message});
    if let Err(status) = post(
        &connection(&link, &link.token),
        "/bridge/programs/reply",
        &body,
        Duration::from_secs(15),
        bridge::LIMIT,
    )
    .await
    {
        eprintln!("lumen-service server-programs: an answer was not accepted ({status})");
    }
}

/// Asks the Server for requests as long as this process lives. Without programs and with the switches
/// off it asks once more, so that the Server learns that nothing is left, and then waits.
async fn relay(computer: Computer) {
    let computer = Rc::new(computer);
    let running = Rc::new(Running::default());
    let mut offered = false;
    let mut failures = 0u32;
    // A Server that does not know this computer's commands is not asked about them for a while.
    let mut unknown = Instant::now();
    // Nor about its model, as long as the key is the one it refused.
    let mut refused: Option<(String, Instant)> = None;
    // The Server was last told that the model here is offered: it hears once that this has ended.
    let mut model_offered = false;
    loop {
        let link = seat::link(&computer.own);
        let programs = match link.as_ref().map(|link| load(&computer.own, link)) {
            Some(Ok(programs)) => programs,
            _ => Vec::new(),
        };
        let on =
            link.as_ref().is_some_and(|link| computer.enabled(link)) && Instant::now() >= unknown;
        running.keep(&programs);
        // The model of this computer is offered, and taken back, with the person's key alone.
        let model_on = link
            .as_ref()
            .is_some_and(|link| model::on(&computer.own, link).is_some());
        let key = link
            .as_ref()
            .filter(|_| model_on || model_offered)
            .and_then(|link| seat::key(&computer.own, link))
            .filter(|key| {
                !refused
                    .as_ref()
                    .is_some_and(|(old, until)| old == key && Instant::now() < *until)
            });
        model_offered &= key.is_some();
        let Some(link) = link.filter(|_| offered || on || key.is_some() || !programs.is_empty())
        else {
            tokio::time::sleep(Duration::from_secs(2)).await;
            continue;
        };
        let mut body = json!({"programs": programs.iter()
            .map(|p| json!({"id": p.id, "name": p.name}))
            .collect::<Vec<_>>()});
        if on && let Ok(active) = computer::active() {
            // Without a successful listing the state is unknown, not "every command ended".
            body["computer"] = json!({"running": active});
        }
        if key.is_some() {
            body["model"] = json!(model_on);
        }
        let asked = Instant::now();
        // The Server holds the question for up to 25 seconds.
        match post(
            &connection(&link, key.as_deref().unwrap_or(&link.token)),
            "/bridge/programs/poll",
            &body,
            Duration::from_secs(40),
            if key.is_some() && model_on {
                MODEL_QUESTION
            } else {
                bridge::LIMIT
            },
        )
        .await
        {
            Ok(mut answer) => {
                if key.is_some() {
                    model::set_refused(&computer.own, &link, false);
                }
                offered = on || !programs.is_empty();
                model_offered = key.is_some() && model_on;
                failures = 0;
                // Commands whose task the person has cancelled.
                let stop: Vec<String> = answer["stop"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|job| job.as_str().map(str::to_owned))
                    .collect();
                if on && !stop.is_empty() {
                    drop(computer.stop_aside(stop, "cancel"));
                }
                if answer["request"].is_object() {
                    let request = answer["request"].take();
                    tokio::task::spawn_local(handle(
                        computer.clone(),
                        link,
                        running.clone(),
                        request,
                    ));
                } else {
                    // Not more than one empty question a second, whatever answers it.
                    tokio::time::sleep(Duration::from_secs(1).saturating_sub(asked.elapsed()))
                        .await;
                }
            }
            // An earlier Server takes no key here (401), and one that will not have this key says 403 or 422: all
            // goes on without the model, with the device token.
            Err(401 | 403 | 422) if key.is_some() => {
                model::set_refused(&computer.own, &link, true);
                refused = key.map(|key| (key, Instant::now() + Duration::from_secs(300)));
                model_offered = false;
            }
            // An earlier Server (also after going back to one) refuses the unknown field.
            Err(422) if on => unknown = Instant::now() + Duration::from_secs(300),
            Err(status) => {
                failures = (failures + 1).min(5);
                // 404: a Server that does not know programs yet.
                let pause = match status {
                    404 => 300,
                    // A model answer may wait for this computer to be back.
                    _ if model_on => (2u64 << failures).min(8),
                    _ => 2u64 << failures,
                };
                tokio::time::sleep(Duration::from_secs(pause)).await;
            }
        }
    }
}

/// `server-programs run`.
pub fn run() -> Result<(), String> {
    // The watcher holds our input: when it ends, so do we, and with us the programs.
    std::thread::spawn(|| {
        let _ = std::io::copy(&mut std::io::stdin().lock(), &mut std::io::sink());
        std::process::exit(0);
    });
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(crate::failed)?;
    let computer = Computer::process()?;
    computer::discard_folder_grants(&computer.own);
    tokio::task::LocalSet::new().block_on(&runtime, relay(computer));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{DirBuilderExt, MetadataExt, symlink};

    const DEVICE: &str = "6f9619ff-8b86-d011-b42d-00cf4fc964ff";

    fn folder(name: &str) -> PathBuf {
        let folder =
            std::env::temp_dir().join(format!("lumen-programs-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&folder);
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(&folder)
            .unwrap();
        folder
    }

    fn pair(folder: &Path, server: &str) -> (seat::Own, seat::Link) {
        let path = folder.join("connection.json");
        std::fs::write(
            &path,
            json!({"server": server, "device_id": DEVICE,
                "token": "synthetic-device-token-0123456789-abcdefghi"})
            .to_string(),
        )
        .unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let own = seat::Own {
            config: Some(folder.to_owned()),
            proof: None,
        };
        let link = seat::link(&own).unwrap();
        (own, link)
    }

    fn tool(folder: &Path, name: &str, mode: u32) -> PathBuf {
        let path = folder.join(name);
        std::fs::write(&path, "#!/bin/sh\n").unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(mode)).unwrap();
        path
    }

    #[test]
    fn a_pasted_entry_keeps_the_full_path_of_its_command_or_is_refused() {
        let folder = folder("parse");
        let found = tool(&folder, "npx", 0o700);
        tool(&folder, "readme", 0o600);
        let search = folder.as_os_str();
        let entry = parse(
            r#" {"brave":{"command":"npx","args":["-y","x"],"env":{"TOKEN_1":"secret"}}} "#,
            search,
        )
        .ok()
        .unwrap();
        assert_eq!(entry.command, found.to_str().unwrap());
        assert_eq!((entry.name.as_str(), entry.args.len()), ("brave", 2));
        assert!(!shown(&entry).to_string().contains("secret"));
        let full = json!({"b": {"command": found}}).to_string();
        assert_eq!(
            parse(&full, OsStr::new("")).ok().unwrap().args,
            Vec::<String>::new()
        );
        for (text, expected) in [
            ("npx -y x", "format"),
            ("{}", "format"),
            (r#"{"a":{"command":"npx"},"b":{"command":"npx"}}"#, "format"),
            (r#"{"mcpServers":{"a":{"command":"npx"}}}"#, "format"),
            (r#"{"a":{"url":"https://x"}}"#, "format"),
            (r#"{"a":{"command":"npx","env":{"1X":"v"}}}"#, "format"),
            (r#"{"a":{"command":"npx","env":{"A=B":"v"}}}"#, "format"),
            (r#"{"":{"command":"npx"}}"#, "name"),
            (r#"{"a\nb":{"command":"npx"}}"#, "name"),
            (r#"{"a":{"command":""}}"#, "command"),
            (r#"{"a":{"command":"missing"}}"#, "command"),
            (r#"{"a":{"command":"readme"}}"#, "command"),
            (r#"{"a":{"command":"./npx"}}"#, "command"),
        ] {
            assert_eq!(
                parse(text, search).err().map(|e| e.0),
                Some(expected),
                "{text}"
            );
        }
        assert_eq!(
            path_for("/opt/node/bin/npx", OsStr::new("/usr/bin")),
            OsString::from("/opt/node/bin:/usr/bin")
        );
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn the_list_is_private_bound_to_the_pairing_and_a_name_entered_again_is_a_new_entry() {
        let folder = folder("list");
        let command = tool(&folder, "tool", 0o700);
        let (own, link) = pair(&folder, "https://server.test");
        let search = folder.as_os_str().to_owned();
        let mut pending = None;
        let mut ask = |request: Value| choose(&own, &link, &mut pending, &search, &request);
        // Nothing is stored before the confirmation, and no confirmation without a preview.
        assert!(ask(json!({"op": "confirm"})).is_err());
        let text = json!({"tool": {"command": command}}).to_string();
        let preview = ask(json!({"op": "preview", "text": text})).unwrap();
        assert_eq!(preview["replaces"], false);
        assert!(load(&own, &link).unwrap().is_empty());
        let first = ask(json!({"op": "confirm"})).unwrap()["programs"][0]["id"].clone();
        assert_eq!(
            std::fs::metadata(folder.join("programs.json"))
                .unwrap()
                .mode()
                & 0o777,
            0o600
        );
        assert_eq!(
            ask(json!({"op": "preview", "text": text})).unwrap()["replaces"],
            true
        );
        let again = ask(json!({"op": "confirm"})).unwrap();
        assert_eq!(again["programs"].as_array().unwrap().len(), 1);
        assert_ne!(again["programs"][0]["id"], first);
        // A preview that fails takes the earlier one with it.
        ask(json!({"op": "preview", "text": text})).unwrap();
        assert_eq!(
            ask(json!({"op": "preview", "text": "x"})).unwrap()["error"],
            "format"
        );
        assert!(ask(json!({"op": "confirm"})).is_err());
        for n in 1..PROGRAMS {
            let text = json!({format!("p{n}"): {"command": command}}).to_string();
            ask(json!({"op": "preview", "text": text})).unwrap();
            ask(json!({"op": "confirm"})).unwrap();
        }
        let more = json!({"one-more": {"command": command}}).to_string();
        assert_eq!(
            ask(json!({"op": "preview", "text": more})).unwrap()["error"],
            "limit"
        );
        let id = load(&own, &link).unwrap()[0].id.clone();
        ask(json!({"op": "remove", "id": id})).unwrap();
        assert_eq!(load(&own, &link).unwrap().len(), PROGRAMS - 1);
        // Another server or device: the list counts for nothing, and the chooser of the old one ends.
        let (_, other) = pair(&folder, "https://other.test");
        assert!(load(&own, &other).unwrap().is_empty());
        assert_eq!(
            ask(json!({"op": "remove", "id": "x"})).unwrap_err(),
            UNPAIRED
        );
        // A list others can read, or a link in its place, is not used and not overwritten.
        let path = folder.join("programs.json");
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert!(load(&own, &link).is_err());
        std::fs::rename(&path, folder.join("real")).unwrap();
        symlink(folder.join("real"), &path).unwrap();
        assert!(load(&own, &link).is_err());
        std::fs::remove_dir_all(folder).unwrap();
    }
}
