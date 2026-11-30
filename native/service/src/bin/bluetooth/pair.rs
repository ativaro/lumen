use super::{DEVICE, Result, TIME, commands, emit, problem};
use dbus::{Message, MessageType, Path, blocking::Connection};
use serde_json::{Value, json};
use std::{
    sync::mpsc::TryRecvError,
    time::{Duration, Instant},
};

const AGENT: &str = "/org/lumen/Bluetooth/Pairing";
const IFACE: &str = "org.bluez.Agent1";
struct Prompt {
    message: Message,
    kind: &'static str,
}
fn send(c: &Connection, msg: Message) -> Result<()> {
    c.channel().send(msg).map(|_| ()).map_err(|_| "unavailable")
}
fn reject(c: &Connection, m: &Message) -> Result<()> {
    send(
        c,
        m.error(
            &"org.bluez.Error.Rejected".into(),
            c"Pairing request declined",
        ),
    )
}
fn respond(c: &Connection, p: Prompt, answer: &Value) -> Result<()> {
    if answer["accept"] != true {
        reject(c, &p.message)?;
        return Err("declined");
    }
    let reply = p.message.method_return();
    let reply = match p.kind {
        "pin" => match answer["value"].as_str() {
            Some(s) if !s.is_empty() && s.len() <= 16 && !s.chars().any(char::is_control) => {
                reply.append1(s)
            }
            _ => {
                reject(c, &p.message)?;
                return Err("invalid");
            }
        },
        "passkey" => match answer["value"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 6 && s.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|s| s.parse::<u32>().ok())
        {
            Some(v) => reply.append1(v),
            None => {
                reject(c, &p.message)?;
                return Err("invalid");
            }
        },
        _ => reply,
    };
    send(c, reply)
}
fn process(c: &Connection, owner: &str, path: &str, serial: u32) -> Result<()> {
    let input = commands();
    let deadline = Instant::now() + Duration::from_secs(85);
    let mut pending: Option<Prompt> = None;
    while Instant::now() < deadline {
        match input.try_recv() {
            Ok(v) if v["cancel"] == true => return Err("cancelled"),
            Ok(v) => {
                if let Some(p) = pending.take() {
                    if v["request"].as_u64() != p.message.get_serial().map(u64::from) {
                        reject(c, &p.message)?;
                        return Err("changed");
                    }
                    respond(c, p, &v)?;
                }
            }
            Err(TryRecvError::Disconnected) => return Err("cancelled"),
            Err(TryRecvError::Empty) => (),
        }
        let Some(mut msg) = c
            .channel()
            .blocking_pop_message(Duration::from_millis(60))
            .map_err(problem)?
        else {
            continue;
        };
        if msg.get_reply_serial() == Some(serial) {
            if msg.sender().as_deref() != Some(owner) {
                if msg.sender().as_deref() == Some("org.freedesktop.DBus") {
                    return Err("changed");
                }
                continue;
            }
            msg.as_result().map_err(problem)?;
            return Ok(());
        }
        if msg.msg_type() != MessageType::MethodCall {
            continue;
        }
        if msg.sender().as_deref() != Some(owner)
            || msg.path().as_deref() != Some(AGENT)
            || msg.interface().as_deref() != Some(IFACE)
        {
            reject(c, &msg)?;
            continue;
        }
        let method = msg.member().map(|m| m.to_string()).unwrap_or_default();
        if method == "Release" || method == "Cancel" {
            if let Some(p) = pending.take() {
                reject(c, &p.message)?;
            }
            send(c, msg.method_return())?;
            if method == "Release" {
                return Err("cancelled");
            }
            emit(json!({"event":"clear"}))?;
            continue;
        }
        if msg.get1::<Path>().as_deref() != Some(path) || pending.is_some() {
            reject(c, &msg)?;
            continue;
        }
        let (kind, value) = match method.as_str() {
            "RequestPinCode" => ("pin", Value::Null),
            "RequestPasskey" => ("passkey", Value::Null),
            "RequestConfirmation" => (
                "compare",
                json!(msg.read2::<Path, u32>().map_err(|_| "invalid")?.1),
            ),
            "RequestAuthorization" => ("allow", Value::Null),
            "DisplayPinCode" => (
                "display",
                json!(msg.read2::<Path, String>().map_err(|_| "invalid")?.1),
            ),
            "DisplayPasskey" => (
                "display",
                json!(format!(
                    "{:06}",
                    msg.read3::<Path, u32, u16>().map_err(|_| "invalid")?.1
                )),
            ),
            // Service authorization is separate from bonding. Never grant a service implicitly.
            _ => {
                reject(c, &msg)?;
                continue;
            }
        };
        emit(json!({"event":"prompt","kind":kind,"value":value,"request":msg.get_serial()}))?;
        if kind == "display" {
            send(c, msg.method_return())?;
        } else {
            pending = Some(Prompt { message: msg, kind });
        }
    }
    Err("timeout")
}
pub(super) fn pair(c: &Connection, owner: &str, path: &str) -> Result<()> {
    let manager = c.with_proxy(owner, "/org/bluez", TIME);
    let agent = Path::new(AGENT).unwrap();
    let _: () = manager
        .method_call(
            "org.bluez.AgentManager1",
            "RegisterAgent",
            (agent.clone(), "KeyboardDisplay"),
        )
        .map_err(problem)?;
    let msg = Message::new_method_call(owner, path, DEVICE, "Pair").map_err(|_| "invalid")?;
    let serial = c.channel().send(msg).map_err(|_| "unavailable")?;
    let result = process(c, owner, path, serial);
    if matches!(
        result,
        Err("cancelled" | "timeout" | "declined" | "invalid")
    ) {
        let _: std::result::Result<(), _> =
            c.with_proxy(owner, path, TIME)
                .method_call(DEVICE, "CancelPairing", ());
    }
    let _: std::result::Result<(), _> =
        manager.method_call("org.bluez.AgentManager1", "UnregisterAgent", (agent,));
    result
}
