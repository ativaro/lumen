//! `lumen-service chat-notices`: the notification of a chat message, with the reply field of the session's own
//! notification service where it has one (`inline-reply`, `org.freedesktop.Notifications`).
//!
//! A child of the server connector on two pipes (`files/chat_reply.py`): no socket, so no other program reaches it,
//! and it ends with the connector. The connector says what to show and carries an answer to the Server as the chat
//! window of this desktop sends. Here are the notification service, the key of each answer, the one repeat and what
//! an outcome means. Nothing is stored.
//!
//! Out, once, when it listens: `{"ready": true}`. In, one JSON object a line: `{"show": {"id", "app", "title", "body", "open", "chat", "plain"?, "reply"?,
//! "placeholder"?, "lost"?}}`, `{"close": id}` (read elsewhere) and `{"sent": {"n", "status"}}` or
//! `{"sent": {"n", "error"}}`. Out:
//! `{"send": {"n", "chat", "text", "key", "ask_alone"}}`, `{"open": {"id", "chat"}}` and
//! `{"failed": {"chat", "text", "key", "reason"}}`.

use std::collections::HashMap;
use std::io::{BufRead, Read, Write};
use std::os::fd::AsRawFd;
use std::sync::mpsc::{self, TryRecvError};
use std::time::Duration;

use dbus::arg::{PropMap, RefArg, Variant};
use dbus::channel::{BusType, Channel};
use dbus::{Message, MessageType};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const SERVICE: &str = "org.freedesktop.Notifications";
const PATH: &str = "/org/freedesktop/Notifications";
const WAIT: Duration = Duration::from_secs(5);
/// The characters the Server takes as one message.
const TEXT: usize = 8000;

/// A notification that is up, by the number its service gave it.
struct Shown {
    show: Value,
    /// The connection that answered `Notify`: only its signals count for this notification.
    owner: String,
    replyable: bool,
    /// Its time on screen is over; the service may still offer the field from its history.
    expired: bool,
    /// New for every notification shown: the key of an answer is made of it and the words, so that one delivered
    /// twice is one message, and the same words under the next notification are another.
    nonce: [u8; 16],
}

/// An answer on its way.
struct Job {
    chat: Value,
    text: String,
    key: String,
    ask: bool,
    again: bool,
    lost: String,
}

