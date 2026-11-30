//! Persist personal profiles through NetworkManager, using the caller's normal permissions.
use super::{Result, check_name, ip_settings, uuid};
use dbus::{
    Path,
    arg::{PropMap, RefArg, Variant},
    blocking::Connection,
};
use serde_json::{Value, json};
use std::{process::Command, time::Duration};

pub(super) fn property(value: impl RefArg + 'static) -> Variant<Box<dyn RefArg>> {
    Variant(Box::new(value))
}

pub(super) fn user_name() -> Result<String> {
    let user = Command::new("/usr/bin/id")
        .arg("-un")
        .output()
        .map_err(|_| "unavailable")?;
    if !user.status.success() {
        return Err("unavailable");
    }
    String::from_utf8(user.stdout)
        .map(|name| name.trim_end_matches('\n').to_owned())
        .map_err(|_| "invalid")
}

pub(super) fn connection(id: &str, name: &str, kind: &str, user: &str) -> Result<PropMap> {
    if !uuid(id) || user.is_empty() || user.contains(':') || user.chars().any(char::is_control) {
        return Err("invalid");
    }
    Ok(PropMap::from([
        ("id".into(), property(name.to_owned())),
        ("uuid".into(), property(id.to_owned())),
        ("type".into(), property(kind.to_owned())),
        ("autoconnect".into(), property(false)),
        (
            "permissions".into(),
            property(vec![format!("user:{user}:")]),
        ),
    ]))
}

pub(super) fn save(settings: ip_settings::SettingsMap) -> Result<()> {
    let bus = Connection::new_system().map_err(|_| "unavailable")?;
    let manager = bus.with_proxy(
        "org.freedesktop.NetworkManager",
        "/org/freedesktop/NetworkManager/Settings",
        Duration::from_secs(6),
    );
    let _: (Path<'static>,) = manager
        .method_call(
            "org.freedesktop.NetworkManager.Settings",
            "AddConnection",
            (settings,),
        )
        .map_err(|error| match error.name().unwrap_or("") {
            "org.freedesktop.NetworkManager.Settings.UuidExists" => "changed",
            "org.freedesktop.DBus.Error.ServiceUnknown"
            | "org.freedesktop.DBus.Error.NameHasNoOwner" => "unavailable",
            "org.freedesktop.NetworkManager.Settings.PermissionDenied"
            | "org.freedesktop.NetworkManager.PermissionDenied"
            | "org.freedesktop.DBus.Error.AccessDenied"
            | "org.freedesktop.DBus.Error.AuthFailed" => "denied",
            "org.freedesktop.DBus.Error.NoReply" | "org.freedesktop.DBus.Error.Timeout" => {
                "timeout"
            }
            _ => "failed",
        })?;
    Ok(())
}

fn ethernet_settings(id: &str, name: &str, user: &str) -> Result<ip_settings::SettingsMap> {
    const WIRED: &str = "802-3-ethernet";
    check_name(name)?;
    let automatic = || PropMap::from([("method".into(), property("auto".to_owned()))]);
    Ok(ip_settings::SettingsMap::from([
        ("connection".into(), connection(id, name, WIRED, user)?),
        (WIRED.into(), PropMap::new()),
        ("ipv4".into(), automatic()),
        ("ipv6".into(), automatic()),
    ]))
}

pub fn create_ethernet(id: &str) -> Result<Value> {
    let request = ip_settings::request()?;
    let fields = request.as_object().ok_or("invalid")?;
    let name = fields.get("name").and_then(Value::as_str).ok_or("name")?;
    if fields.len() != 1 {
        return Err("invalid");
    }
    save(ethernet_settings(id, name, &user_name()?)?)?;
    Ok(json!({"saved":true,"id":id}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ethernet_is_personal_inactive_dual_stack_and_not_bound_to_a_device() {
        let id = "12345678-1234-4567-a123-123456789abc";
        let settings = ethernet_settings(id, "Büro / LAN: 2", "tester").unwrap();
        let group = &settings["connection"];
        assert_eq!(group["id"].0.as_str(), Some("Büro / LAN: 2"));
        assert_eq!(group["uuid"].0.as_str(), Some(id));
        assert_eq!(group["type"].0.as_str(), Some("802-3-ethernet"));
        assert_eq!(group["autoconnect"].0.as_u64(), Some(0));
        assert_eq!(
            group["permissions"]
                .0
                .as_iter()
                .unwrap()
                .next()
                .unwrap()
                .as_str(),
            Some("user:tester:")
        );
        assert!(!group.contains_key("interface-name"));
        assert!(settings["802-3-ethernet"].is_empty());
        for family in ["ipv4", "ipv6"] {
            assert_eq!(settings[family]["method"].0.as_str(), Some("auto"));
        }
        assert!(matches!(
            ethernet_settings(id, " \t", "tester"),
            Err("name")
        ));
        assert!(matches!(
            ethernet_settings("../profile", "LAN", "tester"),
            Err("invalid")
        ));
        assert!(matches!(
            ethernet_settings(id, "LAN", "user:other:"),
            Err("invalid")
        ));
    }
}
