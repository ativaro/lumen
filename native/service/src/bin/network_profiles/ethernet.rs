//! Select and activate a saved Ethernet profile on the adapter the user confirmed.
use super::{Result, ip_settings::SettingsMap, profile_lock, uuid};
use dbus::{
    Path,
    arg::PropMap,
    blocking::{Connection, Proxy, stdintf::org_freedesktop_dbus::Properties},
};
use serde_json::{Value, json};
use std::{
    thread,
    time::{Duration, Instant},
};

const NM: &str = "org.freedesktop.NetworkManager";
const ROOT: &str = "/org/freedesktop/NetworkManager";
const SETTINGS: &str = "org.freedesktop.NetworkManager.Settings";
const PROFILE: &str = "org.freedesktop.NetworkManager.Settings.Connection";
const DEVICE: &str = "org.freedesktop.NetworkManager.Device";
const ACTIVE: &str = "org.freedesktop.NetworkManager.Connection.Active";

fn error(err: dbus::Error) -> &'static str {
    match err.name().unwrap_or("") {
        "org.freedesktop.NetworkManager.Settings.InvalidConnection"
        | "org.freedesktop.DBus.Error.UnknownObject" => "missing",
        "org.freedesktop.NetworkManager.UnknownDevice" => "adapter",
        "org.freedesktop.NetworkManager.PermissionDenied"
        | "org.freedesktop.NetworkManager.Settings.PermissionDenied"
        | "org.freedesktop.DBus.Error.AccessDenied"
        | "org.freedesktop.DBus.Error.AuthFailed" => "denied",
        "org.freedesktop.DBus.Error.ServiceUnknown"
        | "org.freedesktop.DBus.Error.NameHasNoOwner"
        | "org.freedesktop.DBus.Error.Disconnected" => "unavailable",
        "org.freedesktop.DBus.Error.NoReply" | "org.freedesktop.DBus.Error.Timeout" => "timeout",
        _ => "activation",
    }
}

struct Manager {
    bus: Connection,
    owner: String,
    deadline: Instant,
}

impl Manager {
    fn open(timeout: Duration) -> Result<Self> {
        let deadline = Instant::now() + timeout;
        let bus = Connection::new_system().map_err(|_| "unavailable")?;
        let (owner,): (String,) = bus
            .with_proxy(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                Duration::from_secs(3),
            )
            .method_call("org.freedesktop.DBus", "GetNameOwner", (NM,))
            .map_err(error)?;
        Ok(Self {
            bus,
            owner,
            deadline,
        })
    }

