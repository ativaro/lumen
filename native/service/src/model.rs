//! "Lumen may use this computer's AI model": the switch with the address of the model program here (Ollama, LM
//! Studio, llama.cpp, vLLM: all of them speak OpenAI's API), and the one way a request of the Lumen Server reaches it.
//!
//! * The switch is `model.json` (0600) beside the pairing, bound to that server and device, off without it. The
//!   window of the computer's commands (`computer.rs`) keeps it; `lumen-service computer off`, as disconnecting
//!   calls it, removes it.
//! * The address is plain `http` on this computer itself. The Server names one of four calls and gives the body of a
//!   chat request; it never names a host, a port, a path or a header, and no redirect is followed.
//! * Offering, taking and answering need the person's seat key (`seat.rs`): with the device token alone any program
//!   here could pass itself off as her model. The offer and the requests travel with the programs' poll
//!   (`programs.rs`).
//! * An answer goes back in numbered parts (`/bridge/programs/reply`), one at a time over one connection: what has
//!   arrived, at most every 250 ms and 512 KiB, and after 5 s without anything an empty part, so while the model
//!   still loads too. The switch is read again all the while, also while a part waits to be taken. A part that is
//!   not accepted ends the call to the model, and nothing is sent twice.
//! * While the model works, the computer does not go to sleep by itself.

use std::path::PathBuf;
use std::time::Duration;

use base64::{Engine as _, engine::general_purpose::STANDARD};
use http_body_util::{BodyExt, Full, Limited};
use hyper::body::{Bytes, Incoming};
use serde_json::{Value, json};
use tokio::sync::mpsc;
use tokio::time::Instant;

use crate::{bridge, computer, programs, seat};

/// Ollama's address.
const DEFAULT_ADDRESS: &str = "http://127.0.0.1:11434";
/// The least time between two parts, and the longest without one.
const PACE: Duration = Duration::from_millis(250);
const ALIVE: Duration = Duration::from_secs(5);
/// One part: its deadline, and the most of the model's answer it carries. The Server takes a part up to 15 s late
/// while the run is busy reading what came before; giving up sooner would break that answer off.
const DEADLINE: Duration = Duration::from_secs(20);
const PIECE: usize = 512 * 1024;
/// With so much of an answer waiting for its turn, the model is not read further.
const HELD: usize = 1024 * 1024;

fn file(own: &seat::Own) -> Option<PathBuf> {
    Some(own.config.as_ref()?.join("model.json"))
}

/// The address as it is kept, `http://<this computer>:<port>`; `None` for anything else than a program on this very
/// computer. `localhost` is kept as its number, so that no name can lead elsewhere. Written without scheme and port it
/// gets Ollama's, as under "Lokales Modell" on the web (`localAddress`).
pub fn normalize(given: &str) -> Option<String> {
    let given = given.trim();
    let url = if given.contains("://") {
        url::Url::parse(given)
    } else {
        let (authority, rest) = given.split_at(given.find(['/', '?', '#']).unwrap_or(given.len()));
        let written = authority
            .rsplit_once(':')
            .is_some_and(|(_, port)| !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()));
        let port = if written { "" } else { ":11434" };
        url::Url::parse(&format!("http://{authority}{port}{rest}"))
    }
    .ok()?;
    let host = match url.host()? {
        url::Host::Ipv4(ip) if ip.is_loopback() => ip.to_string(),
        url::Host::Ipv6(ip) if ip.is_loopback() => format!("[{ip}]"),
        url::Host::Domain("localhost") => "127.0.0.1".into(),
        _ => return None,
    };
    (url.scheme() == "http"
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(url.path().trim_end_matches('/'), "" | "/v1")
        && url.query().is_none()
        && url.fragment().is_none())
    .then(|| {
        format!(
            "http://{host}:{}",
            url.port_or_known_default().unwrap_or(80)
        )
    })
}

/// What is saved for exactly this pairing: whether the switch is on, and the address.
pub fn saved(own: &seat::Own, link: &seat::Link) -> (bool, String) {
    file(own)
        .and_then(|path| seat::private(&path))
        .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
        .filter(|saved| {
            saved["server"] == link.server.as_str() && saved["device_id"] == link.device.as_str()
        })
        .and_then(|saved| {
            Some((
                saved["enabled"] == true,
                normalize(saved["address"].as_str()?)?,
            ))
        })
        .unwrap_or_else(|| (false, DEFAULT_ADDRESS.into()))
}

