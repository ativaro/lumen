//! Connecting a model provider through the engine: save a key or sign in, pick a model from the
//! engine's catalogue, ask it one short fixed question and say in kinds what is missing. Nothing the
//! provider answers leaves this module: its error texts may repeat the key.
use super::{Client, Error, FAILED, Method, segment};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::time::Duration;

/// The whole of the test request; no content of the person goes with it.
const PROBE: &str = "Reply with OK.";

/// Why a model did not answer the test request.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// The key or sign-in was refused.
    Key,
    /// No credit or quota left.
    Credit,
    /// This model is not there, not allowed for this access, or takes no such question.
    Model,
    /// Too many requests at the moment.
    Limit,
    /// The provider's own failure.
    Busy,
    /// Nobody answered at the address.
    Network,
    /// The access is known but may not ask for answers.
    Rights,
    /// The provider does not serve this country or network.
    Country,
    /// The model cannot use tools, which every conversation needs.
    Tools,
    Other,
}

/// What the engine said about a refused test request, as a kind.
fn refusal(body: &Value) -> Refusal {
    match body["_tag"].as_str() {
        Some("ModelNotFoundError" | "ProviderNotFoundError" | "UnsupportedModelError") => {
            return Refusal::Model;
        }
        Some("ProviderRequestError") => {}
        _ => return Refusal::Other,
    }
    let status = body["status"].as_u64();
    let reason = body["reason"].as_str().unwrap_or_default();
    // Read here to tell the kinds apart, and dropped here.
    let said = body["message"].as_str().unwrap_or_default().to_lowercase();
    let says = |words: &[&str]| words.iter().any(|word| said.contains(word));
    if status == Some(402)
        || matches!(status, Some(400 | 403 | 429))
            && says(&[
                "credit",
                "billing",
                "balance",
                "insufficient_quota",
                "payment",
            ])
    {
        return Refusal::Credit;
    }
    // Before the model's own words: "Missing scopes: model.request" names a right, not a model.
    if matches!(status, Some(400 | 401 | 403 | 451)) {
        if says(&[
            "country",
            "region, or territory",
            "location is not supported",
        ]) {
            return Refusal::Country;
        }
        if says(&[
            "missing scopes",
            "insufficient permission",
            "permissions for",
        ]) {
            return Refusal::Rights;
        }
    }
    match status {
        Some(404) => Refusal::Model,
        Some(400 | 403) if says(&["model"]) => Refusal::Model,
        Some(400) if says(&["api key", "api_key"]) => Refusal::Key,
        Some(401 | 403) => Refusal::Key,
        Some(429) => Refusal::Limit,
        Some(500..) => Refusal::Busy,
        None if reason == "provider" => Refusal::Network,
        _ => match reason {
            "authentication" => Refusal::Key,
            "rate_limit" => Refusal::Limit,
            "overloaded" => Refusal::Busy,
            _ => Refusal::Other,
        },
    }
}

/// The models of `provider` worth trying when the person leaves the choice to Lumen, in the
/// engine's order: ones that talk and use tools, per family the first that is not a variant
/// (`<another model>-fast`, `…-healthcare`) of another one. No model is named here.
pub fn choices(models: &[Value], provider: &str) -> Vec<String> {
    let text = |output: &Value| {
        output
            .as_array()
            .is_none_or(|all| all.iter().all(|one| one == "text"))
    };
    let talking: Vec<&Value> = models
        .iter()
        .filter(|m| {
            m["providerID"] == provider
                && m["status"] != "deprecated"
                && matches!(m["type"].as_str(), None | Some("chat"))
                && text(&m["capabilities"]["output"])
        })
        .collect();
    let tools = talking.iter().any(|m| m["capabilities"]["tools"] == true);
    let ids: HashSet<&str> = talking.iter().filter_map(|m| m["id"].as_str()).collect();
    let variant = |id: &str| {
        id.match_indices('-').any(|(at, _)| {
            // `…-4-5` is a version, not a variant of `…-4`.
            id[at + 1..].starts_with(|c: char| c.is_alphabetic()) && ids.contains(&id[..at])
        })
    };
    // Unfinished ones only where there is nothing else.
    let unfinished = |m: &Value| {
        ["status", "id", "name"].iter().any(|key| {
            m[*key].as_str().is_some_and(|text| {
                text.to_lowercase()
                    .split(|c: char| !c.is_alphabetic())
                    .any(|word| matches!(word, "alpha" | "beta" | "preview"))
            })
        })
    };
    let usable = |m: &&&Value| !tools || m["capabilities"]["tools"] == true;
    let finished = talking.iter().filter(usable).any(|m| !unfinished(m));
    let mut families = HashSet::new();
    talking
        .iter()
        .filter(usable)
        .filter(|m| !finished || !unfinished(m))
        .filter_map(|m| Some((m["id"].as_str()?, m["family"].as_str())))
        .filter(|(id, family)| !variant(id) && family.is_none_or(|one| families.insert(one)))
        .map(|(id, _)| id.to_owned())
        .collect()
}

