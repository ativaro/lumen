//! Read back the running compositor after a persistent effect preference changes.
use super::{Result, platform};
use dbus::blocking::{Connection, stdintf::org_freedesktop_dbus::Properties};
use serde_json::{Value, json};
use std::{collections::HashSet, time::Duration};

const BUS: &str = "org.kde.KWin";
const INTERFACE: &str = "org.kde.kwin.Effects";

fn loaded(conn: Option<&Connection>) -> Option<HashSet<String>> {
    let session = conn?.with_proxy(BUS, "/Effects", Duration::from_secs(1));
    let ids: Vec<String> = session.get(INTERFACE, "loadedEffects").ok()?;
    Some(ids.into_iter().collect())
}

fn confirmed(reply: &Value, live: &HashSet<String>) -> bool {
    reply["edits"].as_object().is_some_and(|edits| {
        edits
            .keys()
            .all(|id| match reply["effects"][id]["enabled"].as_i64() {
                Some(0) => !live.contains(id),
                Some(1) => live.contains(id),
                // A hardware-dependent default has no fixed target; show the actual loaded state.
                Some(-1) => true,
                _ => false,
            })
    })
}

pub(super) async fn control(request: Option<Value>) -> Result<Value> {
    let conn = Connection::new_session().ok();
    let mut live = loaded(conn.as_ref());
    let apply = request.is_some();
    let command = if let Some(data) = request {
        if live.is_none() {
            return Err("unavailable");
        }
        let id = data["id"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 255)
            .ok_or("invalid")?;
        let stamp = data["stamp"].as_str().ok_or("invalid")?;
        let choice = data["choice"]
            .as_str()
            .filter(|v| matches!(*v, "on" | "off" | "default"))
            .ok_or("invalid")?;
        json!({"op":"effect-apply","id":id,"choice":choice,"stamp":stamp})
    } else {
        json!({"op":"effects-state"})
    };
    let mut reply = platform(&command).await?;
    if !reply["effects"].is_object() {
        return Ok(reply);
    }
    if apply {
        for _ in 0..10 {
            live = loaded(conn.as_ref());
            if live.as_ref().is_none_or(|set| confirmed(&reply, set)) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        reply["confirmed"] = json!(live.as_ref().is_some_and(|set| confirmed(&reply, set)));
    }
    reply["session"] = json!(live.is_some());
    if let Some(rows) = reply["effects"].as_object_mut() {
        for (id, effect) in rows {
            effect["loaded"] = json!(live.as_ref().map(|set| set.contains(id)));
        }
    }
    Ok(reply)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn checks_changed_peers_and_accepts_the_compositors_dynamic_default() {
        let data = json!({"edits":{"zoom":"on","other":"off","auto":"default"},"effects":{"zoom":{"enabled":1},"other":{"enabled":0},"auto":{"enabled":-1}}});
        let mut live = HashSet::from(["zoom".into(), "other".into()]);
        assert!(!confirmed(&data, &live));
        live.remove("other");
        assert!(confirmed(&data, &live));
        live.insert("auto".into());
        assert!(confirmed(&data, &live));
    }
}
