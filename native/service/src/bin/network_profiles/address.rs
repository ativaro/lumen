//! IP assignment, interface addresses and default gateway for one saved profile.
use super::{
    Result,
    ip_settings::{SettingsMap, dictionaries, flag},
};
use dbus::arg::{PropMap, Variant};
use serde_json::{Value, json};
use std::net::IpAddr;

fn address(text: &str, name: &str) -> Result<IpAddr> {
    let ip: IpAddr = text.parse().map_err(|_| "ip_address")?;
    if ip.is_ipv4() != (name == "ipv4")
        || ip.is_unspecified()
        || ip.is_multicast()
        || matches!(ip, IpAddr::V4(v) if v.is_broadcast())
    {
        Err("ip_address")
    } else {
        Ok(ip)
    }
}

fn cidr(text: &str, name: &str) -> Result<(IpAddr, u32)> {
    let (host, prefix) = text.split_once('/').ok_or("ip_address")?;
    let ip = address(host, name)?;
    let prefix = prefix.parse::<u32>().map_err(|_| "ip_address")?;
    if (ip.is_ipv4() && !(1..=32).contains(&prefix)) || prefix > 128 {
        return Err("ip_address");
    }
    Ok((ip, prefix))
}

fn identity(row: &PropMap) -> Result<(IpAddr, u32)> {
    let ip = row
        .get("address")
        .and_then(|v| v.0.as_str())
        .and_then(|s| s.parse().ok())
        .ok_or("unsupported")?;
    let prefix = row
        .get("prefix")
        .and_then(|v| v.0.as_u64())
        .and_then(|p| p.try_into().ok())
        .ok_or("unsupported")?;
    Ok((ip, prefix))
}

pub(super) fn family(settings: &SettingsMap, name: &str) -> Result<Value> {
    let Some(group) = settings.get(name) else {
        return Ok(Value::Null);
    };
    let method = group.get("method").and_then(|v| v.0.as_str()).unwrap_or("");
    if !matches!(method, "auto" | "manual" | "disabled") && !(name == "ipv6" && method == "dhcp") {
        return Ok(Value::Null);
    }
    let mut addresses = Vec::new();
    for row in dictionaries(group, "address-data", "addresses")? {
        let (ip, prefix) = identity(&row)?;
        addresses.push(format!("{ip}/{prefix}"));
    }
    Ok(
        json!({"method":method,"addresses":addresses,"gateway":group.get("gateway").and_then(|v|v.0.as_str()).unwrap_or(""),"neverDefault":flag(group,"never-default")}),
    )
}

pub(super) fn change(group: &mut PropMap, name: &str, current: &Value, next: &Value) -> Result<()> {
    let method = next["method"].as_str().ok_or("invalid")?;
    if !(matches!(method, "auto" | "manual")
        || name == "ipv6" && method == "dhcp"
        || method == "disabled" && current["method"] == "disabled")
        || current["neverDefault"] != next["neverDefault"]
    {
        return Err("invalid");
    }
    let addresses = next["addresses"].as_array().ok_or("invalid")?;
    if method == "manual" && addresses.is_empty() {
        return Err("ip_required");
    }
    if method == "disabled" && !addresses.is_empty() {
        return Err("ip_address");
    }
    if current["addresses"] != next["addresses"] {
        let mut old = dictionaries(group, "address-data", "addresses")?
            .into_iter()
            .map(|row| Ok((identity(&row)?, row)))
            .collect::<Result<Vec<_>>>()?;
        let mut requested = Vec::new();
        for a in addresses {
            let key = cidr(a.as_str().ok_or("invalid")?, name)?;
            if requested.contains(&key) {
                return Err("ip_duplicate");
            }
            requested.push(key);
        }
        let mut output = Vec::with_capacity(requested.len());
        for &(ip, prefix) in &requested {
            // Keep attributes on unchanged addresses and on prefix-only edits.
            let index = old
                .iter()
                .position(|(key, _)| *key == (ip, prefix))
                .or_else(|| {
                    old.iter()
                        .position(|(key, _)| key.0 == ip && !requested.contains(key))
                });
            let mut row = index.map(|i| old.swap_remove(i).1).unwrap_or_default();
            row.insert("address".into(), Variant(Box::new(ip.to_string())));
            row.insert("prefix".into(), Variant(Box::new(prefix)));
            output.push(row);
        }
        group.insert("address-data".into(), Variant(Box::new(output)));
    }
    let gateway = next["gateway"].as_str().ok_or("invalid")?;
    if !gateway.is_empty() && (addresses.is_empty() || method == "disabled") {
        return Err("ip_gateway");
    }
    if current["gateway"] != gateway {
        if gateway.is_empty() {
            group.remove("gateway");
        } else {
            if flag(group, "never-default") {
                return Err("ip_gateway");
            }
            let ip = address(gateway, name).map_err(|_| "ip_gateway")?;
            group.insert("gateway".into(), Variant(Box::new(ip.to_string())));
        }
    }
    if current["method"] != method {
        group.insert("method".into(), Variant(Box::new(method.to_owned())));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn prefix_edits_keep_per_address_attributes_and_respect_new_order() {
        let mut row = PropMap::new();
        row.insert("address".into(), Variant(Box::new("192.0.2.10".to_owned())));
        row.insert("prefix".into(), Variant(Box::new(24u32)));
        row.insert("label".into(), Variant(Box::new("eth0:lab".to_owned())));
        let mut group = PropMap::new();
        group.insert("address-data".into(), Variant(Box::new(vec![row])));
        let original = json!({"method":"manual","addresses":["192.0.2.10/24"],"gateway":"","neverDefault":false});
        let mut next = original.clone();
        next["addresses"] = json!(["192.0.2.11/24", "192.0.2.10/25"]);
        change(&mut group, "ipv4", &original, &next).unwrap();
        let rows = dictionaries(&group, "address-data", "addresses").unwrap();
        assert!(!rows[0].contains_key("label"));
        assert_eq!(rows[1]["label"].0.as_str(), Some("eth0:lab"));
        assert_eq!(rows[1]["prefix"].0.as_u64(), Some(25));
    }

    #[test]
    fn interface_addresses_retain_host_bits_and_validate_family_and_prefix() {
        assert_eq!(
            cidr("192.0.2.17/25", "ipv4").unwrap().0.to_string(),
            "192.0.2.17"
        );
        assert!(cidr("192.0.2.17/33", "ipv4").is_err());
        assert!(cidr("2001:db8::4/64", "ipv4").is_err());
        assert!(cidr("ff02::1/64", "ipv6").is_err());
        assert!(cidr("2001:db8::4/128", "ipv6").is_ok());
    }
}
