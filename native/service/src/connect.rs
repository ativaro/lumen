//! `engine.connect`: connect a model provider and prove that it answers. The key or the browser
//! sign-in goes to the engine, a model is chosen from the engine's catalogue and asked one short
//! fixed question. Whatever does not end in an answer is taken back, so what worked before goes on;
//! a note beside the engine's database (IDs and a name, never a key) lets the next start do that
//! where this one ended too early.
//! The request's key is passed to the engine (or to the person's own model program) and nowhere
//! else; no answer of a provider reaches the view.
use crate::engine::{
    Engine, Engines, Env, Failure, LOCAL, Spec, data_home, local_id, random_token,
};
use crate::texts::Texts;
use lumen_engine::{
    Access, Client, Refusal, cheaper, choices, listed_models, model_address, price, takes_tools,
};
use serde_json::{Map, Value, json};
use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::sync::mpsc::UnboundedSender;

/// What the view asked for.
struct Wanted {
    provider: String,
    key: String,
    /// Empty: Lumen chooses.
    model: String,
    /// The browser sign-in way of the provider instead of a key.
    method: String,
    /// Where a program of her own answers, written out in full.
    address: String,
}

impl Wanted {
    fn of(request: &Value) -> Option<Self> {
        let text = |key: &str| {
            let value = request[key].as_str().unwrap_or_default().trim();
            (value.len() <= 4000).then(|| value.to_owned())
        };
        let provider = text("provider")?;
        let plain = |c: u8| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.');
        if provider.is_empty() || provider.starts_with('.') || !provider.bytes().all(plain) {
            return None;
        }
        let model = text("model")?;
        let model = model
            .strip_prefix(&format!("{provider}/"))
            .unwrap_or(&model)
            .to_owned();
        Some(Self {
            key: text("key")?,
            method: text("method")?,
            provider,
            model,
            address: String::new(),
        })
    }
}

fn sentence(refusal: Refusal, wanted: &Wanted) -> &'static str {
    let own = wanted.provider.starts_with(LOCAL);
    match refusal {
        Refusal::Key if !wanted.method.is_empty() => {
            "Der Anbieter hat die Anmeldung nicht angenommen. Melde dich erneut an."
        }
        Refusal::Model if own && wanted.model.is_empty() => NOT_TALKING,
        Refusal::Other if own => NOT_TALKING,
        Refusal::Key if own => "Dein Programm verlangt einen gültigen Schlüssel.",
        Refusal::Key => {
            "Der Anbieter hat den Schlüssel nicht angenommen. Prüfe, ob du ihn vollständig kopiert hast und ob er noch gültig ist."
        }
        Refusal::Credit => {
            "Beim Anbieter ist kein Guthaben oder Kontingent frei. Lade im Konto beim Anbieter Guthaben auf oder hinterlege eine Zahlungsart. Bei einem kostenlosen Kontingent hilft auch Warten."
        }
        Refusal::Model if wanted.model.is_empty() => {
            "Mit diesem Zugang antwortet keines der passenden Modelle. Prüfe beim Anbieter, welche Modelle dein Schlüssel nutzen darf."
        }
        Refusal::Model => {
            "Dieses Modell darf dein Zugang nicht benutzen, oder es gibt es nicht. Wähle „Automatisch auswählen“ oder ein anderes Modell."
        }
        Refusal::Limit => {
            "Der Anbieter bremst gerade die Anfragen. Warte ein paar Minuten und versuche es erneut. Bei einem neuen Konto kann auch noch Guthaben fehlen."
        }
        Refusal::Busy => {
            "Beim Anbieter ist gerade etwas gestört. Versuche es in ein paar Minuten erneut."
        }
        Refusal::Rights => {
            "Der Zugang ist gültig, darf aber keine Antworten anfordern. Gib dem Schlüssel beim Anbieter diese Berechtigung oder erstelle einen Schlüssel ohne Einschränkungen."
        }
        Refusal::Country => "Der Anbieter bietet seinen Dienst in deinem Land oder Netz nicht an.",
        Refusal::Tools if wanted.model.is_empty() => {
            "Keines der Modelle kann Werkzeuge benutzen, und die braucht Lumen. Nimm ein Modell, das Werkzeuge unterstützt."
        }
        Refusal::Tools => {
            "Dieses Modell kann keine Werkzeuge benutzen, und die braucht Lumen. Wähle ein anderes Modell."
        }
        Refusal::Network if own => "Unter dieser Adresse antwortet niemand. Läuft das Programm?",
        Refusal::Network => {
            "Der Anbieter ist nicht erreichbar. Prüfe deine Internetverbindung und versuche es erneut."
        }
        Refusal::Other => {
            "Der Anbieter hat die Testanfrage abgelehnt. Prüfe Schlüssel, Modellzugriff und Guthaben."
        }
    }
}

const NO_KEY: &str = "Bitte den API-Schlüssel deines Anbieters einfügen.";
const ENGINE: &str =
    "Die Engine hat den Zugang nicht angenommen. Bitte die Anbindung prüfen und erneut versuchen.";
const NOT_TALKING: &str = "Dein Programm hat die Testfrage nicht beantwortet. Nimm dort ein Modell, mit dem man sich unterhalten kann; Einbettungsmodelle können das nicht.";
const SIGN_IN: &str = "Die Anmeldung wurde nicht abgeschlossen.";
const UPDATE: &str = "Lumen braucht zuerst die passende KI-Engine – bitte im Lumen Updater installieren, deine Gespräche bleiben erhalten.";

thread_local! {
    /// Providers with an attempt under way (the service runs on one thread).
    static RUNNING: RefCell<HashSet<String>> = RefCell::default();
}

/// One attempt per provider at a time, so none takes back what another one saved.
struct Running(String);

impl Running {
    fn start(provider: &str) -> Option<Self> {
        RUNNING
            .with_borrow_mut(|all| all.insert(provider.to_owned()))
            .then(|| Self(provider.to_owned()))
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        RUNNING.with_borrow_mut(|all| all.remove(&self.0));
    }
}

/// What is to take back if an attempt never ends: per provider the name its access is saved under
/// and the ID of the one in use before.
fn journal(env: &Env) -> PathBuf {
    data_home(env).join("opencode/lumen-ai-attempt.json")
}

fn noted(env: &Env) -> Map<String, Value> {
    std::fs::read(journal(env))
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or_default()
}

/// `None` removes the provider's note.
fn note(env: &Env, provider: &str, entry: Option<Value>) -> std::io::Result<()> {
    let path = journal(env);
    let mut all = noted(env);
    match entry {
        Some(entry) => all.insert(provider.to_owned(), entry),
        None => all.remove(provider),
    };
    if all.is_empty() {
        return match std::fs::remove_file(path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error),
            _ => Ok(()),
        };
    }
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder)?;
    }
    let next = path.with_extension("tmp");
    std::fs::write(&next, Value::Object(all).to_string())?;
    std::fs::rename(next, path)
}

/// Takes back what attempts that never ended left behind; the ones under way keep theirs.
pub(crate) async fn recover(client: &Client, env: &Env) {
    for (provider, entry) in noted(env) {
        let running = RUNNING.with_borrow(|all| all.contains(&provider));
        if !running {
            settle(client, env, &provider, &entry).await;
        }
    }
}