#[derive(Debug, PartialEq)]
enum Outcome {
    Sent,
    Again,
    Failed(&'static str),
}

/// The words as the Server takes them (`chat.rs`, `written`): no control characters but line ends and tabs, no
/// space around.
fn words(text: &str) -> String {
    let kept: String = text
        .chars()
        .filter(|c| !c.is_control() || matches!(c, '\n' | '\t'))
        .collect();
    kept.trim().to_owned()
}

/// Whether the words may ask Lumen: then they go with `ask_alone`, and the Server says by its own rule whether they
/// do (`asks_lumen`). Deliberately wider than that rule. A server from before that field refuses the whole request,
/// so words that name Lumen never reach the others through it; words that do not are sent without the field.
fn asks(text: &str) -> bool {
    text.to_lowercase().contains("@lumen")
}

fn key(nonce: &[u8], text: &str) -> String {
    let digest = Sha256::new()
        .chain_update(nonce)
        .chain_update(text)
        .finalize();
    let hex: String = digest[..16].iter().map(|b| format!("{b:02x}")).collect();
    format!(
        "{}-{}-{}-{}-{}",
        &hex[..8],
        &hex[8..12],
        &hex[12..16],
        &hex[16..20],
        &hex[20..]
    )
}

/// What the connector reports of one try: the Server's status (0: it went out, no answer came back) or why it never
/// went out.
fn outcome(answer: &Value, ask: bool, again: bool) -> Outcome {
    let status = answer["status"].as_u64();
    let error = answer["error"].as_str();
    if status.is_some_and(|status| (200..300).contains(&status)) {
        return Outcome::Sent;
    }
    let unsure = matches!(status, Some(0 | 408 | 429 | 500..));
    // Once more with the same key: what did arrive is not stored twice.
    if !again && (unsure || error == Some("offline")) {
        return Outcome::Again;
    }
    Outcome::Failed(match (status, error) {
        _ if unsure => "unsure",
        (_, Some("offline")) => "offline",
        (_, Some("chat_right")) => "chat_right",
        (_, Some("revoked")) | (Some(401), _) => "revoked",
        (_, Some("changed")) => "changed",
        (Some(404), _) => "gone",
        (Some(403), _) if ask => "ask_right",
        (Some(400 | 422), _) if ask => "old_server",
        _ => "refused",
    })
}

fn call(member: &str) -> Option<Message> {
    Message::new_method_call(SERVICE, PATH, SERVICE, member).ok()
}

const BUS: &str = "org.freedesktop.DBus";

fn bus(member: &str) -> Option<Message> {
    Message::new_method_call(BUS, "/org/freedesktop/DBus", BUS, member).ok()
}

/// The connection that is the notification service now. One that has restarted numbers anew, so that a number of the
/// one before names somebody else's notification.
fn service(channel: &Channel) -> Option<String> {
    let message = bus("GetNameOwner")?.append1(SERVICE);
    let reply = channel.send_with_reply_and_block(message, WAIT).ok()?;
    reply.read1().ok()
}

/// Shows `show`, in place of `replaces` when that is not 0. With what the service can do right now.
fn notify(channel: &Channel, show: &Value, replaces: u32) -> Option<(u32, String, bool)> {
    let capabilities: Vec<String> = channel
        .send_with_reply_and_block(call("GetCapabilities")?, WAIT)
        .ok()
        .and_then(|reply| reply.read1().ok())
        .unwrap_or_default();
    let can = |name: &str| capabilities.iter().any(|value| value == name);
    let text = |name: &str| show[name].as_str().unwrap_or_default().replace('\0', "");
    let reply = text("reply");
    let replyable = !reply.is_empty() && can("inline-reply");
    // With a reply field she has to see whom she answers; without one a chat message says no more than any other
    // Lumen notification does.
    let plain = text("plain");
    let (summary, mut body) = if replyable || plain.is_empty() {
        (text("title"), text("body"))
    } else {
        (text("app"), plain)
    };
    if can("body-markup") {
        body = body
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;");
    }
    let mut actions = vec!["default".to_owned(), text("open")];
    let mut hints = PropMap::new();
    let mut hint = |name: &str, value: String| {
        hints.insert(name.into(), Variant(Box::new(value) as Box<dyn RefArg>));
    };
    hint("x-lumen-id", text("id"));
    if replyable {
        actions.extend(["inline-reply".to_owned(), reply]);
        hint("x-kde-reply-placeholder-text", text("placeholder"));
    }
    let message = call("Notify")?
        .append3(text("app"), replaces, "lumen")
        .append3(summary, body, actions)
        .append2(hints, -1i32);
    let answer = channel.send_with_reply_and_block(message, WAIT).ok()?;
    let owner = answer.sender()?.to_string();
    Some((answer.read1().ok()?, owner, replyable))
}

/// One line to the connector. One that has gone reads nothing; the loop ends with its input.
fn emit(line: Value) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{line}").and_then(|()| out.flush());
}

struct Notices {
    channel: Channel,
    shown: HashMap<u32, Shown>,
    jobs: HashMap<u64, Job>,
    number: u64,
}

impl Notices {
    fn command(&mut self, line: &str) {
        let Ok(value) = serde_json::from_str::<Value>(line) else {
            return;
        };
        if let Some(show) = value.get("show") {
            self.show(show.clone());
        } else if let Some(sent) = value.get("sent") {
            self.sent(sent);
        } else if let Some(id) = value.get("close") {
            self.close(id);
        }
    }

    /// Its message was read: the notification goes, also from the service's history.
    fn close(&mut self, id: &Value) {
        let now = service(&self.channel);
        let channel = &self.channel;
        self.shown.retain(|number, shown| {
            if &shown.show["id"] != id {
                return true;
            }
            // Only the service that gave the number knows it as this one.
            if now.as_ref() == Some(&shown.owner)
                && let Some(message) = call("CloseNotification")
            {
                let _ = channel.send(message.append1(*number));
            }
            false
        });
        channel.flush();
    }

