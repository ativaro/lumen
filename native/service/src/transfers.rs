//! Consume an existing one-shot grant. The caller already holds the native copy supervisor lease.
use crate::{engine::Failure, store, texts::Texts};
use serde_json::{Value, json};
use std::time::{SystemTime, UNIX_EPOCH};

pub async fn claim(request: &Value, t: &Texts) -> Result<Value, Failure> {
    let id = request["id"]
        .as_str()
        .filter(|id| {
            id.len() == 32
                && id
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .ok_or_else(Failure::invalid)?
        .to_owned();
    let revision = request["revision"]
        .as_u64()
        .filter(|n| (1..i64::MAX as u64).contains(n))
        .ok_or_else(Failure::invalid)?;
    let path = request["store"].as_str().ok_or_else(Failure::invalid)?;
    store::store(path, t, move |db| {
        let key = format!("transfer/{id}");
        let Some(raw) = store::read(db, &key)? else {
            return Ok(json!({"claimed":false}));
        };
        let mut ticket: Value = serde_json::from_str(&raw).unwrap_or_default();
        let watch = &ticket["followup"];
        if ticket["id"] != id
            || ticket["action"] != "copy"
            || !ticket["copy_plan"]
                .as_object()
                .is_some_and(|p| !p.is_empty())
            || !ticket["stage_identity"]
                .as_array()
                .is_some_and(|s| s.len() == 2 && s.iter().all(Value::is_u64))
            || !matches!(ticket["discard"], Value::Null | Value::Bool(false))
            || !matches!(ticket["status"].as_str(), Some("paused" | "failed"))
            || watch["state"] != "ready"
            || watch["enabled"] != true
            || watch["resume"] != true
            || watch["revision"].as_u64() != Some(revision)
        {
            return Ok(json!({"claimed":false}));
        }
        let watch = &mut ticket["followup"];
        watch["enabled"] = json!(false);
        watch["resume"] = json!(false);
        watch["pending_notice"] = json!(false);
        watch["state"] = json!("off");
        watch["revision"] = json!(revision + 1);
        ticket["status"] = json!("queued");
        ticket["cancel"] = json!(false);
        ticket["errors"] = json!([]);
        ticket["updated"] = json!(
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs_f64()
        );
        // Compare the entire receipt. A concurrent cancellation, edit or second claim wins atomically.
        let changed = db.execute(
            "UPDATE settings SET value=?1 WHERE key=?2 AND value=?3",
            [ticket.to_string(), key, raw],
        )?;
        Ok(json!({"claimed":changed==1}))
    })
    .await
}
