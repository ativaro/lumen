use super::{Result, json_read, pactl, raw};
use serde_json::Value;
use std::time::Duration;

// Same identity as sound_data.snapshot, including older Pulse servers without object.serial.
fn token(cookie: &str, row: &Value) -> Option<String> {
    fn text(v: &Value) -> String {
        match v {
            Value::String(s) => s.clone(),
            Value::Number(n) => n.to_string(),
            _ => String::new(),
        }
    }
    let index = row["index"].as_u64()?;
    let props = &row["properties"];
    let mut serial = text(&props["object.serial"]);
    if serial.is_empty() {
        let client = match row.get("client") {
            Some(Value::Null) => "None".into(),
            Some(v) => text(v),
            None => String::new(),
        };
        serial = format!("{client}:{}", text(&props["application.process.id"]));
    }
    Some(format!("{cookie}:{index}:{serial}"))
}

fn find<'a>(rows: &'a Value, cookie: &str, id: &str) -> Result<&'a Value> {
    rows.as_array()
        .ok_or("invalid")?
        .iter()
        .find(|r| token(cookie, r).as_deref() == Some(id))
        .ok_or("changed")
}

fn channels(row: &Value) -> Result<Vec<u32>> {
    let order = row["channel_map"].as_str().ok_or("unsupported")?;
    let levels = order
        .split(',')
        .map(|name| {
            row["volume"][name.trim()]["value"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or("unsupported")
        })
        .collect::<Result<Vec<_>>>()?;
    if levels.is_empty() || levels.len() > 32 {
        return Err("unsupported");
    }
    Ok(levels)
}

async fn snapshot() -> Result<(String, Value)> {
    let (info, rows) = tokio::try_join!(
        json_read(&["-f", "json", "info"]),
        json_read(&["-f", "json", "list", "source-outputs"])
    )?;
    Ok((info["cookie"].as_str().ok_or("invalid")?.to_owned(), rows))
}

pub(super) async fn change(id: &str, action: &str, value: &str) -> Result<Value> {
    let (cookie, rows) = snapshot().await?;
    let row = find(&rows, &cookie, id)?;
    if row["client"].is_null() && !row["owner_module"].is_null() {
        return Err("unsupported");
    }
    let index = row["index"].to_string();
    let mut levels = Vec::new();
    let mut source = Value::Null;
    match action {
        "mute" if matches!(value, "1" | "0") => {
            pactl(&["set-source-output-mute", &index, value]).await?;
        }
        "volume" => {
            let gain = value
                .parse::<u32>()
                .ok()
                .filter(|v| *v <= 100)
                .ok_or("invalid")?;
            levels = channels(row)?;
            super::scale_levels(&mut levels, raw(gain));
            let mut cmd = vec!["set-source-output-volume".to_string(), index];
            cmd.extend(levels.iter().map(u32::to_string));
            pactl(&cmd.iter().map(String::as_str).collect::<Vec<_>>()).await?;
        }
        "source" => {
            let inputs = json_read(&["-f", "json", "list", "sources"]).await?;
            let input = find(&inputs, &cookie, value)?;
            source = input["index"].clone();
            pactl(&["move-source-output", &index, &source.to_string()]).await?;
        }
        _ => return Err("invalid"),
    }
    for attempt in 0..5 {
        if attempt > 0 {
            tokio::time::sleep(Duration::from_millis(65)).await;
        }
        let (current_cookie, rows) = snapshot().await?;
        let after = find(&rows, &current_cookie, id)?;
        let verified = match action {
            "source" => after["source"] == source,
            "mute" => after["mute"] == (value == "1"),
            _ => {
                let actual = channels(after)?;
                after["channel_map"] == row["channel_map"]
                    && actual.len() == levels.len()
                    && actual
                        .iter()
                        .zip(&levels)
                        .all(|(a, b)| a.abs_diff(*b) <= 96)
            }
        };
        if verified {
            return Ok(serde_json::json!({"ok":true}));
        }
    }
    Err("rejected")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn token_follows_server_and_instance_with_legacy_fallback() {
        let r = json!({"index":18,"client":"2","properties":{"application.process.id":"123"}});
        assert_eq!(token("ab:cd", &r).as_deref(), Some("ab:cd:18:2:123"));
        let mut r = r;
        r["properties"]["object.serial"] = json!(701);
        let rows = json!([r]);
        assert!(find(&rows, "new", "ab:cd:18:701").is_err());
        assert!(find(&rows, "ab:cd", "ab:cd:18:700").is_err());
        assert!(find(&rows, "ab:cd", "ab:cd:18:701").is_ok());
    }

    #[test]
    fn gain_uses_stream_channel_order_and_fails_for_missing_channels() {
        let mut r = json!({"channel_map":"front-right,front-left","volume":{
            "front-left":{"value":32768},"front-right":{"value":65536}}});
        let mut levels = channels(&r).unwrap();
        super::super::scale_levels(&mut levels, raw(50));
        assert_eq!(levels, [32768, 16384]);
        r["channel_map"] = json!("front-right,mono");
        assert!(channels(&r).is_err());
    }
}
