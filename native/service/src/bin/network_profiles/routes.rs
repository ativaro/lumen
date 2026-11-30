//! Edit persisted routes as a patch. Original D-Bus dictionaries retain every
//! attribute other than the four fields explicitly offered by the editor.
use super::{
    Result,
    ip_settings::{self, SettingsMap, dictionaries},
};
use dbus::arg::{PropMap, Variant};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashSet},
    net::IpAddr,
};

#[derive(Clone, Debug, Deserialize, Eq, Hash, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Route {
    destination: String,
    via: String,
    metric: Option<u32>,
    table: Option<u32>,
}

fn ip(text: &str, v4: bool) -> Option<IpAddr> {
    text.parse::<IpAddr>().ok().filter(|ip| ip.is_ipv4() == v4)
}

impl Route {
    fn parse(name: &str, value: &Value) -> Result<Self> {
        let mut row: Self = serde_json::from_value(value.clone()).map_err(|_| "route_fields")?;
        let v4 = name == "ipv4";
        let bits = if v4 { 32 } else { 128 };
        let (host, suffix) = row
            .destination
            .split_once('/')
            .map_or((row.destination.as_str(), None), |(host, n)| {
                (host, Some(n))
            });
        let addr = ip(host, v4).ok_or("route_dest")?;
        let prefix = suffix
            .map(str::parse::<u32>)
            .transpose()
            .map_err(|_| "route_dest")?
            .unwrap_or(bits);
        if prefix > bits {
            return Err("route_dest");
        }
        let n = match addr {
            IpAddr::V4(a) => u128::from(u32::from(a)),
            IpAddr::V6(a) => u128::from(a),
        };
        if n.trailing_zeros() < bits - prefix {
            return Err("route_network");
        }
        row.destination = format!("{addr}/{prefix}");
        if !row.via.is_empty() {
            let via = ip(&row.via, v4)
                .filter(|v| {
                    !v.is_unspecified()
                        && !v.is_multicast()
                        && !matches!(v,IpAddr::V4(a) if a.is_broadcast())
                })
                .ok_or("route_via")?;
            row.via = via.to_string();
        }
        if row.table == Some(0) {
            return Err("route_table");
        }
        Ok(row)
    }

    fn stored(props: &PropMap) -> Result<Self> {
        let string = |name: &str| {
            props
                .get(name)
                .map(|v| v.0.as_str().ok_or("unsupported"))
                .transpose()
        };
        let number = |name: &str| {
            props
                .get(name)
                .map(|v| {
                    v.0.as_u64()
                        .and_then(|n| n.try_into().ok())
                        .ok_or("unsupported")
                })
                .transpose()
        };
        Ok(Self {
            destination: format!(
                "{}/{}",
                string("dest")?.ok_or("unsupported")?,
                number("prefix")?.ok_or("unsupported")?
            ),
            via: string("next-hop")?.unwrap_or("").to_string(),
            metric: number("metric")?,
            table: number("table")?.filter(|n| *n != 0),
        })
    }

    fn write(&self, props: &mut PropMap) -> Result<()> {
        let (host, prefix) = self.destination.split_once('/').ok_or("route_dest")?;
        props.insert("dest".into(), Variant(Box::new(host.to_owned())));
        props.insert(
            "prefix".into(),
            Variant(Box::new(prefix.parse::<u32>().map_err(|_| "route_dest")?)),
        );
        if self.via.is_empty() {
            props.remove("next-hop");
        } else {
            props.insert("next-hop".into(), Variant(Box::new(self.via.clone())));
        }
        for (key, number) in [("metric", self.metric), ("table", self.table)] {
            if let Some(n) = number {
                props.insert(key.into(), Variant(Box::new(n)));
            } else {
                props.remove(key);
            }
        }
        Ok(())
    }
}

fn attributes(props: &PropMap) -> BTreeMap<String, String> {
    props
        .iter()
        .filter(|(k, _)| {
            !matches!(
                k.as_str(),
                "dest" | "prefix" | "next-hop" | "metric" | "table"
            )
        })
        .map(|(k, v)| {
            let value =
                v.0.as_str()
                    .map(str::to_owned)
                    .or_else(|| v.0.as_i64().map(|n| n.to_string()))
                    .or_else(|| v.0.as_u64().map(|n| n.to_string()))
                    .unwrap_or_else(|| format!("{:?}", v.0));
            (k.clone(), value)
        })
        .collect()
}

fn enabled(group: &PropMap) -> bool {
    matches!(
        group.get("method").and_then(|v| v.0.as_str()),
        Some("manual" | "auto" | "dhcp" | "link-local" | "shared")
    )
}

fn list(settings: &SettingsMap, name: &str) -> Result<Value> {
    let Some(group) = settings.get(name).filter(|g| enabled(g)) else {
        return Ok(Value::Null);
    };
    let mut rows = Vec::new();
    for (index, props) in dictionaries(group, "route-data", "routes")?
        .iter()
        .enumerate()
    {
        rows.push(
            json!({"index": index,"route":Route::stored(props)?,"attributes":attributes(props)}),
        );
    }
    Ok(json!(rows))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    index: Option<usize>,
    route: Option<Value>,
}

