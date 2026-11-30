//! Apply a set of connected outputs in one compositor transaction. The active
//! order also records the primary output, which KScreen can change on disable.
use super::{
    Result, doctor,
    layout::{self, Point},
    preview::confirmation,
    read, uuid,
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use tokio::{net::UnixStream, time::sleep};

#[derive(Clone, PartialEq)]
struct Outputs {
    order: Vec<String>,
    mirrors: BTreeMap<String, String>,
    positions: BTreeMap<String, Point>,
}

impl Outputs {
    fn read(state: &Value) -> Result<Self> {
        let mut active = Vec::new();
        let mut mirrors = BTreeMap::new();
        let mut positions = BTreeMap::new();
        for r in state["outputs"].as_array().ok_or("invalid")? {
            let k = r["key"]
                .as_str()
                .filter(|k| uuid(k))
                .ok_or("changed")?
                .to_owned();
            let source = r["mirrorOf"].as_str().ok_or("changed")?;
            if mirrors.insert(k.clone(), source.into()).is_some() {
                return Err("changed");
            }
            positions.insert(k.clone(), Point::read(r).ok_or("changed")?);
            if r["enabled"] == true {
                active.push((r["priority"].as_u64().ok_or("changed")?, k));
            }
        }
        active.sort();
        Ok(Self {
            order: active.into_iter().map(|(_, k)| k).collect(),
            mirrors,
            positions,
        })
    }

    fn selected(&self, state: &Value, selection: &str) -> Result<Self> {
        let selected: Vec<String> = serde_json::from_str(selection).map_err(|_| "invalid")?;
        let wanted: BTreeSet<_> = selected.iter().cloned().collect();
        if wanted.is_empty() {
            return Err("last_output");
        }
        if wanted.len() != selected.len() || !wanted.iter().all(|k| self.mirrors.contains_key(k)) {
            return Err("invalid");
        }
        let mut next = self.clone();
        next.order.retain(|k| wanted.contains(k));
        for row in state["outputs"].as_array().ok_or("invalid")? {
            let key = row["key"].as_str().ok_or("changed")?;
            let on = wanted.contains(key);
            if on == (row["enabled"] == true) {
                continue;
            }
            if row["canSwitch"] != true {
                return Err("unsupported");
            }
            if on {
                next.order.push(key.into());
            }
        }
        if next.order == self.order {
            return Err("unchanged");
        }
        for k in &next.order {
            if next.mirrors[k] != "none" && !wanted.contains(&next.mirrors[k]) {
                next.mirrors.insert(k.clone(), "none".into());
            }
        }
        next.place_desktops(state)?;
        Ok(next)
    }

    fn place_desktops(&mut self, state: &Value) -> Result<()> {
        let rows = state["outputs"].as_array().ok_or("invalid")?;
        let mut pending = Vec::new();
        for k in &self.order {
            if self.mirrors[k] != "none" {
                continue;
            }
            let mut row = rows
                .iter()
                .find(|r| r["key"] == *k)
                .ok_or("changed")?
                .clone();
            row["enabled"] = json!(true);
            row["replicated"] = json!(false);
            if row["mode"].is_null() {
                row["mode"] = row["preferredMode"].clone();
            }
            pending.push(row);
        }
        if pending.is_empty() {
            return Err("last_output");
        }
        let mut placed = json!({"outputs":[pending.remove(0)]});
        while !pending.is_empty() {
            // Prefer attached outputs with a usable remembered position. This
            // also preserves an L-shaped layout independent of priority order.
            let mut choice = 0;
            let mut move_to = None;
            for (i, row) in pending.iter().enumerate() {
                let movement = layout::extend(&placed, row)?;
                if i == 0 {
                    move_to = movement.as_ref().map(|m| m.trial);
                }
                if movement.is_none() {
                    choice = i;
                    move_to = None;
                    break;
                }
            }
            let mut row = pending.remove(choice);
            if let Some(p) = move_to {
                self.positions
                    .insert(row["key"].as_str().ok_or("invalid")?.into(), p);
                row["position"] = p.value();
            }
            placed["outputs"].as_array_mut().ok_or("invalid")?.push(row);
        }
        Ok(())
    }

    async fn apply(&self, next: &Self) -> Result<()> {
        if next.order.is_empty() {
            return Err("last_output");
        }
        let mut args = Vec::new();
        for (k, source) in &next.mirrors {
            if !self.mirrors.contains_key(k) {
                return Err("changed");
            }
            let on = next.order.contains(k);
            if on != self.order.contains(k) {
                args.push(format!(
                    "output.{k}.{}",
                    if on { "enable" } else { "disable" }
                ));
            }
            if *source != self.mirrors[k] {
                args.push(format!("output.{k}.mirror.{source}"));
            }
            if next.positions[k] != self.positions[k] {
                args.push(next.positions[k].argument(k));
            }
        }
        if self.order != next.order {
            for (i, key) in next.order.iter().enumerate() {
                args.push(format!("output.{key}.priority.{}", i + 1));
            }
        }
        if !args.is_empty() {
            doctor(&args.iter().map(String::as_str).collect::<Vec<_>>()).await?;
        }
        Ok(())
    }

    // With a new topology (unplug, third-party change) recover the outputs we
    // turned off that are still present. Never turn off the last working screen
    // or replace somebody else's primary display or mirror link.
    fn recovery(&self, old: &Self, trial: &Self) -> Self {
        if self == trial {
            return old.clone();
        }
        let mut next = self.clone();
        // A newer position is independent of our output selection. Roll back the
        // selection when its membership, order and replica links still belong to us.
        if self.order == trial.order && self.mirrors == trial.mirrors {
            next.order.clone_from(&old.order);
        }
        for k in &old.order {
            if !trial.order.contains(k) && self.mirrors.contains_key(k) && !next.order.contains(k) {
                next.order.push(k.clone());
            }
        }
        for k in self.mirrors.keys() {
            if let (Some(old_pos), Some(trial_pos)) = (old.positions.get(k), trial.positions.get(k))
                && self.positions[k] == *trial_pos
                && old_pos != trial_pos
            {
                next.positions.insert(k.clone(), *old_pos);
            }
            if let (Some(old_src), Some(trial_src)) = (old.mirrors.get(k), trial.mirrors.get(k))
                && old_src != trial_src
                && self.mirrors[k] == *trial_src
                && (old_src == "none"
                    || (next.order.contains(old_src)
                        && self.mirrors.get(old_src).is_some_and(|s| s == "none")))
            {
                next.mirrors.insert(k.clone(), old_src.clone());
            }
        }
        next
    }
}

async fn restore(old: &Outputs, trial: &Outputs) -> Result<()> {
    let current = Outputs::read(&read().await?)?;
    if &current == old {
        return Ok(());
    }
    let target = current.recovery(old, trial);
    current.apply(&target).await?;
    let actual = Outputs::read(&read().await?)?;
    if actual != target {
        return Err("rollback_failed");
    }
    if actual != *old {
        return Err("changed");
    }
    Ok(())
}

pub(super) async fn preview(
    socket: &mut UnixStream,
    state: &Value,
    selection: &str,
) -> Result<Value> {
    let old = Outputs::read(state)?;
    let next = old.selected(state, selection)?;
    let decision: Result<bool> = async {
        old.apply(&next).await?;
        let applied = read().await?;
        if Outputs::read(&applied)? != next
            || applied["outputs"]
                .as_array()
                .ok_or("invalid")?
                .iter()
                .any(|r| r["enabled"] == true && r["logicalSize"].is_null())
        {
            return Err("rejected");
        }
        let keep = confirmation(socket).await?;
        if keep && read().await?["switchStamp"] != applied["switchStamp"] {
            return Err("changed");
        }
        Ok(keep)
    }
    .await;
    if matches!(decision, Ok(true)) {
        return Ok(json!({"result":"kept"}));
    }
    for attempt in 0..3 {
        match restore(&old, &next).await {
            Ok(()) => return decision.map(|_| json!({"result":"restored"})),
            Err("changed") => return Err("changed"),
            Err(_) if attempt < 2 => sleep(Duration::from_millis(200)).await,
            Err(_) => return Err("rollback_failed"),
        }
    }
    Err("rollback_failed")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(id: u8, enabled: bool, switchable: bool) -> Value {
        json!({"key":format!("00000000-0000-0000-0000-{id:012}"),"enabled":enabled,
            "canSwitch":switchable, "mirrorOf":"none", "priority":id, "scale":1.0,
            "rotation":1,"mode":{"width":800,"height":600},"position":{"x":0,"y":0}})
    }

    #[test]
    fn fixed_outputs_are_preserved_and_overlapping_new_output_moves_to_free_edge() {
        let state = json!({"outputs":[row(1,true,false),row(2,false,true)]});
        let old = Outputs::read(&state).unwrap();
        let a = state["outputs"][0]["key"].as_str().unwrap();
        let b = state["outputs"][1]["key"].as_str().unwrap();
        assert!(matches!(
            old.selected(&state, &json!([b]).to_string()),
            Err("unsupported")
        ));
        let both = old.selected(&state, &json!([a, b]).to_string()).unwrap();
        assert_eq!(both.order, [a, b]);
        assert_eq!(both.positions[b].value(), json!({"x":800,"y":0}));
    }

    #[test]
    fn rollback_keeps_a_new_monitor_when_original_was_unplugged() {
        let state = json!({"outputs":[row(1,true,true),row(2,false,true)]});
        let old = Outputs::read(&state).unwrap();
        let b = state["outputs"][1]["key"].as_str().unwrap();
        let trial = old.selected(&state, &json!([b]).to_string()).unwrap();
        let current = Outputs::read(&json!({"outputs":[row(2,true,true)]})).unwrap();
        let recovered = current.recovery(&old, &trial);
        assert_eq!(recovered.order, [b]);
    }
}
