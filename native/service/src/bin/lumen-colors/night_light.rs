//! Live night-light control. KWin owns the temporary preview and its timeout.
use super::{Result, platform};
use dbus::{
    arg::PropMap,
    blocking::{Connection, stdintf::org_freedesktop_dbus::Properties},
};
use serde_json::{Value, json};
use std::time::Duration;

const BUS: &str = "org.kde.KWin.NightLight";
const PATH: &str = "/org/kde/KWin/NightLight";

fn runtime(props: &PropMap) -> Result<Value> {
    let flag = |name| {
        props
            .get(name)
            .and_then(|v| v.0.as_i64())
            .map(|v| v != 0)
            .ok_or("unavailable")
    };
    let number = |name| {
        props
            .get(name)
            .and_then(|v| v.0.as_u64())
            .ok_or("unavailable")
    };
    if !flag("available")? {
        return Err("unavailable");
    }
    Ok(
        json!({"enabled":flag("enabled")?, "inhibited":flag("inhibited")?,
              "running":flag("running")?, "daylight":flag("daylight")?, "target":number("targetTemperature")?,
              "current":number("currentTemperature")?, "mode":number("mode")?}),
    )
}

fn applied(state: &Value, live: &Value) -> bool {
    let day = state["mode"] != state["modes"]["Constant"] && live["daylight"] == true;
    live["enabled"] == state["active"]
        && live["mode"] == state["mode"]
        && (state["active"] == false
            || live["target"]
                == state[if day {
                    "dayTemperature"
                } else {
                    "nightTemperature"
                }])
}

pub(super) async fn control(op: &str, data: &Value) -> Result<Value> {
    let connection = Connection::new_session().map_err(|_| "unavailable")?;
    let session = connection.with_proxy(BUS, PATH, Duration::from_secs(2));
    let status = || runtime(&session.get_all(BUS).map_err(|_| "unavailable")?);
    // KWin can own its main session name shortly before the night-light plugin is ready.
    let mut properties = session.get_all(BUS);
    if op == "--night-light" {
        for _ in 0..6 {
            let starting = properties
                .as_ref()
                .err()
                .and_then(dbus::Error::name)
                .is_some_and(|name| {
                    matches!(
                        name,
                        "org.freedesktop.DBus.Error.ServiceUnknown"
                            | "org.freedesktop.DBus.Error.UnknownObject"
                            | "org.freedesktop.DBus.Error.UnknownInterface"
                            | "org.freedesktop.DBus.Error.NameHasNoOwner"
                    )
                });
            if !starting {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
            properties = session.get_all(BUS);
        }
    }
    let live = runtime(&properties.map_err(|_| "unavailable")?)?;
    match op {
        "--night-preview" => {
            let kelvin = data["temperature"]
                .as_u64()
                .filter(|n| (1000..=6500).contains(n))
                .ok_or("invalid")?;
            let (): () = session
                .method_call(BUS, "preview", (kelvin as u32,))
                .map_err(|_| "unavailable")?;
            Ok(json!({"preview":15}))
        }
        "--night-stop" => {
            let (): () = session
                .method_call(BUS, "stopPreview", ())
                .map_err(|_| "unavailable")?;
            Ok(json!({"stopped":true}))
        }
        "--night-light" | "--night-apply" => {
            let apply = op == "--night-apply";
            let mut req = json!({"op":if apply { "night-apply" } else { "night-state" }});
            if apply {
                req["changes"] = data
                    .get("changes")
                    .filter(|c| c.is_object())
                    .cloned()
                    .ok_or("invalid")?;
                req["stamp"] = json!(data["stamp"].as_str().ok_or("invalid")?);
            }
            let mut reply = platform(&req).await?;
            if reply.get("state").is_some() {
                reply["runtime"] = if apply {
                    let mut current = status().unwrap_or(Value::Null);
                    for _ in 0..5 {
                        if current.is_null() || applied(&reply["state"], &current) {
                            break;
                        }
                        tokio::time::sleep(Duration::from_millis(100)).await;
                        current = status().unwrap_or(Value::Null);
                    }
                    reply["confirmed"] = json!(applied(&reply["state"], &current));
                    current
                } else {
                    live
                };
            }
            Ok(reply)
        }
        _ => Err("invalid"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn confirmation_uses_the_compositors_target_during_a_transition() {
        let mut state = json!({"active":true,"mode":1,"modes":{"Constant":0},"dayTemperature":6000,"nightTemperature":4200});
        let mut live =
            json!({"enabled":true,"mode":1,"daylight":true,"target":6000,"current":5200});
        assert!(applied(&state, &live));
        live["daylight"] = json!(false);
        assert!(!applied(&state, &live));
        live["target"] = json!(4200);
        assert!(applied(&state, &live));
        state["mode"] = json!(0);
        assert!(!applied(&state, &live));
        live["mode"] = json!(0);
        live["daylight"] = json!(true);
        assert!(applied(&state, &live));
        state["active"] = json!(false);
        assert!(!applied(&state, &live));
        assert!(!applied(&state, &Value::Null));
    }
}
