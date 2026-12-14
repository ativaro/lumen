//! OpenCode 2 wire format. The service and the observer still see the same conversation.
//! Never retry a submission or infer a provider from the first available model.
use super::{Answer, Client, Error, FAILED, Method, StatusCode, segment};
use serde_json::{Value, json};

pub const V2_VERSION: &str = "2.4.6";

fn continuity_ready(data: &Value, plugin: &str) -> bool {
    let Some(path) = plugin
        .strip_prefix("file://")
        .filter(|p| p.starts_with('/'))
    else {
        return false;
    };
    let mut matching = data
        .as_array()
        .into_iter()
        .flatten()
        .filter(|p| p["id"] == "lumen-continuity");
    matching.next().is_some_and(|p| {
        p["state"]["status"] == "active"
            && p["source"]["type"] == "local"
            && p["source"]["path"] == path
    }) && matching.next().is_none()
}

fn list(v: &Value) -> Result<&[Value], Error> {
    v.as_array().map(Vec::as_slice).ok_or(FAILED)
}
fn string(v: &Value) -> Result<&str, Error> {
    v.as_str().filter(|s| !s.is_empty()).ok_or(FAILED)
}
fn session(mut v: Value) -> Result<Value, Error> {
    string(&v["id"])?;
    v["directory"] = v["location"]["directory"].clone();
    Ok(v)
}
fn creation(mut v: Value) -> Result<Value, Error> {
    if let Some(rules) = v.as_object_mut().ok_or(FAILED)?.remove("permission") {
        let mut permissions = vec![];
        for rule in list(&rules)? {
            permissions.push(json!({"action":string(&rule["permission"])?,"resource":string(&rule["pattern"])?,"effect":string(&rule["action"])?}));
        }
        v["permissions"] = Value::Array(permissions);
    }
    Ok(v)
}

fn messages(sid: &str, data: &Value) -> Result<Value, Error> {
    let mut rows = Vec::<Value>::new();
    let mut parent = None;
    // The API returns the newest page first. A completed text part isn't a
    // completed turn. Only the closing idle record can confirm that.
    for row in list(data)?.iter().rev() {
        let id = string(&row["id"])?;
        // Never put the provider's response body (possibly containing credentials)
        // or an internal system update in a conversation event.
        let mut info = json!({"sessionID":sid,"id":id,"time":{"created":row["time"]["created"]}});
        match string(&row["type"])? {
            "user" => {
                parent = Some(id);
                info["role"] = json!("user");
                let mut parts = vec![json!({"type":"text","text":row["text"]})];
                for file in row["files"].as_array().into_iter().flatten() {
                    parts.push(json!({"type":"file","filename":file["name"],"url":file["uri"]}));
                }
                rows.push(json!({"info":info,"parts":parts}));
            }
            "assistant" => {
                if !row["error"].is_null() {
                    // Failure is final only when the corresponding idle record arrives.
                    continue;
                }
                info["role"] = json!("assistant");
                info["finish"] = row["finish"].clone();
                info["tokens"] = row["tokens"].clone();
                info["cost"] = row["cost"].clone();
                info["parentID"] = json!(parent);
                info["modelID"] = row["model"]["id"].clone();
                info["providerID"] = row["model"]["providerID"].clone();
                info["time"]["completed"] = Value::Null;
                let mut parts = vec![];
                for (n, c) in list(&row["content"])?.iter().enumerate() {
                    let mut part = c.clone();
                    if !part.is_object() {
                        return Err(FAILED);
                    }
                    if c["type"] == "tool" {
                        part["tool"] = c["name"].clone();
                        part["callID"] = c["id"].clone();
                    }
                    part["messageID"] = json!(id);
                    part["sessionID"] = json!(sid);
                    if part["id"].is_null() {
                        part["id"] = json!(format!("{id}_{n}"))
                    }
                    parts.push(part);
                }
                rows.push(json!({"info":info,"parts":parts}));
            }
            "idle" => {
                if row["outcome"] != "succeeded" {
                    let error = &row["error"];
                    let kind = match (error["type"].as_str(), error["status"].as_u64()) {
                        (Some("provider.auth"), _) | (_, Some(401)) => "auth",
                        (Some("provider.quota"), _) => "quota",
                        (Some("provider.rate-limit"), _) | (_, Some(429)) => "busy",
                        (Some("provider.no-route"), _) => "model",
                        _ => "failed",
                    };
                    rows.push(json!({"info":{"id":id,"sessionID":sid,"role":"assistant","parentID":parent,
                        "time":row["time"],"error":{"name":"ProviderError","lumen_v2":kind}},"parts":[]}));
                } else if let Some(last) =
                    rows.last_mut().filter(|v| v["info"]["role"] == "assistant")
                {
                    last["info"]["time"]["completed"] = row["time"]["created"].clone();
                }
                parent = None;
            }
            _ => {}
        }
    }
    Ok(Value::Array(rows))
}

