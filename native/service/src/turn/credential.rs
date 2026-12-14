//! Detect changes to the connections that a conversation started with.
//! Account selection and authentication are exclusively OpenCode's job.
use super::{Engine, Failure, Texts, engine};
use serde_json::Value;
use sha2::{Digest, Sha256};

const FIELD: &str = "lumen_credential";

fn marker(integration: &str, ids: &[String], salt: &str) -> Option<String> {
    if ids.is_empty() {
        return None;
    }
    let mut hash = Sha256::new();
    hash.update(salt);
    hash.update((integration.len() as u64).to_be_bytes());
    hash.update(integration);
    for id in ids {
        hash.update((id.len() as u64).to_be_bytes());
        hash.update(id);
    }
    Some(format!("{salt}:{}", engine::hex(&hash.finalize())))
}
fn unavailable(t: &Texts) -> Failure {
    Failure::new(t.tr(
        "Lumen kann den Zugang für dieses Gespräch gerade nicht prüfen. Bitte versuche es erneut.",
    ))
}

async fn current(
    instance: &Engine,
    model: &Value,
    salt: String,
    t: &Texts,
) -> Result<Option<String>, Failure> {
    let provider = model["providerID"].as_str().ok_or_else(|| unavailable(t))?;
    let Some(integration) = instance
        .client
        .provider_integration(provider)
        .await
        .map_err(|_| unavailable(t))?
    else {
        return Ok(None);
    };
    let ids = instance
        .client
        .connection_ids(&integration)
        .await
        .map_err(|_| unavailable(t))?;
    Ok(marker(&integration, &ids, &salt))
}
pub(super) async fn remember(
    instance: &Engine,
    model: &Value,
    metadata: &mut Value,
    t: &Texts,
) -> Result<(), Failure> {
    let salt = engine::random_token().map_err(|_| unavailable(t))?;
    if let Some(value) = current(instance, model, salt, t).await? {
        metadata[FIELD] = Value::String(value);
    }
    Ok(())
}

pub(super) async fn check(
    instance: &Engine,
    model: &Value,
    metadata: &Value,
    t: &Texts,
) -> Result<(), Failure> {
    // Older conversations and providers without a stored account have no marker.
    let Some(value) = metadata.get(FIELD) else {
        return Ok(());
    };
    let saved = value.as_str().ok_or_else(|| unavailable(t))?;
    let (salt, digest) = saved.split_once(':').ok_or_else(|| unavailable(t))?;
    if [salt, digest]
        .iter()
        .any(|s| s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err(unavailable(t));
    }
    let observed = current(instance, model, salt.to_owned(), t).await?;
    match observed.as_deref() {
        Some(current) if current == saved => Ok(()),
        Some(_) => Err(Failure::new(t.tr("Der Zugang für dieses Gespräch hat sich geändert. Dein Entwurf bleibt erhalten. Bitte öffne ein neues Gespräch."))),
        None => Err(unavailable(t)),
    }
}

pub(super) fn redact(session: &mut Value) {
    if let Some(metadata) = session.get_mut("metadata").and_then(Value::as_object_mut) {
        metadata.remove(FIELD);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn changes_are_scoped_to_one_integration_without_choosing_an_account() {
        let ids = ["first".to_owned(), "second".to_owned()];
        let original = marker("provider", &ids, "salt");
        assert!(original.is_some());
        assert!(!original.as_ref().unwrap().contains("first"));
        assert_eq!(marker("provider", &[], "salt"), None);
        assert_eq!(original, marker("provider", &ids, "salt"));
        assert_ne!(original, marker("provider", &ids, "other"));
        assert_ne!(original, marker("different", &ids, "salt"));
        assert_ne!(original, marker("provider", &ids[..1], "salt"));
        assert_ne!(
            original,
            marker("provider", &["second".into(), "first".into()], "salt")
        );
    }

    #[test]
    fn listing_keeps_conversation_fields_but_no_account_marker() {
        let mut row = json!({"id":"s","metadata":{"client":"lumen","lumen_credential":"private"}});
        redact(&mut row);
        assert_eq!(row, json!({"id":"s","metadata":{"client":"lumen"}}));
    }
}
