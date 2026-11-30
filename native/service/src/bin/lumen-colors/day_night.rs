//! Validate the complete proposed schedule before committing against its original revision.
use super::{Result, platform};
use serde_json::{Value, json};

fn clock(value: &Value) -> Option<u32> {
    let text = value.as_str()?.as_bytes();
    if text.len() != 8 || text[2] != b':' || text[5] != b':' {
        return None;
    }
    let pair = |offset: usize| {
        let digits = &text[offset..offset + 2];
        digits
            .iter()
            .all(u8::is_ascii_digit)
            .then(|| u32::from(digits[0] - b'0') * 10 + u32::from(digits[1] - b'0'))
    };
    let (h, m, s) = (pair(0)?, pair(3)?, pair(6)?);
    (h < 24 && m < 60 && s < 60).then_some(h * 3600 + m * 60 + s)
}

fn validate(mut state: Value, request: &Value) -> Result<()> {
    if request["stamp"].as_str().is_none() || request["stamp"] != state["stamp"] {
        return Err("changed");
    }
    let changes = request["changes"]
        .as_object()
        .filter(|c| !c.is_empty())
        .ok_or("invalid")?;
    for (key, value) in changes {
        let valid = match key.as_str() {
            "source" => matches!(value.as_str(), Some("Location" | "Times")),
            "automaticLocation" => value.is_boolean(),
            "sunriseStart" | "sunsetStart" => clock(value).is_some(),
            "transitionDuration" => value.as_u64().is_some_and(|v| (60..=36000).contains(&v)),
            "manualLatitude" => value.as_f64().is_some_and(|v| (-90.0..=90.0).contains(&v)),
            "manualLongitude" => value
                .as_f64()
                .is_some_and(|v| (-180.0..=180.0).contains(&v)),
            _ => false,
        };
        if !valid {
            return Err("invalid");
        }
        if state["locked"][key] == true {
            return Err("locked");
        }
        state[key] = value.clone();
    }
    if state["source"] == "Times" {
        let distance = clock(&state["sunriseStart"])
            .ok_or("invalid")?
            .abs_diff(clock(&state["sunsetStart"]).ok_or("invalid")?);
        let length = state["transitionDuration"].as_u64().ok_or("invalid")?;
        if distance == 0 || length > u64::from(distance.min(86400 - distance)) {
            return Err("overlap");
        }
    }
    Ok(())
}

// Query the existing provider by unique bus name. Reading this view must never start geolocation.
pub(super) fn forecast() -> Result<Value> {
    use dbus::{arg::PropMap, blocking::Connection};
    use std::time::Duration;
    let bus = Connection::new_session().map_err(|_| "unavailable")?;
    let timeout = Duration::from_millis(800);
    let daemon = bus.with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", timeout);
    let (owner,): (String,) = daemon
        .method_call(
            "org.freedesktop.DBus",
            "GetNameOwner",
            ("org.kde.NightTime",),
        )
        .map_err(|_| "unavailable")?;
    let provider = bus.with_proxy(owner, "/org/kde/NightTime/Manager", timeout);
    let interface = "org.kde.NightTime.Manager";
    let (data,): (PropMap,) = provider
        .method_call(interface, "Subscribe", (PropMap::new(),))
        .map_err(|_| "unavailable")?;
    if let Some(cookie) = data.get("Cookie").and_then(|v| v.0.as_u64()) {
        let _: std::result::Result<(), _> =
            provider.method_call(interface, "Unsubscribe", (cookie as u32,));
    }
    let schedule = data.get("Schedule").ok_or("unavailable")?;
    let mut fields = schedule.0.as_iter().ok_or("unavailable")?;
    if fields.next().and_then(|a| a.as_str()) != Some("dynamic") {
        return Err("unavailable");
    }
    let rows = fields
        .next()
        .and_then(|v| v.as_iter()?.next()?.as_iter())
        .ok_or("unavailable")?;
    let mut days = Vec::new();
    for row in rows.take(32) {
        let mut values = row.as_iter().ok_or("unavailable")?;
        let mut next = || values.next().and_then(|v| v.as_i64()).ok_or("unavailable");
        let noon = next()?;
        let morning = next()?;
        let _morning_end = next()?;
        let evening = next()?;
        days.push(json!({"noon":noon,"morning":morning,"evening":evening}));
    }
    Ok(json!({"days":days}))
}

pub(super) async fn control(request: Option<Value>) -> Result<Value> {
    let result = platform(&json!({"op":"schedule-state"})).await?;
    let Some(mut req) = request else {
        return Ok(result);
    };
    let Some(state) = result.get("state") else {
        return Ok(result);
    };
    validate(state.clone(), &req)?;
    req["op"] = json!("schedule-apply");
    platform(&req).await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn transitions_respect_both_sides_of_midnight() {
        let state = json!({"stamp":"x","source":"Times","sunriseStart":"23:55:00","sunsetStart":"00:10:00","transitionDuration":60});
        for (seconds, expected) in [(900, Ok(())), (901, Err("overlap"))] {
            assert_eq!(
                validate(
                    state.clone(),
                    &json!({"stamp":"x","changes":{"transitionDuration":seconds}})
                ),
                expected
            );
        }
        for time in ["24:00:00", "00:60:00", "00:00:60", "٠١:00:00"] {
            assert_eq!(clock(&json!(time)), None);
        }
    }
}
