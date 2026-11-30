//! Inspect pointing devices and change one supported KWin input property at a time.
use dbus::{
    arg::{PropMap, prop_cast},
    blocking::{
        Connection, Proxy,
        stdintf::org_freedesktop_dbus::{Properties, RequestNameReply},
    },
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    env,
    io::{self, Read},
    time::Duration,
};

const ROOT: &str = "/org/kde/KWin/InputDevice";
const MANAGER: &str = "org.kde.KWin.InputDeviceManager";
const DEVICE: &str = "org.kde.KWin.InputDevice";
const TIMEOUT: Duration = Duration::from_secs(2);
type Result<T> = std::result::Result<T, &'static str>;

const SWITCHES: [(&str, &str); 4] = [
    ("leftHanded", "supportsLeftHanded"),
    ("naturalScroll", "supportsNaturalScroll"),
    ("disableWhileTyping", "supportsDisableWhileTyping"),
    ("middleEmulation", "supportsMiddleEmulation"),
];

// KWin selects each of these mutually exclusive modes by enabling its property.
struct Method {
    key: &'static str,
    touchpad_only: bool,
    options: [(&'static str, &'static str); 2],
}
const METHODS: &[Method] = &[
    Method {
        key: "accelerationProfile",
        touchpad_only: false,
        options: [
            (
                "pointerAccelerationProfileFlat",
                "supportsPointerAccelerationProfileFlat",
            ),
            (
                "pointerAccelerationProfileAdaptive",
                "supportsPointerAccelerationProfileAdaptive",
            ),
        ],
    },
    Method {
        key: "scrollMethod",
        touchpad_only: true,
        options: [
            ("scrollTwoFinger", "supportsScrollTwoFinger"),
            ("scrollEdge", "supportsScrollEdge"),
        ],
    },
    Method {
        key: "clickMethod",
        touchpad_only: true,
        options: [
            ("clickMethodAreas", "supportsClickMethodAreas"),
            ("clickMethodClickfinger", "supportsClickMethodClickfinger"),
        ],
    },
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    owner: String,
    id: String,
    identity: String,
    property: String,
    before: Value,
    value: Value,
}

fn device_id(id: &str) -> bool {
    id.strip_prefix("event").is_some_and(|number| {
        !number.is_empty() && number.len() <= 10 && number.bytes().all(|b| b.is_ascii_digit())
    })
}

fn flag(properties: &PropMap, name: &str) -> bool {
    prop_cast::<bool>(properties, name) == Some(&true)
}

fn describe(id: &str, p: &PropMap) -> Result<Option<Value>> {
    let touchpad = flag(p, "touchpad");
    if !flag(p, "pointer") && !touchpad {
        return Ok(None);
    }
    if prop_cast::<String>(p, "sysName").map(String::as_str) != Some(id) {
        return Err("changed");
    }
    let name = prop_cast::<String>(p, "name").ok_or("read")?;
    let identity = json!([
        id,
        name,
        prop_cast::<u32>(p, "vendor"),
        prop_cast::<u32>(p, "product"),
        prop_cast::<String>(p, "deviceGroupId"),
        touchpad
    ]);
    let token: String = Sha256::digest(identity.to_string())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let mut values = Map::new();
    for (key, capability) in SWITCHES {
        if flag(p, capability)
            && (key != "disableWhileTyping" || touchpad)
            && let Some(value) = prop_cast::<bool>(p, key)
        {
            values.insert(key.into(), json!(value));
        }
    }
    let fingers = prop_cast::<i32>(p, "tapFingerCount").copied().unwrap_or(0);
    if touchpad && fingers > 0 {
        for key in ["tapToClick", "tapAndDrag", "tapDragLock"] {
            if let Some(value) = prop_cast::<bool>(p, key) {
                values.insert(key.into(), json!(value));
            }
        }
        if fingers >= 3
            && flag(p, "supportsLmrTapButtonMap")
            && let Some(value) = prop_cast::<bool>(p, "lmrTapButtonMap")
        {
            values.insert("lmrTapButtonMap".into(), json!(value));
        }
    }
    for method in METHODS {
        if (!method.touchpad_only || touchpad)
            && method
                .options
                .iter()
                .all(|(key, cap)| flag(p, cap) && prop_cast::<bool>(p, key).is_some())
        {
            // An inactive pair can mean a different method selected outside Lumen.
            let active = method.options.iter().find(|(key, _)| flag(p, key));
            values.insert(method.key.into(), json!(active.map(|(key, _)| *key)));
        }
    }
    if flag(p, "supportsPointerAcceleration")
        && let Some(v) = prop_cast::<f64>(p, "pointerAcceleration")
            .copied()
            .filter(|v| (-1.0..=1.0).contains(v))
    {
        values.insert("pointerAcceleration".into(), json!(v));
    }
    Ok(Some(
        json!({"id":id, "identity":token, "name":name, "touchpad":touchpad, "values":values}),
    ))
}