/// The address of the model program, while the switch is on.
pub fn on(own: &seat::Own, link: &seat::Link) -> Option<String> {
    let (enabled, address) = saved(own, link);
    enabled.then_some(address)
}

pub fn save(
    own: &seat::Own,
    link: &seat::Link,
    enabled: bool,
    address: &str,
) -> std::io::Result<()> {
    let path = file(own).ok_or(std::io::ErrorKind::NotFound)?;
    let raw = json!({"server": link.server, "device_id": link.device, "enabled": enabled, "address": address});
    let written = computer::replace(&path, raw.to_string().as_bytes());
    // Off holds on a full disk too: then the whole choice goes.
    if written.is_err() && !enabled {
        return std::fs::remove_file(path);
    }
    written
}

fn refusal(own: &seat::Own) -> Option<PathBuf> {
    Some(own.config.as_ref()?.join("model-refused.json"))
}

/// The Server refused the offer (an earlier one takes no key here, or not this one): noted for the window, which says
/// so instead of "reachable", until a question with the key is taken again. A file of its own: `model.json` is the
/// window's to write.
pub fn set_refused(own: &seat::Own, link: &seat::Link, refused: bool) {
    let Some(path) = refusal(own) else { return };
    if refused {
        let raw = json!({"server": link.server, "device_id": link.device});
        let _ = computer::replace(&path, raw.to_string().as_bytes());
    } else {
        let _ = std::fs::remove_file(path);
    }
}

fn refused(own: &seat::Own, link: &seat::Link) -> bool {
    refusal(own)
        .and_then(|path| seat::private(&path))
        .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
        .is_some_and(|noted| {
            noted["server"] == link.server.as_str() && noted["device_id"] == link.device.as_str()
        })
}

/// Disconnecting: nothing of the choice stays.
pub fn forget(own: &seat::Own) -> Result<(), String> {
    for path in [file(own), refusal(own)].into_iter().flatten() {
        match std::fs::remove_file(path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                return Err(computer::UNSAVED.into());
            }
            _ => {}
        }
    }
    Ok(())
}

/// What the window shows. Only while the switch is on is the model program asked what it has.
pub fn view(own: &seat::Own, link: &seat::Link) -> Value {
    let (enabled, address) = saved(own, link);
    let mut view = json!({"enabled": enabled, "address": address});
    if enabled {
        view["state"] = json!(match seat::key(own, link) {
            None => "no_key",
            Some(_) if refused(own, link) => "refused",
            Some(_) => state(&address),
        });
    }
    view
}

/// `ok`, `empty` or `unreachable`, within a second: the window waits for it.
fn state(address: &str) -> &'static str {
    let listed = async {
        let (response, _connection) = call(address, "/v1/models", None).await.ok()?;
        if response.status() != 200 {
            return None;
        }
        let body = Limited::new(response.into_body(), HELD)
            .collect()
            .await
            .ok()?;
        let list: Value = serde_json::from_slice(&body.to_bytes()).ok()?;
        Some(list["data"].as_array()?.is_empty())
    };
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build();
    match runtime.ok().and_then(|runtime| {
        runtime.block_on(async {
            tokio::time::timeout(Duration::from_secs(1), listed)
                .await
                .ok()?
        })
    }) {
        Some(false) => "ok",
        Some(true) => "empty",
        None => "unreachable",
    }
}

