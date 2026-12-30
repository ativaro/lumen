//! A task event invalidates the view. Only the device's conversation list says which turn
//! is now last. A turn id from the event itself might belong to a different conversation.
use super::{Connection, Failure, Value, json, request, uuid};
use std::{collections::HashSet, time::Duration};

pub(super) struct Conversation {
    root: String,
    current: String,
}

async fn get(connection: &Connection, path: &str, t: Duration) -> Result<Value, Failure> {
    let reply = request(connection, path, None, t).await?;
    if reply.status != 200 {
        return Err(Failure::Closed);
    }
    serde_json::from_slice(&reply.body).map_err(|_| Failure::Incomplete)
}

impl Conversation {
    pub(super) fn from(request: &Value) -> Option<Self> {
        Some(Self {
            root: request["conversation"]
                .as_str()
                .filter(|s| uuid(s))?
                .to_owned(),
            current: request["current"].as_str().filter(|s| uuid(s))?.to_owned(),
        })
    }

    async fn latest(
        &self,
        connection: &Connection,
        t: Duration,
    ) -> Result<Option<String>, Failure> {
        let mut path = "/bridge/conversations".to_owned();
        let mut seen = HashSet::new();
        loop {
            let page = get(connection, &path, t).await?;
            let items = page["items"].as_array().ok_or(Failure::Incomplete)?;
            if let Some(turn) = items
                .iter()
                .find(|item| item["conversation_id"] == self.root)
            {
                let id = turn["id"]
                    .as_str()
                    .filter(|s| uuid(s))
                    .ok_or(Failure::Incomplete)?;
                return Ok(Some(id.to_owned()));
            }
            if page["next"].is_null() {
                return Ok(None);
            }
            let cursor = page["next"]
                .as_str()
                .filter(|s| uuid(s))
                .ok_or(Failure::Incomplete)?;
            if !seen.insert(cursor.to_owned()) {
                return Err(Failure::Incomplete);
            }
            path = format!("/bridge/conversations?before={cursor}");
        }
    }

    /// A reconnect may have missed more than one page. Stop at the visible turn, keeping
    /// earlier pages the person has already loaded in the view.
    pub(super) async fn change(
        &mut self,
        connection: &Connection,
        t: Duration,
    ) -> Result<Value, Failure> {
        let Some(id) = self.latest(connection, t).await? else {
            return Ok(json!({}));
        };
        if self.current == id {
            return Ok(json!({"changed": true}));
        }
        let row = get(connection, &format!("/bridge/tasks/{id}"), t).await?;
        if row["id"] != id || row["conversation_id"] != self.root {
            return Err(Failure::Incomplete);
        }
        let mut before = id.clone();
        let mut history = Vec::new();
        let mut seen = HashSet::new();
        loop {
            let page = get(connection, &format!("/bridge/tasks/{before}/history"), t).await?;
            let mut rows = page.as_array().ok_or(Failure::Incomplete)?.iter().rev();
            if rows.clone().next().is_none_or(|last| last["id"] != before) {
                return Err(Failure::Incomplete);
            }
            for turn in &mut rows {
                let key = turn["id"].as_str().ok_or(Failure::Incomplete)?;
                if !seen.insert(key.to_owned()) {
                    return Err(Failure::Incomplete);
                }
                history.push(turn.clone());
            }
            let parent = &history.last().ok_or(Failure::Incomplete)?["parent_id"];
            if seen.contains(&self.current) || parent == &self.current || parent.is_null() {
                break;
            }
            before = parent
                .as_str()
                .filter(|s| uuid(s) && !seen.contains(*s))
                .ok_or(Failure::Incomplete)?
                .to_owned();
        }
        history.reverse();
        self.current = id;
        Ok(json!({"task": row, "history": history}))
    }
}