struct Session {
    bus: Connection,
    owner: String,
}
impl Session {
    fn open() -> Result<Self> {
        let bus = Connection::new_session().map_err(|_| "unavailable")?;
        let (owner,): (String,) = bus
            .with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", TIMEOUT)
            .method_call("org.freedesktop.DBus", "GetNameOwner", ("org.kde.KWin",))
            .map_err(|_| "unavailable")?;
        Ok(Self { bus, owner })
    }
    fn proxy(&self, id: &str) -> Result<Proxy<'_, &Connection>> {
        if !device_id(id) {
            return Err("invalid");
        }
        Ok(self
            .bus
            .with_proxy(&*self.owner, format!("{ROOT}/{id}"), TIMEOUT))
    }
    fn ids(&self) -> Result<Vec<String>> {
        let manager = self.bus.with_proxy(&*self.owner, ROOT, TIMEOUT);
        let (ids,): (Vec<String>,) = match manager.method_call(MANAGER, "ListPointers", ()) {
            Err(e) if e.name() == Some("org.freedesktop.DBus.Error.UnknownMethod") => (manager
                .get(MANAGER, "devicesSysNames")
                .map_err(|_| "unavailable")?,),
            result => result.map_err(|_| "unavailable")?,
        };
        Ok(ids)
    }
    fn read(&self, id: &str) -> Result<Option<Value>> {
        let p = match self.proxy(id)?.get_all(DEVICE) {
            Ok(map) => map,
            Err(e)
                if matches!(
                    e.name(),
                    Some(
                        "org.freedesktop.DBus.Error.UnknownObject"
                            | "org.freedesktop.DBus.Error.UnknownInterface"
                    )
                ) =>
            {
                return Ok(None);
            }
            Err(_) => return Err("read"),
        };
        describe(id, &p)
    }
    fn list(&self) -> Result<Value> {
        let mut rows = vec![];
        for id in self.ids()? {
            if let Some(row) = self.read(&id)? {
                rows.push(row);
            }
        }
        rows.sort_by_cached_key(|r| {
            (
                r["name"].as_str().unwrap_or("").to_lowercase(),
                r["id"].to_string(),
            )
        });
        Ok(json!({"owner":self.owner,"devices":rows}))
    }
    fn change(&self, req: Change) -> Result<Value> {
        if req.owner != self.owner {
            return Err("changed");
        }
        if self
            .bus
            .request_name("org.lumen.PointerSettingsWrite", false, false, true)
            .map_err(|_| "unavailable")?
            != RequestNameReply::PrimaryOwner
        {
            return Err("busy");
        }
        let read = || -> Result<Value> {
            let row = self.read(&req.id)?.ok_or("changed")?;
            if row["identity"].as_str() != Some(&req.identity) {
                return Err("changed");
            }
            row["values"]
                .get(&req.property)
                .cloned()
                .ok_or("unsupported")
        };
        let old = read()?;
        if !matches_value(&old, &req.before) {
            return Err("changed");
        }
        let device = self.proxy(&req.id)?;
        let key = req.property.as_str();
        if let Some(method) = METHODS.iter().find(|m| m.key == key) {
            let (property, _) = method
                .options
                .iter()
                .find(|(option, _)| req.value.as_str() == Some(*option))
                .ok_or("invalid")?;
            device.set(DEVICE, property, true).map_err(|_| "write")?;
        } else if old.is_boolean() {
            let value = req.value.as_bool().ok_or("invalid")?;
            device.set(DEVICE, key, value).map_err(|_| "write")?;
        } else {
            let value = req
                .value
                .as_f64()
                .filter(|v| (-1.0..=1.0).contains(v))
                .ok_or("invalid")?;
            device.set(DEVICE, key, value).map_err(|_| "write")?;
        }
        if !matches_value(&read()?, &req.value) {
            return Err("unconfirmed");
        }
        Ok(json!({"ok":true}))
    }
}

fn matches_value(a: &Value, b: &Value) -> bool {
    match (a.as_f64(), b.as_f64()) {
        (Some(x), Some(y)) => (x - y).abs() < 1e-9,
        _ => a == b,
    }
}
fn run() -> Result<Value> {
    let args: Vec<_> = env::args().skip(1).collect();
    match args.as_slice() {
        [action] if action == "--list" => Session::open()?.list(),
        [action] if action == "--set" => {
            let mut body = vec![];
            io::stdin()
                .take(4097)
                .read_to_end(&mut body)
                .map_err(|_| "invalid")?;
            if body.len() > 4096 {
                return Err("invalid");
            }
            let req = serde_json::from_slice(&body).map_err(|_| "invalid")?;
            Session::open()?.change(req)
        }
        _ => Err("invalid"),
    }
}
fn main() {
    println!("{}", run().unwrap_or_else(|error| json!({"error":error})));
}