/// `GET path`, or with a body `POST path`, to the model program: plain HTTP to this computer, no proxy and no
/// redirect. The connection closes with what is returned, and the model sees it. `Err`: the error a part names.
async fn call(
    address: &str,
    path: &str,
    body: Option<Bytes>,
) -> Result<(hyper::Response<Incoming>, bridge::Task), &'static str> {
    let host = address.strip_prefix("http://").ok_or("unreachable")?;
    let connected =
        tokio::time::timeout(Duration::from_secs(5), tokio::net::TcpStream::connect(host)).await;
    let Ok(Ok(stream)) = connected else {
        return Err("unreachable");
    };
    let (mut sender, connection) =
        hyper::client::conn::http1::handshake(hyper_util::rt::TokioIo::new(stream))
            .await
            .map_err(|_| "broken")?;
    let task = bridge::Task(tokio::spawn(async move {
        let _ = connection.await;
    }));
    let mut request = hyper::Request::builder()
        .method(if body.is_some() { "POST" } else { "GET" })
        .uri(path)
        .header("host", host)
        .header("user-agent", "Lumen-Desktop");
    if body.is_some() {
        request = request.header("content-type", "application/json");
    }
    let request = request
        .body(Full::new(body.unwrap_or_default()))
        .map_err(|_| "broken")?;
    let response = sender.send_request(request).await.map_err(|_| "broken")?;
    Ok((response, task))
}