/// What the catalogue asks for a million tokens in and out, in US dollars.
pub fn price(model: &Value) -> Option<(f64, f64)> {
    let tiers = model["cost"].as_array()?;
    let base = tiers
        .iter()
        .find(|t| t["tier"].is_null())
        .or(tiers.first())?;
    Some((base["input"].as_f64()?, base["output"].as_f64()?))
}

/// After "no credit" for `refused`: one of `candidates` that may still answer, a free one or else
/// one that costs at most half.
pub fn cheaper(
    models: &[Value],
    provider: &str,
    candidates: &[String],
    refused: &str,
) -> Option<String> {
    let cost = |id: &str| {
        models
            .iter()
            .find(|m| m["providerID"] == provider && m["id"] == id)
            .and_then(price)
            .map(|(input, output)| input + output)
    };
    let others = || candidates.iter().filter(|id| *id != refused);
    others()
        .find(|id| cost(id) == Some(0.))
        .or_else(|| {
            let limit = cost(refused)? / 2.;
            others().find(|id| cost(id).is_some_and(|c| c <= limit))
        })
        .cloned()
}

/// The address of a model program as a person writes it: `localhost` becomes
/// `http://127.0.0.1:11434/v1` (Ollama's port; a name could be rebound, so it is kept as the
/// address it stands for), `rechner:1234` gets `http://` and `/v1`. `None`:
/// this is no such address.
pub fn model_address(written: &str) -> Option<String> {
    let mut address = written.trim().trim_end_matches('/').to_owned();
    if !address.contains("://") {
        let (authority, path) = address.split_at(address.find('/').unwrap_or(address.len()));
        let port = authority
            .rsplit_once(':')
            .is_some_and(|(_, port)| port.parse::<u16>().is_ok());
        address = format!(
            "http://{authority}{}{path}",
            if port { "" } else { ":11434" }
        );
    }
    let url = reqwest::Url::parse(&address).ok()?;
    if url.scheme() != "http"
        || url.host_str().is_none_or(str::is_empty)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || address.chars().any(char::is_whitespace)
    {
        return None;
    }
    if url.host_str() == Some("localhost") {
        let (scheme, rest) = address.split_once("://")?;
        address = format!("{scheme}://127.0.0.1{}", &rest["localhost".len()..]);
    }
    if url.path() == "/" {
        address.push_str("/v1");
    }
    Some(address)
}

/// Speaks to a program of the person's own, and only to the address given.
fn direct() -> Result<reqwest::Client, Refusal> {
    reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .build()
        .map_err(|_| Refusal::Other)
}

/// Whether a model of a program takes a request with a tool, asked the way a conversation asks.
/// `None`: it said nothing about tools. No time limit of Lumen's: the program loads the model first.
pub async fn takes_tools(address: &str, key: &str, model: &str) -> Option<bool> {
    let body = json!({"model": model, "stream": false,
        "messages": [{"role": "user", "content": PROBE}],
        "tools": [{"type": "function", "function": {"name": "nothing",
            "description": "Does nothing.",
            "parameters": {"type": "object", "properties": {}}}}]});
    let mut request = direct()
        .ok()?
        .post(format!("{address}/chat/completions"))
        .header("content-type", "application/json")
        .body(body.to_string());
    if !key.is_empty() {
        request = request.bearer_auth(key);
    }
    let response = request.send().await.ok()?;
    match response.status().as_u16() {
        200 => Some(true),
        400 | 404 | 422 => {
            let said = response.bytes().await.ok()?;
            let said = String::from_utf8_lossy(&said).to_lowercase();
            said.contains("tool").then_some(false)
        }
        _ => None,
    }
}

