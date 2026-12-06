//! Forget one confirmed personal profile. NetworkManager, not the client, retires
//! the object only once its last activation has finished.
use super::{
    Result, creation,
    ip_settings::{self, SettingsMap},
    manager::Manager,
    profile_lock,
};
use dbus::{Path, arg::PropMap, blocking::stdintf::org_freedesktop_dbus::Properties};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    thread,
    time::{Duration, Instant},
};

const ROOT: &str = "/org/freedesktop/NetworkManager";
const SETTINGS_PATH: &str = "/org/freedesktop/NetworkManager/Settings";
const NM: &str = "org.freedesktop.NetworkManager";
const SETTINGS: &str = "org.freedesktop.NetworkManager.Settings";
const PROFILE: &str = "org.freedesktop.NetworkManager.Settings.Connection";
const KEYFILE_DIR: &str = "/etc/NetworkManager/system-connections";
const VOLATILE_PROFILE: u32 = 0x04;
const IN_MEMORY: u32 = 0x02;
const VOLATILE: u32 = 0x10;
const BLOCK_AUTOCONNECT: u32 = 0x20;
const NO_REAPPLY: u32 = 0x40;

fn text<'a>(props: &'a PropMap, key: &str) -> Option<&'a str> {
    props.get(key).and_then(|value| value.0.as_str())
}

fn lookup_error(error: dbus::Error) -> &'static str {
    // Missing the Settings endpoint itself proves nothing about the saved UUID.
    if error.name() == Some("org.freedesktop.NetworkManager.Settings.InvalidConnection") {
        return "missing";
    }
    match ip_settings::failure(error) {
        "missing" => "unavailable",
        other => other,
    }
}

fn lookup(nm: &Manager, id: &str) -> Result<Path<'static>> {
    let (path,) = nm
        .proxy(SETTINGS_PATH)?
        .method_call(SETTINGS, "GetConnectionByUuid", (id,))
        .map_err(lookup_error)?;
    Ok(path)
}

fn settings(nm: &Manager, path: &Path<'_>) -> Result<SettingsMap> {
    let (settings,) = nm
        .proxy(path)?
        .method_call(PROFILE, "GetSettings", ())
        .map_err(|error| {
            // NM lists object paths for all profiles, but refuses their contents
            // to users outside the profile ACL. Only this particular error is
            // expected when a different user's object is being enumerated.
            if error.name() == Some("org.freedesktop.NetworkManager.Settings.PermissionDenied") {
                "private"
            } else {
                ip_settings::failure(error)
            }
        })?;
    Ok(settings)
}

fn allowed_target(group: &PropMap, props: &PropMap, user: &str) -> Result<&'static str> {
    let kind = match text(group, "type") {
        Some("802-3-ethernet") => "802-3-ethernet",
        Some("802-11-wireless") => "802-11-wireless",
        Some("wireguard") => "wireguard",
        Some("vpn") => "vpn",
        _ => return Err("unsupported"),
    };
    let filename = text(props, "Filename").ok_or("unsupported")?;
    if std::path::Path::new(filename).parent() != Some(std::path::Path::new(KEYFILE_DIR))
        || props.get("Unsaved").and_then(|v| v.0.as_u64()) != Some(0)
        || props.get("Flags").and_then(|v| v.0.as_u64()) != Some(0)
        || ip_settings::flag(group, "read-only")
    {
        return Err("readonly");
    }
    let expected = format!("user:{user}:");
    let mut permissions = group
        .get("permissions")
        .and_then(|v| v.0.as_iter())
        .ok_or("protected")?;
    if user.is_empty()
        || permissions.next().and_then(|v| v.as_str()) != Some(&expected)
        || permissions.next().is_some()
    {
        return Err("protected");
    }
    Ok(kind)
}

fn check_dependency(values: &SettingsMap, id: &str) -> Result<()> {
    let group = values.get("connection").ok_or("unsupported")?;
    if text(group, "uuid")
        .ok_or("unsupported")?
        .eq_ignore_ascii_case(id)
    {
        return Err("changed");
    }
    if let Some(secondaries) = group.get("secondaries") {
        for item in secondaries.0.as_iter().ok_or("unsupported")? {
            if item.as_str().ok_or("unsupported")?.eq_ignore_ascii_case(id) {
                return Err("in-use");
            }
        }
    }
    if ["controller", "master"]
        .iter()
        .any(|key| text(group, key).is_some_and(|v| v.eq_ignore_ascii_case(id)))
    {
        return Err("in-use");
    }
    // Only these NetworkManager settings accept a connection UUID as parent.
    for setting in [
        "6lowpan",
        "ip-tunnel",
        "ipvlan",
        "macsec",
        "macvlan",
        "vlan",
        "vxlan",
    ] {
        if values
            .get(setting)
            .and_then(|group| text(group, "parent"))
            .is_some_and(|parent| parent.eq_ignore_ascii_case(id))
        {
            return Err("in-use");
        }
    }
    Ok(())
}

