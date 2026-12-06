//! Re-read the claimed action from the configured server. Local IPC supplies only its ID and revision.
use crate::{bridge, computer_command, computer_files, computer_receipt, folders, seat};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::time::Duration;

const REFUSED: &str = "Die bestätigte Rechnerhandlung ist nicht verfügbar.";
fn uuid(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(i, b)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                b.is_ascii_hexdigit()
            }
        })
}
fn status(state: &str) -> Value {
    json!({"state":state,"stdout":"","stderr":"","truncated":false})
}

pub async fn answer(request: &Value) -> Value {
    // Bound local work even when several different tasks have a personal decision.
    static SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let Ok(slot) = SLOTS.try_acquire() else {
        return json!({"error":"busy"});
    };
    let own = seat::Own::process();
    let result = async {
        if !seat::proof_ok(&own, request["proof"].as_str().unwrap_or("")) {
            return Err(REFUSED.to_owned());
        }
        let link = seat::link(&own).ok_or(REFUSED)?;
        if request["device"].as_str() != Some(&link.device)
            || request["server"].as_str() != Some(&link.server)
        {
            return Err(REFUSED.into());
        }
        let id = request["id"].as_str().filter(|v| uuid(v)).ok_or(REFUSED)?;
        let revision = request["revision"]
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or(REFUSED)?;
        let pairing = folders::scope(&own)?;
        let connection = bridge::Connection {
            server: link.server,
            token: link.token,
            ca_file: link.ca_file,
            home: std::env::var_os("HOME").map(Into::into),
        };
        let reply = bridge::request(
            &connection,
            &format!("/bridge/actions/{id}"),
            None,
            Duration::from_secs(3),
        )
        .await
        .map_err(|_| REFUSED)?;
        if reply.status != 200 {
            return Err(REFUSED.into());
        }
        let row: Value = serde_json::from_slice(&reply.body).map_err(|_| REFUSED)?;
        if row["id"] != id
            || row["device_id"] != link.device
            || row["app"] != "computer_effect"
            || row["state"] != "claimed"
            || row["valid"] != true
            || row["revision"].as_u64() != Some(revision)
        {
            return Err(REFUSED.into());
        }
        let effect = row["effect"].clone();
        tokio::task::spawn_blocking(move || {
            let _slot = slot;
            apply(&own, &pairing, &effect)
        })
        .await
        .map_err(|_| REFUSED)?
    }
    .await;
    result.unwrap_or_else(|_| json!({"error":REFUSED}))
}

fn apply(own: &seat::Own, pairing: &str, plan: &Value) -> Result<Value, String> {
    let id = plan["approval"]
        .as_str()
        .filter(|v| uuid(v))
        .ok_or(REFUSED)?;
    if folders::scope(own)? != pairing {
        return Err(REFUSED.into());
    }
    let db = folders::store(own)?;
    let selection: computer_files::Selection =
        serde_json::from_value(plan["selection"].clone()).map_err(|_| REFUSED)?;
    match computer_receipt::admit(&db, pairing, id, plan)? {
        computer_receipt::Admission::Start => (),
        computer_receipt::Admission::Unknown => return Ok(status("unknown")),
        computer_receipt::Admission::Finished(state) => return Ok(status(&state)),
    }
    let result = match computer_files::material(&db, pairing, &selection, own) {
        Ok(material)
            if material.preview == plan["snapshot"]
                && folders::scope(own).as_deref() == Ok(pairing) =>
        {
            let computer_files::Action::Command { command, .. } = selection.action;
            let inputs = material
                .files
                .into_iter()
                .map(|(name, bytes)| computer_command::Input {
                    name,
                    data: STANDARD.encode(bytes),
                })
                .collect();
            match computer_command::run(id, &computer_command::Script { command, inputs }) {
                Ok(value) => value,
                // Failure to collect a started process is not evidence that nothing ran.
                Err(_) => return Ok(status("unknown")),
            }
        }
        _ => status("changed"),
    };
    computer_receipt::finish(&db, id, pairing, result["state"].as_str().ok_or(REFUSED)?)?;
    Ok(result)
}
