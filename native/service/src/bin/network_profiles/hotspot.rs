//! Personal access-point profiles. Secrets travel over stdin and NetworkManager D-Bus only.
use super::{
    Result,
    creation::{self, property},
    ip_settings::{self, SettingsMap},
    list, nmcli, uuid,
    wireless::{self, SECURITY, WLAN},
};
use dbus::arg::PropMap;
use serde_json::{Value, json};
use std::collections::BTreeSet;

pub fn ids(ids: &[String]) -> Result<BTreeSet<String>> {
    if !ids.iter().all(|id| uuid(id)) {
        return Err("invalid");
    }
    let mut found = BTreeSet::new();
    for chunk in ids.chunks(64) {
        let mut args = vec![
            "-f",
            "connection.uuid,802-11-wireless.mode",
            "connection",
            "show",
        ];
        for id in chunk {
            args.extend(["uuid", id]);
        }
        let output = nmcli(&args)?;
        for block in output.split("\n\n") {
            let mut id = None;
            let mut ap = false;
            for line in block.lines() {
                if let Some(value) = line.strip_prefix("connection.uuid:") {
                    id = Some(value);
                }
                if line == "802-11-wireless.mode:ap" {
                    ap = true;
                }
            }
            if ap
                && let Some(id) = id
                && chunk.iter().any(|s| s == id)
            {
                found.insert(id.to_owned());
            }
        }
    }
    Ok(found)
}

pub fn catalog() -> Result<Value> {
    let rows: Vec<_> = list()?
        .into_iter()
        .filter(|p| matches!(p.kind.as_str(), "wifi" | "802-11-wireless"))
        .collect();
    let aps = ids(&rows.iter().map(|p| p.id.clone()).collect::<Vec<_>>())?;
    Ok(
        json!({"profiles":rows.iter().filter(|p| aps.contains(&p.id)).map(|p| json!({"id":p.id,"name":p.name,"active":p.active,"readonly":p.readonly})).collect::<Vec<_>>() }),
    )
}

fn get<'a>(map: &'a PropMap, key: &str) -> Option<&'a str> {
    map.get(key).and_then(|v| v.0.as_str())
}

fn inputs(req: &Value) -> Result<(&str, &str, &str)> {
    let ssid = req["ssid"]
        .as_str()
        .filter(|s| !s.trim().is_empty() && s.len() <= 32 && !s.chars().any(char::is_control))
        .ok_or("ssid")?;
    let security = req["security"]
        .as_str()
        .filter(|s| matches!(*s, "wpa-psk" | "sae" | "open"))
        .ok_or("security")?;
    let pass = req["password"].as_str().ok_or("password")?;
    let passphrase =
        (8..=63).contains(&pass.len()) && pass.bytes().all(|c| (32..=126).contains(&c));
    let raw_key =
        security == "wpa-psk" && pass.len() == 64 && pass.bytes().all(|c| c.is_ascii_hexdigit());
    if !pass.is_empty() && (security == "open" || !(passphrase || raw_key)) {
        return Err("password");
    }
    Ok((ssid, security, pass))
}
fn state(revision: &Value, settings: &SettingsMap) -> Result<Value> {
    let wifi = settings.get(WLAN).ok_or("unsupported")?;
    if get(wifi, "mode") != Some("ap") {
        return Err("unsupported");
    }
    let bytes: Vec<u8> = wifi
        .get("ssid")
        .and_then(|v| v.0.as_iter())
        .ok_or("unsupported")?
        .map(|b| {
            b.as_u64()
                .and_then(|n| u8::try_from(n).ok())
                .ok_or("unsupported")
        })
        .collect::<Result<_>>()?;
    let ssid = String::from_utf8(bytes).map_err(|_| "unsupported")?;
    let security = settings
        .get(SECURITY)
        .map(|sec| get(sec, "key-mgmt").unwrap_or("unknown"))
        .unwrap_or("open");
    Ok(json!({"revision":revision,"ssid":ssid,"security":security}))
}

pub fn control(op: &str, id: &str) -> Result<Value> {
    if op == "--hotspot" {
        return ip_settings::transaction(id, |rev, s| Ok((json!({"state":state(rev,s)?}), false)));
    }
    let req = ip_settings::request()?;
    let (ssid, security, pass) = inputs(&req)?;
    if op == "--create-hotspot" {
        if security != "open" && pass.is_empty() {
            return Err("password");
        }
        if security == "open" && req["confirmOpen"] != true {
            return Err("security");
        }
        let mut settings = wireless::base(id, ssid, "", &creation::user_name()?)?;
        settings
            .get_mut(WLAN)
            .ok_or("invalid")?
            .insert("mode".into(), property("ap".to_owned()));
        if security != "open" {
            settings.insert(
                SECURITY.into(),
                PropMap::from([
                    ("key-mgmt".into(), property(security.to_owned())),
                    ("proto".into(), property(vec!["rsn".to_owned()])),
                    ("psk".into(), property(pass.to_owned())),
                ]),
            );
        }
        settings.insert(
            "ipv4".into(),
            PropMap::from([("method".into(), property("shared".to_owned()))]),
        );
        creation::save(settings)?;
        return Ok(json!({"created":id}));
    }
    ip_settings::transaction(id, |rev, settings| {
        if rev != &req["revision"] {
            return Err("changed");
        }
        let before = state(rev, settings)?;
        if !matches!(
            before["security"].as_str(),
            Some("wpa-psk" | "sae" | "open")
        ) {
            return Err("unsupported");
        }
        let different = before["security"] != security;
        if different && security == "open" && req["confirmOpen"] != true {
            return Err("security");
        }
        if different && security != "open" && pass.is_empty() {
            return Err("password");
        }
        let renamed = before["ssid"] != ssid;
        if renamed {
            settings
                .get_mut(WLAN)
                .ok_or("invalid")?
                .insert("ssid".into(), property(ssid.as_bytes().to_vec()));
            // Keep a manually chosen display name; ordinary new profiles track their SSID.
            let connection = settings.get_mut("connection").ok_or("invalid")?;
            if get(connection, "id") == before["ssid"].as_str() {
                connection.insert("id".into(), property(ssid.to_owned()));
            }
        }
        if security == "open" {
            settings.remove(SECURITY);
        } else {
            let sec = settings.entry(SECURITY.into()).or_default();
            if different {
                sec.insert("key-mgmt".into(), property(security.to_owned()));
                sec.insert("proto".into(), property(vec!["rsn".to_owned()]));
            }
            if !pass.is_empty() {
                sec.insert("psk".into(), property(pass.to_owned()));
            }
        }
        Ok((
            json!({"saved":id}),
            renamed || different || !pass.is_empty(),
        ))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names_keys_and_security_modes_are_checked_before_storage() {
        for (ssid, security, password, ok) in [
            ("Cafe", "open", "", true),
            ("Cafe", "open", "12345678", false),
            ("Cafe", "sae", "1234567", false),
            ("Cafe", "wpa-psk", &"a".repeat(64), true),
            ("Cafe", "sae", &"a".repeat(64), false),
            (&"ö".repeat(16), "sae", "printable key", true),
            (&"ö".repeat(17), "sae", "printable key", false),
            ("Cafe", "wep", "", false),
        ] {
            assert_eq!(
                inputs(&json!({"ssid":ssid,"security":security,"password":password})).is_ok(),
                ok
            );
        }
    }
}
