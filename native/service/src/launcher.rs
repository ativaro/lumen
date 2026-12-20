//! The number on an app's icon in the task manager and the launcher: `launcher.count` tells the session's
//! `com.canonical.Unity.LauncherEntry` (Plasma's task manager draws it, with no help of Lumen's) how many things wait
//! for the person in one Lumen app. The connection to the session bus stays open for as long as the service runs,
//! because the task manager drops a count when the program that sent it leaves the bus. Without a session bus
//! nothing happens, and the answer says so.
//!
//! `launcher.count` carries `app`, the desktop entry of one Lumen app (`lumen-chat`), and `count`; it answers
//! `{"sent": true|false}`, or `{"failed":"unusable"}` for a request it cannot read. A count of 0 takes the number away.

use std::cell::RefCell;
use std::collections::HashMap;
use std::time::Duration;

use dbus::Message;
use dbus::arg::{RefArg, Variant};
use dbus::channel::{BusType, Channel};
use serde_json::{Map, Value, json};

/// The entry's object: the name of the program does not matter to the task manager, the interface does.
const PATH: &str = "/com/canonical/unity/launcherentry/1";
const INTERFACE: &str = "com.canonical.Unity.LauncherEntry";

thread_local! {
    static BUS: RefCell<Option<Channel>> = const { RefCell::new(None) };
}

/// The desktop entry of a Lumen app: `lumen-` and what an entry's name is made of, nothing else.
fn app(request: &Map<String, Value>) -> Option<&str> {
    let app = request.get("app")?.as_str()?;
    (app.len() > 6
        && app.len() <= 64
        && app.starts_with("lumen-")
        && app
            .bytes()
            .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'-')))
    .then_some(app)
}

/// `Update("application://<app>.desktop", {count, count-visible})`.
fn update(app: &str, count: i64) -> Option<Message> {
    let mut properties: HashMap<String, Variant<Box<dyn RefArg>>> = HashMap::new();
    properties.insert("count".into(), Variant(Box::new(count)));
    properties.insert("count-visible".into(), Variant(Box::new(count > 0)));
    Message::new_signal(PATH, INTERFACE, "Update")
        .ok()
        .map(|signal| signal.append2(format!("application://{app}.desktop"), properties))
}

fn send(message: Message) -> bool {
    BUS.with_borrow_mut(|bus| {
        if bus.as_ref().is_some_and(|channel| !channel.is_connected()) {
            *bus = None;
        }
        if bus.is_none() {
            *bus = Channel::get_private(BusType::Session).ok();
        }
        let Some(channel) = bus.as_ref() else {
            return false;
        };
        // What the bus says to this connection (its name, a ping) is of no use; read it away so nothing piles up.
        let _ = channel.read_write(Some(Duration::ZERO));
        while channel.pop_message().is_some() {}
        let sent = channel.send(message).is_ok();
        channel.flush();
        if !sent {
            *bus = None;
        }
        sent
    })
}

/// `launcher.count`.
pub fn serve(request: &Map<String, Value>) -> Value {
    let message = app(request)
        .zip(request.get("count").and_then(Value::as_u64))
        .and_then(|(app, count)| update(app, i64::try_from(count).ok()?));
    match message {
        Some(message) => json!({"sent": send(message)}),
        None => json!({"failed": "unusable"}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request(value: Value) -> Map<String, Value> {
        value.as_object().unwrap().clone()
    }

    /// What a task manager reads from the signal: the entry it names and the two properties it takes.
    fn read(message: &Message) -> (String, i64, bool) {
        let (uri, properties): (String, HashMap<String, Variant<Box<dyn RefArg>>>) =
            message.read2().unwrap();
        (
            uri,
            properties["count"].0.as_i64().unwrap(),
            properties["count-visible"].0.as_i64().unwrap() == 1,
        )
    }

    #[test]
    fn the_signal_names_the_entry_and_shows_a_count_above_zero() {
        let message = update("lumen-chat", 3).unwrap();
        assert_eq!(&*message.interface().unwrap(), INTERFACE);
        assert_eq!(&*message.member().unwrap(), "Update");
        assert_eq!(&*message.path().unwrap(), PATH);
        assert_eq!(message.msg_type(), dbus::MessageType::Signal);
        assert_eq!(
            read(&message),
            ("application://lumen-chat.desktop".into(), 3, true)
        );
        // Nothing waits: the number goes away.
        assert_eq!(
            read(&update("lumen-chat", 0).unwrap()),
            ("application://lumen-chat.desktop".into(), 0, false)
        );
    }

    #[test]
    fn only_the_entry_of_a_lumen_app_and_a_count_are_taken() {
        let ask = |value| serve(&request(value));
        for bad in [
            json!({}),
            json!({"app": "lumen-chat"}),
            json!({"count": 1}),
            json!({"app": "lumen-chat", "count": -1}),
            json!({"app": "lumen-chat", "count": "1"}),
            json!({"app": "lumen-chat", "count": u64::MAX}),
            json!({"app": "firefox", "count": 1}),
            json!({"app": "lumen-", "count": 1}),
            json!({"app": "lumen-Chat", "count": 1}),
            json!({"app": "lumen-chat.desktop", "count": 1}),
            json!({"app": "lumen-chat/../x", "count": 1}),
            json!({"app": format!("lumen-{}", "a".repeat(60)), "count": 1}),
            json!({"app": 7, "count": 1}),
        ] {
            assert_eq!(ask(bad.clone()), json!({"failed": "unusable"}), "{bad}");
        }
    }
}