    fn show(&mut self, show: Value) {
        let now = service(&self.channel);
        let replaces = self
            .shown
            .iter()
            .find(|(_, shown)| shown.show["id"] == show["id"] && now.as_ref() == Some(&shown.owner))
            .map_or(0, |(number, _)| *number);
        let mut nonce = [0u8; 16];
        if std::fs::File::open("/dev/urandom")
            .and_then(|mut file| file.read_exact(&mut nonce))
            .is_err()
        {
            return;
        }
        let Some((number, owner, replyable)) = notify(&self.channel, &show, replaces) else {
            eprintln!("lumen-service chat-notices: the notification service took no notification");
            return;
        };
        self.shown.remove(&replaces);
        self.shown.insert(
            number,
            Shown {
                show,
                owner,
                replyable,
                expired: false,
                nonce,
            },
        );
    }

    fn signal(&mut self, message: &Message) {
        if message.msg_type() != MessageType::Signal
            || message.interface().as_deref() != Some(SERVICE)
            || message.path().as_deref() != Some(PATH)
        {
            return;
        }
        let Some(number) = message.get1::<u32>() else {
            return;
        };
        // A signal sent to this connection by name passes every match rule: its sender counts here.
        let Some(shown) = self
            .shown
            .get(&number)
            .filter(|shown| message.sender().as_deref() == Some(shown.owner.as_str()))
        else {
            return;
        };
        match message.member().as_deref() {
            Some("ActionInvoked") if message.get2::<u32, &str>().1 == Some("default") => {
                emit(json!({"open": {"id": shown.show["id"], "chat": shown.show["chat"]}}));
            }
            Some("NotificationReplied") if shown.replyable => {
                let text = words(message.get2::<u32, &str>().1.unwrap_or_default());
                if text.is_empty() {
                    return;
                }
                let job = Job {
                    chat: shown.show["chat"].clone(),
                    key: key(&shown.nonce, &text),
                    ask: asks(&text),
                    again: false,
                    lost: shown.show["lost"].as_str().unwrap_or_default().to_owned(),
                    text,
                };
                self.number += 1;
                if job.text.chars().count() > TEXT {
                    failed(&job, "long");
                } else {
                    self.carry(self.number, job);
                }
            }
            Some("NotificationClosed") => {
                // 1: expired (the specification's reasons).
                if message.get2::<u32, u32>().1 == Some(1) {
                    if let Some(shown) = self.shown.get_mut(&number) {
                        shown.expired = true;
                    }
                } else {
                    self.shown.remove(&number);
                }
            }
            _ => {}
        }
    }

    fn carry(&mut self, number: u64, job: Job) {
        emit(
            json!({"send": {"n": number, "chat": job.chat, "text": job.text, "key": job.key, "ask_alone": job.ask}}),
        );
        self.jobs.insert(number, job);
    }

    fn sent(&mut self, answer: &Value) {
        let Some(number) = answer["n"].as_u64() else {
            return;
        };
        let Some(mut job) = self.jobs.remove(&number) else {
            return;
        };
        match outcome(answer, job.ask, job.again) {
            Outcome::Sent => {}
            Outcome::Again => {
                job.again = true;
                self.carry(number, job);
            }
            Outcome::Failed(reason) => failed(&job, reason),
        }
    }

    /// The connector ends: an answer still on its way is shown with its words, and no reply field stays up that
    /// nobody would hear: its notification becomes an ordinary one.
    fn end(&mut self) {
        for job in self.jobs.values() {
            let show = json!({"app": "Lumen Server", "title": job.lost, "body": job.text});
            notify(&self.channel, &show, 0);
        }
        let now = service(&self.channel);
        for (number, shown) in &self.shown {
            if !shown.replyable || now.as_ref() != Some(&shown.owner) {
                continue;
            }
            if !shown.expired {
                let mut show = shown.show.clone();
                show["reply"] = Value::Null;
                notify(&self.channel, &show, *number);
            } else if let Some(close) = call("CloseNotification") {
                let _ = self.channel.send(close.append1(*number));
            }
        }
        self.channel.flush();
    }
}

fn failed(job: &Job, reason: &str) {
    emit(json!({"failed": {"chat": job.chat, "text": job.text, "key": job.key, "reason": reason}}));
}

