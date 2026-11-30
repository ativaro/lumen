//! Keep stored XKB identities, variants and custom names together during edits.
use super::{LOCK, PLATFORM, theme_selection};
use dbus::blocking::Connection;
use serde_json::{Value, json};
use std::{collections::HashSet, time::Duration};

const SERVICE: &str = "org.kde.keyboard";
const IFACE: &str = "org.kde.KeyboardLayouts";
const WAIT: Duration = Duration::from_millis(900);
type Result<T> = std::result::Result<T, &'static str>;

struct Session {
    bus: Connection,
    owner: String,
}

impl Session {
    fn connect() -> Result<Self> {
        let bus = Connection::new_session().map_err(|_| "unavailable")?;
        let (owner,): (String,) = bus
            .with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", WAIT)
            .method_call("org.freedesktop.DBus", "GetNameOwner", (SERVICE,))
            .map_err(|_| "unavailable")?;
        Ok(Self { bus, owner })
    }

    fn state(&self) -> Result<Value> {
        let proxy = self.bus.with_proxy(&self.owner, "/Layouts", WAIT);
        let (rows,): (Vec<(String, String, String)>,) = proxy
            .method_call(IFACE, "getLayoutsList", ())
            .map_err(|_| "unavailable")?;
        let (index,): (u32,) = proxy
            .method_call(IFACE, "getLayout", ())
            .map_err(|_| "unavailable")?;
        Ok(json!({"owner":self.owner,"rows":rows,"index":index}))
    }

    fn switch(&self, req: &Value) -> Result<Value> {
        let live = self.state()?;
        if live != req["before"] {
            return Err("changed");
        }
        let index = req["index"].as_u64().ok_or("invalid")?;
        if index >= live["rows"].as_array().ok_or("unavailable")?.len() as u64 {
            return Err("invalid");
        }
        let (ok,): (bool,) = self
            .bus
            .with_proxy(&self.owner, "/Layouts", WAIT)
            .method_call(IFACE, "setLayout", (index as u32,))
            .map_err(|_| "unavailable")?;
        let after = self.state()?;
        if !ok || after["index"] != index || after["rows"] != live["rows"] {
            return Err("changed");
        }
        Ok(json!({"live":after}))
    }
}

fn array<'a>(v: &'a Value, key: &str) -> Result<&'a Vec<Value>> {
    v[key].as_array().ok_or("invalid")
}

fn project(before: &Value, order: &[Value], catalog: &[Value]) -> Result<Value> {
    let old = array(before, "layouts")?;
    let old_variants = array(before, "variants")?;
    let old_labels = array(before, "labels")?;
    // A surplus nonempty entry has no corresponding layout. Don't drop that user data.
    if [old_variants, old_labels]
        .iter()
        .any(|items| items.iter().skip(old.len()).any(|v| v != ""))
    {
        return Err("configuration");
    }
    let mut kept = HashSet::new();
    let mut added = HashSet::new();
    let mut ids = Vec::new();
    let mut variants = Vec::new();
    let mut labels = Vec::new();
    for item in order {
        let (id, variant, label) = if let Some(index) = item.as_u64() {
            let i = usize::try_from(index).map_err(|_| "invalid")?;
            if !kept.insert(i) {
                return Err("invalid");
            }
            (
                old.get(i).and_then(Value::as_str).ok_or("invalid")?,
                old_variants.get(i).and_then(Value::as_str).unwrap_or(""),
                old_labels.get(i).and_then(Value::as_str).unwrap_or(""),
            )
        } else {
            let id = item["id"].as_str().ok_or("invalid")?;
            let variant = item["variant"].as_str().ok_or("invalid")?;
            if !catalog.iter().any(|row| row[0] == id && row[1] == variant) {
                return Err("missing");
            }
            if !added.insert((id, variant)) {
                return Err("invalid");
            }
            (id, variant, "")
        };
        ids.push(id);
        variants.push(variant);
        labels.push(label);
    }
    for i in kept {
        let pair = (
            old[i].as_str().ok_or("invalid")?,
            old_variants.get(i).and_then(Value::as_str).unwrap_or(""),
        );
        if added.contains(&pair) {
            return Err("invalid");
        }
    }
    // Keep an equivalent original representation (e.g. missing trailing variants) byte-for-byte.
    fn parallel(values: &[&str], prior: &[Value]) -> Value {
        let end = values
            .iter()
            .rposition(|s| !s.is_empty())
            .map_or(0, |i| i + 1);
        let prior_end = prior.iter().rposition(|s| s != "").map_or(0, |i| i + 1);
        if prior.len() <= values.len() && json!(prior[..prior_end]) == json!(values[..end]) {
            return json!(prior);
        }
        json!(values[..end])
    }
    Ok(
        json!({"layouts":ids,"variants":parallel(&variants, old_variants),"labels":parallel(&labels, old_labels)}),
    )
}

pub(super) async fn handle(op: &str) -> Result<Value> {
    let live = || {
        Session::connect()
            .and_then(|s| s.state())
            .unwrap_or(Value::Null)
    };
    if op == "--layout-live" {
        return Ok(json!({"live":live()}));
    }
    if op == "--switch-layout" {
        let req = theme_selection::read_request()?;
        return Session::connect()?.switch(&req);
    }
    let state = theme_selection::platform(PLATFORM, &["--layout-state"]).await?;
    if op == "--keyboard-layouts" {
        let catalog = theme_selection::platform(PLATFORM, &["--layout-catalog"])
            .await
            .unwrap_or_else(|_| json!({"catalog":[]}));
        return Ok(json!({"state":state["state"],"catalog":catalog["catalog"],"live":live()}));
    }
    let req = theme_selection::read_request()?;
    let _guard = theme_selection::session_lock(LOCK)?;
    let before = &state["state"];
    if before != &req["before"] {
        return Err("changed");
    }
    if before["system"] == true {
        return Err("locked");
    }
    let order = array(&req, "order")?;
    let catalog = if order.iter().any(|item| !item.is_u64()) {
        theme_selection::platform(PLATFORM, &["--layout-catalog"]).await?
    } else {
        json!({"catalog":[]})
    };
    let after = project(before, order, array(&catalog, "catalog")?)?;
    let change = json!({"before":before,"after":after}).to_string();
    theme_selection::platform(PLATFORM, &["--write-layouts", &change]).await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn edits_keep_labels_variants_and_legacy_rows_together() {
        let before =
            json!({"layouts":["ch","us","custom"],"variants":["fr"],"labels":["Arbeit","Test"]});
        let catalog = [json!(["de", "", "German"])];
        let edit = project(
            &before,
            &[json!(2), json!({"id":"de","variant":""}), json!(0)],
            &catalog,
        )
        .unwrap();
        assert_eq!(
            edit,
            json!({"layouts":["custom","de","ch"],"variants":["","","fr"],"labels":["","","Arbeit"]})
        );
        assert!(project(&before, &[json!(0), json!(0)], &catalog).is_err());
        assert!(project(&before, &[json!({"id":"other","variant":""})], &catalog).is_err());
        assert!(
            project(
                &json!({"layouts":[],"variants":["orphan"],"labels":[]}),
                &[],
                &catalog
            )
            .is_err()
        );
    }
}
