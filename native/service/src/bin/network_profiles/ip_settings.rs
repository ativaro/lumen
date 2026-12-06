//! Read and update a saved IP profile with NetworkManager’s atomic version check.
use super::Result;
use dbus::{
    Path as ObjectPath,
    arg::{PropMap, RefArg, Variant},
    blocking::{Connection, stdintf::org_freedesktop_dbus::Properties},
};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    io::{self, Read},
    path::Path,
    time::Duration,
};

const NM: &str = "org.freedesktop.NetworkManager";
const SETTINGS: &str = "org.freedesktop.NetworkManager.Settings";
const PROFILE: &str = "org.freedesktop.NetworkManager.Settings.Connection";
pub(super) type SettingsMap = HashMap<String, PropMap>;

pub(super) fn failure(e: dbus::Error) -> &'static str {
    match e.name().unwrap_or("") {
        "org.freedesktop.NetworkManager.Settings.VersionIdMismatch" => "changed",
        "org.freedesktop.DBus.Error.UnknownObject"
        | "org.freedesktop.NetworkManager.Settings.InvalidConnection" => "missing",
        "org.freedesktop.NetworkManager.Settings.PermissionDenied"
        | "org.freedesktop.NetworkManager.PermissionDenied"
        | "org.freedesktop.DBus.Error.AuthFailed"
        | "org.freedesktop.DBus.Error.AccessDenied" => "denied",
        "org.freedesktop.DBus.Error.ServiceUnknown"
        | "org.freedesktop.DBus.Error.NameHasNoOwner"
        | "org.freedesktop.DBus.Error.NoServer"
        | "org.freedesktop.DBus.Error.Disconnected" => "unavailable",
        "org.freedesktop.DBus.Error.NoReply" | "org.freedesktop.DBus.Error.Timeout" => "timeout",
        _ => "failed",
    }
}

pub(super) fn flag(group: &PropMap, key: &str) -> bool {
    group
        .get(key)
        .and_then(|v| v.0.as_u64())
        .is_some_and(|v| v != 0)
}

pub(super) fn request() -> Result<Value> {
    let mut bytes = Vec::new();
    io::stdin()
        .take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| "invalid")?;
    if bytes.len() > 65536 {
        return Err("invalid");
    }
    serde_json::from_slice(&bytes).map_err(|_| "invalid")
}

// Read each a{sv} as typed values, including optional attributes provided by NM.
pub(super) fn dictionaries(group: &PropMap, key: &str, legacy: &str) -> Result<Vec<PropMap>> {
    let Some(array) = group.get(key) else {
        if group
            .get(legacy)
            .and_then(|v| v.0.as_iter())
            .is_some_and(|mut it| it.next().is_some())
        {
            return Err("unsupported");
        }
        return Ok(vec![]);
    };
    array
        .0
        .as_iter()
        .ok_or("unsupported")?
        .map(|dict| {
            let mut props = PropMap::new();
            let mut iter = dict.as_iter().ok_or("unsupported")?;
            while let Some(key) = iter.next() {
                let key = key.as_str().ok_or("unsupported")?;
                let value = iter
                    .next()
                    .and_then(RefArg::as_iter)
                    .and_then(|mut v| v.next())
                    .ok_or("unsupported")?;
                props.insert(key.to_owned(), Variant(value.box_clone()));
            }
            Ok(props)
        })
        .collect()
}

pub(super) fn transaction(
    id: &str,
    edit: impl FnOnce(&Value, &mut SettingsMap) -> Result<(Value, bool)>,
) -> Result<Value> {
    let bus = Connection::new_system().map_err(|_| "unavailable")?;
    let timeout = Duration::from_secs(5);
    let (owner,): (String,) = bus
        .with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", timeout)
        .method_call("org.freedesktop.DBus", "GetNameOwner", (NM,))
        .map_err(failure)?;
    let (path,): (ObjectPath<'static>,) = bus
        .with_proxy(&*owner, "/org/freedesktop/NetworkManager/Settings", timeout)
        .method_call(SETTINGS, "GetConnectionByUuid", (id,))
        .map_err(failure)?;
    let proxy = bus.with_proxy(&*owner, path, timeout);
    let properties = proxy.get_all(PROFILE).map_err(failure)?;
    let version = properties
        .get("VersionId")
        .and_then(|v| v.0.as_u64())
        .filter(|v| *v != 0)
        .ok_or("unsupported")?;
    let file = properties
        .get("Filename")
        .and_then(|v| v.0.as_str())
        .ok_or("unsupported")?;
    let unsaved = flag(&properties, "Unsaved");
    if !Path::new(file).is_absolute()
        || Path::new(file).starts_with("/run")
        || Path::new(file).starts_with("/usr")
        || unsaved
    {
        return Err("readonly");
    }
    let (mut settings,): (SettingsMap,) = proxy
        .method_call(PROFILE, "GetSettings", ())
        .map_err(failure)?;
    let connection = settings.get("connection").ok_or("invalid")?;
    if flag(connection, "read-only") {
        return Err("readonly");
    }
    if !matches!(
        connection.get("type").and_then(|v| v.0.as_str()),
        Some("802-3-ethernet" | "802-11-wireless")
    ) {
        return Err("unsupported");
    }
    let revision = json!({"profile":id, "owner":owner, "version":version.to_string()});
    let (reply, dirty) = edit(&revision, &mut settings)?;
    if dirty {
        // NetworkManager also exports compatibility arrays. Sending them back
        // can shadow newer values and strip per-route / per-address attributes.
        for name in ["ipv4", "ipv6"] {
            if let Some(group) = settings.get_mut(name) {
                for (new, legacy) in [
                    ("dns-data", "dns"),
                    ("address-data", "addresses"),
                    ("route-data", "routes"),
                ] {
                    if group.contains_key(new) {
                        group.remove(legacy);
                    }
                }
            }
        }
        let mut args = PropMap::new();
        args.insert("version-id".into(), Variant(Box::new(version)));
        let _: (PropMap,) = proxy
            .method_call(PROFILE, "Update2", (settings, 1u32, args))
            .map_err(failure)?;
    }
    Ok(reply)
}

pub(super) fn handle(
    id: &str,
    save: bool,
    family: fn(&SettingsMap, &str) -> Result<Value>,
    change: fn(&mut PropMap, &str, &Value, &Value) -> Result<()>,
) -> Result<Value> {
    transaction(id, |rev, settings| {
        let before = json!({"profile":rev["profile"],"owner":rev["owner"],"version":rev["version"],"ipv4":family(settings,"ipv4")?,"ipv6":family(settings,"ipv6")?});
        if !save {
            return Ok((json!({"state":before}), false));
        }
        let req = request()?;
        if req.get("before") != Some(&before) {
            return Err("changed");
        }
        let next = req
            .get("families")
            .and_then(Value::as_object)
            .ok_or("invalid")?;
        if !next.contains_key("ipv4") || !next.contains_key("ipv6") {
            return Err("invalid");
        }
        let mut dirty = false;
        for name in ["ipv4", "ipv6"] {
            if next.get(name) == before.get(name) {
                continue;
            }
            if before[name].is_null() {
                return Err("unsupported");
            }
            if let Err(reason) = change(
                settings.get_mut(name).ok_or("unsupported")?,
                name,
                &before[name],
                &next[name],
            ) {
                if reason.starts_with("ip_") {
                    return Ok((json!({"error":reason, "family":name}), false));
                }
                return Err(reason);
            }
            dirty = true;
        }
        Ok((json!({"saved":true}), dirty))
    })
}