/// Runs until the connector closes the input or the session bus is gone.
pub fn run() -> Result<(), String> {
    // A unit that stops sends TERM to every process in it. This one ends with its input, after it has said what is
    // unsent and taken its reply fields back.
    crate::sys::note_stop();
    let mut channel = Channel::get_private(BusType::Session).map_err(crate::failed)?;
    channel.set_watch_enabled(true);
    let socket = channel.watch().fd;
    // Some services send their signals to everyone, some to the sender alone.
    let rule = format!("type='signal',interface='{SERVICE}',path='{PATH}'");
    let listen = bus("AddMatch").ok_or("no AddMatch message")?.append1(rule);
    channel
        .send_with_reply_and_block(listen, WAIT)
        .map_err(crate::failed)?;

    let (lines, input) = mpsc::channel::<String>();
    let (mut woken, mut wake) = std::io::pipe().map_err(crate::failed)?;
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines() {
            let Ok(line) = line else { break };
            if lines.send(line).is_err() || wake.write_all(b".").is_err() {
                break;
            }
        }
        // The pipe's end wakes the loop, which by then finds the lines at their end too.
        drop(lines);
        drop(wake);
    });

    let mut notices = Notices {
        channel,
        shown: HashMap::new(),
        jobs: HashMap::new(),
        number: 0,
    };
    emit(json!({"ready": true}));
    loop {
        // What came in while a call waited for its answer is queued already and wakes nothing.
        while let Some(message) = notices.channel.pop_message() {
            notices.signal(&message);
        }
        let [line, signal] = crate::sys::wait([woken.as_raw_fd(), socket]);
        if signal && notices.channel.read_write(Some(Duration::ZERO)).is_err() {
            return Ok(());
        }
        if line {
            let _ = woken.read(&mut [0u8; 64]);
            loop {
                match input.try_recv() {
                    Ok(line) => notices.command(&line),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        notices.end();
                        return Ok(());
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_words_go_as_the_server_takes_them_and_one_naming_lumen_goes_with_ask_alone() {
        assert_eq!(words("  Ja,\nbis\tgleich \u{7}\r\n"), "Ja,\nbis\tgleich");
        assert_eq!(words(" \u{0}\u{1b} "), "");
        for asked in [
            "@Lumen wann?",
            "Frag (@LUMEN)!",
            "a@lumen.de",
            "@Lumenkraft",
        ] {
            assert!(asks(asked), "{asked}");
        }
        // A control character the Server drops does not hide the name from this check.
        assert!(asks(&words("@Lu\u{7}men wann?")));
        for plain in ["Lumen, wann?", "@Ben ja", "@ Lumen"] {
            assert!(!asks(plain), "{plain}");
        }
    }

    #[test]
    fn a_key_stands_for_one_answer_under_one_notification() {
        let one = key(&[1; 16], "ok");
        assert_eq!(one, key(&[1; 16], "ok"));
        assert_ne!(one, key(&[1; 16], "ok!"));
        assert_ne!(one, key(&[2; 16], "ok"));
        assert_eq!(
            one.split('-').map(str::len).collect::<Vec<_>>(),
            [8, 4, 4, 4, 12]
        );
    }

    #[test]
    fn an_unclear_try_goes_once_more_and_every_other_outcome_has_its_reason() {
        let status = |status: u64| json!({"n": 1, "status": status});
        let error = |error: &str| json!({"n": 1, "error": error});
        assert_eq!(outcome(&status(200), false, false), Outcome::Sent);
        for unclear in [
            status(0),
            status(408),
            status(429),
            status(503),
            error("offline"),
        ] {
            assert_eq!(outcome(&unclear, false, false), Outcome::Again, "{unclear}");
        }
        for (answer, ask, reason) in [
            (status(0), false, "unsure"),
            (status(502), true, "unsure"),
            (error("offline"), false, "offline"),
            (error("chat_right"), true, "chat_right"),
            (error("revoked"), false, "revoked"),
            (status(401), false, "revoked"),
            (error("changed"), false, "changed"),
            (status(404), false, "gone"),
            (status(403), true, "ask_right"),
            (status(403), false, "refused"),
            (status(422), true, "old_server"),
            (status(422), false, "refused"),
            (error("unavailable"), false, "refused"),
        ] {
            assert_eq!(
                outcome(&answer, ask, true),
                Outcome::Failed(reason),
                "{answer}"
            );
        }
    }
}
