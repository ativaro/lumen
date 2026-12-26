//! The client and the reply loop against a deterministic local engine.
use lumen_engine::{
    Answer, Client, Error, FAILED, Method, Observer, StatusCode, TIMEOUT, response,
};
use serde_json::{Value, json};
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    time::Instant,
};

/// What the local engine sends back for one request.
enum Reply {
    Json(Value),
    Raw(u16, &'static str, Vec<u8>),
    /// An event stream: each piece after a pause, then the flag is raised and the connection closes.
    Stream(Vec<Vec<u8>>, Option<Arc<AtomicBool>>),
    /// An event stream that stays open as the engine's does: once the flag is up it sends the piece,
    /// and only the client ends it.
    Live(Arc<AtomicBool>, Vec<u8>),
}

struct Request {
    method: String,
    target: String,
    authorization: String,
    body: String,
}

type Handler = dyn Fn(&Request) -> Reply + Send + Sync;

/// An HTTP/1.1 engine on a free loopback port; every answer closes its connection.
async fn engine(handler: Arc<Handler>) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        while let Ok((stream, _)) = listener.accept().await {
            tokio::spawn(answer(stream, handler.clone()));
        }
    });
    address
}

async fn answer(mut stream: TcpStream, handler: Arc<Handler>) {
    let mut raw = Vec::new();
    let mut buffer = [0; 4096];
    let head = loop {
        if let Some(at) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
            break at;
        }
        match stream.read(&mut buffer).await {
            Ok(0) | Err(_) => return,
            Ok(n) => raw.extend_from_slice(&buffer[..n]),
        }
    };
    let text = String::from_utf8_lossy(&raw[..head]).into_owned();
    let mut lines = text.split("\r\n");
    let mut first = lines.next().unwrap_or_default().split(' ');
    let (method, target) = (
        first.next().unwrap_or_default(),
        first.next().unwrap_or_default(),
    );
    let header = |name: &str| {
        text.split("\r\n")
            .find_map(|line| {
                line.split_once(':')
                    .filter(|(key, _)| key.eq_ignore_ascii_case(name))
                    .map(|(_, value)| value.trim().to_owned())
            })
            .unwrap_or_default()
    };
    let length: usize = header("content-length").parse().unwrap_or(0);
    let mut body = raw[head + 4..].to_vec();
    while body.len() < length {
        match stream.read(&mut buffer).await {
            Ok(0) | Err(_) => return,
            Ok(n) => body.extend_from_slice(&buffer[..n]),
        }
    }
    let request = Request {
        method: method.into(),
        target: target.into(),
        authorization: header("authorization"),
        body: String::from_utf8_lossy(&body).into_owned(),
    };
    let (status, kind, pieces, sent) = match handler(&request) {
        Reply::Json(value) => (
            200,
            "application/json",
            vec![value.to_string().into_bytes()],
            None,
        ),
        Reply::Raw(status, kind, body) => (status, kind, vec![body], None),
        Reply::Stream(pieces, sent) => (200, "text/event-stream", pieces, sent),
        Reply::Live(when, piece) => {
            let head = b"HTTP/1.1 200 X\r\nContent-Type: text/event-stream\r\n\r\n";
            let _ = stream.write_all(head).await;
            while !when.load(Ordering::SeqCst) {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
            let _ = stream.write_all(&piece).await;
            while stream.read(&mut buffer).await.is_ok_and(|n| n > 0) {}
            return;
        }
    };
    let streamed = kind == "text/event-stream";
    let mut head = format!("HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\nConnection: close\r\n");
    if !streamed {
        head += &format!("Content-Length: {}\r\n", pieces[0].len());
    }
    head += "\r\n";
    if stream.write_all(head.as_bytes()).await.is_err() {
        return;
    }
    for piece in pieces {
        if streamed {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        // Split inside UTF-8, as a real network packet may do.
        for bytes in piece.chunks(if streamed { 7 } else { piece.len().max(1) }) {
            if stream.write_all(bytes).await.is_err() || stream.flush().await.is_err() {
                return;
            }
        }
    }
    if let Some(sent) = sent {
        sent.store(true, Ordering::SeqCst);
    }
}

fn frames(values: &[Value]) -> Vec<Vec<u8>> {
    values
        .iter()
        .map(|value| format!("data: {value}\r\n\r\n").into_bytes())
        .collect()
}

#[tokio::test]
async fn v2_startup_waits_only_for_readiness_and_never_submits() {
    for (case, expected) in [
        ("html", false),
        ("wrong-version", false),
        ("transient-session", true),
        ("transient-info", true),
        ("unavailable", false),
        ("no-plugin", false),
    ] {
        let calls = Arc::new(Mutex::new(Vec::new()));
        let seen = calls.clone();
        let address = engine(Arc::new(move |req| {
            let mut seen = seen.lock().unwrap();
            let first = !seen.iter().any(|(_, path)| path == &req.target);
            seen.push((req.method.clone(), req.target.clone()));
            match req.target.as_str() {
                "/api/info" if case == "html" => Reply::Raw(200, "text/html", b"<html>".to_vec()),
                "/api/info" if case == "wrong-version" => Reply::Json(json!({"version":"1.18.34"})),
                "/api/info" if case == "unavailable" || case == "transient-info" && first => {
                    Reply::Raw(503, "application/json", b"{}".to_vec())
                }
                "/api/info" => Reply::Json(json!({"version":lumen_engine::V2_VERSION})),
                "/api/session?limit=1" if case == "transient-session" && first => {
                    Reply::Raw(503, "application/json", b"{}".to_vec())
                }
                "/api/session?limit=1" => Reply::Json(json!({"data":[]})),
                "/api/plugin" if case == "no-plugin" => Reply::Json(json!({"data":[]})),
                "/api/plugin" => Reply::Json(json!({"data":[{"id":"lumen-continuity",
                    "state":{"status":"active"},"source":{"type":"local","path":"/probe/"}}]})),
                "/api/agent" => Reply::Json(json!({"data":[{"name":"build"}]})),
                _ => Reply::Raw(404, "application/json", b"{}".to_vec()),
            }
        }))
        .await;
        let ready = client(&address).into_v2().ready_v2("file:///probe/").await;
        let calls = calls.lock().unwrap();
        assert_eq!(ready, expected, "{case}");
        assert!(calls.iter().all(|(method, _)| method == "GET"));
        assert!(!calls.iter().any(|(_, path)| path.contains("prompt")));
    }
}

fn client(address: &str) -> Client {
    Client::attached(address, "test-only").unwrap()
}

#[derive(Default)]
struct Watch {
    values: Mutex<Vec<String>>,
    revoked: AtomicBool,
    stop_after_text: bool,
    /// `waiting` answers `true` this many times.
    hold: AtomicUsize,
    asked: AtomicUsize,
    /// What `abandoned` was told.
    said: Mutex<Option<String>>,
}
impl Observer for Watch {
    type Error = Error;
    async fn check(&self) -> Result<(), Error> {
        if self.revoked.load(Ordering::SeqCst) {
            Err(Error(StatusCode::FORBIDDEN, "revoked"))
        } else {
            Ok(())
        }
    }
    async fn text(&self, text: &str) -> Result<(), Error> {
        self.values.lock().unwrap().push(text.into());
        if self.stop_after_text {
            self.revoked.store(true, Ordering::SeqCst);
        }
        Ok(())
    }
    async fn waiting(&self) -> Result<bool, Error> {
        self.asked.fetch_add(1, Ordering::SeqCst);
        let held = self.hold.load(Ordering::SeqCst) > 0;
        if held {
            self.hold.fetch_sub(1, Ordering::SeqCst);
        }
        Ok(held)
    }
    fn abandoned(&self, said: Option<&str>) -> Error {
        *self.said.lock().unwrap() = said.map(str::to_owned);
        GAVE_UP
    }
}

const GAVE_UP: Error = Error(StatusCode::BAD_GATEWAY, "gave up");

/// The engine of the reply-loop tests: a first stream with foreign and private parts, then a
/// second one with a repeated delta, after which the answer is complete.
#[derive(Default)]
struct Peer {
    done: Arc<AtomicBool>,
    starts: AtomicUsize,
    streams: AtomicUsize,
}

fn peer(state: Arc<Peer>) -> Arc<Handler> {
    Arc::new(move |request: &Request| {
        assert_eq!(request.authorization, "Basic b3BlbmNvZGU6dGVzdC1vbmx5");
        match request.target.as_str() {
            "/event" => {
                let stream = state.streams.fetch_add(1, Ordering::SeqCst);
                let values = if stream == 0 {
                    vec![
                        json!({"type":"message.updated","properties":{"info":{"id":"answer","sessionID":"s","role":"assistant"}}}),
                        json!({"type":"message.part.updated","properties":{"part":{"id":"secret","messageID":"answer","sessionID":"s","type":"reasoning","text":"PRIVATE_REASONING"}}}),
                        json!({"type":"message.part.updated","properties":{"part":{"id":"a","messageID":"answer","sessionID":"other","type":"text","text":"FOREIGN"}}}),
                        json!({"type":"message.part.updated","properties":{"part":{"id":"a","messageID":"answer","sessionID":"s","type":"text","text":"Hallo"}}}),
                    ]
                } else {
                    vec![
                        json!({"type":"message.part.delta","id":"delta-once","data":{"sessionID":"s","messageID":"answer","partID":"a","field":"text","delta":" 🌍"}});
                        2
                    ]
                };
                Reply::Stream(frames(&values), (stream > 0).then(|| state.done.clone()))
            }
            "/session/s/prompt_async" => {
                state.starts.fetch_add(1, Ordering::SeqCst);
                Reply::Json(json!({}))
            }
            "/session/s/message" => Reply::Json(if state.done.load(Ordering::SeqCst) {
                json!([{"info":{"id":"answer","sessionID":"s","role":"assistant","finish":"stop","time":{"completed":1}},"parts":[{"id":"a","sessionID":"s","messageID":"answer","type":"text","text":"Hallo 🌍"}]}])
            } else {
                json!([{"info":{"id":"answer","sessionID":"s","role":"assistant","finish":"tool-calls","time":{"completed":1}},"parts":[{"id":"a","sessionID":"s","messageID":"answer","type":"text","text":"Intermediate tool result"}]}])
            }),
            "/session/status" => Reply::Json(
                json!({"s":{"type":if state.done.load(Ordering::SeqCst){"idle"}else{"busy"}}}),
            ),
            other => panic!("unexpected request {other}"),
        }
    })
}

#[tokio::test]
async fn stream_reconnect_keeps_one_prompt_and_final_text() {
    let state = Arc::new(Peer::default());
    let engine = client(&engine(peer(state.clone())).await);
    let watch = Watch::default();
    let deadline = Instant::now() + Duration::from_secs(4);
    let value = response(&engine, "s", json!({}), deadline, true, &watch)
        .await
        .unwrap_or_else(|e| panic!("{} {}", e.0, e.1));
    assert_eq!(value["parts"][0]["text"], "Hallo 🌍");
    assert_eq!(state.starts.load(Ordering::SeqCst), 1);
    assert!(state.streams.load(Ordering::SeqCst) >= 2);
    let values = watch.values.lock().unwrap();
    assert!(values.iter().any(|v| v == "Hallo"));
    assert!(values.iter().any(|v| v == "Hallo 🌍"));
    assert!(values.iter().all(|v| !v.contains("PRIVATE_REASONING")
        && !v.contains("FOREIGN")
        && !v.contains("🌍 🌍")));
}

#[tokio::test]
async fn the_idle_event_ends_the_reply_without_waiting_for_the_next_poll() {
    // The engine finishes right after the first poll and says so on the open event stream.
    let done = Arc::new(AtomicBool::new(false));
    let finished = Arc::new(Mutex::new(None));
    let polls = Arc::new(AtomicUsize::new(0));
    let (up, at, count) = (done.clone(), finished.clone(), polls.clone());
    let address = engine(Arc::new(move |request: &Request| {
        match request.target.as_str() {
            "/event" => Reply::Live(
                up.clone(),
                frames(&[json!({"id":"e1","type":"session.status","properties":{"sessionID":"s","status":{"type":"idle"}}})])
                    .remove(0),
            ),
            "/session/s/prompt_async" => Reply::Json(json!({})),
            "/session/s/message" => {
                count.fetch_add(1, Ordering::SeqCst);
                let finish = if up.load(Ordering::SeqCst) { "stop" } else { "tool-calls" };
                Reply::Json(json!([{"info":{"id":"a","sessionID":"s","role":"assistant","finish":finish,"time":{"completed":1}},
                    "parts":[{"id":"p","sessionID":"s","messageID":"a","type":"text","text":"Fertig"}]}]))
            }
            "/session/status" if up.load(Ordering::SeqCst) => Reply::Json(json!({})),
            "/session/status" => {
                *at.lock().unwrap() = Some(Instant::now());
                up.store(true, Ordering::SeqCst);
                Reply::Json(json!({"s":{"type":"busy"}}))
            }
            other => panic!("unexpected request {other}"),
        }
    }))
    .await;
    let deadline = Instant::now() + Duration::from_secs(4);
    let value = response(
        &client(&address),
        "s",
        json!({}),
        deadline,
        true,
        &Watch::default(),
    )
    .await
    .unwrap();
    let late = finished
        .lock()
        .unwrap()
        .expect("the engine finished")
        .elapsed();
    assert_eq!(value["info"]["finish"], "stop");
    assert!(late < Duration::from_millis(500), "{late:?}");
    // The event brings the one poll forward; it does not add polls.
    assert_eq!(polls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn revoked_stream_cannot_emit_a_later_result() {
    let state = Arc::new(Peer::default());
    let engine = client(&engine(peer(state.clone())).await);
    let watch = Watch {
        stop_after_text: true,
        ..Watch::default()
    };
    let deadline = Instant::now() + Duration::from_secs(4);
    let error = response(&engine, "s", json!({}), deadline, true, &watch)
        .await
        .unwrap_err();
    assert_eq!(error.0, StatusCode::FORBIDDEN);
    assert_eq!(state.starts.load(Ordering::SeqCst), 1);
    let values = watch.values.lock().unwrap();
    assert_eq!(values.len(), 1);
    assert_ne!(values[0], "Hallo 🌍");
}

#[tokio::test]
async fn deadline_stops_a_live_stream() {
    let state = Arc::new(Peer::default());
    let engine = client(&engine(peer(state.clone())).await);
    let start = Instant::now();
    let error = response(
        &engine,
        "s",
        json!({}),
        start + Duration::from_millis(120),
        true,
        &Watch::default(),
    )
    .await
    .unwrap_err();
    assert_eq!(error, TIMEOUT);
    assert!(start.elapsed() < Duration::from_millis(750));
    assert_eq!(state.starts.load(Ordering::SeqCst), 1);
}

/// A session that already holds a finished answer to an earlier prompt; the reply to the new
/// prompt appears only after a while.
struct Continuing {
    prompts: AtomicUsize,
    polls: AtomicUsize,
    /// The reply to the new prompt carries this text and finish.
    text: Option<&'static str>,
}
fn continuing(state: Arc<Continuing>) -> Arc<Handler> {
    Arc::new(move |request: &Request| match request.target.as_str() {
        "/event" => Reply::Raw(404, "application/json", b"{}".to_vec()),
        "/session/s/prompt_async" => {
            state.prompts.fetch_add(1, Ordering::SeqCst);
            Reply::Json(json!({}))
        }
        "/session/s/message" => {
            let polls = state.polls.fetch_add(1, Ordering::SeqCst);
            let mut rows = vec![
                json!({"info":{"id":"q1","sessionID":"s","role":"user"},"parts":[{"type":"text","text":"Erste Frage"}]}),
                json!({"info":{"id":"a1","sessionID":"s","role":"assistant","parentID":"q1","finish":"stop","time":{"completed":1}},"parts":[{"id":"p1","sessionID":"s","messageID":"a1","type":"text","text":"Alte Antwort"}]}),
                json!({"info":{"id":"q2","sessionID":"s","role":"user"},"parts":[{"type":"text","text":"Neue Frage"}]}),
            ];
            if polls >= 2 {
                let parts = state.text.map_or(json!([]), |text| {
                    json!([{"id":"p2","sessionID":"s","messageID":"a2","type":"text","text":text}])
                });
                rows.push(json!({"info":{"id":"a2","sessionID":"s","role":"assistant","parentID":"q2","finish":"stop","time":{"completed":2}},"parts":parts}));
            }
            Reply::Json(json!(rows))
        }
        "/session/status" => Reply::Json(json!({})),
        other => panic!("unexpected request {other}"),
    })
}

#[tokio::test]
async fn continuing_session_ignores_the_earlier_answer() {
    let state = Arc::new(Continuing {
        prompts: AtomicUsize::new(0),
        polls: AtomicUsize::new(0),
        text: Some("Neue Antwort"),
    });
    let engine = client(&engine(continuing(state.clone())).await);
    let watch = Watch::default();
    let deadline = Instant::now() + Duration::from_secs(6);
    let payload = json!({"messageID":"q2","parts":[{"type":"text","text":"Neue Frage"}]});
    let value = response(&engine, "s", payload, deadline, true, &watch)
        .await
        .unwrap();
    assert_eq!(value["info"]["id"], "a2");
    assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
    assert!(state.polls.load(Ordering::SeqCst) >= 3);
    assert!(
        watch
            .values
            .lock()
            .unwrap()
            .iter()
            .all(|v| !v.contains("Alte Antwort"))
    );
}

#[tokio::test]
async fn empty_reply_completes_only_for_a_named_prompt() {
    for named in [true, false] {
        let state = Arc::new(Continuing {
            prompts: AtomicUsize::new(0),
            polls: AtomicUsize::new(2),
            text: None,
        });
        let engine = client(&engine(continuing(state.clone())).await);
        let payload = if named {
            json!({"messageID":"q2"})
        } else {
            json!({})
        };
        let result = response(
            &engine,
            "s",
            payload,
            Instant::now() + Duration::from_millis(1500),
            true,
            &Watch::default(),
        )
        .await;
        if named {
            assert_eq!(result.unwrap()["info"]["id"], "a2");
        } else {
            // Without a named prompt an empty last reply is no answer: the loop waits until its
            // deadline.
            assert_eq!(result.unwrap_err(), TIMEOUT);
        }
        assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
    }
}

/// A session that continues and that the engine compacts while it answers the new prompt: it goes on
/// under user messages of its own.
#[tokio::test]
async fn a_reply_after_a_compaction_answers_the_prompt() {
    for streaming in [true, false] {
        let polls = Arc::new(AtomicUsize::new(0));
        let address = engine(Arc::new(move |request: &Request| {
            let user = |id: &str, at: u32| json!({"info":{"id":id,"sessionID":"s","role":"user","time":{"created":at}},"parts":[]});
            let reply = |id: &str, parent: &str, at: u32, finish: &str, text: &str| {
                json!({"info":{"id":id,"sessionID":"s","role":"assistant","parentID":parent,"summary":id == "sum",
                    "finish":finish,"time":{"created":at,"completed":at}},
                    "parts":[{"id":format!("p{id}"),"sessionID":"s","messageID":id,"type":"text","text":text}]})
            };
            match request.target.as_str() {
                "/event" => Reply::Raw(404, "application/json", b"{}".to_vec()),
                "/session/s/prompt_async" => Reply::Json(json!({})),
                "/session/s/message" => {
                    let poll = polls.fetch_add(1, Ordering::SeqCst);
                    let mut rows = vec![
                        user("q1", 1),
                        reply("a1", "q1", 2, "stop", "Alte Antwort"),
                        user("q2", 3),
                        reply("a2", "q2", 4, "tool-calls", "Ich sehe nach."),
                        user("compaction", 5),
                        reply("sum", "compaction", 6, "stop", "Zusammenfassung"),
                    ];
                    if poll >= 2 {
                        rows.extend([user("continue", 7), reply("f", "continue", 8, "stop", "Fertig")]);
                    }
                    Reply::Json(json!(rows))
                }
                "/session/status" if polls.load(Ordering::SeqCst) < 2 => {
                    Reply::Json(json!({"s":{"type":"busy"}}))
                }
                "/session/status" => Reply::Json(json!({})),
                other => panic!("unexpected request {other}"),
            }
        }))
        .await;
        let watch = Watch::default();
        let value = response(
            &client(&address),
            "s",
            json!({"messageID":"q2"}),
            Instant::now() + Duration::from_secs(8),
            streaming,
            &watch,
        )
        .await
        .unwrap();
        assert_eq!(value["info"]["id"], "f", "streaming: {streaming}");
        let shown = watch.values.lock().unwrap();
        assert!(
            shown
                .iter()
                .all(|v| !v.contains("Alte Antwort") && !v.contains("Zusammenfassung")),
            "{shown:?}"
        );
    }
}

#[tokio::test]
async fn a_failed_poll_ends_the_reply() {
    // The polls decide completion: a refused one ends the reply.
    let address = engine(Arc::new(|request: &Request| {
        match (request.method.as_str(), request.target.as_str()) {
            ("POST", "/session/s/prompt_async") => Reply::Json(json!({})),
            ("GET", "/session/s/message") => Reply::Raw(404, "application/json", vec![]),
            other => panic!("unexpected request {other:?}"),
        }
    }))
    .await;
    let result = response(
        &client(&address),
        "s",
        json!({}),
        None::<Instant>,
        false,
        &Watch::default(),
    )
    .await;
    assert_eq!(result.unwrap_err(), FAILED);
}

#[tokio::test]
async fn waiting_holds_completion() {
    let state = Arc::new(Continuing {
        prompts: AtomicUsize::new(0),
        polls: AtomicUsize::new(2),
        text: Some("Neue Antwort"),
    });
    let engine = client(&engine(continuing(state.clone())).await);
    let watch = Watch {
        hold: AtomicUsize::new(2),
        ..Watch::default()
    };
    let started = Instant::now();
    let value = response(
        &engine,
        "s",
        json!({"messageID":"q2"}),
        Instant::now() + Duration::from_secs(6),
        true,
        &watch,
    )
    .await
    .unwrap();
    assert_eq!(value["info"]["id"], "a2");
    // Two held polls, one second apart, before the completing one.
    assert_eq!(watch.asked.load(Ordering::SeqCst), 3);
    assert!(started.elapsed() >= Duration::from_secs(2));
    assert_eq!(state.prompts.load(Ordering::SeqCst), 1);
}

/// An engine as with a model it does not know: it accepts the prompt and is idle at once; with
/// `events` it reports an error. Its reply is there `answers_after` the engine started.
fn failing(prompts: Arc<AtomicUsize>, events: bool, answers_after: Duration) -> Arc<Handler> {
    let started = Instant::now();
    Arc::new(move |request: &Request| match request.target.as_str() {
        "/event" if !events => Reply::Raw(404, "application/json", b"{}".to_vec()),
        "/event" => {
            let error = |session: &str, message: &str| json!({"type":"session.error","properties":{"sessionID":session,"error":{"name":"UnknownError","data":{"message":message}}}});
            Reply::Stream(
                frames(&[
                    error("s", "Model not found: p/none.\n    at chunk.js:1"),
                    error("other", "FOREIGN"),
                ]),
                None,
            )
        }
        "/session/s/prompt_async" => {
            prompts.fetch_add(1, Ordering::SeqCst);
            Reply::Raw(204, "application/json", vec![])
        }
        "/session/s/message" => {
            let mut rows = vec![
                json!({"info":{"id":"q","sessionID":"s","role":"user"},"parts":[{"type":"text","text":"Frage"}]}),
            ];
            if started.elapsed() >= answers_after {
                rows.push(json!({"info":{"id":"a","sessionID":"s","role":"assistant","parentID":"q","finish":"stop","time":{"completed":1}},"parts":[{"id":"p","sessionID":"s","messageID":"a","type":"text","text":"Doch noch"}]}));
            }
            Reply::Json(json!(rows))
        }
        "/session/status" => Reply::Json(json!({})),
        other => panic!("unexpected request {other}"),
    })
}

/// One prompt against `failing`, with a deadline well beyond the reply loop's own patience.
async fn failed_prompt(
    events: bool,
    answers_after: Duration,
    watch: &Watch,
) -> (Result<Value, Error>, usize) {
    let prompts = Arc::new(AtomicUsize::new(0));
    let engine = client(&engine(failing(prompts.clone(), events, answers_after)).await);
    let result = response(
        &engine,
        "s",
        json!({"messageID":"q"}),
        Instant::now() + Duration::from_secs(45),
        true,
        watch,
    )
    .await;
    (result, prompts.load(Ordering::SeqCst))
}

#[tokio::test]
async fn an_engine_that_gives_up_ends_the_reply_with_what_it_said() {
    let watch = Watch::default();
    let started = Instant::now();
    let (result, prompts) = failed_prompt(true, Duration::MAX, &watch).await;
    assert_eq!(result.unwrap_err(), GAVE_UP);
    // One window for desktop and server.
    assert!((15..25).contains(&started.elapsed().as_secs()));
    assert_eq!(
        watch.said.lock().unwrap().as_deref(),
        Some("Model not found: p/none.")
    );
    assert_eq!(prompts, 1);
}

#[tokio::test]
async fn an_error_the_engine_got_over_does_not_cut_the_time_its_reply_has() {
    let (result, prompts) = failed_prompt(true, Duration::from_secs(6), &Watch::default()).await;
    assert_eq!(result.unwrap()["info"]["id"], "a");
    assert_eq!(prompts, 1);
}

#[tokio::test]
async fn waiting_for_the_user_is_not_giving_up() {
    // A question stays open longer than the engine may be idle without a reply. Without an event
    // stream the polls are a second apart, so it is held for more than 15 s.
    let watch = Watch {
        hold: AtomicUsize::new(18),
        ..Watch::default()
    };
    let started = Instant::now();
    let (result, _) = failed_prompt(false, Duration::from_secs(20), &watch).await;
    assert_eq!(result.unwrap()["info"]["id"], "a");
    assert!(started.elapsed() >= Duration::from_secs(20));
}

#[tokio::test]
async fn directory_page_and_limit_shape_every_request() {
    let targets = Arc::new(Mutex::new(Vec::new()));
    let seen = targets.clone();
    let address = engine(Arc::new(move |request: &Request| {
        seen.lock()
            .unwrap()
            .push((request.method.clone(), request.target.clone()));
        let path = request.target.split('?').next().unwrap_or_default();
        match path {
            "/event" => Reply::Raw(404, "application/json", b"{}".to_vec()),
            "/global/health" => Reply::Json(json!({"healthy":true})),
            "/session/s/prompt_async" => Reply::Json(json!({})),
            "/session/s/message" => Reply::Json(json!([
                {"info":{"id":"a","sessionID":"s","role":"assistant","parentID":"m","finish":"stop","time":{"completed":1}},"parts":[{"id":"p","sessionID":"s","messageID":"a","type":"text","text":"ok"}]}
            ])),
            "/session/status" => Reply::Json(json!({})),
            "/large" => Reply::Json(json!("x".repeat(64))),
            "/refused" => Reply::Raw(404, "application/json", br#"{"data":{"message":"Session not found"}}"#.to_vec()),
            "/html" => Reply::Raw(500, "text/html", b"<html>".to_vec()),
            "/html-ok" => Reply::Raw(200, "text/html", b"<html>".to_vec()),
            other => panic!("unexpected request {other}"),
        }
    }))
    .await;
    let engine = client(&address).directory("/home/ü x").page(100);
    assert!(engine.health(Duration::from_secs(1)).await);
    response(
        &engine,
        "s",
        json!({"messageID":"m"}),
        Instant::now() + Duration::from_secs(4),
        true,
        &Watch::default(),
    )
    .await
    .unwrap();
    let directory = "directory=%2Fhome%2F%C3%BC%20x";
    let targets = targets.lock().unwrap().clone();
    for (method, target) in [
        ("GET", format!("/global/health?{directory}")),
        ("GET", format!("/event?{directory}")),
        ("POST", format!("/session/s/prompt_async?{directory}")),
        ("GET", format!("/session/s/message?limit=100&{directory}")),
        ("GET", format!("/session/status?{directory}")),
    ] {
        assert!(
            targets.contains(&(method.into(), target.clone())),
            "{method} {target} in {targets:?}"
        );
    }
    let ask = |client: Client, path: &'static str| async move {
        client.setup_call(Method::GET, path, None).await
    };
    // The answer limit.
    assert_eq!(
        ask(client(&address).limit(32), "/large").await.unwrap_err(),
        FAILED
    );
    assert!(
        ask(client(&address), "/large")
            .await
            .unwrap()
            .json()
            .is_ok()
    );
    // Any answer comes as it is; only a successful one with API data reads as JSON.
    assert_eq!(
        ask(client(&address), "/refused").await.unwrap(),
        Answer {
            path: "/refused".into(),
            status: StatusCode::NOT_FOUND,
            content_type: "application/json".into(),
            body: br#"{"data":{"message":"Session not found"}}"#.to_vec(),
        }
    );
    for (path, status) in [
        ("/refused", StatusCode::NOT_FOUND),
        ("/html", StatusCode::INTERNAL_SERVER_ERROR),
        ("/html-ok", StatusCode::OK),
    ] {
        let answer = ask(client(&address), path).await.unwrap();
        assert_eq!(
            (answer.status, answer.json()),
            (status, Err(FAILED)),
            "{path}"
        );
        assert!(!answer.body.is_empty(), "{path}");
    }
}

#[tokio::test]
async fn each_call_has_its_method_address_and_body() {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let record = seen.clone();
    let address = engine(Arc::new(move |request: &Request| {
        record.lock().unwrap().push(format!(
            "{} {} {}",
            request.method, request.target, request.body
        ));
        Reply::Json(json!({}))
    }))
    .await;
    let e = client(&address);
    // An id stays one segment of its address.
    let odd = "a/b?c";
    for answer in [
        e.sessions(200).await,
        e.create_session(json!({"title":"t"})).await,
        e.session("ses_a-1").await,
        e.session(odd).await,
        e.session_usage("ses_1").await,
        e.abort_session("ses_1").await,
        e.delete_session("ses_1").await,
        e.session_status().await,
        e.messages("ses_1", None).await,
        e.messages("ses_1", Some(6)).await,
        e.replace_part("ses_1", "msg_1", "prt_1", json!({"id":"prt_1"}))
            .await,
        e.permissions().await,
        e.reply_permission("per_1", true).await,
        e.reply_permission("per_1", false).await,
        e.questions().await,
        e.answer_question("que_1", json!([["Ja"]])).await,
        e.reject_question("que_1").await,
        e.mcp().await,
        e.skills().await,
        e.providers().await,
        e.config().await,
        e.config_providers().await,
    ] {
        assert_eq!(answer.unwrap().json(), Ok(json!({})));
    }
    assert_eq!(
        *seen.lock().unwrap(),
        [
            r#"GET /session?limit=200 "#,
            r#"POST /session {"title":"t"}"#,
            r#"GET /session/ses_a-1 "#,
            r#"GET /session/a%2Fb%3Fc "#,
            r#"GET /api/session/ses_1 "#,
            r#"POST /session/ses_1/abort {}"#,
            r#"DELETE /session/ses_1 "#,
            r#"GET /session/status "#,
            r#"GET /session/ses_1/message "#,
            r#"GET /session/ses_1/message?limit=6 "#,
            r#"PATCH /session/ses_1/message/msg_1/part/prt_1 {"id":"prt_1"}"#,
            r#"GET /permission "#,
            r#"POST /permission/per_1/reply {"reply":"once"}"#,
            r#"POST /permission/per_1/reply {"reply":"reject"}"#,
            r#"GET /question "#,
            r#"POST /question/que_1/reply {"answers":[["Ja"]]}"#,
            r#"POST /question/que_1/reject {}"#,
            r#"GET /mcp "#,
            r#"GET /skill "#,
            r#"GET /provider "#,
            r#"GET /config "#,
            r#"GET /config/providers "#,
        ]
    );
}

#[test]
fn only_a_loopback_engine_is_attached() {
    for url in [
        "https://127.0.0.1:4096/",
        "http://localhost:4096/",
        "http://127.0.0.1/",
        "http://127.0.0.1:4096/api",
        "http://127.0.0.1:4096/?a=1",
        "http://user:pw@127.0.0.1:4096/",
        "http://example.invalid:4096/",
    ] {
        assert_eq!(Client::attached(url, "pw").err(), Some(FAILED), "{url}");
    }
    assert!(Client::attached("http://127.0.0.1:4096", "").is_err());
    assert!(Client::attached("http://127.0.0.1:4096", &"p".repeat(257)).is_err());
    let attached = Client::attached("http://127.0.0.1:4096/", "pw").unwrap();
    assert_eq!(attached.url(), "http://127.0.0.1:4096");
}

fn gone(pid: i32) -> bool {
    std::fs::read_to_string(format!("/proc/{pid}/stat")).map_or(true, |stat| {
        stat.rsplit(") ")
            .next()
            .is_some_and(|rest| rest.starts_with('Z'))
    })
}

/// A shell that starts a long-running tool and prints its process ID, like an engine running a
/// command.
async fn shell(group: bool) -> (tokio::process::Child, i32) {
    let mut command = tokio::process::Command::new("/bin/sh");
    command
        .args(["-c", "sleep 60 & echo $!; wait"])
        .stdout(std::process::Stdio::piped());
    if group {
        command.process_group(0);
    }
    let mut child = command.spawn().unwrap();
    let mut stdout = child.stdout.take().unwrap();
    let mut line = Vec::new();
    let mut byte = [0];
    while stdout.read(&mut byte).await.unwrap() == 1 && byte[0] != b'\n' {
        line.push(byte[0]);
    }
    (child, String::from_utf8(line).unwrap().parse().unwrap())
}

#[tokio::test]
async fn group_reap_ends_the_tools_of_the_engine() {
    let (mut child, tool) = shell(true).await;
    let started = Instant::now();
    lumen_engine::reap(&mut child, true).await;
    while !gone(tool) {
        assert!(started.elapsed() < Duration::from_secs(3), "tool survived");
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    // Without the group only the engine itself is signalled; its tool is left behind.
    let (mut child, tool) = shell(false).await;
    lumen_engine::reap(&mut child, false).await;
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert!(!gone(tool));
    let _ = std::process::Command::new("kill")
        .args(["-KILL", &tool.to_string()])
        .status();
}

#[tokio::test]
async fn a_web_page_is_not_an_engine_health_check() {
    // An engine with a different API may serve its web app on unknown GET routes.
    let address = engine(Arc::new(|_| {
        Reply::Raw(200, "text/html; charset=utf-8", b"<!doctype html>".to_vec())
    }))
    .await;
    assert!(!client(&address).health(Duration::from_secs(1)).await);
}

#[tokio::test]
async fn v2_uses_one_bound_prompt_and_waits_for_idle() {
    let sent = Arc::new(AtomicUsize::new(0));
    let count = sent.clone();
    let addr=engine(Arc::new(move |r|{
        let data=match (r.method.as_str(),r.target.as_str()) {
            ("GET","/api/session/s")=>json!({"id":"s","agent":"build","model":{"providerID":"p","id":"m"}}),
            ("PUT","/api/experimental/session/s/instructions/entries/lumen")=>{
                assert_eq!(serde_json::from_str::<Value>(&r.body).unwrap(),json!({"value":"private rules"}));
                Value::Null
            }
            ("POST","/api/session/s/prompt")=>{
                count.fetch_add(1,Ordering::SeqCst);
                assert_eq!(serde_json::from_str::<Value>(&r.body).unwrap(),json!({"text":"hello","id":"msg_01","files":[]}));
                json!({"sessionID":"s","id":"msg_01"})
            }
            ("GET","/api/session/s/message?order=desc&limit=200")=>json!([
                {"id":"idle","type":"idle","outcome":"succeeded","time":{"created":32}},
                {"id":"a","type":"assistant","content":[{"type":"text","text":"hello there"}],"finish":"stop","time":{"created":30}},
                {"id":"msg_01","type":"user","text":"hello","time":{"created":29}}
            ]),
            _=>panic!("unexpected request: {}",r.target)
        };
        Reply::Json(json!({"data":data}))
    })).await;
    let engine = client(&addr).into_v2();
    let mut payload = json!({"messageID":"msg_01","agent":"build","system":"private rules",
        "model":{"providerID":"p","modelID":"wrong"},"parts":[{"type":"text","text":"hello"}]});
    assert!(engine.prompt("s", payload.clone()).await.is_err());
    assert_eq!(sent.load(Ordering::SeqCst), 0);
    payload["model"]["modelID"] = json!("m");
    let answer = response(
        &engine,
        "s",
        payload,
        Instant::now() + Duration::from_secs(2),
        true,
        &Watch::default(),
    )
    .await
    .unwrap();
    assert_eq!(answer["parts"][0]["text"], "hello there");
    assert_eq!(sent.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn v2_setup_lists_active_auto_providers_without_selecting_a_model() {
    let address = engine(Arc::new(|r| {
        assert_eq!(r.method, "GET");
        let data = match r.target.as_str() {
            "/api/integration" => json!([{"id":"unconfigured","name":"Only in catalogue"}]),
            "/api/provider" => json!([
                {"id":"openai","activation":"auto"},
                {"id":"local","activation":"enabled"},
                {"id":"off","activation":"disabled"},
                {"id":"future","activation":"unknown"}
            ]),
            "/api/model" => json!([{"id":"probe","providerID":"openai","name":"Probe"}]),
            _ => panic!("unexpected setup request"),
        };
        Reply::Json(json!({"data":data}))
    }))
    .await;
    let client = client(&address).into_v2();
    for path in ["/provider", "/config/providers"] {
        let answer = client.setup_call(Method::GET, path, None).await.unwrap();
        let data = answer.json().unwrap();
        assert_eq!(data["connected"], json!(["openai", "local"]));
        assert!(data.get("default").is_none());
        let openai = data["all"]
            .as_array()
            .unwrap()
            .iter()
            .find(|p| p["id"] == "openai")
            .unwrap();
        assert_eq!(openai["models"]["probe"]["name"], "Probe");
    }
}

#[tokio::test]
async fn v2_resolves_only_one_exact_provider_to_its_own_integration() {
    let address = engine(Arc::new(|r| {
        assert_eq!(
            (r.method.as_str(), r.target.as_str()),
            ("GET", "/api/provider")
        );
        Reply::Json(json!({"data":[
            {"id":"other","integrationID":"unrelated"},
            {"id":"chosen","integrationID":"login"},
            {"id":"local"},
            {"id":"ambiguous","integrationID":"one"},
            {"id":"ambiguous","integrationID":"two"}
        ]}))
    }))
    .await;
    let client = client(&address).into_v2();
    assert_eq!(
        client
            .provider_integration("chosen")
            .await
            .unwrap()
            .as_deref(),
        Some("login")
    );
    assert_eq!(client.provider_integration("local").await.unwrap(), None);
    assert!(client.provider_integration("absent").await.is_err());
    assert!(client.provider_integration("ambiguous").await.is_err());
}

#[tokio::test]
async fn a_shell_command_is_asked_for_in_its_sessions_directory() {
    let address = engine(Arc::new(|r| {
        assert_eq!(r.method, "GET");
        match r.target.as_str() {
            "/api/session/ses_1" => Reply::Json(json!({"data":
                {"id":"ses_1","location":{"directory":"/w/a b"}}})),
            "/api/shell/sh_here?location%5Bdirectory%5D=%2Fw%2Fa%20b" => {
                Reply::Json(json!({"data":{"id":"sh_here","status":"running"}}))
            }
            "/api/shell/sh_other?location%5Bdirectory%5D=%2Fw%2Fa%20b" => {
                Reply::Raw(404, "application/json", b"{}".to_vec())
            }
            "/api/shell/sh_broken?location%5Bdirectory%5D=%2Fw%2Fa%20b" => {
                Reply::Raw(500, "application/json", b"{}".to_vec())
            }
            _ => panic!("unexpected request {}", r.target),
        }
    }))
    .await;
    let client = client(&address).into_v2();
    assert!(client.runs_shell("ses_1", "sh_here").await.unwrap());
    assert!(!client.runs_shell("ses_1", "sh_other").await.unwrap());
    assert!(client.runs_shell("ses_1", "sh_broken").await.is_err());
}

#[tokio::test]
async fn connection_descriptors_use_only_the_public_integration_contract() {
    let address = engine(Arc::new(|r| {
        assert_eq!(r.method, "GET");
        let data = match r.target.as_str() {
            "/api/integration/first" => json!({"id":"first","connections":[
                {"type":"credential","method":"key","id":"one"},
                {"type":"env"},
                {"type":"credential","method":"oauth","id":"two"},
                {"type":"credential","method":"key","id":"three"}
            ]}),
            "/api/integration/empty" => json!({"id":"empty","connections":[]}),
            "/api/integration/wrong" => json!({"id":"another","connections":[]}),
            "/api/integration/missing" => {
                json!({"id":"missing","connections":[{"type":"credential"}]})
            }
            _ => panic!("unexpected request"),
        };
        Reply::Json(json!({"data":data}))
    }))
    .await;
    let client = client(&address).into_v2();
    assert_eq!(
        client.connection_ids("first").await.unwrap(),
        ["one", "two", "three"]
    );
    assert!(client.connection_ids("empty").await.unwrap().is_empty());
    for invalid in ["wrong", "missing", ".", "..", ""] {
        assert!(client.connection_ids(invalid).await.is_err());
    }
}

fn user_page() -> Vec<Value> {
    (1..=200)
        .rev()
        .map(|i| json!({"id":format!("msg_{i}"),"type":"user","text":"test"}))
        .collect()
}

#[tokio::test]
async fn v2_reads_older_pages_in_order_and_respects_the_requested_window() {
    let addr = engine(Arc::new(|r| {
        assert_eq!(r.method, "GET");
        match r.target.as_str() {
            "/api/session/s/message?order=desc&limit=200" => {
                Reply::Json(json!({"data":user_page(),"cursor":{"next":"a&b"}}))
            }
            "/api/session/s/message?limit=200&cursor=a%26b" => {
                Reply::Json(json!({"data":[{"id":"msg_0","type":"user","text":"first"}]}))
            }
            _ => panic!("unexpected route"),
        }
    }))
    .await;
    let client = client(&addr).into_v2();
    let all = client.messages("s", None).await.unwrap().json().unwrap();
    assert_eq!(all.as_array().unwrap().len(), 201);
    assert_eq!(all[0]["info"]["id"], "msg_0");
    assert_eq!(all[200]["info"]["id"], "msg_200");
    let recent = client
        .messages("s", Some(200))
        .await
        .unwrap()
        .json()
        .unwrap();
    assert_eq!(recent.as_array().unwrap().len(), 200);
    assert_eq!(recent[0]["info"]["id"], "msg_1");
}

#[tokio::test]
async fn v2_incomplete_or_cyclic_pages_never_confirm_a_partial_history() {
    for token in [Value::Null, json!("same")] {
        let calls = Arc::new(AtomicUsize::new(0));
        let count = calls.clone();
        let addr = engine(Arc::new(move |_| {
            assert!(count.fetch_add(1, Ordering::SeqCst) < 2);
            Reply::Json(json!({"data":user_page(),"cursor":{"next":token}}))
        }))
        .await;
        assert!(client(&addr).into_v2().messages("s", None).await.is_err());
        assert!(calls.load(Ordering::SeqCst) <= 2);
    }
}

fn snapshot_fixture() -> Value {
    json!({"info":{"id":"ses_a","projectID":"one","agent":"agent","model":{"id":"m","providerID":"p"},"permissions":[],"location":{"directory":"/one"},"time":{"created":1,"updated":2}},"messages":[{"type":"user","id":"msg_a","text":"question"}]})
}

#[tokio::test]
async fn v2_transfer_is_bound_and_rechecked_before_use() {
    let addr = engine(Arc::new(|r| {
        assert_eq!(r.target, "/api/experimental/session/ses_a/export");
        Reply::Json(json!({"data":snapshot_fixture()}))
    }))
    .await;
    let source = client(&addr).limit(100).into_v2();
    let saved = source.export_session("ses_a").await.unwrap();
    let bytes = saved.encode().unwrap();
    assert!(lumen_engine::SessionSnapshot::decode("ses_b", &bytes).is_err());
    let snapshot = lumen_engine::SessionSnapshot::decode("ses_a", &bytes).unwrap();
    assert_eq!(snapshot.info()["projectID"], "one");
    assert!(client(&addr).export_session("ses_a").await.is_err());
    for altered in [false, true] {
        let posts = Arc::new(AtomicUsize::new(0));
        let counter = posts.clone();
        let dest = engine(Arc::new(move |r| {
            let mut data = snapshot_fixture();
            data["info"]["time"]["updated"] = json!(3);
            match (r.method.as_str(), r.target.as_str()) {
                ("GET", "/api/session/ses_a") => Reply::Raw(
                    404,
                    "application/json",
                    br#"{"_tag":"SessionNotFoundError","sessionID":"ses_a"}"#.to_vec(),
                ),
                ("POST", "/api/experimental/session/import") => {
                    counter.fetch_add(1, Ordering::SeqCst);
                    assert_eq!(
                        serde_json::from_str::<Value>(&r.body).unwrap(),
                        snapshot_fixture()
                    );
                    Reply::Json(json!({"data":data["info"]}))
                }
                ("GET", "/api/experimental/session/ses_a/export") => {
                    if altered {
                        data["messages"] = json!([]);
                    }
                    Reply::Json(json!({"data":data}))
                }
                _ => panic!("unexpected transfer"),
            }
        }))
        .await;
        let target = client(&dest).into_v2();
        assert!(target.import_session("ses_b", &snapshot).await.is_err());
        assert_eq!(
            target.import_session("ses_a", &snapshot).await.is_ok(),
            !altered
        );
        assert_eq!(posts.load(Ordering::SeqCst), 1);
    }
}

#[tokio::test]
async fn v2_transfer_never_overwrites_or_interprets_an_unrelated_404_as_absence() {
    let bytes = serde_json::to_vec(&snapshot_fixture()).unwrap();
    let snapshot = lumen_engine::SessionSnapshot::decode("ses_a", &bytes).unwrap();
    for status in [200, 404, 503] {
        let calls = Arc::new(AtomicUsize::new(0));
        let n = calls.clone();
        let addr = engine(Arc::new(move |r| {
            n.fetch_add(1, Ordering::SeqCst);
            assert_eq!(r.method, "GET");
            Reply::Raw(
                status,
                "application/json",
                br#"{"_tag":"SessionNotFoundError","sessionID":"ses_b"}"#.to_vec(),
            )
        }))
        .await;
        assert!(
            client(&addr)
                .into_v2()
                .import_session("ses_a", &snapshot)
                .await
                .is_err()
        );
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }
}

#[test]
fn v2_snapshot_rejects_ambiguous_history_or_unexpected_state() {
    for path in ["other", "duplicate", "foreign", "permission", "parent"] {
        let mut data = snapshot_fixture();
        match path {
            "other" => data["other"] = json!({}),
            "duplicate" => data["messages"] = json!([data["messages"][0], data["messages"][0]]),
            "foreign" => data["messages"][0]["sessionID"] = json!("ses_b"),
            "permission" => data["info"]["permissions"] = Value::Null,
            "parent" => data["info"]["parentID"] = json!("ses_b"),
            _ => unreachable!(),
        }
        assert!(
            lumen_engine::SessionSnapshot::decode("ses_a", &serde_json::to_vec(&data).unwrap())
                .is_err()
        );
    }
}

#[tokio::test]
async fn only_history_can_use_the_larger_budget_and_all_pages_share_it() {
    let first = json!({"data":user_page(),"cursor":{"next":"older"}});
    let limit = serde_json::to_vec(&first).unwrap().len();
    let addr = engine(Arc::new(move |r| {
        if r.target.contains("cursor=older") {
            return Reply::Json(json!({"data":[]}));
        }
        Reply::Json(first.clone())
    }))
    .await;
    let ordinary = client(&addr).limit(100).into_v2();
    assert!(ordinary.messages("s", None).await.is_err());
    let bounded = ordinary.history_limit(limit);
    assert!(bounded.messages("s", Some(200)).await.is_ok());
    assert!(bounded.messages("s", None).await.is_err());
    let larger = bounded.history_limit(limit + 32);
    assert!(larger.messages("s", None).await.is_ok());
    assert!(larger.skills().await.is_err());
}

#[tokio::test]
async fn v2_import_can_clear_only_the_old_process_busy_timestamp() {
    let mut source = snapshot_fixture();
    source["info"]["time"]["busy"] = json!(2);
    let snapshot =
        lumen_engine::SessionSnapshot::decode("ses_a", &serde_json::to_vec(&source).unwrap())
            .unwrap();
    for change in [
        "busy",
        "changed_busy",
        "permission",
        "created",
        "null",
        "text",
    ] {
        let server = engine(Arc::new(move |r| {
            let mut data = snapshot_fixture();
            data["info"]["time"]["updated"] = json!(4);
            match change {
                "changed_busy" => data["info"]["time"]["busy"] = json!(5),
                "permission" => data["info"]["permissions"] = json!([{"effect":"allow"}]),
                "created" => data["info"]["time"]["created"] = json!(5),
                "null" => data["info"]["time"]["busy"] = Value::Null,
                "text" => data["messages"][0]["text"] = json!("altered"),
                _ => {}
            }
            match r.target.as_str() {
                "/api/session/ses_a" => Reply::Raw(
                    404,
                    "application/json",
                    br#"{"_tag":"SessionNotFoundError","sessionID":"ses_a"}"#.to_vec(),
                ),
                "/api/experimental/session/import" => Reply::Json(json!({"data":data["info"]})),
                "/api/experimental/session/ses_a/export" => Reply::Json(json!({"data":data})),
                _ => panic!("unexpected import route"),
            }
        }))
        .await;
        assert_eq!(
            client(&server)
                .into_v2()
                .import_session("ses_a", &snapshot)
                .await
                .is_ok(),
            change == "busy",
            "{change}"
        );
    }
}

#[tokio::test]
async fn v2_catalogue_keeps_status_and_all_prices_without_provider_settings() {
    let address = engine(Arc::new(|r| {
        assert_eq!(r.method, "GET");
        let rows = match r.target.as_str() {
            "/api/integration" => json!([]),
            "/api/provider" => json!([{"id":"p","name":"provider","activation":"enabled"}]),
            "/api/model" => json!([{"id":"m","providerID":"p","status":"deprecated",
                "cost":[{"input":0,"output":0,"private":"OMIT"},{"input":3,"output":6}],
                "settings":{"apiKey":"OMIT"}}]),
            _ => panic!("unexpected {}", r.target),
        };
        Reply::Json(json!({"data":rows}))
    }))
    .await;
    let data = client(&address)
        .into_v2()
        .config_providers()
        .await
        .unwrap()
        .json()
        .unwrap();
    let m = &data["providers"][0]["models"]["m"];
    assert_eq!(m["status"], "deprecated");
    assert_eq!(m["order"], 0);
    assert_eq!(
        m["cost"],
        json!([{"input":0,"output":0},{"input":3,"output":6}])
    );
    assert!(!data.to_string().contains("OMIT"));
}

#[test]
fn restored_messages_use_the_same_turn_projection_as_live_history() {
    let mut data = snapshot_fixture();
    data["messages"] = json!([
        {"id":"msg_a","type":"user","text":"question"},
        {"id":"msg_b","type":"assistant","content":[{"type":"text","text":"answer"}],"finish":"stop"},
        {"id":"msg_c","type":"idle","outcome":"succeeded","time":{"created":3}},
        {"id":"msg_d","type":"user","text":"next"},
        {"id":"msg_e","type":"assistant","content":[{"type":"text","text":"pending"}]}
    ]);
    let saved = lumen_engine::SessionSnapshot::decode("ses_a", &serde_json::to_vec(&data).unwrap())
        .unwrap();
    let rows = saved.messages().unwrap();
    assert_eq!(rows.as_array().unwrap().len(), 4);
    assert_eq!(rows[0]["parts"][0]["text"], "question");
    assert_eq!(rows[1]["info"]["parentID"], "msg_a");
    assert_eq!(rows[1]["info"]["time"]["completed"], 3);
    assert_eq!(rows[1]["parts"][0]["text"], "answer");
    assert_eq!(rows[3]["info"]["parentID"], "msg_d");
    assert!(rows[3]["info"]["time"]["completed"].is_null());
    assert!(rows[0]["info"].get("permissions").is_none());
}