/// The models a program at `address` (`model_address`) offers.
pub async fn listed_models(address: &str, key: &str) -> Result<Vec<String>, Refusal> {
    let client = direct()?;
    let mut request = client
        .get(format!("{address}/models"))
        .timeout(Duration::from_secs(20));
    if !key.is_empty() {
        request = request.bearer_auth(key);
    }
    let mut response = request.send().await.map_err(|_| Refusal::Network)?;
    match response.status().as_u16() {
        200 => {}
        401 | 403 => return Err(Refusal::Key),
        _ => return Err(Refusal::Other),
    }
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| Refusal::Network)? {
        if data.len() + chunk.len() > 1024 * 1024 {
            return Err(Refusal::Other);
        }
        data.extend_from_slice(&chunk);
    }
    let value: Value = serde_json::from_slice(&data).map_err(|_| Refusal::Other)?;
    Ok(value["data"]
        .as_array()
        .ok_or(Refusal::Other)?
        .iter()
        .filter_map(|row| row["id"].as_str())
        .filter(|id| !id.is_empty() && id.len() < 180)
        .map(str::to_owned)
        .take(200)
        .collect())
}

/// A saved key or sign-in, as the engine lists it.
pub struct Access {
    pub id: String,
    pub label: String,
    /// `key`, `oauth` or `external`; empty where the engine does not say.
    pub kind: String,
}

/// A sign-in the engine started: the page to open and what it says to do there.
pub struct SignIn {
    pub attempt: String,
    pub url: String,
    pub instructions: String,
}

impl Client {
    /// Asks `model` the fixed test question. No session, no instructions, and no time limit of
    /// Lumen's: a slow model is not a broken one, and the person can cancel.
    pub async fn try_model(&self, provider: &str, model: &str) -> Result<(), Refusal> {
        // Engine 2.6.7 may answer "not found" for a model it already lists while it is still taking
        // a new configuration in. Nothing went to the provider then, so it is asked again shortly.
        for _ in 0..20 {
            let data = self.ask_once(provider, model).await?;
            let listed = || async {
                let models = self.models().await.unwrap_or_default();
                models
                    .iter()
                    .any(|m| m["providerID"] == provider && m["id"] == model)
            };
            match data {
                None => return Ok(()),
                Some(data) if data["_tag"] == "ModelNotFoundError" && listed().await => {
                    tokio::time::sleep(Duration::from_millis(250)).await;
                }
                Some(data) => return Err(refusal(&data)),
            }
        }
        Err(Refusal::Model)
    }

    /// `None`: it answered; else what the engine said.
    async fn ask_once(&self, provider: &str, model: &str) -> Result<Option<Value>, Refusal> {
        let body = json!({"prompt": PROBE, "model": {"providerID": provider, "id": model}});
        let response = self
            .client
            .post(self.address("/api/experimental/generate/text"))
            .basic_auth("opencode", Some(&self.password))
            .header("content-type", "application/json")
            .body(body.to_string())
            .send()
            .await
            .map_err(|_| Refusal::Other)?;
        if response.status().is_success() {
            return Ok(None);
        }
        let data = response.bytes().await.map_err(|_| Refusal::Other)?;
        Ok(Some(serde_json::from_slice(&data).unwrap_or(Value::Null)))
    }

    /// The engine's catalogue of models that can be used now.
    pub async fn models(&self) -> Result<Vec<Value>, Error> {
        let data = self.api(Method::GET, "/api/model", None).await?;
        data.as_array().cloned().ok_or(FAILED)
    }

    /// Saves a key; the engine takes it unchecked and uses it from now on. `label` tells this one
    /// apart from every other, so that taking it back touches nothing else.
    pub async fn add_key(&self, integration: &str, key: &str, label: &str) -> Result<(), Error> {
        let path = format!("/api/integration/{}/connect/key", segment(integration));
        let body = json!({"key": key, "label": label});
        self.api(Method::POST, &path, Some(body)).await.map(drop)
    }

