//! Manage BlueZ devices without changing the session's default pairing agent.
use dbus::{
    Path,
    arg::PropMap,
    blocking::{
        Connection,
        stdintf::org_freedesktop_dbus::{ObjectManager, Properties},
    },
};
use serde_json::{Value, json};
use std::{
    env,
    io::{self, BufRead, Write},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

#[path = "bluetooth/pair.rs"]
mod pairing;
type Result<T> = std::result::Result<T, &'static str>;
const TIME: Duration = Duration::from_secs(5);
const ADAPTER: &str = "org.bluez.Adapter1";
const DEVICE: &str = "org.bluez.Device1";

fn problem(e: dbus::Error) -> &'static str {
    match e.name().unwrap_or("") {
        "org.bluez.Error.AuthenticationCanceled" | "org.bluez.Error.Canceled" => "cancelled",
        "org.bluez.Error.AuthenticationRejected" | "org.bluez.Error.Rejected" => "declined",
        "org.bluez.Error.AuthenticationTimeout" | "org.freedesktop.DBus.Error.NoReply" => "timeout",
        "org.bluez.Error.InProgress" => "busy",
        "org.bluez.Error.NotReady" => "off",
        "org.bluez.Error.NotAuthorized" | "org.freedesktop.DBus.Error.AccessDenied" => "denied",
        "org.bluez.Error.DoesNotExist" | "org.freedesktop.DBus.Error.UnknownObject" => "changed",
        "org.freedesktop.DBus.Error.NameHasNoOwner"
        | "org.freedesktop.DBus.Error.ServiceUnknown" => "unavailable",
        _ => "failed",
    }
}
fn field<'a>(props: &'a PropMap, k: &str) -> Option<&'a str> {
    props.get(k)?.0.as_str()
}
fn flag(props: &PropMap, k: &str) -> bool {
    props.get(k).and_then(|v| v.0.as_i64()) == Some(1)
}
fn inventory(c: &Connection, owner: &str) -> Result<Value> {
    let objects = c
        .with_proxy(owner, "/", TIME)
        .get_managed_objects()
        .map_err(problem)?;
    let mut adapters = Vec::new();
    let mut devices = Vec::new();
    for (path, interfaces) in objects {
        if let Some(p) = interfaces.get(ADAPTER)
            && let Some(address) = field(p, "Address")
        {
            adapters.push(json!({"path":path.to_string(),"address":address,"name":field(p,"Alias").unwrap_or(address),"powered":flag(p,"Powered")}));
        }
        if let Some(p) = interfaces.get(DEVICE)
            && let (Some(address), Some(adapter)) = (field(p, "Address"), field(p, "Adapter"))
        {
            let audio = field(p, "Icon").is_some_and(|s| s.starts_with("audio"))
                || p.get("UUIDs")
                    .and_then(|v| v.0.as_iter())
                    .is_some_and(|mut uuids| {
                        uuids.any(|u| {
                            u.as_str().is_some_and(|s| {
                                ["0000110a-", "0000110b-", "0000111e-", "00001108-"]
                                    .iter()
                                    .any(|prefix| s.starts_with(prefix))
                            })
                        })
                    });
            let battery = interfaces
                .get("org.bluez.Battery1")
                .and_then(|b| b.get("Percentage"))
                .and_then(|v| v.0.as_u64());
            devices.push(json!({"path":path.to_string(),"adapter":adapter,"address":address,"name":field(p,"Alias").unwrap_or(address),
                               "audio":audio,"battery":battery,"paired":flag(p,"Paired"),"connected":flag(p,"Connected"),"blocked":flag(p,"Blocked")}));
        }
    }
    for rows in [&mut adapters, &mut devices] {
        rows.sort_by(|a, b| a["path"].as_str().cmp(&b["path"].as_str()));
    }
    Ok(json!({"owner":owner,"adapters":adapters,"devices":devices}))
}
fn emit(value: Value) -> Result<()> {
    let mut stdout = io::stdout().lock();
    writeln!(stdout, "{value}")
        .and_then(|_| stdout.flush())
        .map_err(|_| "cancelled")
}
fn commands() -> Receiver<Value> {
    let (tx, rx) = mpsc::sync_channel(4);
    thread::spawn(move || {
        for line in io::stdin()
            .lock()
            .lines()
            .map_while(std::result::Result::ok)
        {
            if line.len() > 512 {
                break;
            }
            if let Ok(v) = serde_json::from_str(&line)
                && tx.send(v).is_err()
            {
                break;
            }
        }
    });
    rx
}
fn discovery(c: &Connection, owner: &str, path: &str) -> Result<()> {
    let adapter = c.with_proxy(owner, path, TIME);
    let input = commands();
    let _: () = adapter
        .method_call(ADAPTER, "StartDiscovery", ())
        .map_err(problem)?;
    let started = emit(json!({"event":"searching"}));
    if started.is_ok() {
        let _ = input.recv_timeout(Duration::from_secs(25));
    }
    let _: () = adapter
        .method_call(ADAPTER, "StopDiscovery", ())
        .map_err(problem)?;
    started
}
fn run(args: &[String]) -> Result<Value> {
    let c = Connection::new_system().map_err(problem)?;
    let (owner,): (String,) = c
        .with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", TIME)
        .method_call("org.freedesktop.DBus", "GetNameOwner", ("org.bluez",))
        .map_err(problem)?;
    let before = inventory(&c, &owner)?;
    if args == ["--list"] {
        return Ok(before);
    }
    let [op, expected, apath, aaddr, tail @ ..] = args else {
        return Err("invalid");
    };
    if expected != &owner {
        return Err("changed");
    }
    let adapter = before["adapters"]
        .as_array()
        .and_then(|r| {
            r.iter()
                .find(|r| r["path"] == **apath && r["address"] == **aaddr)
        })
        .ok_or("changed")?;
    let proxy = c.with_proxy(owner.as_str(), apath.as_str(), TIME);
    let powered = adapter["powered"] == true;
    match (op.as_str(), tail) {
        ("on" | "off", []) => {
            proxy.set(ADAPTER, "Powered", op == "on").map_err(problem)?;
        }
        _ if !powered && op != "forget" => return Err("off"),
        ("scan", []) => discovery(&c, &owner, apath)?,
        (action, [path, addr]) => {
            let d = before["devices"]
                .as_array()
                .and_then(|r| {
                    r.iter().find(|r| {
                        r["path"] == **path && r["address"] == **addr && r["adapter"] == **apath
                    })
                })
                .ok_or("changed")?;
            let target = c.with_proxy(owner.as_str(), path.as_str(), Duration::from_secs(25));
            match action {
                "pair" if d["paired"] == false && d["blocked"] == false => {
                    pairing::pair(&c, &owner, path)?
                }
                "connect" if d["paired"] == true && d["blocked"] == false => {
                    let _: () = target.method_call(DEVICE, "Connect", ()).map_err(problem)?;
                }
                "disconnect" if d["connected"] == true => {
                    let _: () = target
                        .method_call(DEVICE, "Disconnect", ())
                        .map_err(problem)?;
                }
                "forget" if d["paired"] == true => {
                    let _: () = proxy
                        .method_call(
                            ADAPTER,
                            "RemoveDevice",
                            (Path::new(path.as_str()).map_err(|_| "invalid")?,),
                        )
                        .map_err(problem)?;
                }
                _ => return Err("changed"),
            }
        }
        _ => return Err("invalid"),
    }
    let until = Instant::now() + Duration::from_secs(2);
    loop {
        let after = inventory(&c, &owner)?;
        let row = after["devices"].as_array().and_then(|r| {
            r.iter()
                .find(|r| r["path"].as_str() == tail.first().map(String::as_str))
        });
        let a = after["adapters"]
            .as_array()
            .and_then(|r| {
                r.iter()
                    .find(|r| r["path"] == **apath && r["address"] == **aaddr)
            })
            .ok_or("changed")?;
        let matched = match op.as_str() {
            "scan" => true,
            "on" | "off" => a["powered"] == (op == "on"),
            "forget" => row.is_none() || row.is_some_and(|d| d["paired"] == false),
            "pair" => row.is_some_and(|d| d["paired"] == true),
            _ => row.is_some_and(|d| d["connected"] == (op == "connect")),
        };
        if matched {
            return Ok(after);
        }
        if Instant::now() >= until {
            return Err("changed");
        }
        thread::sleep(Duration::from_millis(80));
    }
}
fn main() {
    let _ = emit(
        run(&env::args().skip(1).collect::<Vec<_>>())
            .unwrap_or_else(|error| json!({"error":error})),
    );
}