/// Removes the access saved under the note's name and, if it was the one in use, puts the earlier
/// one back. The note stays while that did not work.
async fn settle(client: &Client, env: &Env, provider: &str, entry: &Value) -> bool {
    let done = take_back(client, env, provider, entry).await;
    // A newer attempt may have written its own note meanwhile; that one is not ours to remove.
    done && (!holds(env, provider, entry) || note(env, provider, None).is_ok())
}

/// Whether the provider's note is still the one of this attempt (or cannot be read).
fn holds(env: &Env, provider: &str, entry: &Value) -> bool {
    noted(env)
        .get(provider)
        .is_none_or(|now| now["label"] == entry["label"])
}

async fn take_back(client: &Client, env: &Env, provider: &str, entry: &Value) -> bool {
    let Ok(now) = client.connections(provider).await else {
        return false;
    };
    let mine = |access: &Access| entry["label"] == access.label.as_str();
    // `restore`: ours is gone already, but the earlier one could not be put back in use then.
    let used = now.first().is_some_and(mine) || entry["restore"] == true && !now.iter().any(mine);
    let mut done = true;
    for access in now.iter().filter(|a| mine(a)) {
        done &= client.remove_connection(&access.id).await.is_ok();
    }
    // One that someone else saved meanwhile and that is in use stays in use.
    let Some(previous) = entry["previous"].as_str().filter(|_| used) else {
        return done;
    };
    let Ok(now) = client.connections(provider).await else {
        return false;
    };
    if now.first().is_some_and(|a| a.id != previous)
        && now.iter().any(|a| a.id == previous)
        && client.use_connection(previous).await.is_err()
    {
        let mut entry = entry.clone();
        entry["restore"] = json!(true);
        if holds(env, provider, &entry) {
            let _ = note(env, provider, Some(entry));
        }
        return false;
    }
    done
}

pub async fn connect(
    engines: Rc<Engines>,
    stream: tokio::net::UnixStream,
    request: Value,
    leftover: Vec<u8>,
) {
    let (read, mut write) = stream.into_split();
    let (events, mut outgoing) = tokio::sync::mpsc::unbounded_channel::<Value>();
    // Set by `{"op": "cancel"}` and by a view that closed the connection.
    let stopped = Rc::new(Cell::new(false));
    let writer = tokio::task::spawn_local(async move {
        while let Some(mut event) = outgoing.recv().await {
            event["v"] = json!(crate::VERSION);
            if write
                .write_all(format!("{event}\n").as_bytes())
                .await
                .is_err()
            {
                break;
            }
        }
        let _ = write.shutdown().await;
    });
    let reader = {
        let stopped = stopped.clone();
        tokio::task::spawn_local(async move {
            let mut lines = BufReader::new(std::io::Cursor::new(leftover).chain(read)).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if serde_json::from_str::<Value>(&line).is_ok_and(|v| v["op"] == "cancel") {
                    break;
                }
            }
            stopped.set(true);
        })
    };
    let end = run(&engines, &request, &events, &stopped).await;
    let _ = events.send(end);
    drop(events);
    let _ = writer.await;
    reader.abort();
}

fn end(message: String) -> Value {
    json!({"event": "end", "ok": false, "message": message})
}

async fn run(
    engines: &Rc<Engines>,
    request: &Value,
    events: &UnboundedSender<Value>,
    stopped: &Cell<bool>,
) -> Value {
    let t = Texts::of(request);
    let Some(mut wanted) = Wanted::of(request) else {
        return end(t.tr("Bitte zuerst einen Anbieter wählen."));
    };
    let prepared = unless(stopped, prepare(engines, request, &mut wanted, &t)).await;
    let (engine, server) = match prepared {
        None => return cancelled(true),
        Some(Err(message)) => return end(message),
        Some(Ok(prepared)) => prepared,
    };
    // Counted like a turn: the engine stays while the provider thinks.
    let _hold = engine.turn();
    let client = &engine.client;
    if !client.is_v2() {
        return untested(engines, client, &wanted, &t).await;
    }
    let Some(_running) = Running::start(&wanted.provider) else {
        return end(
            t.tr("Für diesen Anbieter läuft gerade schon ein Test. Warte, bis er fertig ist.")
        );
    };
    let provider = wanted.provider.clone();
    // What an attempt that never ended left is taken back first.
    if let Some(entry) = noted(&engine.env).get(&provider)
        && !settle(client, &engine.env, &provider, entry).await
    {
        return end(t.tr(ENGINE));
    }
    let Ok(before) = client.connections(&provider).await else {
        return end(t.tr("Diesen Anbieter kennt die Engine nicht."));
    };
    let saves = !wanted.key.is_empty() || !wanted.method.is_empty();
    let entry = match random_token() {
        Ok(token) => json!({"label": format!("Lumen {}", &token[..8]),
            "previous": before.first().map(|a| &a.id)}),
        Err(_) => return end(t.tr(ENGINE)),
    };
    let label = entry["label"].as_str().unwrap_or_default().to_owned();
    if saves && note(&engine.env, &provider, Some(entry.clone())).is_err() {
        return end(t.tr(ENGINE));
    }
    let progress = Progress::default();
    // Saving is never cut off half way: a key that arrives after the take-back would stay.
    let saved = if wanted.method.is_empty() && !wanted.key.is_empty() {
        client.add_key(&provider, &wanted.key, &label).await
    } else {
        Ok(())
    };
    let done = match saved {
        Err(_) => Some(Err(t.tr(ENGINE))),
        Ok(()) => {
            let work = attempt_with(&engine, &wanted, &before, &label, events, &progress, &t);
            unless(stopped, work).await
        }
    };
    // A proven access must not be taken back by a later start: without the note gone it is not
    // called proven, and goes back now.
    let done = match done {
        Some(Ok(_)) if saves && note(&engine.env, &provider, None).is_err() => {
            Some(Err(t.tr(ENGINE)))
        }
        done => done,
    };
    if let Some(Ok(mut answer)) = done {
        if !server.is_null() {
            // Only a program on this device may become the model for "local service only".
            answer["loopback"] = json!(crate::turn::loopback(&wanted.address));
            answer["server"] = server;
        } else if let Ok(now) = client.connections(&provider).await
            && let Some(used) = now.first()
        {
            answer["kind"] = json!(used.kind);
        }
        return answer;
    }
    let pending = progress.sign_in.take();
    if !pending.is_empty() {
        let _ = client.cancel_sign_in(&provider, &pending).await;
    }
    let restored = !saves || settle(client, &engine.env, &provider, &entry).await;
    let mut message = match done {
        None => return cancelled(restored),
        Some(Err(message)) => message,
        Some(Ok(_)) => unreachable!(),
    };
    let more = if !restored {
        "Der neue Zugang ließ sich nicht wieder entfernen und ist vielleicht noch gespeichert. Lumen versucht es beim nächsten Mal erneut."
    } else if !before.is_empty() {
        "Deine bisherige Verbindung bleibt erhalten."
    } else {
        ""
    };
    if !more.is_empty() {
        message = format!("{message} {}", t.tr(more));
    }
    let mut answer = end(message);
    answer["asked"] = json!(progress.asked.get());
    // The engine's name for what was asked: the view knows a program only as "one of her own".
    answer["provider"] = json!(provider);
    answer
}