fn change(group: &mut PropMap, name: &str, patch: &[Value]) -> Result<()> {
    if !enabled(group) {
        return Err("unsupported");
    }
    let mut rows = dictionaries(group, "route-data", "routes")?
        .into_iter()
        .map(Some)
        .collect::<Vec<_>>();
    let count = rows.len();
    let mut touched = HashSet::new();
    for entry in patch {
        if entry.get("index").is_none() || entry.get("route").is_none() {
            return Err("invalid");
        }
        let edit: Edit = serde_json::from_value(entry.clone()).map_err(|_| "invalid")?;
        if let Some(i) = edit.index
            && (i >= count || !touched.insert(i))
        {
            return Err("invalid");
        }
        match (edit.index, edit.route) {
            (Some(i), None) => rows[i] = None,
            (i, Some(value)) => {
                let route = Route::parse(name, &value)?;
                let mut props = i.and_then(|n| rows[n].take()).unwrap_or_default();
                route.write(&mut props)?;
                if let Some(n) = i {
                    rows[n] = Some(props);
                } else {
                    rows.push(Some(props));
                }
            }
            _ => return Err("invalid"),
        }
    }
    let output = rows.into_iter().flatten().collect::<Vec<_>>();
    let mut identities = HashSet::new();
    for row in &output {
        if !identities.insert((Route::stored(row)?, attributes(row))) {
            return Err("route_duplicate");
        }
    }
    group.insert("route-data".into(), Variant(Box::new(output)));
    Ok(())
}

pub(super) fn check(name: &str) -> Result<Value> {
    Ok(json!({"route":Route::parse(name,&ip_settings::request()?)?}))
}

pub(super) fn handle(id: &str, save: bool) -> Result<Value> {
    ip_settings::transaction(id, |revision, settings| {
        if !save {
            return Ok((
                json!({"state":{"revision":revision,"ipv4":list(settings,"ipv4")?, "ipv6":list(settings,"ipv6")?}}),
                false,
            ));
        }
        let request = ip_settings::request()?;
        if request.get("revision") != Some(revision) {
            return Err("changed");
        }
        let changes = request["changes"].as_object().ok_or("invalid")?;
        if changes
            .keys()
            .any(|k| !matches!(k.as_str(), "ipv4" | "ipv6"))
        {
            return Err("invalid");
        }
        let mut dirty = false;
        for (family, patch) in changes {
            let edits = patch.as_array().ok_or("invalid")?;
            if !edits.is_empty() {
                if let Err(reason) = change(
                    settings.get_mut(family).ok_or("unsupported")?,
                    family,
                    edits,
                ) {
                    return Ok((json!({"error":reason,"family":family}), false));
                }
                dirty = true;
            }
        }
        Ok((json!({"saved":true}), dirty))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn route(dest: &str) -> Value {
        json!({"destination":dest,"via":"","metric":null,"table":null})
    }

    #[test]
    fn subnet_boundary_default_route_and_host_destinations() {
        assert_eq!(
            Route::parse("ipv6", &route("::/0")).unwrap().destination,
            "::/0"
        );
        assert_eq!(
            Route::parse("ipv4", &route("192.0.2.7"))
                .unwrap()
                .destination,
            "192.0.2.7/32"
        );
        assert_eq!(
            Route::parse("ipv4", &route("192.0.2.7/24")),
            Err("route_network")
        );
        assert!(Route::parse("ipv6", &route("192.0.2.0/24")).is_err());
    }

    #[test]
    fn editing_and_removing_routes_preserves_typed_attributes_at_the_original_index() {
        let mut group = PropMap::new();
        group.insert("method".into(), Variant(Box::new("auto".to_owned())));
        let mut original = PropMap::new();
        Route::parse("ipv4", &route("192.0.2.0/24"))
            .unwrap()
            .write(&mut original)
            .unwrap();
        original.insert("mtu".into(), Variant(Box::new(1380u32)));
        let mut other = PropMap::new();
        Route::parse("ipv4", &route("203.0.113.0/24"))
            .unwrap()
            .write(&mut other)
            .unwrap();
        group.insert(
            "route-data".into(),
            Variant(Box::new(vec![other, original])),
        );
        change(
            &mut group,
            "ipv4",
            &[
                json!({"index": 0, "route": null}),
                json!({"index": 1, "route": route("198.51.100.0/24")}),
            ],
        )
        .unwrap();
        let rows = dictionaries(&group, "route-data", "routes").unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(
            Route::stored(&rows[0]).unwrap().destination,
            "198.51.100.0/24"
        );
        assert_eq!(rows[0]["mtu"].0.arg_type(), dbus::arg::ArgType::UInt32);
        assert_eq!(rows[0]["mtu"].0.as_u64(), Some(1380));
        let edits = [json!({"route": route("192.0.2.0/24")})];
        assert_eq!(change(&mut group, "ipv4", &edits), Err("invalid"));
    }
}