fn independent(nm: &Manager, path: &Path<'_>, id: &str) -> Result<()> {
    let (paths,): (Vec<Path<'static>>,) = nm
        .proxy(SETTINGS_PATH)?
        .method_call(SETTINGS, "ListConnections", ())
        .map_err(ip_settings::failure)?;
    let mut occurrences = 0;
    for other in paths {
        if &other == path {
            occurrences += 1;
            continue;
        }
        let values = match settings(nm, &other) {
            Ok(values) => values,
            Err("private" | "missing") => continue,
            Err(reason) => return Err(reason),
        };
        check_dependency(&values, id)?;
    }
    if occurrences != 1 {
        return Err("changed");
    }
    Ok(())
}

struct Target {
    path: Path<'static>,
    version: u64,
    profile: Value,
    revision: Value,
}

fn prepare(nm: &Manager, id: &str) -> Result<Target> {
    let path = lookup(nm, id)?;
    let proxy = nm.proxy(&path)?;
    let props = proxy.get_all(PROFILE).map_err(ip_settings::failure)?;
    let version = props
        .get("VersionId")
        .and_then(|v| v.0.as_u64())
        .filter(|v| *v != 0)
        .ok_or("unsupported")?;
    let values = settings(nm, &path).map_err(|reason| {
        if reason == "private" {
            "denied"
        } else {
            reason
        }
    })?;
    let group = values.get("connection").ok_or("unsupported")?;
    if !text(group, "uuid")
        .ok_or("unsupported")?
        .eq_ignore_ascii_case(id)
    {
        return Err("changed");
    }
    let name = text(group, "id").ok_or("unsupported")?;
    let kind = allowed_target(group, &props, &creation::user_name()?)?;
    let (permissions,): (HashMap<String, String>,) = nm
        .proxy(ROOT)?
        .method_call(NM, "GetPermissions", ())
        .map_err(ip_settings::failure)?;
    if !matches!(
        permissions
            .get("org.freedesktop.NetworkManager.settings.modify.own")
            .map(String::as_str),
        Some("auth" | "yes")
    ) {
        return Err("denied");
    }
    independent(nm, &path, id)?;
    let revision = json!({"profile":id,"path":path.to_string(),"version":version.to_string(),"owner":nm.owner,"bus":nm.bus_id()?});
    let current: u64 = proxy
        .get(PROFILE, "VersionId")
        .map_err(ip_settings::failure)?;
    if current != version || !nm.still_owner()? {
        return Err("changed");
    }
    if nm.already_active(&path)? {
        return Err("active");
    }
    Ok(Target {
        path,
        version,
        profile: json!({"id":id,"name":name,"type":kind}),
        revision,
    })
}

fn confirm(nm: &Manager, target: &Target, id: &str) -> Result<Value> {
    let until = Instant::now() + Duration::from_secs(2);
    loop {
        match lookup(nm, id) {
            Err("missing") if nm.still_owner()? => return Ok(json!({"removed":true,"id":id})),
            Ok(path) if path == target.path => {
                match nm
                    .proxy(&path)?
                    .get::<u32>(PROFILE, "Flags")
                    .map_err(ip_settings::failure)
                {
                    Ok(flags) if flags & VOLATILE_PROFILE != 0 => {
                        if nm.already_active(&path)? && nm.still_owner()? {
                            return Ok(json!({"pending":true,"id":id}));
                        }
                    }
                    Err("missing") => (),
                    _ => return Err("unknown"),
                }
            }
            _ => return Err("unknown"),
        }
        if Instant::now() >= until {
            return Err("unknown");
        }
        thread::sleep(Duration::from_millis(30));
    }
}

pub(super) fn handle(id: &str, save: bool) -> Result<Value> {
    let input = if save {
        Some(ip_settings::request()?)
    } else {
        None
    };
    let _lock = if save {
        Some(profile_lock("lumen-network-removal.lock")?)
    } else {
        None
    };
    let nm = Manager::open(Duration::from_secs(if save { 50 } else { 10 }))?;
    let target = prepare(&nm, id)?;
    let Some(input) = input else {
        return Ok(json!({"profile":target.profile,"revision":target.revision}));
    };
    if input.get("revision") != Some(&target.revision) {
        return Err("changed");
    }

    // Delete() has no version or activation guard. The CAS is checked by NM
    // *after* authorization. An in-memory profile owns the original keyfile:
    // its eventual removal deletes both. A racing activation keeps both the
    // original configuration and live link until ordinary disconnection.
    let args = PropMap::from([("version-id".into(), creation::property(target.version))]);
    let _: (PropMap,) = nm
        .proxy_with_timeout(&target.path, Duration::from_secs(35))?
        .method_call(
            PROFILE,
            "Update2",
            (
                SettingsMap::new(),
                IN_MEMORY | VOLATILE | BLOCK_AUTOCONNECT | NO_REAPPLY,
                args,
            ),
        )
        .map_err(|e| match ip_settings::failure(e) {
            "timeout" | "unavailable" => "unknown",
            reason => reason,
        })?;
    confirm(&nm, &target, id).map_err(|_| "unknown")
}

#[cfg(test)]
mod tests {
    use super::*;
    use creation::property;

    const ID: &str = "c1e87fae-a41a-43a9-89cf-66d4c471e293";
    const OTHER: &str = "2dc84d82-fab3-42a1-8c8c-95aa88ad91e1";

    #[test]
    fn only_the_daemon_can_confirm_the_requested_uuid_is_missing() {
        for (name, expected) in [
            (
                "org.freedesktop.NetworkManager.Settings.InvalidConnection",
                "missing",
            ),
            ("org.freedesktop.DBus.Error.UnknownObject", "unavailable"),
            ("org.freedesktop.DBus.Error.NameHasNoOwner", "unavailable"),
            (
                "org.freedesktop.NetworkManager.Settings.PermissionDenied",
                "denied",
            ),
        ] {
            assert_eq!(
                lookup_error(dbus::Error::new_custom(name, "test")),
                expected
            );
        }
    }

    #[test]
    fn only_persistent_exclusive_supported_personal_connections_can_be_forgotten() {
        let mut group = creation::connection(ID, "Home", "802-11-wireless", "tester").unwrap();
        let mut props = PropMap::from([
            ("Unsaved".into(), property(false)),
            ("Flags".into(), property(0u32)),
            (
                "Filename".into(),
                property(format!("{KEYFILE_DIR}/wifi.nmconnection")),
            ),
        ]);
        assert_eq!(
            allowed_target(&group, &props, "tester"),
            Ok("802-11-wireless")
        );
        assert_eq!(allowed_target(&group, &props, "other"), Err("protected"));
        for permissions in [
            vec![],
            vec!["user:tester:".to_owned(), "user:other:".to_owned()],
        ] {
            group.insert("permissions".into(), property(permissions));
            assert_eq!(allowed_target(&group, &props, "tester"), Err("protected"));
        }
        group.insert(
            "permissions".into(),
            property(vec!["user:tester:".to_owned()]),
        );
        for flag in [1u32, 2, 4, 8, 16] {
            props.insert("Flags".into(), property(flag));
            assert_eq!(allowed_target(&group, &props, "tester"), Err("readonly"));
        }
        props.insert("Flags".into(), property(0u32));
        for filename in [
            "/usr/lib/NetworkManager/system-connections/p",
            "/run/NetworkManager/system-connections/p",
            "",
            "/etc/NetworkManager/system-connections/../outside",
        ] {
            props.insert("Filename".into(), property(filename.to_owned()));
            assert_eq!(allowed_target(&group, &props, "tester"), Err("readonly"));
        }
        group.insert("type".into(), property("bridge".to_owned()));
        assert_eq!(allowed_target(&group, &props, "tester"), Err("unsupported"));
    }

    #[test]
    fn recognize_only_real_uuid_dependencies_and_reject_duplicate_profile_identity() {
        let create = || {
            SettingsMap::from([(
                "connection".into(),
                creation::connection(OTHER, "Office", "802-3-ethernet", "tester").unwrap(),
            )])
        };
        for parent in [
            "6lowpan",
            "ip-tunnel",
            "ipvlan",
            "macsec",
            "macvlan",
            "vlan",
            "vxlan",
        ] {
            let mut values = create();
            values.insert(
                parent.into(),
                PropMap::from([("parent".into(), property(ID.to_uppercase()))]),
            );
            assert_eq!(check_dependency(&values, ID), Err("in-use"));
        }
        let mut values = create();
        values.insert(
            "veth".into(),
            PropMap::from([("peer".into(), property(ID.to_owned()))]),
        );
        assert_eq!(check_dependency(&values, ID), Ok(()));
        for property_name in ["controller", "master"] {
            let mut values = create();
            values
                .get_mut("connection")
                .unwrap()
                .insert(property_name.into(), property(ID.to_owned()));
            assert_eq!(check_dependency(&values, ID), Err("in-use"));
        }
        let group = values.get_mut("connection").unwrap();
        group.insert("secondaries".into(), property(vec![ID.to_owned()]));
        assert_eq!(check_dependency(&values, ID), Err("in-use"));
        assert_eq!(check_dependency(&values, OTHER), Err("changed"));
    }
}