/// The engine of the 1 series (where no newer one exists for this computer) takes a key but offers
/// no test without a conversation.
async fn untested(engines: &Engines, client: &Client, wanted: &Wanted, t: &Texts) -> Value {
    if wanted.provider.starts_with(LOCAL) || !wanted.method.is_empty() {
        return end(t.tr("Auf diesem Gerät lässt sich hier nur ein API-Schlüssel speichern."));
    }
    if wanted.key.is_empty() && wanted.model.is_empty() {
        return end(t.tr(NO_KEY));
    }
    if !wanted.key.is_empty() {
        if client
            .add_key_untested(&wanted.provider, &wanted.key)
            .await
            .is_err()
        {
            return end(t.tr(ENGINE));
        }
        // A running engine of this series does not read the new key.
        engines.retire_all();
    }
    let mut answer = json!({"event": "end", "ok": true, "tested": false});
    if !wanted.model.is_empty() {
        answer["model"] = json!(format!("{}/{}", wanted.provider, wanted.model));
    }
    answer
}

/// `restored` false: what this attempt saved may still be there.
fn cancelled(restored: bool) -> Value {
    json!({"event": "end", "ok": false, "cancelled": true, "kept": !restored})
}

async fn unless<T>(stopped: &Cell<bool>, work: impl Future<Output = T>) -> Option<T> {
    let mut work = std::pin::pin!(work);
    while !stopped.get() {
        tokio::select! {
            value = &mut work => return Some(value),
            () = tokio::time::sleep(Duration::from_millis(50)) => {}
        }
    }
    None
}

/// Whether this computer is one for which only the engine of the 1 series exists.
const ONLY_ENGINE_1: bool = !cfg!(all(target_os = "linux", target_arch = "x86_64"));

/// The engine that knows the provider, and the person's own model program.
async fn prepare(
    engines: &Rc<Engines>,
    request: &Value,
    wanted: &mut Wanted,
    t: &Texts,
) -> Result<(Rc<Engine>, Value), String> {
    let mut server = Value::Null;
    if wanted.provider == LOCAL {
        let address = model_address(request["address"].as_str().unwrap_or_default())
            .ok_or_else(|| t.tr("Das ist keine Adresse wie localhost:11434."))?;
        // The rule conversations follow, asked before anything is sent or saved.
        if request["policy"]["privacy"] == "local" && !crate::turn::loopback(&address) {
            return Err(t.tr("„Nur lokaler Dienst“ ist eingestellt, und diese Adresse liegt nicht auf diesem Gerät. Es wurde nichts geändert. Nimm ein Programm auf diesem Gerät oder wähle unter „Modelle & Ressourcen“ die konfigurierten Anbieter."));
        }
        let kept = &request["policy"]["local_server"];
        let models = match listed_models(&address, &wanted.key).await {
            Ok(models) => json!(models),
            // Its list wants the saved key, which only the engine has: the test will use it.
            Err(Refusal::Key)
                if wanted.key.is_empty()
                    && kept["url"] == address.as_str()
                    && kept["models"].as_array().is_some_and(|m| !m.is_empty()) =>
            {
                // And the model that works there, not the first that answers.
                // A program on another computer is never `local_model`.
                let prefix = format!("{}/", local_id(&address));
                if let Some(used) = ["local_model", "model"]
                    .iter()
                    .find_map(|key| request["policy"][*key].as_str()?.strip_prefix(&prefix))
                    && wanted.model.is_empty()
                {
                    wanted.model = used.to_owned();
                }
                kept["models"].clone()
            }
            Err(Refusal::Key) if wanted.key.is_empty() => {
                return Err(t.tr("Dieses Programm verlangt einen Schlüssel."));
            }
            Err(refusal @ (Refusal::Key | Refusal::Network)) => {
                return Err(t.tr(sentence(refusal, wanted)));
            }
            Err(_) => {
                return Err(t.tr(
                    "Unter dieser Adresse läuft kein passendes Modellprogramm. Prüfe die Adresse.",
                ));
            }
        };
        if models.as_array().is_none_or(Vec::is_empty) {
            return Err(t.tr(
                "Dein Programm hat noch kein Modell. Lade dort eines und versuche es erneut.",
            ));
        }
        wanted.provider = local_id(&address);
        server = json!({"url": address, "models": models});
        wanted.address = address;
    }
    // The test speaks to the chosen provider whatever the policy allows conversations.
    let mut asked = request.clone();
    let kept = if server.is_null() {
        request["policy"]["local_server"].clone()
    } else {
        server.clone()
    };
    asked["policy"] = json!({"local_server": kept});
    let spec = Spec::of(&asked, t).map_err(|_| t.tr(ENGINE))?;
    let engine = engines
        .get(&spec, t)
        .await
        .map_err(|f: Failure| f.message)?;
    if !engine.client.is_v2() && !ONLY_ENGINE_1 {
        return Err(t.tr(UPDATE));
    }
    Ok((engine, server))
}

/// How far an attempt got, for what has to be undone or said when it ends early.
#[derive(Default)]
struct Progress {
    sign_in: RefCell<String>,
    /// A test question went out.
    asked: Cell<bool>,
}

