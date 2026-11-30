// Per-application monitor targets. Native KWin rules can store only a mutable screen index.
use super::{PLATFORM, theme_selection};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Output {
    name: String,
    manufacturer: String,
    model: String,
    serial: String,
}

fn valid_text(value: &str, limit: usize) -> bool {
    value.len() <= limit && !value.chars().any(char::is_control)
}

fn valid_app(app: &str) -> bool {
    !app.is_empty() && app == app.trim() && valid_text(app, 320)
}

impl Output {
    fn valid(&self) -> bool {
        !self.name.trim().is_empty()
            && self.name != "Placeholder-1"
            && [&self.name, &self.manufacturer, &self.model, &self.serial]
                .iter()
                .all(|value| valid_text(value, 512))
    }

    fn same_target(&self, other: &Self) -> bool {
        self.manufacturer == other.manufacturer
            && self.model == other.model
            && self.serial == other.serial
            && (!self.serial.is_empty() || self.name == other.name)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Placement {
    app: String,
    output: Output,
}

fn rows(view: &Value) -> Option<Vec<Placement>> {
    let values: Vec<Placement> = serde_json::from_value(view["rows"].clone()).ok()?;
    let mut apps = HashSet::new();
    if values.len() > 128
        || values
            .iter()
            .any(|p| !valid_app(&p.app) || !p.output.valid() || !apps.insert(&p.app))
    {
        return None;
    }
    Some(values)
}

fn catalogue(view: &Value) -> Vec<Output> {
    let Some(items) = view["outputs"].as_array() else {
        return vec![];
    };
    items
        .iter()
        .filter_map(|item| {
            let output: Output = serde_json::from_value(item.clone()).ok()?;
            output.valid().then_some(output)
        })
        .collect()
}

fn list(mut view: Value) -> Result<Value, &'static str> {
    if view["stamp"].as_str().is_none_or(|s| s.len() != 64)
        || !view["locked"].is_boolean()
        || !view["rows"].is_array()
        || !view["outputs"].is_array()
        || !matches!(
            view["status"].as_str(),
            Some("ready" | "missing" | "disabled" | "unavailable")
        )
    {
        return Err("unavailable");
    }
    if rows(&view).is_none() {
        view["rows"] = json!([]);
        view["locked"] = json!(true);
    }
    view["outputs"] = json!(catalogue(&view));
    Ok(view)
}

fn patch(view: &Value, req: &Value) -> Result<Value, &'static str> {
    let fields = req.as_object().ok_or("invalid")?;
    if fields.len() != 3 || !fields.contains_key("output") || !req["stamp"].is_string() {
        return Err("invalid");
    }
    if req["stamp"] != view["stamp"] {
        return Err("changed");
    }
    if view["locked"] != false {
        return Err("locked");
    }
    if view["status"] != "ready" {
        return Err("unavailable");
    }
    let app = req["app"]
        .as_str()
        .filter(|s| valid_app(s))
        .ok_or("invalid")?;
    let mut all = rows(view).ok_or("locked")?;
    let index = all.iter().position(|r| r.app == app);
    if req["output"].is_null() {
        all.remove(index.ok_or("changed")?);
    } else {
        let value: Output = serde_json::from_value(req["output"].clone()).map_err(|_| "invalid")?;
        if !value.valid() {
            return Err("invalid");
        }
        let candidates = catalogue(view);
        let mut matches = candidates.iter().filter(|output| value.same_target(output));
        if matches.next() != Some(&value) || matches.next().is_some() {
            return Err("changed");
        }
        if let Some(i) = index {
            all[i].output = value;
        } else {
            if all.len() >= 128 {
                return Err("limit");
            }
            all.push(Placement {
                app: app.into(),
                output: value,
            });
        }
    }
    if serde_json::to_vec(&all).map_err(|_| "invalid")?.len() > 65536 {
        return Err("limit");
    }
    Ok(json!({"stamp":view["stamp"], "rows":all}))
}

pub(super) async fn handle(op: &str) -> Result<Value, &'static str> {
    if op == "--window-placements" {
        return list(theme_selection::platform(PLATFORM, &["--placements"]).await?);
    }
    let request = theme_selection::read_request()?;
    let _lock = theme_selection::session_lock("lumen-window-placements.lock")?;
    let view = list(theme_selection::platform(PLATFORM, &["--placements"]).await?)?;
    let update = patch(&view, &request)?;
    let saved =
        theme_selection::platform(PLATFORM, &["--write-placements", &update.to_string()]).await?;
    if saved["rows"] != update["rows"] {
        return Err("changed");
    }
    let mut result = saved;
    result["outputs"] = view["outputs"].clone();
    list(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn target(name: &str, serial: &str) -> Value {
        json!({"name":name,"manufacturer":"Test","model":"LCD","serial":serial})
    }

    fn snapshot(outputs: Value) -> Value {
        json!({"rows":[],"stamp":"4".repeat(64),"locked":false,"status":"ready","outputs":outputs})
    }

    fn request(view: &Value, output: Value) -> Value {
        json!({"app":"org.example.App", "stamp":view["stamp"], "output":output})
    }

    #[test]
    fn only_distinct_connected_targets_can_be_chosen() {
        let a = target("DP-1", "one");
        let b = target("HDMI-1", "one");
        let socket = target("DP-3", "");
        let second_socket = target("DP-4", "");
        let view = snapshot(json!([
            a,
            b,
            socket,
            second_socket,
            target("Placeholder-1", "")
        ]));
        assert_eq!(
            list(view.clone()).unwrap()["outputs"],
            json!([a, b, socket, second_socket])
        );
        assert_eq!(patch(&view, &request(&view, a)), Err("changed"));
        let saved = patch(&view, &request(&view, socket.clone())).unwrap();
        assert_eq!(saved["rows"][0]["output"], socket);
        assert_eq!(
            patch(&view, &request(&view, target("DP-3", "added"))),
            Err("changed")
        );
    }

    #[test]
    fn malformed_books_and_stale_requests_never_discard_rows() {
        let mut view = snapshot(json!([target("DP-1", "one")]));
        let req = request(&view, target("DP-1", "one"));
        let saved = patch(&view, &req).unwrap();
        view["rows"] = saved["rows"].clone();
        assert_eq!(
            patch(&view, &request(&view, Value::Null)).unwrap()["rows"],
            json!([])
        );
        let mut incomplete = req.clone();
        incomplete.as_object_mut().unwrap().remove("output");
        assert_eq!(patch(&view, &incomplete), Err("invalid"));
        view["stamp"] = json!("other");
        assert_eq!(patch(&view, &req), Err("changed"));
        view["stamp"] = req["stamp"].clone();
        view["rows"]
            .as_array_mut()
            .unwrap()
            .push(saved["rows"][0].clone());
        assert_eq!(list(view.clone()).unwrap()["locked"], true);
        assert_eq!(patch(&view, &req), Err("locked"));
    }
}