/// What a call to the model brings, in its order.
enum News {
    /// Status, content type and `retry-after`.
    Head(u16, Option<String>, Option<u32>),
    Data(Bytes),
    End,
    Failed(&'static str),
}

/// Asks the model and passes on what it says, as fast as it is taken. No time limit of its own: the Server ends a
/// call that stays silent.
async fn ask(address: String, path: &'static str, body: Option<Bytes>, news: mpsc::Sender<News>) {
    let (response, _connection) = match call(&address, path, body).await {
        Ok(answer) => answer,
        Err(error) => {
            let _ = news.send(News::Failed(error)).await;
            return;
        }
    };
    let status = response.status();
    // A redirect is not followed: it would lead past the address the person gave.
    if status.is_redirection() || status.as_u16() > 599 {
        let _ = news.send(News::Failed("unreachable")).await;
        return;
    }
    let text = |name: &str| response.headers().get(name).and_then(|v| v.to_str().ok());
    let head = News::Head(
        status.as_u16(),
        text("content-type")
            .filter(|kind| kind.chars().count() <= 200)
            .map(str::to_owned),
        text("retry-after").and_then(|wait| wait.trim().parse().ok()),
    );
    if news.send(head).await.is_err() {
        return;
    }
    let mut body = response.into_body();
    while let Some(frame) = body.frame().await {
        let Ok(frame) = frame else {
            let _ = news.send(News::Failed("broken")).await;
            return;
        };
        if let Ok(data) = frame.into_data()
            && news.send(News::Data(data)).await.is_err()
        {
            return;
        }
    }
    let _ = news.send(News::End).await;
}

/// Sends one part of an answer; `false`: the Server no longer expects it, or it did not get there.
async fn send(line: &mut bridge::Kept, id: &Value, message: Value) -> bool {
    let body = json!({"id": id, "message": message})
        .to_string()
        .into_bytes();
    match line.post("/bridge/programs/reply", body, DEADLINE).await {
        Ok(200..300) => true,
        other => {
            eprintln!(
                "lumen-service server-programs: a part of a model answer was not accepted ({})",
                other.unwrap_or(0)
            );
            false
        }
    }
}

/// One request of the Server for the model of this computer: `link` is the pairing that offered it.
pub async fn relay(own: &seat::Own, link: &seat::Link, mut request: Value) {
    let Some(key) = seat::key(own, link) else {
        return;
    };
    // The address, as long as the switch is on for the pairing that offered.
    let address = || {
        seat::link(own)
            .filter(|now| programs::same_pairing(now, link))
            .and_then(|now| on(own, &now))
    };
    let id = request["id"].take();
    let mut line = bridge::Kept::new(programs::connection(link, &key));
    // First of all the Server hears that the request is here: the model may take long.
    let at = address();
    let first = match at {
        Some(_) => json!({"n": 0}),
        None => json!({"n": 0, "error": "off"}),
    };
    if !send(&mut line, &id, first).await {
        return;
    }
    let Some(at) = at else {
        return;
    };
    // Taken out, so that the request's text goes once it is decoded.
    let model = request["model"].take();
    let call = match model["call"].as_str() {
        Some("chat") => model["body"]
            .as_str()
            .and_then(|body| STANDARD.decode(body).ok())
            .map(|body| ("/v1/chat/completions", Some(Bytes::from(body)))),
        Some("models") => Some(("/v1/models", None)),
        Some("lmstudio") => Some(("/api/v1/models", None)),
        Some("ollama") => Some(("/api/ps", None)),
        _ => None,
    };
    drop(model);
    let Some((path, body)) = call else {
        send(&mut line, &id, json!({"n": 1, "error": "broken"})).await;
        return;
    };
    let _awake = computer::awake_while("Lumen benutzt das KI-Modell");
    let (tell, mut news) = mpsc::channel(16);
    // Ends the call to the model with this answer, however it ends.
    let _call = bridge::Task(tokio::spawn(ask(at, path, body, tell)));
    let (mut head, mut held, mut ended) = (None, Vec::new(), false);
    let (mut n, mut sent) = (1u32, Instant::now());
    loop {
        let waiting = head.is_some() || !held.is_empty() || ended;
        let due = sent + if waiting { PACE } else { ALIVE };
        let failed = tokio::select! {
            item = news.recv(), if !ended && held.len() < HELD => match item {
                Some(News::Head(status, kind, wait)) => {
                    head = Some((status, kind, wait));
                    continue;
                }
                Some(News::Data(data)) => {
                    held.extend_from_slice(&data);
                    continue;
                }
                Some(News::End) => {
                    ended = true;
                    continue;
                }
                Some(News::Failed(error)) => Some(error),
                None => Some("broken"),
            },
            // The switch is read between the parts too: turning it off takes effect at once.
            () = tokio::time::sleep_until(due.min(Instant::now() + PACE)) => match address() {
                None => Some("off"),
                Some(_) if Instant::now() < due => continue,
                Some(_) => None,
            },
        };
        let mut message = json!({"n": n});
        n += 1;
        if let Some(error) = failed {
            message["error"] = json!(error);
            send(&mut line, &id, message).await;
            return;
        }
        sent = Instant::now();
        if let Some((status, kind, wait)) = head.take() {
            message["status"] = json!(status);
            if let Some(kind) = kind {
                message["type"] = json!(kind);
            }
            if let Some(wait) = wait {
                message["retry_after"] = json!(wait);
            }
        }
        let piece = held.len().min(PIECE);
        if piece > 0 {
            message["data"] = json!(STANDARD.encode(&held[..piece]));
            held.drain(..piece);
        }
        let last = ended && held.is_empty();
        if last {
            message["end"] = json!(true);
        }
        // Off does not wait for a part that the Server takes late.
        let accepted = tokio::select! {
            accepted = send(&mut line, &id, message) => accepted,
            () = async { while address().is_some() { tokio::time::sleep(PACE).await } } => false,
        };
        if !accepted || last {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_program_on_this_computer_is_an_address() {
        for (given, kept) in [
            ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
            (" LOCALHOST:1234/v1/ ", "http://127.0.0.1:1234"),
            ("http://[::1]:8000/", "http://[::1]:8000"),
            // Without a port it is Ollama's, as under "Lokales Modell" on the web; a written one stays.
            ("127.1.2.3", "http://127.1.2.3:11434"),
            ("localhost", "http://127.0.0.1:11434"),
            ("localhost/v1", "http://127.0.0.1:11434"),
            ("[::1]", "http://[::1]:11434"),
            ("localhost:80", "http://127.0.0.1:80"),
            ("http://localhost", "http://127.0.0.1:80"),
            (DEFAULT_ADDRESS, DEFAULT_ADDRESS),
        ] {
            assert_eq!(normalize(given).as_deref(), Some(kept), "{given}");
        }
        for foreign in [
            "",
            "https://127.0.0.1:1",
            "http://10.0.0.1:1",
            "http://0.0.0.0:1",
            "http://[::ffff:127.0.0.1]:1",
            "http://localhost.example:1",
            "http://127.0.0.1.example:1",
            "http://127.0.0.1@example.org:1",
            "http://user:secret@127.0.0.1:1",
            "http://127.0.0.1:1/v1/chat",
            "http://127.0.0.1:1?a=b",
            "http://127.0.0.1:1#a",
            "file:///run/model.sock",
        ] {
            assert_eq!(normalize(foreign), None, "{foreign}");
        }
    }
}