fn prompt(v: &Value) -> Result<Value, Error> {
    let mut text = vec![];
    let mut files = vec![];
    for p in list(&v["parts"])? {
        match p["type"].as_str() {
            Some("text") => text.push(p["text"].as_str().ok_or(FAILED)?),
            Some("file") => {
                files.push(json!({"uri":string(&p["url"])?,"name":string(&p["filename"])?}))
            }
            _ => return Err(FAILED),
        }
    }
    let id = string(&v["messageID"])?;
    if !id.starts_with("msg_") || v.get("format").is_some() {
        return Err(FAILED);
    }
    Ok(json!({"text":text.join("\n\n"),"id":id,"files":files}))
}

impl Client {
    pub fn into_v2(mut self) -> Self {
        self.v2 = true;
        self
    }
    pub fn is_v2(&self) -> bool {
        self.v2
    }
    async fn api(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, Error> {
        let a = self.wire(method, path, body).await?;
        if a.status.as_u16() == 404 && path.starts_with("/api/session/") {
            return Err(Error(a.status, FAILED.1));
        }
        if !a.status.is_success() {
            return Err(FAILED);
        }
        if a.status == StatusCode::NO_CONTENT || a.body.is_empty() {
            return Ok(Value::Null);
        }
        let mut v = a.json()?;
        Ok(v.get_mut("data").map(Value::take).unwrap_or(v))
    }
    async fn read(&self, path: &str) -> Result<Value, Error> {
        self.api(Method::GET, path, None).await
    }
    async fn submit(&self, sid: &str, v: Value) -> Result<Value, Error> {
        let input = prompt(&v)?;
        let current = self.read(&format!("/api/session/{sid}")).await?;
        if current["model"]["id"] != v["model"]["modelID"]
            || current["model"]["providerID"] != v["model"]["providerID"]
            || current["agent"] != v["agent"]
        {
            return Err(FAILED);
        }
        // Use OpenCode's session-scoped system instruction, never append
        // persona, memory or policy to user text.
        let system = string(&v["system"])?;
        self.api(
            Method::PUT,
            &format!("/api/experimental/session/{sid}/instructions/entries/lumen"),
            Some(json!({"value":system})),
        )
        .await?;
        let id = input["id"].clone();
        let result = self
            .api(
                Method::POST,
                &format!("/api/session/{sid}/prompt"),
                Some(input),
            )
            .await?;
        if result["id"] != id || result["sessionID"] != sid {
            return Err(FAILED);
        }
        Ok(Value::Null)
    }
    pub(super) async fn v2_request(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Answer, Error> {
        let (route, query) = path.split_once('?').unwrap_or((path, ""));
        let nodes = route.trim_start_matches('/').split('/').collect::<Vec<_>>();
        let value = match (method.as_str(), nodes.as_slice()) {
            ("GET", ["session"]) => {
                let rows = self.read(&format!("/api/session?{query}")).await?;
                Value::Array(
                    list(&rows)?
                        .iter()
                        .cloned()
                        .map(session)
                        .collect::<Result<_, _>>()?,
                )
            }
            ("POST", ["session"]) => {
                let request = creation(body.ok_or(FAILED)?)?;
                let rules = request.get("permissions").cloned();
                let created = session(self.api(method, "/api/session", Some(request)).await?)?;
                if rules.is_some_and(|rules| created["permissions"] != rules) {
                    return Err(FAILED);
                }
                created
            }
            ("GET", ["session", "status"]) => {
                let active = self.read("/api/session/active").await?;
                let mut out = json!({});
                for (sid, _) in active.as_object().ok_or(FAILED)? {
                    out[sid] = json!({"type":"busy"})
                }
                out
            }
            ("GET", ["session", sid] | ["api", "session", sid]) => {
                session(self.read(&format!("/api/session/{sid}")).await?)?
            }
            ("DELETE", ["session", sid]) => {
                self.api(method, &format!("/api/session/{sid}"), None)
                    .await?
            }
            ("POST", ["session", sid, "prompt_async"]) => {
                self.submit(sid, body.ok_or(FAILED)?).await?
            }
            ("GET", ["session", sid, "message"]) => {
                let limit = query.strip_prefix("limit=").unwrap_or("200");
                messages(
                    sid,
                    &self
                        .read(&format!(
                            "/api/session/{sid}/message?order=desc&limit={limit}"
                        ))
                        .await?,
                )?
            }
            ("POST", ["session", sid, "abort"]) => {
                self.api(method, &format!("/api/session/{sid}/interrupt"), None)
                    .await?
            }
            ("GET", ["permission"]) => self.requests(false).await?,
            ("GET", ["question"]) => self.requests(true).await?,
            ("POST", [kind @ ("permission" | "question"), id, "reply" | "reject"]) => {
                self.reply_v2(kind, id, body.ok_or(FAILED)?).await?
            }
            ("GET", ["config"]) => self.settings().await?,
            ("GET", ["config", "providers"] | ["provider"]) => self.catalogue().await?,
            ("GET", ["provider", "auth"]) => self.auth_methods().await?,
            ("PUT", ["auth", id]) => {
                let key = body.ok_or(FAILED)?;
                if key["type"] != "api" {
                    return Err(FAILED);
                }
                self.api(
                    Method::POST,
                    &format!("/api/integration/{id}/connect/key"),
                    Some(json!({"key":string(&key["key"])?})),
                )
                .await?;
                json!(true)
            }
            ("GET", ["mcp"]) => {
                let mut servers = json!({});
                for row in list(&self.read("/api/mcp").await?)? {
                    servers[string(&row["name"])?] = json!({"status":row["status"]["status"]});
                }
                servers
            }
            ("GET", ["skill"]) => self.read("/api/skill").await?,
            _ => return Err(FAILED),
        };
        Ok(Answer {
            path: path.into(),
            status: if value.is_null() {
                StatusCode::NO_CONTENT
            } else {
                StatusCode::OK
            },
            content_type: "application/json".into(),
            body: serde_json::to_vec(&value).map_err(|_| FAILED)?,
        })
    }
}

fn model_name(m: &Value) -> Option<String> {
    Some(format!(
        "{}/{}",
        m["providerID"].as_str()?,
        m["model"].as_str()?
    ))
}
fn form(row: &Value) -> Result<Value, Error> {
    let mut questions = vec![];
    for field in list(&row["fields"])? {
        if !matches!(field["type"].as_str(), Some("string" | "multiselect"))
            || field["hidden"] == true
            || field.get("when").is_some()
        {
            return Err(FAILED);
        }
        let title = field["title"]
            .as_str()
            .or_else(|| row["title"].as_str())
            .unwrap_or_default();
        let options = field["options"].as_array().cloned().unwrap_or_default();
        questions.push(json!({"header":title,"question":field["description"].as_str().unwrap_or(title),
            "options":options,"multiple":field["type"]=="multiselect","custom":options.is_empty()||field["custom"]==true}));
    }
    Ok(json!({"id":row["id"],"sessionID":row["sessionID"],"questions":questions}))
}
fn form_answer(row: &Value, answers: &Value) -> Result<Value, Error> {
    form(row)?;
    let fields = list(&row["fields"])?;
    if fields.len() != list(answers)?.len() {
        return Err(FAILED);
    }
    let mut out = json!({});
    for (field, values) in fields.iter().zip(list(answers)?) {
        let key = string(&field["key"])?;
        let mut selected = vec![];
        for item in list(values)? {
            let options = field["options"].as_array();
            let value = match options.and_then(|opts| opts.iter().find(|o| o["label"] == *item)) {
                Some(opt) => &opt["value"],
                None if field["custom"] == true || options.is_none_or(Vec::is_empty) => item,
                _ => return Err(FAILED),
            };
            selected.push(string(value)?);
        }
        out[key] = match field["type"].as_str() {
            Some("multiselect") => json!(selected),
            Some("string") if selected.len() == 1 => json!(selected[0]),
            _ => return Err(FAILED),
        };
    }
    Ok(json!({"answer":out}))
}
impl Client {
    async fn requests(&self, questions: bool) -> Result<Value, Error> {
        let rows = self
            .read(if questions {
                "/api/form"
            } else {
                "/api/permission/request"
            })
            .await?;
        let mut out = vec![];
        for row in list(&rows)? {
            let entry = if questions {
                form(row)?
            } else {
                json!({"id":row["id"],"sessionID":row["sessionID"],"permission":row["action"],
                    "patterns":row["resources"],"metadata":row["metadata"]})
            };
            out.push(entry);
        }
        Ok(Value::Array(out))
    }
    async fn reply_v2(&self, kind: &str, id: &str, body: Value) -> Result<Value, Error> {
        let question = kind == "question";
        let pending = self
            .read(if question {
                "/api/form"
            } else {
                "/api/permission/request"
            })
            .await?;
        let row = list(&pending)?
            .iter()
            .find(|r| r["id"] == id)
            .ok_or(FAILED)?;
        let sid = segment(string(&row["sessionID"])?);
        if !question {
            if !matches!(body["reply"].as_str(), Some("once" | "reject")) {
                return Err(FAILED);
            }
            let detail = json!({"decision":body["reply"]});
            return self
                .api(
                    Method::POST,
                    &format!("/api/session/{sid}/permission/{id}/reply"),
                    Some(detail),
                )
                .await;
        }
        let path = format!("/api/session/{sid}/form/{id}");
        if let Some(answers) = body.get("answers") {
            self.api(
                Method::POST,
                &format!("{path}/reply"),
                Some(form_answer(row, answers)?),
            )
            .await
        } else {
            self.api(Method::DELETE, &path, None).await
        }
    }
    async fn auth_methods(&self) -> Result<Value, Error> {
        let mut out = json!({});
        for row in list(&self.read("/api/integration").await?)? {
            let id = string(&row["id"])?;
            let mut methods = vec![];
            for m in list(&row["methods"])? {
                if m["type"] == "key" {
                    methods.push(json!({"type":"api"}))
                }
                if m["type"] == "oauth" {
                    methods.push(json!({"type":"oauth"}))
                }
            }
            out[id] = Value::Array(methods)
        }
        Ok(out)
    }
    async fn settings(&self) -> Result<Value, Error> {
        let docs = self.read("/api/config").await?;
        let mut out = json!({"provider":{},"plugin":[]});
        let mut plugins = vec![];
        for plugin in list(&self.read("/api/plugin").await?)? {
            if plugin["source"]["type"] != "builtin" {
                plugins.push(Value::from(string(&plugin["id"])?));
            }
        }
        out["plugin"] = Value::Array(plugins);
        for item in list(&docs)? {
            let cfg = &item["info"];
            if let Some(m) = model_name(&cfg["model"]) {
                out["model"] = json!(m)
            }
            if let Some(m) = model_name(&cfg["agents"]["title"]["model"]) {
                out["small_model"] = json!(m)
            }
            if let Some(providers) = cfg["providers"].as_object() {
                for (id, p) in providers {
                    let mut opts = json!({});
                    for key in ["baseURL", "transport"] {
                        if let Some(setting) = p["settings"][key].as_str() {
                            opts[key] = json!(setting);
                        }
                    }
                    out["provider"][id] = json!({"options":opts});
                }
            }
            if let Some(policies) = cfg["policies"].as_array() {
                let scope = policies
                    .iter()
                    .filter(|r| r["action"] == "provider.use")
                    .collect::<Vec<_>>();
                if !scope.is_empty() {
                    let only = scope.len() == 2
                        && scope[0]["resource"] == "*"
                        && scope[0]["effect"] == "deny"
                        && scope[1]["effect"] == "allow";
                    out["enabled_providers"] = if only {
                        json!([scope[1]["resource"]])
                    } else {
                        Value::Null
                    }
                }
            }
        }
        Ok(out)
    }
    async fn catalogue(&self) -> Result<Value, Error> {
        let mut all = serde_json::Map::new();
        let mut connected = vec![];
        for p in list(&self.read("/api/integration").await?)? {
            let id = string(&p["id"])?;
            all.insert(id.into(), json!({"id":id,"name":p["name"],"models":{}}));
        }
        for p in list(&self.read("/api/provider").await?)? {
            let id = string(&p["id"])?;
            // /api/provider lists active providers. A connection activated by
            // a stored credential reports "auto", unlike an explicit "enabled".
            if matches!(p["activation"].as_str(), Some("enabled" | "auto")) {
                connected.push(id.to_string())
            }
            let mut entry = json!({"id":id,"name":p["name"],"models":{}});
            if p["settings"]["apiKey"] == "public" {
                entry["options"] = json!({"apiKey":"public"})
            }
            all.insert(id.into(), entry);
        }
        for model in list(&self.read("/api/model").await?)? {
            let pid = string(&model["providerID"])?;
            let id = string(&model["id"])?;
            if let Some(provider) = all.get_mut(pid) {
                provider["models"][id] =
                    json!({"id":id,"name":model["name"],"limit":model["limit"]});
            }
        }
        let providers = all.into_values().collect::<Vec<_>>();
        Ok(json!({"all":providers,"providers":providers,"connected":connected}))
    }
}

impl Client {
    pub async fn ready_v2(&self, plugin: &str) -> bool {
        use std::time::Duration;
        tokio::time::timeout(Duration::from_secs(12), async {
            if !self.health(Duration::from_secs(2)).await {
                return false;
            }
            if !self
                .read("/api/session?limit=1")
                .await
                .is_ok_and(|r| r.is_array())
            {
                return false;
            }
            loop {
                if self
                    .read("/api/plugin")
                    .await
                    .is_ok_and(|v| continuity_ready(&v, plugin))
                    && self
                        .read("/api/agent")
                        .await
                        .is_ok_and(|v| v.as_array().is_some_and(|rows| !rows.is_empty()))
                {
                    return true;
                }
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
        })
        .await
        .unwrap_or(false)
    }
    /// Provider IDs need not match integration IDs. Project only the binding
    /// reported by the engine, never provider settings or credential values.
    pub async fn provider_integration(&self, provider: &str) -> Result<Option<String>, Error> {
        if !self.is_v2() || provider.is_empty() {
            return Err(FAILED);
        }
        let data = self.read("/api/provider").await?;
        let mut rows = list(&data)?.iter().filter(|row| row["id"] == provider);
        let row = rows.next().ok_or(FAILED)?;
        if rows.next().is_some() {
            return Err(FAILED);
        }
        match &row["integrationID"] {
            Value::Null => Ok(None),
            id => Ok(Some(string(id)?.to_owned())),
        }
    }
    /// Public, non-secret connection descriptors. Preserve engine order for
    /// equality checks only. No connection is inferred to be the active one.
    pub async fn connection_ids(&self, integration: &str) -> Result<Vec<String>, Error> {
        if !self.is_v2() || matches!(integration, "" | "." | "..") {
            return Err(FAILED);
        }
        let row = self
            .read(&format!("/api/integration/{}", segment(integration)))
            .await?;
        if row["id"] != integration {
            return Err(FAILED);
        }
        list(&row["connections"])?
            .iter()
            .filter(|c| c["type"] == "credential")
            .map(|c| string(&c["id"]).map(str::to_owned))
            .collect()
    }
    pub async fn model_available(&self, model: &Value) -> bool {
        let Ok(models) = self.read("/api/model").await else {
            return false;
        };
        models.as_array().is_some_and(|rows| {
            rows.iter().any(|row| {
                row["id"] == model["modelID"] && row["providerID"] == model["providerID"]
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn readiness_checks_the_managed_plugin_instead_of_any_active_plugin() {
        let url = "file:///test/continuity/";
        let mut ours = json!({"id":"lumen-continuity","state":{"status":"active"},
            "source":{"type":"local","path":"/test/continuity/"}});
        let other = json!({"id":"other","state":{"status":"active"}});
        assert!(!continuity_ready(&json!([other]), url));
        assert!(continuity_ready(&json!([other, ours]), url));
        assert!(!continuity_ready(&json!([ours, ours]), url));
        assert!(!continuity_ready(&json!([ours]), "file:///somewhere/else/"));
        ours["state"]["status"] = json!("failed");
        assert!(!continuity_ready(&json!([other, ours]), url));
    }

    #[test]
    fn only_idle_completes_the_current_prompt() {
        let mut data = vec![
            json!({"type":"assistant","id":"a","finish":"stop","time":{"completed":22},
                 "content":[{"type":"text","text":"answer"}]}),
            json!({"type":"user","id":"u","text":"ask"}),
        ];
        let v = messages("s", &json!(data)).unwrap();
        assert!(v[1]["info"]["time"]["completed"].is_null());
        data.insert(
            0,
            json!({"type":"idle","id":"e","outcome":"succeeded","time":{"created":24}}),
        );
        let v = messages("s", &json!(data)).unwrap();
        assert_eq!(v.as_array().unwrap().len(), 2);
        assert_eq!(v[0]["parts"][0]["text"], "ask");
        assert_eq!(v[1]["info"]["parentID"], "u");
        assert_eq!(v[1]["info"]["time"]["completed"], 24);
        assert_eq!(v[1]["info"]["finish"], "stop");
    }

    #[test]
    fn failures_are_typed_and_private() {
        for (kind, status, expected) in [
            ("provider.auth", 401, "auth"),
            ("provider.quota", 429, "quota"),
            ("provider.rate-limit", 429, "busy"),
            ("provider.no-route", 404, "model"),
            ("unknown", 500, "failed"),
        ] {
            let error = json!({"type":kind,"status":status,"response":{"body":"sensitive"}});
            let rows = messages(
                "s",
                &json!([
                    {"id":"i","type":"idle","outcome":"failed","error":error},
                    {"id":"a","type":"assistant","error":error},
                    {"id":"u","type":"user","text":"question"}
                ]),
            )
            .unwrap();
            assert_eq!(rows.as_array().unwrap().len(), 2);
            assert_eq!(rows[1]["info"]["error"]["lumen_v2"], expected);
            assert_eq!(rows[1]["info"]["parentID"], "u");
            assert!(!rows.to_string().contains("sensitive"));
        }
    }

    #[test]
    fn rules_and_forms_keep_their_meaning() {
        let rules = json!({"permission":[{"permission":"*","pattern":"*","action":"deny"}]});
        assert_eq!(
            creation(rules).unwrap(),
            json!({"permissions":[{"action":"*","resource":"*","effect":"deny"}]})
        );
        let mut f = json!({"id":"i","sessionID":"s","fields":[{"type":"string","title":"Choice","key":"key","options":[{"label":"One","value":"one"}]}]});
        assert_eq!(form(&f).unwrap()["questions"][0]["question"], "Choice");
        assert_eq!(
            form_answer(&f, &json!([["One"]])).unwrap(),
            json!({"answer":{"key":"one"}})
        );
        assert!(form_answer(&f, &json!([])).is_err());
        f["fields"][0]["hidden"] = json!(true);
        assert!(form(&f).is_err());
    }
}