/// Chooses the model and asks it. `Ok` is the view's answer.
async fn attempt_with(
    engine: &Engine,
    wanted: &Wanted,
    before: &[Access],
    label: &str,
    events: &UnboundedSender<Value>,
    progress: &Progress,
    t: &Texts,
) -> Result<Value, String> {
    let client = &engine.client;
    let provider = wanted.provider.as_str();
    let own = provider.starts_with(LOCAL);
    let failed = |_| t.tr(ENGINE);
    if !wanted.method.is_empty() {
        let started = client
            .sign_in(provider, &wanted.method, label)
            .await
            .map_err(|_| t.tr("Diese Anmeldung konnte nicht gestartet werden."))?;
        *progress.sign_in.borrow_mut() = started.attempt.clone();
        let _ = events.send(json!({"event": "browser", "url": started.url,
            "instructions": started.instructions}));
        loop {
            tokio::time::sleep(Duration::from_millis(500)).await;
            let state = client.sign_in_state(provider, &started.attempt).await;
            match state.map_err(failed)?.as_str() {
                "pending" => {}
                "complete" => break,
                _ => return Err(t.tr(SIGN_IN)),
            }
        }
        progress.sign_in.borrow_mut().clear();
    }
    let _ = events.send(json!({"event": "testing"}));
    // The engine lists a provider's models a moment after it has the access.
    let mut models = Vec::new();
    for _ in 0..50 {
        models = client.models().await.map_err(failed)?;
        if models.iter().any(|m| m["providerID"] == provider) {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let listed = models.iter().any(|m| m["providerID"] == provider);
    let candidates = if wanted.model.is_empty() {
        choices(&models, provider)
    } else {
        vec![wanted.model.clone()]
    };
    let unkeyed = wanted.key.is_empty() && before.is_empty() && !own;
    // OpenCode lists its free models to everyone, but conversations do not use that access.
    let anonymous = unkeyed
        && provider == "opencode"
        && crate::turn::only_anonymous_opencode(engine, t)
            .await
            .map_err(|_| t.tr(ENGINE))?;
    if unkeyed && !listed || anonymous {
        return Err(t.tr(NO_KEY));
    }
    let mut refusal = Refusal::Model;
    let mut queue = candidates.clone().into_iter();
    let mut cheap = false;
    while let Some(model) = queue.next() {
        let row = models
            .iter()
            .find(|m| m["providerID"] == provider && m["id"] == model.as_str());
        let tools = if own {
            // A program's list says nothing about tools, so it is asked with one.
            progress.asked.set(true);
            takes_tools(&wanted.address, &wanted.key, &model).await != Some(false)
        } else {
            row.is_none_or(|m| m["capabilities"]["tools"] != false)
        };
        let said = if tools {
            progress.asked.set(true);
            client.try_model(provider, &model).await
        } else {
            Err(Refusal::Tools)
        };
        match said {
            Ok(()) => {
                let name = row.and_then(|m| m["name"].as_str()).unwrap_or(&model);
                let mut answer = json!({"event": "end", "ok": true, "name": name,
                    "model": format!("{provider}/{model}")});
                if let Some((input, output)) = row.filter(|_| !own).and_then(price) {
                    answer["price"] = json!({"input": input, "output": output});
                }
                return Ok(answer);
            }
            Err(said) if !cheap => refusal = said,
            // The one cheaper try did not help either: what was missing first is said.
            Err(_) => break,
        }
        if !wanted.model.is_empty() {
            break;
        }
        match refusal {
            // Only a model that is not for this access leads on to the next one; a program of her
            // own also lists models that take no conversation (embeddings).
            Refusal::Model | Refusal::Tools => {}
            Refusal::Other if own => {}
            // The account may still have a free or a much cheaper model.
            Refusal::Credit => {
                let Some(other) = cheaper(&models, provider, &candidates, &model) else {
                    break;
                };
                cheap = true;
                queue = vec![other].into_iter();
            }
            _ => break,
        }
    }
    // Nothing was saved and nothing given: what is refused is the missing key.
    if unkeyed && refusal == Refusal::Key && wanted.method.is_empty() {
        return Err(t.tr(NO_KEY));
    }
    Err(t.tr(sentence(refusal, wanted)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, Read, Write};

    /// Every key a stand-in was shown.
    type Seen = std::sync::Arc<std::sync::Mutex<Vec<String>>>;

    /// A provider on a loopback port that decides by the key: `sk-good…` answers (but not for a
    /// `-healthcare` model), the others refuse as providers do, `sk-hang` never answers. It takes
    /// the Responses and the Chat Completions form and lists two models for a program of her own,
    /// one of which takes no tools. With `own` it is a program that wants that key.
    fn provider(own: &'static str) -> (String, Seen) {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}/v1", listener.local_addr().unwrap());
        let seen = Seen::default();
        let shown = seen.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let shown = shown.clone();
                std::thread::spawn(move || answer(stream, own, &shown));
            }
        });
        (address, seen)
    }

    fn answer(stream: std::net::TcpStream, own: &str, seen: &Seen) -> Option<()> {
        let mut reader = std::io::BufReader::new(stream.try_clone().ok()?);
        let mut line = String::new();
        reader.read_line(&mut line).ok()?;
        let path = line.split(' ').nth(1)?.to_owned();
        let (mut key, mut length) = (String::new(), 0);
        loop {
            line.clear();
            reader.read_line(&mut line).ok()?;
            let lower = line.to_ascii_lowercase();
            if line == "\r\n" {
                break;
            }
            if lower.starts_with("authorization: bearer ") {
                key = line[22..].trim().to_owned();
            }
            if let Some(value) = lower.strip_prefix("content-length:") {
                length = value.trim().parse().ok()?;
            }
        }
        if !key.is_empty() {
            seen.lock().unwrap().push(key.clone());
        }
        let mut body = vec![0; length];
        reader.read_exact(&mut body).ok()?;
        let body: Value = serde_json::from_slice(&body).unwrap_or_default();
        let model = body["model"].as_str().unwrap_or_default().to_owned();
        let mut stream = stream;
        let refuse = |status: u16, code: &str, message: &str| {
            let body = json!({"error": {"message": message, "type": code, "code": code}});
            (status, "application/json", body.to_string())
        };
        if key == "sk-slow" {
            std::thread::sleep(Duration::from_secs(2));
        }
        let (status, kind, sent) = if !own.is_empty() && key != own {
            refuse(401, "invalid_api_key", "Invalid key")
        } else if path == "/v1/models" {
            (
                200,
                "application/json",
                json!({"data": [{"id": "no-tools"}, {"id": "small-one"}]}).to_string(),
            )
        } else if model == "no-tools" && body["tools"].is_array() {
            refuse(
                400,
                "invalid_request_error",
                "no-tools does not support tools",
            )
        } else if key == "sk-scopes" {
            refuse(
                403,
                "insufficient_permissions",
                "Missing scopes: model.request.",
            )
        } else if key == "sk-country" {
            refuse(
                403,
                "unsupported_country_region_territory",
                "Country, region, or territory not supported",
            )
        } else if key == "sk-hang" {
            std::thread::sleep(Duration::from_secs(120));
            return None;
        } else if key == "sk-bad" {
            refuse(
                401,
                "invalid_api_key",
                "Incorrect API key provided: sk-bad.",
            )
        } else if key == "sk-poor" {
            refuse(
                429,
                "insufficient_quota",
                "You exceeded your current quota, please check your plan and billing details.",
            )
        } else if key == "sk-busy" {
            refuse(
                429,
                "rate_limit_exceeded",
                "Rate limit reached for requests.",
            )
        } else if key.is_empty() && path == "/v1/responses" {
            refuse(401, "missing_api_key", "You didn't provide an API key.")
        } else if key == "sk-nomodel" || model.ends_with("-healthcare") {
            refuse(
                404,
                "model_not_found",
                "The model does not exist or you do not have access to it.",
            )
        } else if path == "/v1/responses" {
            let item = json!({"type": "message", "id": "i1", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "OK"}]});
            let events = [
                json!({"type": "response.created", "response": {"id": "r1", "created_at": 1, "model": model}}),
                json!({"type": "response.output_item.added", "output_index": 0,
                    "item": {"type": "message", "id": "i1", "role": "assistant", "content": []}}),
                json!({"type": "response.output_text.delta", "item_id": "i1", "output_index": 0,
                    "content_index": 0, "delta": "OK"}),
                json!({"type": "response.output_item.done", "output_index": 0, "item": item}),
                json!({"type": "response.completed", "response": {"id": "r1", "status": "completed",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}),
            ];
            let sent = events
                .iter()
                .map(|e| format!("event: {}\ndata: {e}\n\n", e["type"].as_str().unwrap()))
                .collect();
            (200, "text/event-stream", sent)
        } else {
            let chunk = |delta: Value, finish: Value| {
                format!(
                    "data: {}\n\n",
                    json!({"id": "c", "object": "chat.completion.chunk", "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})
                )
            };
            let sent = chunk(json!({"role": "assistant", "content": "OK"}), Value::Null)
                + &chunk(json!({}), json!("stop"))
                + "data: [DONE]\n\n";
            (200, "text/event-stream", sent)
        };
        write!(stream, "HTTP/1.1 {status} X\r\ncontent-type: {kind}\r\nconnection: close\r\ncontent-length: {}\r\n\r\n{sent}", sent.len()).ok()
    }

    /// Sends `request` as a view does and gives the last line; `cancel` after the first one.
    async fn view(engines: &Rc<Engines>, request: Value, cancel: bool) -> Value {
        let (client, service) = tokio::net::UnixStream::pair().unwrap();
        let engines = engines.clone();
        let op = request["op"] == "engine.turn";
        tokio::task::spawn_local(async move {
            if op {
                crate::turn::turn(engines, service, request, Vec::new()).await
            } else {
                connect(engines, service, request, Vec::new()).await
            }
        });
        let (read, mut write) = client.into_split();
        let mut lines = BufReader::new(read).lines();
        let mut last = Value::Null;
        while let Some(line) = lines.next_line().await.unwrap() {
            // No key of hers is ever in what the service says.
            assert!(!line.contains("sk-"), "{line}");
            last = serde_json::from_str(&line).unwrap();
            if cancel && (last["event"] == "testing" || last["event"] == "browser") {
                tokio::time::sleep(Duration::from_millis(500)).await;
                write.write_all(b"{\"op\":\"cancel\"}\n").await.unwrap();
            }
        }
        last
    }

    /// A fresh profile with a copy of the real engine; `openai` is where that provider is reached.
    struct Profile {
        folder: std::path::PathBuf,
        engine: Value,
    }

    impl Profile {
        fn new(name: &str, openai: &str) -> Self {
            let program = std::env::var("LUMEN_PROBE_ENGINE").expect("LUMEN_PROBE_ENGINE");
            let folder = std::env::temp_dir().join(format!("lumen-{name}-{}", std::process::id()));
            let work = folder.join("work");
            std::fs::create_dir_all(&work).unwrap();
            // The views' store as far as a turn reads it.
            rusqlite::Connection::open(folder.join("lumen.sqlite3"))
                .unwrap()
                .execute_batch("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL); PRAGMA user_version=3;")
                .unwrap();
            let env = environment(&folder, openai);
            let managed = crate::engine::managed_v2(&crate::engine::strings(&env).unwrap());
            std::fs::create_dir_all(managed.parent().unwrap()).unwrap();
            std::fs::copy(program, &managed).unwrap();
            let engine = json!({"directory": work, "env": env});
            Self { folder, engine }
        }

        fn engines(&self) -> Rc<Engines> {
            Rc::new(Engines::new(crate::engine::plugin(&self.folder).unwrap()))
        }

        fn ask(&self, provider: &str, key: &str, model: &str, address: &str) -> Value {
            json!({"op": "engine.connect", "engine": self.engine, "policy": {},
                "provider": provider, "key": key, "model": model, "address": address,
                "method": ""})
        }

        async fn running(&self, engines: &Rc<Engines>, server: &Value) -> Rc<Engine> {
            let t = Texts::default();
            let request = json!({"engine": self.engine, "policy": {"local_server": server}});
            let spec = Spec::of(&request, &t).unwrap();
            engines.get(&spec, &t).await.unwrap()
        }

        async fn saved(&self, engines: &Rc<Engines>, provider: &str) -> Vec<String> {
            let engine = self.running(engines, &Value::Null).await;
            for _ in 0..50 {
                if let Ok(ids) = engine.client.connection_ids(provider).await {
                    return ids;
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
            panic!("{provider} is not there")
        }

        /// Engine 2.6.7 may send its first one-off request for a built-in provider to the built-in
        /// address before the configured one applies; only this stand-in notices, so ask until it
        /// answers.
        async fn warm(&self, engines: &Rc<Engines>) {
            let first = self.running(engines, &Value::Null).await;
            self.saved(engines, "openai").await;
            first
                .client
                .add_key("openai", "sk-good", "warm")
                .await
                .unwrap();
            for _ in 0..50 {
                let said = first.client.try_model("openai", "gpt-6.3-astra").await;
                println!("warm-up: {said:?}");
                if said.is_ok() {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
            for id in first.client.connection_ids("openai").await.unwrap() {
                first.client.remove_connection(&id).await.unwrap();
            }
        }
    }

    fn environment(folder: &std::path::Path, openai: &str) -> Value {
        let config = json!({"providers": {"openai": {"settings": {"baseURL": openai}}}});
        json!({"HOME": folder, "XDG_CONFIG_HOME": folder.join("config"),
            "XDG_DATA_HOME": folder.join("data"), "XDG_CACHE_HOME": folder.join("cache"),
            "XDG_STATE_HOME": folder.join("state"), "XDG_RUNTIME_DIR": folder.join("run"),
            "PATH": "/usr/bin:/bin", "OPENCODE_CONFIG_CONTENT": config.to_string()})
    }

    fn run_local(work: impl Future<Output = ()>) {
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        tokio::task::LocalSet::new().block_on(&runtime, work);
    }

    fn message(end: &Value) -> String {
        end["message"].as_str().unwrap_or_default().to_owned()
    }

    /// The real engine against a stand-in provider, without any other network:
    /// `LUMEN_PROBE_ENGINE=<copy of the pinned executable> cargo test -- --ignored a_real_engine`
    #[test]
    #[ignore = "needs LUMEN_PROBE_ENGINE, a copy of the pinned engine"]
    fn a_real_engine_connects_a_provider_and_takes_back_what_does_not_answer() {
        run_local(async move {
            let (at, _) = provider("");
            let profile = Profile::new("connect", &at);
            let (folder, engine) = (profile.folder.clone(), profile.engine.clone());
            let work = folder.join("work");
            let engines = profile.engines();
            let ask = |provider: &str, key: &str, model: &str, address: &str| {
                profile.ask(provider, key, model, address)
            };
            let saved = |provider: &'static str| profile.saved(&engines, provider);
            profile.warm(&engines).await;
            let refused = [
                ("sk-bad", "Schlüssel nicht angenommen"),
                ("sk-poor", "kein Guthaben"),
                ("sk-nomodel", "keines der passenden Modelle"),
                ("sk-busy", "bremst gerade"),
            ];

            // Nothing was connected: a refused key leaves nothing behind.
            let end = view(&engines, ask("openai", "sk-bad", "", ""), false).await;
            println!("first, bad key: {end}");
            assert_eq!(end["ok"], false);
            assert_eq!(saved("openai").await, Vec::<String>::new());
            let end = view(&engines, ask("openai", "", "", ""), false).await;
            assert!(
                end["message"].as_str().unwrap().contains("API-Schlüssel"),
                "{end}"
            );

            // OpenCode's free access answers no conversation, so it connects nothing.
            let end = view(&engines, ask("opencode", "", "", ""), false).await;
            println!("opencode without a key: {end}");
            assert!(
                end["message"].as_str().unwrap().contains("API-Schlüssel"),
                "{end}"
            );

            let end = view(&engines, ask("openai", "sk-good", "", ""), false).await;
            println!("good key: {end}");
            assert_eq!(end["ok"], true, "{end}");
            let model = end["model"].as_str().unwrap().to_owned();
            assert!(
                model.starts_with("openai/") && !model.ends_with("-healthcare"),
                "{model}"
            );
            let works = saved("openai").await;
            assert_eq!(works.len(), 1);

            // Every refusal says what is missing and the working access stays, so that
            // conversations begun with it go on (`turn/credential.rs` compares the ids in order).
            for (key, words) in refused {
                let end = view(&engines, ask("openai", key, "", ""), false).await;
                println!("{key}: {end}");
                assert_eq!(end["ok"], false);
                let message = end["message"].as_str().unwrap();
                assert!(
                    message.contains(words) && message.contains("bleibt erhalten"),
                    "{message}"
                );
                assert_eq!(saved("openai").await, works, "{key}");
            }
            let chosen = view(&engines, ask("openai", "", "nope", ""), false).await;
            println!("unknown model: {chosen}");
            assert!(
                chosen["message"]
                    .as_str()
                    .unwrap()
                    .contains("Dieses Modell"),
                "{chosen}"
            );
            let end = view(&engines, ask("openai", "sk-hang", "", ""), true).await;
            println!("cancelled: {end}");
            assert_eq!(end["cancelled"], true, "{end}");
            assert_eq!(saved("openai").await, works);
            let end = view(&engines, ask("openai", "", "", ""), false).await;
            assert_eq!(end["ok"], true, "the old access still answers: {end}");

            // A browser sign-in: the page to open comes from the engine; cancelling leaves all as it was.
            let mut signing = ask("openai", "", "", "");
            signing["method"] = json!("chatgpt-token-sharing");
            let (client, service) = tokio::net::UnixStream::pair().unwrap();
            let serving =
                tokio::task::spawn_local(connect(engines.clone(), service, signing, Vec::new()));
            let (read, mut write) = client.into_split();
            let mut lines = BufReader::new(read).lines();
            let page: Value =
                serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
            assert_eq!(page["event"], "browser", "{page}");
            assert!(
                page["url"]
                    .as_str()
                    .unwrap()
                    .starts_with("https://auth.openai.com/")
            );
            write.write_all(b"{\"op\":\"cancel\"}\n").await.unwrap();
            let end = lines.next_line().await.unwrap().unwrap();
            assert!(end.contains("\"cancelled\":true"), "{end}");
            serving.await.unwrap();
            assert_eq!(saved("openai").await, works);

            // A conversation with the chosen model.
            let turn = |n: u8, model: &str, policy: Value| {
                json!({"op": "engine.turn", "engine": engine, "store": folder.join("lumen.sqlite3"),
                    "persona": {"profile": "", "override": false, "choice": ""}, "policy": policy,
                    "message": format!("msg_0000000000000000000{n}"), "text": "Hallo", "agent": "build",
                    "session": "", "model": model})
            };
            let end = view(
                &engines,
                turn(1, &model, json!({"timeout_seconds": 90})),
                false,
            )
            .await;
            println!("conversation: {end}");
            assert_eq!(end["ok"], true, "{end}");

            // A program of her own, by address.
            let address = at.trim_start_matches("http://").trim_end_matches("/v1");
            let end = view(&engines, ask(LOCAL, "", "", address), false).await;
            println!("own program: {end}");
            let own = end["model"].as_str().unwrap().to_owned();
            assert!(
                own.starts_with("lumen-local-") && own.ends_with("/small-one"),
                "the model that takes tools: {end}"
            );
            let policy = json!({"privacy": "local", "local_model": own,
                "local_server": end["server"], "timeout_seconds": 90});
            let end = view(&engines, turn(2, "", policy), false).await;
            println!("conversation, local only: {end}");
            assert_eq!(end["ok"], true, "{end}");
            let end = view(&engines, ask(LOCAL, "", "", "127.0.0.1:9"), false).await;
            println!("own program, nobody there: {end}");
            assert!(
                end["message"]
                    .as_str()
                    .unwrap()
                    .contains("antwortet niemand"),
                "{end}"
            );
            engines.shutdown().await;

            // A provider nobody answers for.
            let engines = Rc::new(Engines::new(crate::engine::plugin(&folder).unwrap()));
            let nowhere = json!({"directory": work,
                "env": environment(&folder, "http://127.0.0.1:9/v1")});
            let mut request = ask("openai", "sk-good", "", "");
            request["engine"] = nowhere;
            let end = view(&engines, request, false).await;
            println!("unreachable: {end}");
            assert!(
                end["message"]
                    .as_str()
                    .unwrap()
                    .contains("nicht erreichbar"),
                "{end}"
            );
            engines.shutdown().await;
            std::fs::remove_dir_all(folder).unwrap();
        });
    }

    /// What the two readers of the first version found. Every point is its own entry in `open`, so
    /// that one run says which of them hold.
    #[test]
    #[ignore = "needs LUMEN_PROBE_ENGINE, a copy of the pinned engine"]
    fn a_real_engine_keeps_keys_where_they_belong_and_survives_an_attempt_that_never_ends() {
        run_local(async move {
            let (at, _) = provider("");
            let profile = Profile::new("keep", &at);
            let engines = profile.engines();
            profile.warm(&engines).await;
            let ask = |provider: &str, key: &str, model: &str, address: &str| {
                profile.ask(provider, key, model, address)
            };
            let mut open: Vec<String> = Vec::new();
            let mut check = |number: &str, held: bool, said: &dyn std::fmt::Display| {
                println!("{number}: {held} {said}");
                if !held {
                    open.push(format!("{number}: {said}"));
                }
            };

            // 1/11: `localhost` is kept as the address it stands for; "local only" refuses another
            // computer before anything is sent or saved.
            let (first, first_saw) = provider("sk-own");
            let port = first
                .trim_end_matches("/v1")
                .rsplit(':')
                .next()
                .unwrap()
                .to_owned();
            let mut request = ask(LOCAL, "sk-own", "", &format!("localhost:{port}"));
            request["policy"] = json!({"privacy": "local", "local_model": "x/y"});
            let end = view(&engines, request, false).await;
            check(
                "1",
                end["ok"] == true && end["server"]["url"] == first.as_str(),
                &end,
            );
            let server = end["server"].clone();
            let used = end["model"].as_str().unwrap_or_default();
            let id = used.split('/').next().unwrap_or_default().to_owned();
            let mut request = ask(LOCAL, "sk-own", "", "10.255.255.1:1");
            request["policy"] = json!({"privacy": "local", "local_model": "x/y"});
            let end = view(&engines, request, false).await;
            check(
                "11",
                message(&end).contains("liegt nicht auf diesem Gerät"),
                &end,
            );

            // 14: the saved key tests the same address again; 3 says whether a question went out.
            let mut request = ask(LOCAL, "", "", &first);
            let working = format!("{id}/small-one");
            request["policy"] = json!({"local_server": server, "local_model": working});
            let end = view(&engines, request, false).await;
            check(
                "14",
                end["model"] == working.as_str() && end["loopback"] == true,
                &end,
            );
            let mut request = ask(LOCAL, "", "", &first);
            request["policy"] = json!({"local_server": server, "model": working});
            let end = view(&engines, request, false).await;
            check("2 model", end["model"] == working.as_str(), &end);
            let end = view(&engines, ask(LOCAL, "", "", &first), false).await;
            check(
                "3",
                message(&end).contains("verlangt einen Schlüssel") && end["asked"] != true,
                &end,
            );

            // 2/15: the key saved for one program never reaches another one.
            let (second, second_saw) = provider("");
            let mut request = ask(LOCAL, "", "", &second);
            request["policy"] = json!({"local_server": server});
            let end = view(&engines, request, false).await;
            let shown = second_saw.lock().unwrap().clone();
            check(
                "2",
                end["ok"] == true && !shown.iter().any(|key| key == "sk-own"),
                &format!("{end} {shown:?}"),
            );
            check(
                "15",
                first_saw.lock().unwrap().iter().all(|key| key == "sk-own"),
                &"the first program saw only its own key",
            );
            // 17: a wrong path is not a refusal of credit.
            let end = view(
                &engines,
                ask(LOCAL, "", "", &second.replace("/v1", "/wrong")),
                false,
            )
            .await;
            check("17", message(&end).contains("Prüfe die Adresse"), &end);

            // 20, 21: a model without tools; missing rights; a blocked country.
            let end = view(&engines, ask(LOCAL, "", "no-tools", &second), false).await;
            check("20", message(&end).contains("keine Werkzeuge"), &end);
            for (key, words) in [("sk-scopes", "Berechtigung"), ("sk-country", "Land")] {
                let end = view(&engines, ask("openai", key, "", ""), false).await;
                check("21", message(&end).contains(words), &end);
            }

            // 3 (third reading): a program that answers no conversation is not a "provider".
            let t = Texts::default();
            let own = Wanted::of(&json!({"provider": "lumen-local-ab", "model": ""})).unwrap();
            let said = t.tr(sentence(Refusal::Other, &own));
            check(
                "3 program",
                !said.contains("Anbieter") && !said.contains("Guthaben"),
                &said,
            );

            // 18: the success names the model and what it costs.
            let end = view(&engines, ask("openai", "sk-good", "", ""), false).await;
            check(
                "18",
                end["name"].is_string()
                    && end["price"]["output"].is_number()
                    && end["kind"] == "key",
                &end,
            );
            let working = profile.saved(&engines, "openai").await;

            // Two saved accounts: the take-back leaves the same ones in the same order.
            let running = profile.running(&engines, &Value::Null).await;
            running
                .client
                .add_key("openai", "sk-good", "second")
                .await
                .unwrap();
            let both = profile.saved(&engines, "openai").await;
            running.client.use_connection(&working[0]).await.unwrap();
            let chosen = profile.saved(&engines, "openai").await;
            view(&engines, ask("openai", "sk-bad", "", ""), false).await;
            let after = profile.saved(&engines, "openai").await;
            check(
                "two accounts",
                chosen[0] == working[0] && both.len() == 2 && after == chosen,
                &format!("{chosen:?} {after:?}"),
            );
            for id in after.iter().filter(|id| **id != working[0]) {
                running.client.remove_connection(id).await.unwrap();
            }
            drop(running);

            // 4: a second attempt waits its turn, and what someone else saves meanwhile stays.
            let hang = ask("openai", "sk-hang", "", "");
            let (client, service) = tokio::net::UnixStream::pair().unwrap();
            let serving = tokio::task::spawn_local(connect(
                engines.clone(),
                service,
                hang.clone(),
                Vec::new(),
            ));
            let (read, mut write) = client.into_split();
            let mut lines = BufReader::new(read).lines();
            lines.next_line().await.unwrap(); // testing
            let other = tokio::time::timeout(
                Duration::from_secs(10),
                view(&engines, ask("openai", "sk-bad", "", ""), false),
            )
            .await
            .unwrap_or_default();
            check(
                "4 second attempt",
                message(&other).contains("läuft gerade"),
                &other,
            );
            let running = profile.running(&engines, &Value::Null).await;
            running
                .client
                .add_key("openai", "sk-good", "someone else")
                .await
                .unwrap();
            write.write_all(b"{\"op\":\"cancel\"}\n").await.unwrap();
            lines.next_line().await.unwrap();
            serving.await.unwrap();
            let after = profile.saved(&engines, "openai").await;
            check(
                "4 foreign credential",
                after.len() == 2 && after.contains(&working[0]),
                &format!("{after:?}"),
            );
            for id in after.iter().filter(|id| **id != working[0]) {
                running.client.remove_connection(id).await.unwrap();
            }
            running.client.use_connection(&working[0]).await.unwrap();
            drop(running);

            // 5: the service ends during a test; the next engine takes the unproven key back.
            let (client, service) = tokio::net::UnixStream::pair().unwrap();
            let serving =
                tokio::task::spawn_local(connect(engines.clone(), service, hang, Vec::new()));
            let (read, _write) = client.into_split();
            BufReader::new(read).lines().next_line().await.unwrap();
            serving.abort();
            let _ = serving.await;
            let left = profile.saved(&engines, "openai").await;
            engines.shutdown().await;
            let engines = profile.engines();
            let after = profile.saved(&engines, "openai").await;
            check(
                "5",
                left.len() == 2 && after == working,
                &format!("{left:?} then {after:?}"),
            );
            let note = profile.folder.join("data/opencode/lumen-ai-attempt.json");
            check("5 note", !note.exists(), &note.display());

            // The new engine's first one-off request may go to the built-in address (see `warm`).
            let running = profile.running(&engines, &Value::Null).await;
            for _ in 0..50 {
                if running
                    .client
                    .try_model("openai", "gpt-6.3-astra")
                    .await
                    .is_ok()
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
            drop(running);

            // 5 (third reading): a note that cannot be cleared would let the next start remove the
            // access, so it is not called proven and goes back at once.
            let (client, service) = tokio::net::UnixStream::pair().unwrap();
            let serving = tokio::task::spawn_local(connect(
                engines.clone(),
                service,
                ask("openai", "sk-slow", "", ""),
                Vec::new(),
            ));
            let (read, _write) = client.into_split();
            let mut lines = BufReader::new(read).lines();
            lines.next_line().await.unwrap(); // testing
            std::fs::remove_file(&note).unwrap();
            std::fs::create_dir(&note).unwrap(); // cannot be removed like a file
            let end = lines.next_line().await.unwrap().unwrap();
            serving.await.unwrap();
            let after = profile.saved(&engines, "openai").await;
            check(
                "5 proven",
                end.contains("Die Engine hat den Zugang nicht angenommen") && after == working,
                &format!("{end} {after:?}"),
            );
            std::fs::remove_dir(&note).unwrap();

            engines.shutdown().await;
            std::fs::remove_dir_all(profile.folder).unwrap();
            assert!(open.is_empty(), "{open:#?}");
        });
    }

    /// A stand-in for the engine of the 1 series: it takes keys and says it is healthy.
    const ENGINE_1: &str = r#"#!/usr/bin/env python3
import http.server, sys

class Engine(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def answer(self, body):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self): self.answer(b'{"healthy":true}')
    def do_PUT(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        with open(__file__ + '.put', 'ab') as log: log.write(self.path.encode() + b' ' + body)
        self.answer(b'true')

if 'serve' in sys.argv:
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Engine)
    print('listening on http://127.0.0.1:%d' % server.server_port, flush=True)
    server.serve_forever()
"#;

    /// 12: where only the engine of the 1 series exists, a key is still saved and said to be
    /// untested, and the engine that runs, which does not know it, is replaced.
    #[test]
    fn the_old_engine_takes_a_key_without_claiming_a_test() {
        use std::os::unix::fs::PermissionsExt;
        let folder = std::env::temp_dir().join(format!("lumen-engine-1-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let script = folder.join("opencode");
        std::fs::write(&script, ENGINE_1).unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700)).unwrap();
        run_local(async move {
            let mut env = environment(&folder, "http://127.0.0.1:9/v1");
            env["LUMEN_OPENCODE_BIN"] = json!(script);
            let engines = Engines::new(crate::engine::plugin(&folder).unwrap());
            let t = Texts::default();
            let request = json!({"engine": {"directory": folder, "env": env}, "policy": {}});
            let spec = Spec::of(&request, &t).unwrap();
            let old = engines.get(&spec, &t).await.unwrap();
            let ask = |key: &str, model: &str| {
                Wanted::of(&json!({"provider": "openai", "key": key, "model": model, "method": ""}))
                    .unwrap()
            };
            // A chosen model is kept, also without a key; no request goes out for that.
            let end = untested(&engines, &old.client, &ask("", "m"), &t).await;
            assert_eq!(end["model"], "openai/m", "{end}");
            assert!(engines.current(&spec).is_some(), "nothing changed");
            let end = untested(&engines, &old.client, &ask("sk-old", ""), &t).await;
            assert_eq!(
                (&end["ok"], &end["tested"]),
                (&json!(true), &json!(false)),
                "{end}"
            );
            let new = engines.get(&spec, &t).await.unwrap();
            assert!(!Rc::ptr_eq(&old, &new), "the key needs a new engine");
            let put = std::fs::read_to_string(script.with_extension("put")).unwrap();
            let (path, body) = put.split_once(' ').unwrap();
            assert!(path.starts_with("/auth/openai?"), "{path}");
            assert_eq!(
                serde_json::from_str::<Value>(body).unwrap(),
                json!({"type": "api", "key": "sk-old"})
            );
            engines.shutdown().await;
            std::fs::remove_dir_all(folder).unwrap();
        });
    }

    /// What the stand-in of `an_attempt_that_is_taken_back_later` holds.
    #[derive(Default)]
    struct Accounts {
        /// (id, label); the one in use first.
        saved: Vec<(String, String)>,
        refuses_to_switch: bool,
        /// Written to the note while the list is read, as a newer attempt would.
        newer: Option<(PathBuf, String)>,
    }

    /// The three requests a take-back makes, answered like the engine.
    fn accounts(state: std::sync::Arc<std::sync::Mutex<Accounts>>) -> String {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}/", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let mut reader = std::io::BufReader::new(stream);
                let (mut first, mut line, mut length) = (String::new(), String::new(), 0);
                reader.read_line(&mut first).unwrap();
                loop {
                    line.clear();
                    reader.read_line(&mut line).unwrap();
                    if line == "\r\n" {
                        break;
                    }
                    if let Some(value) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                        length = value.trim().parse().unwrap();
                    }
                }
                reader.read_exact(&mut vec![0; length]).unwrap();
                let mut state = state.lock().unwrap();
                let mut words = first.split(' ');
                let (method, path) = (words.next().unwrap(), words.next().unwrap());
                let id = path.split(['/', '?']).nth(3).unwrap_or_default().to_owned();
                let (status, body) = match method {
                    "GET" => {
                        if let Some((path, note)) = state.newer.take() {
                            std::fs::write(path, note).unwrap();
                        }
                        let rows: Vec<Value> = state
                            .saved
                            .iter()
                            .map(|(id, label)| {
                                json!({"type": "credential", "id": id, "label": label,
                                    "method": "key"})
                            })
                            .collect();
                        (
                            200,
                            json!({"data": {"id": "openai", "connections": rows}}).to_string(),
                        )
                    }
                    "DELETE" => {
                        state.saved.retain(|(saved, _)| *saved != id);
                        (200, "{}".into())
                    }
                    _ if state.refuses_to_switch => (500, "{}".into()),
                    _ => {
                        let at = state
                            .saved
                            .iter()
                            .position(|(saved, _)| *saved == id)
                            .unwrap();
                        let used = state.saved.remove(at);
                        state.saved.insert(0, used);
                        (200, "{}".into())
                    }
                };
                let answer = format!(
                    "HTTP/1.1 {status} X\r\ncontent-type: application/json\r\nconnection: close\r\ncontent-length: {}\r\n\r\n{body}",
                    body.len()
                );
                reader.get_mut().write_all(answer.as_bytes()).unwrap();
            }
        });
        address
    }

    /// 4 and 6: a take-back that could not put the earlier access back is finished later, and one
    /// that ran long leaves a newer attempt's note alone.
    #[test]
    fn an_attempt_that_is_taken_back_later() {
        let folder = std::env::temp_dir().join(format!("lumen-note-{}", std::process::id()));
        let env: Env = [("XDG_DATA_HOME".to_owned(), folder.display().to_string())].into();
        let state = std::sync::Arc::new(std::sync::Mutex::new(Accounts::default()));
        let address = accounts(state.clone());
        run_local(async move {
            let client = Client::attached(&address, "x").unwrap().into_v2();
            let row = |id: &str, label: &str| (id.to_owned(), label.to_owned());
            state.lock().unwrap().saved =
                vec![row("new", "Lumen 1"), row("other", "b"), row("old", "a")];
            state.lock().unwrap().refuses_to_switch = true;
            let entry = json!({"label": "Lumen 1", "previous": "old"});
            note(&env, "openai", Some(entry)).unwrap();
            recover(&client, &env).await;
            assert!(noted(&env).contains_key("openai"), "4: the note stays");
            state.lock().unwrap().refuses_to_switch = false;
            recover(&client, &env).await;
            assert_eq!(state.lock().unwrap().saved[0].0, "old", "4: finished later");
            assert!(noted(&env).is_empty());

            note(
                &env,
                "openai",
                Some(json!({"label": "Lumen 2", "previous": null})),
            )
            .unwrap();
            let newer = json!({"openai": {"label": "Lumen 3", "previous": "old"}}).to_string();
            state.lock().unwrap().newer = Some((journal(&env), newer));
            recover(&client, &env).await;
            assert_eq!(noted(&env)["openai"]["label"], "Lumen 3", "6");
            std::fs::remove_dir_all(folder).unwrap();
        });
    }
}
