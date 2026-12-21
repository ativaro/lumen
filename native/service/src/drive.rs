//! Reconcile a completed Drive inventory with the account's permanent deletion
//! events. No content, file paths or local fingerprints go to the server.
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    cursor: String,
    files: Vec<String>,
    folders: Vec<String>,
}

#[derive(Deserialize)]
struct Version {
    id: String,
    path: String,
    hash: String,
    trashed: bool,
}

#[derive(Deserialize)]
struct Local {
    path: String,
    hash: Option<String>,
    signature: Vec<i128>,
}

#[derive(Deserialize)]
struct Missing {
    base: Version,
    signature: Option<Vec<i128>>,
    local: Option<Local>,
    pending: bool,
}

impl Missing {
    fn action(&self) -> &'static str {
        let Some(file) = &self.local else {
            return "forget";
        };
        if !self.base.trashed
            && file.path == self.base.path
            && !self.base.hash.is_empty()
            && file.hash.as_ref() == Some(&self.base.hash)
            && self.signature.as_ref() == Some(&file.signature)
            && file.signature.len() == 5
        {
            "archive"
        } else {
            "review"
        }
    }
}

#[derive(Deserialize)]
struct Batch {
    cursor: String,
    files: Vec<Missing>,
    folders: Vec<String>,
    proof: Proof,
}

fn matches(expected: &[String], confirmed: &[String]) -> bool {
    let ids = expected.iter().collect::<BTreeSet<_>>();
    !ids.iter().any(|s| s.is_empty())
        && ids.len() == expected.len()
        && confirmed.len() == ids.len()
        && confirmed.iter().collect::<BTreeSet<_>>() == ids
}

fn verify(batch: Batch) -> Option<Value> {
    let files: Vec<_> = batch.files.iter().map(|f| f.base.id.clone()).collect();
    if !(1..=256).contains(&(files.len() + batch.folders.len()))
        || batch.cursor.is_empty()
        || batch.cursor != batch.proof.cursor
        || batch.files.iter().any(|entry| entry.pending)
        || !matches(&files, &batch.proof.files)
        || !matches(&batch.folders, &batch.proof.folders)
    {
        return None;
    }
    let actions: BTreeMap<_, _> = batch
        .files
        .iter()
        .map(|f| (&f.base.id, f.action()))
        .collect();
    Some(json!({"verified":true, "actions":actions}))
}

pub fn serve(request: &mut Map<String, Value>) -> Value {
    request
        .remove("batch")
        .and_then(|value| serde_json::from_value(value).ok())
        .and_then(verify)
        .unwrap_or_else(|| json!({"verified":false}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn batch() -> Value {
        json!({"cursor":"current","files":[{"base":{"id":"version","path":"item","hash":"hash","trashed":false},
            "local":{"path":"item","hash":"hash","signature":[1,2,3,4,5]},
            "pending":false,"signature":[1,2,3,4,5]}],"folders":["folder"],
            "proof":{"cursor":"current","files":["version"],"folders":["folder"]}})
    }
    fn decision(value: Value) -> Value {
        serve(json!({"batch":value}).as_object_mut().unwrap())
    }
    #[test]
    fn proof_must_be_complete_and_typed() {
        for (key, bad) in [
            ("cursor", json!("old")),
            ("files", json!([])),
            ("files", json!(["folder"])),
            ("files", json!(["version", "version"])),
            ("folders", json!(["another"])),
        ] {
            let mut b = batch();
            b["proof"][key] = bad;
            assert_eq!(decision(b)["verified"], false);
        }
        let mut b = batch();
        b["files"][0]["pending"] = json!(true);
        assert_eq!(decision(b)["verified"], false);
    }
    #[test]
    fn archive_only_the_same_unchanged_file() {
        assert_eq!(decision(batch())["actions"]["version"], "archive");
        for (field, change) in [
            ("hash", json!("new")),
            ("path", json!("moved")),
            ("signature", json!([1, 9, 3, 4, 5])),
        ] {
            let mut b = batch();
            b["files"][0]["local"][field] = change;
            assert_eq!(decision(b)["actions"]["version"], "review");
        }
        let mut b = batch();
        b["files"][0]["local"] = Value::Null;
        assert_eq!(decision(b)["actions"]["version"], "forget");
    }
}
