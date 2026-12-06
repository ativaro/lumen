//! VPNs that NetworkManager starts when a saved Wi-Fi or Ethernet profile connects.
use super::{Result, ip_settings, list, uuid};
use dbus::arg::{PropMap, Variant};
use serde_json::{Value, json};
use std::collections::HashSet;

fn linked(connection: &PropMap) -> Result<Vec<String>> {
    let Some(value) = connection.get("secondaries") else {
        return Ok(Vec::new());
    };
    value
        .0
        .as_iter()
        .ok_or("unsupported")?
        .map(|entry| entry.as_str().map(str::to_owned).ok_or("unsupported"))
        .collect()
}

fn selection(
    request: &Value,
    previous: &[String],
    available: &HashSet<&str>,
) -> Result<Vec<String>> {
    let mut seen = HashSet::new();
    let mut added = Vec::new();
    for item in request.as_array().ok_or("invalid")? {
        let id = item.as_str().ok_or("invalid")?;
        if !seen.insert(id) {
            return Err("invalid");
        }
        if !previous.iter().any(|p| p == id) {
            if !uuid(id) || !available.contains(id) {
                return Err("vpn_missing");
            }
            added.push(id.to_owned());
        }
    }
    // Preserve NetworkManager's order and unknown references that the user kept.
    let mut result: Vec<_> = previous
        .iter()
        .filter(|id| seen.contains(id.as_str()))
        .cloned()
        .collect();
    result.extend(added);
    Ok(result)
}

pub fn handle(id: &str, save: bool) -> Result<Value> {
    let _lock = if save {
        Some(super::profile_lock("lumen-network-removal.lock")?)
    } else {
        None
    };
    let request = if save {
        Some(ip_settings::request()?)
    } else {
        None
    };
    ip_settings::transaction(id, |revision, settings| {
        if request.as_ref().is_some_and(|r| &r["revision"] != revision) {
            return Err("changed");
        }
        let connection = settings.get_mut("connection").ok_or("invalid")?;
        let previous = linked(connection)?;
        let vpns: Vec<_> = list()?.into_iter().filter(|p| p.kind == "vpn").collect();
        if let Some(r) = &request {
            let available = vpns.iter().map(|p| p.id.as_str()).collect();
            let selected = selection(&r["linked"], &previous, &available)?;
            let changed = selected != previous;
            if changed {
                if selected.is_empty() {
                    connection.remove("secondaries");
                } else {
                    connection.insert("secondaries".into(), Variant(Box::new(selected)));
                }
            }
            Ok((json!({"saved":id}), changed))
        } else {
            let profiles: Vec<_> = vpns
                .iter()
                .map(|p| json!({"id": p.id, "name": p.name}))
                .collect();
            Ok((
                json!({"revision":revision,"linked":previous,"profiles":profiles}),
                false,
            ))
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    const A: &str = "11111111-1111-4111-8111-111111111111";
    const B: &str = "22222222-2222-4222-8222-222222222222";
    const C: &str = "33333333-3333-4333-8333-333333333333";
    #[test]
    fn existing_order_and_unavailable_references_survive_unrelated_changes() {
        let existing = vec![B.into(), A.into()];
        assert_eq!(
            selection(&json!([A, C, B]), &existing, &[C].into()).unwrap(),
            [B, A, C]
        );
        assert_eq!(
            selection(&json!([A]), &existing, &HashSet::new()).unwrap(),
            [A]
        );
    }
    #[test]
    fn only_visible_vpns_can_be_added_once() {
        let available = [A].into();
        for bad in [
            json!([B]),
            json!([A, A]),
            json!([false]),
            json!({}),
            json!([""]),
        ] {
            assert!(selection(&bad, &[], &available).is_err());
        }
    }
}