    fn proxy<'a>(&'a self, path: impl Into<Path<'a>>) -> Result<Proxy<'a, &'a Connection>> {
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("timeout");
        }
        Ok(self
            .bus
            .with_proxy(&*self.owner, path, remaining.min(Duration::from_secs(5))))
    }

    fn profile(&self, id: &str) -> Result<Path<'static>> {
        let (path,): (Path<'static>,) = self
            .proxy("/org/freedesktop/NetworkManager/Settings")?
            .method_call(SETTINGS, "GetConnectionByUuid", (id,))
            .map_err(error)?;
        let (settings,): (SettingsMap,) = self
            .proxy(&path)?
            .method_call(PROFILE, "GetSettings", ())
            .map_err(error)?;
        let group = settings.get("connection").ok_or("invalid")?;
        if text(group, "type")? != "802-3-ethernet" {
            return Err("unsupported");
        }
        Ok(path)
    }

    fn candidate(&self, path: &Path<'_>, profile: &Path<'_>) -> Result<Option<Adapter>> {
        let props = self.proxy(path)?.get_all(DEVICE).map_err(error)?;
        if !compatible(&props, profile)? {
            return Ok(None);
        }
        let name = text(&props, "Interface")?.to_owned();
        let active =
            Path::new(text(&props, "ActiveConnection")?.to_owned()).map_err(|_| "invalid")?;
        let (active_id, active_name) = if active == "/" {
            (String::new(), String::new())
        } else {
            let connection = self.proxy(&active)?.get_all(ACTIVE).map_err(error)?;
            (
                text(&connection, "Uuid")?.to_owned(),
                text(&connection, "Id")?.to_owned(),
            )
        };
        Ok(Some(Adapter {
            name,
            active,
            active_id,
            active_name,
        }))
    }

    fn already_active(&self, profile: &Path<'_>) -> Result<bool> {
        let active: Vec<Path<'static>> = self
            .proxy(ROOT)?
            .get(NM, "ActiveConnections")
            .map_err(error)?;
        for conn in active {
            let saved: Path = self
                .proxy(&conn)?
                .get(ACTIVE, "Connection")
                .map_err(error)?;
            if &saved == profile {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

struct Adapter {
    name: String,
    active: Path<'static>,
    active_id: String,
    active_name: String,
}

fn text<'a>(props: &'a PropMap, key: &str) -> Result<&'a str> {
    props.get(key).and_then(|v| v.0.as_str()).ok_or("invalid")
}

fn compatible(props: &PropMap, profile: &Path<'_>) -> Result<bool> {
    let number = |key: &str| props.get(key).and_then(|v| v.0.as_u64()).ok_or("invalid");
    // NetworkManager includes bridge, veth, Wi-Fi and other device kinds in GetDevices.
    // Offer only managed Ethernet devices which are stably disconnected or activated.
    if number("DeviceType")? != 1
        || number("Managed")? != 1
        || !matches!(number("State")?, 30 | 100)
    {
        return Ok(false);
    }
    let mut paths = props
        .get("AvailableConnections")
        .and_then(|v| v.0.as_iter())
        .ok_or("invalid")?;
    Ok(paths.any(|p| p.as_str() == Some(profile.as_ref())))
}

pub fn devices(id: &str) -> Result<Value> {
    let nm = Manager::open(Duration::from_secs(6))?;
    let profile = nm.profile(id)?;
    let (paths,): (Vec<Path<'static>>,) = nm
        .proxy(ROOT)?
        .method_call(NM, "GetDevices", ())
        .map_err(error)?;
    let mut adapters = Vec::new();
    for path in paths {
        match nm.candidate(&path, &profile) {
            Ok(Some(adapter)) => adapters.push(adapter),
            Ok(None) | Err("missing") => (), // A hot-unplug can finish during this enumeration.
            Err(cause) => return Err(cause),
        }
    }
    adapters.sort_by(|a, b| a.name.cmp(&b.name));
    let devices: Vec<_> = adapters
        .into_iter()
        .map(|adapter| {
            json!({
                "id": adapter.name,
                "name": adapter.name,
                "active_id": adapter.active_id,
                "active_name": adapter.active_name,
            })
        })
        .collect();
    Ok(json!({"devices":devices}))
}

pub fn connect(id: &str, device: &str, expected: &str) -> Result<Value> {
    if device.is_empty()
        || device.len() >= 16
        || device.contains('/')
        || device.chars().any(char::is_control)
        || (!expected.is_empty() && !uuid(expected))
    {
        return Err("invalid");
    }
    // Two Lumen confirmations from the same login cannot both replace the same connection.
    let _lock = profile_lock("lumen-ethernet-activation.lock")?;
    let nm = Manager::open(Duration::from_secs(38))?;
    let profile = nm.profile(id)?;
    let (path,): (Path<'static>,) = nm
        .proxy(ROOT)?
        .method_call(NM, "GetDeviceByIpIface", (device,))
        .map_err(error)?;
    let adapter = nm.candidate(&path, &profile)?.ok_or("adapter")?;
    if adapter.name != device {
        return Err("adapter");
    }
    if !adapter.active_id.eq_ignore_ascii_case(expected) || nm.already_active(&profile)? {
        return Err("changed");
    }
    // ActivateConnection has no compare-and-swap parameter. Recheck the exact
    // active *object* after other reads and bind activation to both exact paths.
    let latest: Path = nm
        .proxy(&path)?
        .get(DEVICE, "ActiveConnection")
        .map_err(error)?;
    if latest != adapter.active {
        return Err("changed");
    }
    let (new_active,): (Path<'static>,) = nm
        .proxy(ROOT)?
        .method_call(NM, "ActivateConnection", (&profile, &path, Path::from("/")))
        .map_err(error)?;
    loop {
        let state: u32 =
            nm.proxy(&new_active)?
                .get(ACTIVE, "State")
                .map_err(|e| match error(e) {
                    "missing" => "activation",
                    other => other,
                })?;
        match state {
            2 => {
                let current: Path = nm
                    .proxy(&path)?
                    .get(DEVICE, "ActiveConnection")
                    .map_err(error)?;
                return if current == new_active {
                    Ok(json!({"connected":id}))
                } else {
                    Err("changed")
                };
            }
            0 | 1 => thread::sleep(Duration::from_millis(200)),
            _ => return Err("activation"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::creation::property;

    #[test]
    fn target_must_be_compatible_managed_ethernet_in_a_stable_state() {
        let desired = Path::from("/profiles/target");
        let mut props = PropMap::from([
            ("DeviceType".into(), property(1u32)),
            ("Managed".into(), property(true)),
            ("State".into(), property(30u32)),
            (
                "AvailableConnections".into(),
                property(vec![desired.clone()]),
            ),
        ]);
        assert_eq!(compatible(&props, &desired), Ok(true));
        assert_eq!(
            compatible(&props, &Path::from("/profiles/other")),
            Ok(false)
        );
        for state in [10, 20, 40, 110] {
            props.insert("State".into(), property(state as u32));
            assert_eq!(compatible(&props, &desired), Ok(false));
        }
        props.insert("State".into(), property(100u32));
        assert_eq!(compatible(&props, &desired), Ok(true));
        props.insert("Managed".into(), property(false));
        assert_eq!(compatible(&props, &desired), Ok(false));
        props.insert("Managed".into(), property(true));
        props.insert("DeviceType".into(), property(2u32));
        assert_eq!(compatible(&props, &desired), Ok(false));
    }
}
