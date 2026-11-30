//! Change only the replica link. KWin owns scaling and presentation on the target.
use super::{
    Result, doctor,
    layout::{self, Move, Point},
    preview::{active, confirmation},
    read, uuid,
};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::{net::UnixStream, time::sleep};

fn source_of<'a>(state: &'a Value, key: &str) -> Result<&'a str> {
    active(state, key)?["mirrorOf"].as_str().ok_or("changed")
}

fn validate(state: &Value, key: &str, source: &str) -> Result<()> {
    if active(state, key)?["canSetMirror"] != true || key == source {
        return Err("layout");
    }
    if source != "none" && (!uuid(source) || active(state, source)?["canSupplyMirror"] != true) {
        return Err("layout");
    }
    Ok(())
}

async fn set(key: &str, source: &str, position: Option<Point>) -> Result<()> {
    let mirror = format!("output.{key}.mirror.{source}");
    let position = position.map(|p| p.argument(key));
    let mut args = vec![mirror.as_str()];
    args.extend(position.as_deref());
    doctor(&args).await?;
    Ok(())
}

// Keep later changes by another display editor, including a different mirror source.
async fn restore(key: &str, old: &str, trial: &str, movement: Option<&Move>) -> Result<()> {
    let state = read().await?;
    let current = source_of(&state, key)?;
    if current != old && current != trial {
        return Err("changed");
    }
    let position = Point::read(active(&state, key)?);
    let revert_position = movement
        .filter(|m| position == Some(m.trial))
        .map(|m| m.old);
    if current != old || revert_position.is_some() {
        validate(&state, key, old)?;
        set(key, old, revert_position).await?;
    }
    let now = read().await?;
    if source_of(&now, key)? != old {
        return Err("rollback_failed");
    }
    if let Some(m) = movement {
        match Point::read(active(&now, key)?) {
            Some(p) if p == m.old => {}
            Some(p) if p == m.trial => return Err("rollback_failed"),
            _ => return Err("changed"),
        }
    }
    Ok(())
}

pub(super) async fn preview(
    socket: &mut UnixStream,
    state: &Value,
    key: &str,
    trial: &str,
) -> Result<Value> {
    let old = source_of(state, key)?;
    validate(state, key, trial)?;
    if old == trial {
        return Err("invalid");
    }
    let movement = if trial == "none" {
        layout::extend(state, active(state, key)?)?
    } else {
        None
    };
    let position = movement.as_ref().map(|m| m.trial);
    let decision: Result<bool> = async {
        set(key, trial, position).await?;
        let applied = read().await?;
        if source_of(&applied, key)? != trial
            || (position.is_some() && Point::read(active(&applied, key)?) != position)
        {
            return Err("rejected");
        }
        let keep = confirmation(socket).await?;
        if keep {
            let current = read().await?;
            if source_of(&current, key)? != trial
                || current["layoutStamp"] != applied["layoutStamp"]
            {
                return Err("changed");
            }
        }
        Ok(keep)
    }
    .await;
    if matches!(decision, Ok(true)) {
        return Ok(json!({"result":"kept"}));
    }
    for attempt in 0..3 {
        match restore(key, old, trial, movement.as_ref()).await {
            Ok(()) => return decision.map(|_| json!({"result":"restored"})),
            Err("changed" | "layout") => return Err("changed"),
            Err(_) if attempt < 2 => sleep(Duration::from_millis(200)).await,
            Err(_) => return Err("rollback_failed"),
        }
    }
    Err("rollback_failed")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_self_chains_and_orphaning_existing_replicas() {
        let a = "00000000-0000-0000-0000-000000000001";
        let b = "00000000-0000-0000-0000-000000000002";
        let c = "00000000-0000-0000-0000-000000000003";
        let state = json!({"outputs":[
            {"key":a,"enabled":true,"canSupplyMirror":true,"canSetMirror":false},
            {"key":b,"enabled":true,"canSupplyMirror":false,"canSetMirror":true},
            {"key":c,"enabled":true,"canSupplyMirror":true,"canSetMirror":true}
        ]});
        assert!(validate(&state, c, c).is_err());
        assert!(validate(&state, c, b).is_err());
        assert!(validate(&state, a, c).is_err());
        assert!(validate(&state, b, "none").is_ok());
        assert!(validate(&state, c, a).is_ok());
    }
}
