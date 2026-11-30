//! Resolver settings for saved connections.
use super::{
    Result,
    ip_settings::{SettingsMap, flag},
};
use dbus::arg::{PropMap, Variant};
use serde_json::{Value, json};
use std::net::IpAddr;

pub(super) fn family(settings: &SettingsMap, name: &str) -> Result<Value> {
    let Some(group) = settings.get(name) else {
        return Ok(Value::Null);
    };
    let method = group.get("method").and_then(|v| v.0.as_str()).unwrap_or("");
    if !matches!(method, "auto" | "manual" | "dhcp") {
        return Ok(Value::Null);
    }
    let mut servers = Vec::new();
    if let Some(value) = group.get("dns-data") {
        for entry in value.0.as_iter().ok_or("unsupported")? {
            servers.push(entry.as_str().ok_or("unsupported")?);
        }
    } else if group
        .get("dns")
        .and_then(|v| v.0.as_iter())
        .is_some_and(|mut v| v.next().is_some())
    {
        return Err("unsupported");
    }
    Ok(json!({"method":method,"servers":servers,"automatic":!flag(group,"ignore-auto-dns")}))
}

pub(super) fn change(group: &mut PropMap, name: &str, current: &Value, next: &Value) -> Result<()> {
    let desired = next["servers"].as_array().ok_or("invalid")?;
    let existing = current["servers"].as_array().ok_or("unsupported")?;
    let auto = next["automatic"].as_bool().ok_or("invalid")?;
    if next.get("method") != current.get("method") {
        return Err("invalid");
    }
    if desired != existing {
        let mut servers = Vec::new();
        for entry in desired {
            let text = entry.as_str().ok_or("address")?;
            // Preserve existing extended DNS URIs verbatim when editing other servers.
            if !existing.contains(entry)
                && !text
                    .parse::<IpAddr>()
                    .is_ok_and(|ip| ip.is_ipv4() == (name == "ipv4"))
            {
                return Err("address");
            }
            servers.push(text.to_owned());
        }
        group.insert("dns-data".into(), Variant(Box::new(servers)));
    }
    if current["automatic"] != auto {
        if current["method"] == "manual" {
            return Err("unsupported");
        }
        group.insert("ignore-auto-dns".into(), Variant(Box::new(!auto)));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retained_extended_addresses_can_be_combined_with_plain_addresses() {
        let before = json!({"method":"auto","automatic":true,"servers":["192.0.2.2#dns.example"]});
        let mut next = before.clone();
        next["servers"] = json!(["2001:db8::1"]);
        let mut group = PropMap::new();
        assert_eq!(change(&mut group, "ipv4", &before, &next), Err("address"));
        assert!(group.is_empty());
        next["servers"] = json!(["192.0.2.2#dns.example", "192.0.2.17"]);
        change(&mut group, "ipv4", &before, &next).unwrap();
        assert_eq!(group.len(), 1);
        assert_eq!(group["dns-data"].0.as_iter().unwrap().count(), 2);
    }

    #[test]
    fn manual_addresses_do_not_enable_automatic_resolvers() {
        let before = json!({"method":"manual","automatic":true,"servers":[]});
        let mut next = before.clone();
        next["automatic"] = json!(false);
        assert_eq!(
            change(&mut PropMap::new(), "ipv6", &before, &next),
            Err("unsupported")
        );
    }
}