    /// Saves a key in the engine of the 1 series, which offers no test without a conversation.
    pub async fn add_key_untested(&self, provider: &str, key: &str) -> Result<(), Error> {
        let path = format!("/auth/{}", segment(provider));
        let body = json!({"type": "api", "key": key});
        let answer = self.request(Method::PUT, &path, Some(body)).await?;
        answer.status.is_success().then_some(()).ok_or(FAILED)
    }

    /// The saved accesses of a provider; the one in use comes first.
    pub async fn connections(&self, integration: &str) -> Result<Vec<Access>, Error> {
        let path = format!("/api/integration/{}", segment(integration));
        let row = self.api(Method::GET, &path, None).await?;
        Ok(row["connections"]
            .as_array()
            .ok_or(FAILED)?
            .iter()
            .filter(|c| c["type"] == "credential")
            .filter_map(|c| {
                let text = |key: &str| c[key].as_str().unwrap_or_default().to_owned();
                Some(Access {
                    id: c["id"].as_str()?.to_owned(),
                    label: text("label"),
                    kind: text("method"),
                })
            })
            .collect())
    }

    /// Takes back a key or sign-in saved just now.
    pub async fn remove_connection(&self, id: &str) -> Result<(), Error> {
        let path = format!("/api/credential/{}", segment(id));
        self.api(Method::DELETE, &path, None).await.map(drop)
    }

    pub async fn use_connection(&self, id: &str) -> Result<(), Error> {
        let path = format!("/api/credential/{}/activate", segment(id));
        self.api(Method::POST, &path, None).await.map(drop)
    }

    /// Starts the provider's sign-in in a browser. Only ways that come back by themselves.
    pub async fn sign_in(
        &self,
        integration: &str,
        method: &str,
        label: &str,
    ) -> Result<SignIn, Error> {
        let path = format!("/api/integration/{}/connect/oauth", segment(integration));
        let answer = self
            .api(
                Method::POST,
                &path,
                Some(json!({"methodID": method, "label": label})),
            )
            .await?;
        let text = |key: &str| answer[key].as_str().map(str::to_owned).ok_or(FAILED);
        let sign_in = SignIn {
            attempt: text("attemptID")?,
            url: text("url")?,
            instructions: text("instructions")?,
        };
        let web = sign_in.url.starts_with("https://");
        if answer["mode"] != "auto" || !web {
            self.cancel_sign_in(integration, &sign_in.attempt).await?;
            return Err(FAILED);
        }
        Ok(sign_in)
    }

    /// `pending`, `complete`, `failed` or `expired`.
    pub async fn sign_in_state(&self, integration: &str, attempt: &str) -> Result<String, Error> {
        let path = format!(
            "/api/integration/{}/connect/oauth/{}",
            segment(integration),
            segment(attempt)
        );
        let answer = self.api(Method::GET, &path, None).await?;
        answer["status"].as_str().map(str::to_owned).ok_or(FAILED)
    }

