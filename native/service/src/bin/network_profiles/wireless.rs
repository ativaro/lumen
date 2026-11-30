//! Create a per-user, inactive Wi-Fi profile. NetworkManager's secret agent
//! obtains credentials on activation. No password is handled by this process.
use super::{
    Result,
    creation::{self, property},
    fields,
    ip_settings::SettingsMap,
    nmcli,
};
use dbus::arg::PropMap;
use serde_json::{Value, json};

pub(super) const WLAN: &str = "802-11-wireless";
pub(super) const SECURITY: &str = "802-11-wireless-security";

fn interfaces(list: &str) -> Result<Vec<String>> {
    let mut devices = Vec::new();
    for row in list.lines() {
        let [kind, name]: [String; 2] = fields(row)?.try_into().map_err(|_| "invalid")?;
        if kind == "wifi" {
            devices.push(name);
        }
    }
    devices.sort();
    Ok(devices)
}

pub fn adapters() -> Result<Vec<String>> {
    interfaces(&nmcli(&["-f", "TYPE,DEVICE", "device", "status"])?)
}

pub(super) fn base(id: &str, ssid: &str, adapter: &str, user: &str) -> Result<SettingsMap> {
    if ssid.trim().is_empty() || ssid.len() > 32 || ssid.chars().any(char::is_control) {
        return Err("ssid");
    }
    let mut connection = creation::connection(id, ssid, WLAN, user)?;
    if !adapter.is_empty() {
        connection.insert("interface-name".into(), property(adapter.to_owned()));
    }
    Ok(SettingsMap::from([
        ("connection".into(), connection),
        (
            WLAN.into(),
            PropMap::from([("ssid".into(), property(ssid.as_bytes().to_vec()))]),
        ),
    ]))
}

fn profile(id: &str, ssid: &str, security: &str, adapter: &str, user: &str) -> Result<SettingsMap> {
    let mut settings = base(id, ssid, adapter, user)?;
    let wifi = settings.get_mut(WLAN).ok_or("invalid")?;
    wifi.insert("hidden".into(), property(true));
    wifi.insert("mode".into(), property("infrastructure".to_owned()));
    match security {
        "open" => (),
        "wpa-psk" | "sae" | "owe" => {
            let mut sec = PropMap::from([
                ("key-mgmt".into(), property(security.to_owned())),
                ("proto".into(), property(vec!["rsn".to_owned()])),
            ]);
            if security != "owe" {
                sec.insert("psk-flags".into(), property(1u32));
            }
            settings.insert(SECURITY.into(), sec);
        }
        _ => return Err("unsupported"),
    }
    Ok(settings)
}

pub fn create(id: &str, ssid: &str, security: &str, adapter: &str) -> Result<Value> {
    if !adapter.is_empty() && !adapters()?.iter().any(|name| name == adapter) {
        return Err("adapter");
    }
    creation::save(profile(
        id,
        ssid,
        security,
        adapter,
        &creation::user_name()?,
    )?)?;
    Ok(json!({"created":id}))
}

#[cfg(test)]
mod tests {
    use super::*;
    const ID: &str = "00000000-0000-4000-a000-000000000001";

    #[test]
    fn only_wifi_interfaces_are_offered_and_binding_is_exact() {
        let names = interfaces("wifi:wlan1\nethernet:enp0\nwifi:wlan0\nwifi-p2p:p2p0\n").unwrap();
        assert_eq!(names, ["wlan0", "wlan1"]);
        for name in names {
            let settings = profile(ID, "same SSID", "sae", &name, "qa").unwrap();
            assert_eq!(
                settings["connection"]["interface-name"].0.as_str(),
                Some(name.as_str())
            );
        }
    }

    #[test]
    fn ssid_uses_octets_and_open_is_always_explicit() {
        assert!(profile(ID, &"ü".repeat(16), "open", "", "qa").is_ok());
        for s in ["", "\nLab", &"ü".repeat(17)] {
            assert!(profile(ID, s, "open", "", "qa").is_err());
        }
        assert!(profile(ID, "Lab", "unknown", "", "qa").is_err());
        let open = profile(ID, "001122", "open", "", "qa").unwrap();
        assert!(!open.contains_key(SECURITY));
        assert!(!open["connection"].contains_key("interface-name"));
    }
}
