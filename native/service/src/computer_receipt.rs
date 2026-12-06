//! A local decision can start its effect once, including across service death.
//! Output belongs to the person at the server. The receipt keeps only the decision,
//! the pairing, the fingerprint and a fixed outcome.
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::Value;
use sha2::{Digest, Sha256};

const UNAVAILABLE: &str = "Die lokale Handlungsquittung ist nicht verfügbar.";

#[derive(Debug, PartialEq)]
pub enum Admission {
    Start,
    Unknown,
    Finished(String),
}

pub fn admit(
    db: &Connection,
    pairing: &str,
    approval: &str,
    plan: &Value,
) -> Result<Admission, String> {
    let bytes = serde_json::to_vec(plan).map_err(|_| UNAVAILABLE)?;
    let fingerprint = Sha256::digest(bytes);
    // The reservation is committed before control returns to effectful code.
    db.execute_batch(
        "PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS action_receipts (
            approval TEXT PRIMARY KEY, pairing TEXT NOT NULL, plan_hash BLOB NOT NULL,
            outcome TEXT CHECK(outcome IN ('completed','failed','changed'))
        ) STRICT;",
    )
    .map_err(|_| UNAVAILABLE)?;
    if db
        .execute(
            "INSERT INTO action_receipts(approval,pairing,plan_hash) VALUES (?1,?2,?3)
                   ON CONFLICT(approval) DO NOTHING",
            params![approval, pairing, fingerprint.as_slice()],
        )
        .map_err(|_| UNAVAILABLE)?
        == 1
    {
        return Ok(Admission::Start);
    }
    let outcome: Option<Option<String>> = db
        .query_row(
            "SELECT outcome FROM action_receipts WHERE approval=?1 AND pairing=?2 AND plan_hash=?3",
            params![approval, pairing, fingerprint.as_slice()],
            |row| row.get(0),
        )
        .optional()
        .map_err(|_| UNAVAILABLE)?;
    match outcome {
        Some(Some(value)) => Ok(Admission::Finished(value)),
        Some(None) => Ok(Admission::Unknown),
        None => Err("Diese Entscheidung gehört zu einer anderen Verbindung oder Vorschau.".into()),
    }
}

pub fn finish(db: &Connection, approval: &str, pairing: &str, outcome: &str) -> Result<(), String> {
    let n=db.execute("UPDATE action_receipts SET outcome=?3 WHERE approval=?1 AND pairing=?2 AND outcome IS NULL",
        params![approval,pairing,outcome]).map_err(|_| UNAVAILABLE)?;
    if n == 1 {
        Ok(())
    } else {
        Err(UNAVAILABLE.into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_new_wording_or_pairing_does_not_restart_an_admitted_operation() {
        let db = Connection::open_in_memory().unwrap();
        let preview = json!({"command":"wc -l input.txt"});
        assert_eq!(
            admit(&db, "seat", "id", &preview).unwrap(),
            Admission::Start
        );
        assert_eq!(
            admit(&db, "seat", "id", &preview).unwrap(),
            Admission::Unknown
        );
        assert!(admit(&db, "other", "id", &preview).is_err());
        assert!(admit(&db, "seat", "id", &json!({"command":"ls"})).is_err());
        assert!(finish(&db, "id", "other", "completed").is_err());
        assert!(finish(&db, "id", "seat", "arbitrary output").is_err());
        finish(&db, "id", "seat", "completed").unwrap();
        assert_eq!(
            admit(&db, "seat", "id", &preview).unwrap(),
            Admission::Finished("completed".into())
        );
        assert!(finish(&db, "id", "seat", "failed").is_err());
    }
}