    pub async fn cancel_sign_in(&self, integration: &str, attempt: &str) -> Result<(), Error> {
        let path = format!(
            "/api/integration/{}/connect/oauth/{}",
            segment(integration),
            segment(attempt)
        );
        self.api(Method::DELETE, &path, None).await.map(drop)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refused_test_request_is_told_apart_without_its_words() {
        let said = |status: Option<u16>, reason: &str, message: &str| {
            let mut body = json!({"_tag":"ProviderRequestError","reason":reason,"message":message});
            if let Some(status) = status {
                body["status"] = json!(status);
            }
            refusal(&body)
        };
        // The sentences providers send.
        for (status, reason, message, kind) in [
            (
                Some(401),
                "authentication",
                "Incorrect API key provided",
                Refusal::Key,
            ),
            (
                Some(400),
                "invalid_request",
                "API key not valid.",
                Refusal::Key,
            ),
            (
                Some(429),
                "rate_limit",
                "You exceeded your current quota, please check your plan and billing details.",
                Refusal::Credit,
            ),
            (
                Some(400),
                "invalid_request",
                "Your credit balance is too low to access the API.",
                Refusal::Credit,
            ),
            (Some(402), "rate_limit", "Payment Required", Refusal::Credit),
            (
                Some(403),
                "authentication",
                "Project does not have access to model",
                Refusal::Model,
            ),
            (
                Some(404),
                "invalid_request",
                "The model does not exist",
                Refusal::Model,
            ),
            (
                Some(429),
                "rate_limit",
                "Rate limit reached for requests",
                Refusal::Limit,
            ),
            (
                Some(500),
                "provider",
                "The server had an error",
                Refusal::Busy,
            ),
            (
                None,
                "provider",
                "getaddrinfo EAI_AGAIN api.openai.com",
                Refusal::Network,
            ),
            (
                Some(200),
                "provider",
                "The provider response ended unexpectedly.",
                Refusal::Other,
            ),
            (
                Some(403),
                "authentication",
                "Missing scopes: model.request. You have insufficient permissions for this operation.",
                Refusal::Rights,
            ),
            (
                Some(403),
                "authentication",
                "Country, region, or territory not supported",
                Refusal::Country,
            ),
        ] {
            assert_eq!(said(status, reason, message), kind, "{message}");
        }
        assert_eq!(
            refusal(&json!({"_tag":"ModelNotFoundError"})),
            Refusal::Model
        );
        assert_eq!(refusal(&Value::Null), Refusal::Other);
    }

    #[test]
    fn the_own_choice_leaves_variants_and_non_talking_models_out() {
        let model = |id: &str, family: &str, tools: bool, output: &str, status: &str| {
            json!({"id":id,"providerID":"p","family":family,"status":status,"type":"chat",
                "capabilities":{"tools":tools,"output":[output]}})
        };
        let models = [
            model("big-1-healthcare", "big", true, "text", "active"),
            model("big-2", "big", true, "text", "active"),
            model("big-1", "big", true, "text", "active"),
            model("small-4-5", "small", true, "text", "active"),
            model("small-4", "small", true, "text", "active"),
            model("speak", "speak", true, "audio", "active"),
            model("plain", "plain", false, "text", "active"),
            model("old", "old", true, "text", "deprecated"),
        ];
        // `big-1-healthcare` is a variant of `big-1`; `small-4-5` is a version.
        assert_eq!(choices(&models, "p"), ["big-2", "small-4-5"]);
        assert!(choices(&models, "q").is_empty());
    }

    #[test]
    fn unfinished_models_come_last_and_no_credit_leads_to_one_cheaper_model() {
        let model = |id: &str, cost: f64| {
            json!({"id":id,"providerID":"p","family":id,"type":"chat",
                "capabilities":{"tools":true,"output":["text"]},
                "cost":[{"input":cost,"output":cost}]})
        };
        let models = [
            model("next-preview", 1.),
            model("big", 10.),
            model("middle", 8.),
            model("small", 4.),
            model("free", 0.),
        ];
        let all = choices(&models, "p");
        assert_eq!(all, ["big", "middle", "small", "free"]);
        assert_eq!(choices(&models[..1], "p"), ["next-preview"]);
        let next = |ids: &[String], refused| cheaper(&models, "p", ids, refused);
        assert_eq!(next(&all, "big").as_deref(), Some("free"));
        // Nothing free: only a clearly cheaper one, not the next best.
        assert_eq!(next(&all[..3], "big").as_deref(), Some("small"));
        assert_eq!(next(&all[..2], "big"), None);
        assert_eq!(price(&models[1]), Some((10., 10.)));
    }

    #[test]
    fn an_address_is_written_out_in_full() {
        for (written, full) in [
            (" localhost ", "http://127.0.0.1:11434/v1"),
            ("127.0.0.1:1234", "http://127.0.0.1:1234/v1"),
            ("LocalHost:1234/v1", "http://127.0.0.1:1234/v1"),
            ("http://rechner:8080/v1/", "http://rechner:8080/v1"),
            ("http://rechner", "http://rechner/v1"),
            ("192.168.1.20/api", "http://192.168.1.20:11434/api"),
        ] {
            assert_eq!(model_address(written).as_deref(), Some(full), "{written}");
        }
        for wrong in [
            "",
            "https://rechner",
            "http://me:secret@rechner",
            "a b",
            "ftp://x",
        ] {
            assert_eq!(model_address(wrong), None, "{wrong}");
        }
    }
}
