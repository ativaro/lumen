//! Desktop proxy preferences. KConfig performs the platform-specific read and commit.
use serde_json::{Map, Value, json};
use std::{
    collections::BTreeMap,
    env,
    io::{self, Read, Write},
    process::{Command, Stdio},
};
use url::Url;

type Fields = BTreeMap<String, String>;
type Result<T> = std::result::Result<T, &'static str>;
const MODES: [&str; 5] = ["direct", "manual", "pac", "discover", "environment"];
const SHARED: [&str; 6] = [
    "httpProxy",
    "httpsProxy",
    "ftpProxy",
    "socksProxy",
    "NoProxyFor",
    "ReversedException",
];
const VARIABLES: [&str; 6] = [
    "http_proxy",
    "https_proxy",
    "ftp_proxy",
    "all_proxy",
    "no_proxy",
    "0",
];
const PRESET: &str = "LumenInactiveProxy";
const PAC: &str = "Proxy Config Script";

fn config(request: Value) -> Result<Value> {
    let helper = env::current_exe()
        .map_err(|_| "read")?
        .with_file_name("lumen-proxy-config");
    let mut child = Command::new(helper)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "read")?;
    child
        .stdin
        .take()
        .ok_or("read")?
        .write_all(request.to_string().as_bytes())
        .map_err(|_| "read")?;
    let out = child.wait_with_output().map_err(|_| "read")?;
    let value: Value = serde_json::from_slice(&out.stdout).map_err(|_| "read")?;
    match value["error"].as_str() {
        Some("changed") => Err("changed"),
        Some("locked") => Err("locked"),
        Some("busy") => Err("busy"),
        Some(_) => Err("write"),
        None if out.status.success() && value["revision"].is_string() => Ok(value),
        _ => Err("read"),
    }
}

fn clean(s: &str) -> bool {
    s.len() <= 4096 && !s.chars().any(char::is_control)
}
fn variable(s: &str) -> bool {
    let mut chars = s.chars();
    chars
        .next()
        .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

// Return the KIO representation and the address presented for editing.
// Keep an explicit default port: some consumers distinguish a missing port.
fn endpoint(field: &str, input: &str) -> Result<(String, String)> {
    let s = input.trim();
    if s.is_empty() {
        return Ok((String::new(), String::new()));
    }
    if !clean(input) || s.chars().any(char::is_whitespace) || s.contains(['@', '?', '#', '\\', '%'])
    {
        return Err("endpoint");
    }
    let default = match field {
        "socksProxy" => "socks",
        "ftpProxy" => "ftp",
        _ => "http",
    };
    let (scheme, authority) = s.split_once("://").unwrap_or((default, s));
    let authority = authority.strip_suffix('/').unwrap_or(authority);
    if authority.contains('/')
        || authority.is_empty()
        || !matches!(
            scheme,
            "http" | "https" | "ftp" | "socks" | "socks4" | "socks4a" | "socks5" | "socks5h"
        )
    {
        return Err("endpoint");
    }
    let url = Url::parse(&format!("{scheme}://{authority}")).map_err(|_| "endpoint")?;
    let host = url.host_str().filter(|s| !s.is_empty()).ok_or("endpoint")?;
    let port = if authority.ends_with(']') {
        None
    } else {
        authority
            .rsplit_once(':')
            .map(|(_, p)| p.parse::<u16>().ok().filter(|n| *n > 0).ok_or("endpoint"))
            .transpose()?
    };
    let base = format!("{scheme}://{host}");
    Ok(match port {
        Some(p) => (format!("{base} {p}"), format!("{base}:{p}")),
        None => (base.clone(), base),
    })
}
fn script(s: &str) -> Result<String> {
    if !clean(s) || s.contains('\\') {
        return Err("pac");
    }
    if s.starts_with('/') {
        return Url::from_file_path(s).map(|u| u.into()).map_err(|_| "pac");
    }
    let u = Url::parse(s).map_err(|_| "pac")?;
    if !u.username().is_empty()
        || u.password().is_some()
        || u.fragment().is_some()
        || !match u.scheme() {
            "file" => u.to_file_path().is_ok(),
            "http" | "https" => u.host().is_some(),
            _ => false,
        }
    {
        return Err("pac");
    }
    Ok(u.into())
}
fn show(field: &str, value: &str, kind: &str) -> Option<String> {
    if value.is_empty() {
        return Some(String::new());
    }
    if !clean(value) {
        return None;
    }
    if kind == "environment" {
        return variable(value).then(|| value.to_string());
    }
    match field {
        "ReversedException" => Some(
            if matches!(
                value.to_ascii_lowercase().as_str(),
                "true" | "yes" | "on" | "1"
            ) {
                "1"
            } else {
                "0"
            }
            .into(),
        ),
        "NoProxyFor" => (!value.contains(['@', '?', '#'])).then(|| value.into()),
        _ => {
            let s = match value.rsplit_once(' ') {
                Some((host, port)) => format!("{host}:{port}"),
                None => value.into(),
            };
            endpoint(field, &s).ok().map(|(_, display)| display)
        }
    }
}
fn read_preset(raw: &str) -> Result<Option<(String, Fields)>> {
    if raw.is_empty() {
        return Ok(None);
    }
    let (kind, fields): (String, Fields) = serde_json::from_str(raw).map_err(|_| "preset")?;
    if !matches!(kind.as_str(), "manual" | "environment")
        || !fields.keys().all(|k| SHARED.contains(&k.as_str()))
    {
        return Err("preset");
    }
    Ok(Some((kind, fields)))
}
struct Preferences {
    raw: Fields,
    mode: String,
    active: String,
    manual: Fields,
    environment: Fields,
    valid_preset: bool,
}
impl Preferences {
    fn from(state: &Value) -> Result<Self> {
        let raw: Fields = serde_json::from_value(state["values"].clone()).map_err(|_| "read")?;
        let get = |k: &str| raw.get(k).map(String::as_str).unwrap_or("");
        let mode = match get("ProxyType") {
            "" => "direct",
            s => s
                .parse::<usize>()
                .ok()
                .and_then(|i| MODES.get(i))
                .copied()
                .unwrap_or("unknown"),
        };
        let parsed = read_preset(get(PRESET));
        let valid_preset = parsed.is_ok();
        let preset = parsed.unwrap_or(None);
        let active = match mode {
            "manual" | "environment" => mode,
            _ => match &preset {
                Some((k, _)) if k == "manual" => "environment",
                Some(_) => "manual",
                None if SHARED[..5]
                    .iter()
                    .any(|k| VARIABLES[..5].contains(&get(k).to_ascii_lowercase().as_str())) =>
                {
                    "environment"
                }
                _ => "manual",
            },
        };
        let live: Fields = SHARED.iter().map(|&k| (k.into(), get(k).into())).collect();
        let (manual, environment) = if active == "manual" {
            let defaults = SHARED
                .into_iter()
                .zip(VARIABLES)
                .map(|(k, v)| (k.into(), v.into()))
                .collect();
            (
                live,
                preset
                    .filter(|(k, _)| k == "environment")
                    .map(|(_, v)| v)
                    .unwrap_or(defaults),
            )
        } else {
            (
                preset
                    .filter(|(k, _)| k == "manual")
                    .map(|(_, v)| v)
                    .unwrap_or_default(),
                live,
            )
        };
        Ok(Self {
            mode: mode.into(),
            active: active.into(),
            manual,
            environment,
            raw,
            valid_preset,
        })
    }
    fn fields(&self, kind: &str) -> &Fields {
        if kind == "environment" {
            &self.environment
        } else {
            &self.manual
        }
    }
    fn view(&self, state: &Value) -> Value {
        let mut values = json!({"mode":self.mode});
        let mut protected = Vec::new();
        for kind in ["manual", "environment"] {
            for field in SHARED {
                if kind == "environment" && field == "ReversedException" {
                    continue;
                }
                let path = format!("{kind}.{field}");
                let raw = self
                    .fields(kind)
                    .get(field)
                    .map(String::as_str)
                    .unwrap_or("");
                let value = show(field, raw, kind).unwrap_or_else(|| {
                    protected.push(path.clone());
                    String::new()
                });
                values[path] = json!(value);
            }
        }
        let pac = self.raw.get(PAC).map(String::as_str).unwrap_or("");
        values["pac"] = json!(if pac.is_empty()
            || (!pac.contains(['?', '@', '#']) && script(pac).is_ok())
        {
            pac
        } else {
            protected.push("pac".into());
            ""
        });
        json!({"revision":state["revision"],"locked":state["locked"],"values":values,"protected":protected,"notified":state["notified"]})
    }
    fn patch(&self, changes: &Map<String, Value>) -> Result<Fields> {
        let mode = changes
            .get("mode")
            .map(|v| v.as_str().ok_or("invalid"))
            .transpose()?
            .unwrap_or(&self.mode);
        let index = MODES.iter().position(|&m| m == mode).ok_or("invalid")?;
        let mut patch = Fields::new();
        if mode != self.mode {
            patch.insert("ProxyType".into(), index.to_string());
        }
        let changing_layout = matches!(mode, "manual" | "environment") && mode != self.active;
        // KDE shares storage between proxy addresses and environment variable names.
        // Remember which layout owns those slots, including while a third mode is active.
        if matches!(self.mode.as_str(), "manual" | "environment")
            && !matches!(mode, "manual" | "environment")
            && self.raw.get(PRESET).is_none_or(String::is_empty)
        {
            let other = if self.active == "manual" {
                "environment"
            } else {
                "manual"
            };
            patch.insert(
                PRESET.into(),
                serde_json::to_string(&(other, self.fields(other))).map_err(|_| "invalid")?,
            );
        }
        if changing_layout {
            if !self.valid_preset {
                return Err("preset");
            }
            let prior = self.fields(&self.active);
            for (field, value) in prior {
                if field != "ReversedException" && show(field, value, &self.active).is_none() {
                    return Err("protected");
                }
            }
            patch.insert(
                PRESET.into(),
                serde_json::to_string(&(&self.active, prior)).map_err(|_| "invalid")?,
            );
            for field in SHARED {
                patch.insert(
                    field.into(),
                    self.fields(mode).get(field).cloned().unwrap_or_default(),
                );
            }
        }
        for (key, v) in changes {
            if key == "mode" {
                continue;
            }
            let input = v.as_str().filter(|s| clean(s)).ok_or("invalid")?;
            if key == "pac" && mode == "pac" {
                patch.insert(PAC.into(), script(input.trim())?);
                continue;
            }
            let (kind, field) = key.split_once('.').ok_or("invalid")?;
            if kind != mode || !matches!(kind, "manual" | "environment") || !SHARED.contains(&field)
            {
                return Err("invalid");
            }
            let value = if kind == "environment" {
                if field == "ReversedException" || (!input.is_empty() && !variable(input)) {
                    return Err("variable");
                }
                input.into()
            } else {
                match field {
                    "ReversedException" if matches!(input, "0" | "1") => input.into(),
                    "ReversedException" => return Err("invalid"),
                    "NoProxyFor" if input.contains(['@', '?', '#']) => return Err("exceptions"),
                    "NoProxyFor" => input
                        .split(',')
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>()
                        .join(","),
                    _ => endpoint(field, input)?.0,
                }
            };
            patch.insert(field.into(), value);
        }
        if mode == "pac"
            && !patch.contains_key(PAC)
            && self.raw.get(PAC).is_none_or(String::is_empty)
        {
            return Err("pac");
        }
        patch.retain(|k, v| self.raw.get(k) != Some(v));
        Ok(patch)
    }
}
fn run() -> Result<Value> {
    let args: Vec<_> = env::args().skip(1).collect();
    let state = config(json!({"op":"read"}))?;
    let prefs = Preferences::from(&state)?;
    if args == ["--read"] {
        return Ok(prefs.view(&state));
    }
    if args != ["--save"] {
        return Err("invalid");
    }
    let mut bytes = Vec::new();
    io::stdin()
        .take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| "invalid")?;
    if bytes.len() > 65536 {
        return Err("invalid");
    }
    let req: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid")?;
    if req["revision"] != state["revision"] {
        return Err("changed");
    }
    let patch = prefs.patch(req["changes"].as_object().ok_or("invalid")?)?;
    if patch.is_empty() {
        return Ok(prefs.view(&state));
    }
    let result = config(json!({"op":"write","revision":state["revision"],"patch":patch}))?;
    Ok(Preferences::from(&result)?.view(&result))
}
fn main() {
    println!("{}", run().unwrap_or_else(|e| json!({"error":e})));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn addresses_preserve_ports_and_reject_embedded_credentials() {
        for (s, expected) in [
            ("[::1]:8080", "http://[::1] 8080"),
            ("http://example.test:80", "http://example.test 80"),
            ("proxy.test", "http://proxy.test"),
        ] {
            assert_eq!(endpoint("httpProxy", s).unwrap().0, expected);
        }
        for s in [
            "https://a@x",
            "x:65536",
            "a:0",
            "a:80/path",
            "http://:3128",
            "a:",
        ] {
            assert!(endpoint("httpProxy", s).is_err(), "{s}");
        }
    }
    #[test]
    fn disabling_a_proxy_preserves_the_meaning_of_bare_hostnames_and_variable_names() {
        for (mode, label, raw) in [("1", "manual", "proxybox"), ("4", "environment", "GATEWAY")] {
            let mut state = json!({"values":{"ProxyType":mode,"httpProxy":raw}});
            let p = Preferences::from(&state).unwrap();
            for (k, v) in p
                .patch(json!({"mode":"direct"}).as_object().unwrap())
                .unwrap()
            {
                state["values"][k] = json!(v);
            }
            let next = Preferences::from(&state).unwrap();
            assert_eq!(next.active, label);
            let patch = next
                .patch(json!({"mode":label}).as_object().unwrap())
                .unwrap();
            assert_eq!(patch.len(), 1);
            assert_eq!(patch["ProxyType"], mode);
        }
    }
    #[test]
    fn masked_values_survive_unrelated_edits() {
        let state = json!({"values":{"ProxyType":"1","httpProxy":"http://user:secret@test 8080","Proxy Config Script":"https://test/path?secret"}});
        let p = Preferences::from(&state).unwrap();
        assert!(!p.view(&state).to_string().contains("secret"));
        let edit = json!({"manual.httpsProxy":"example.test:8080"});
        let patch = p.patch(edit.as_object().unwrap()).unwrap();
        assert_eq!(patch.len(), 1);
        assert_eq!(
            p.patch(json!({"mode":"environment"}).as_object().unwrap()),
            Err("protected")
        );
    }
}
