//! Import static palette data and derive personal schemes without modifying their source.
use super::{MAX_SCHEME, Result, hex, lookup, platform, roots, user_schemes, valid_id};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs,
    io::{Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::Path,
};

pub(super) type Palette = BTreeMap<String, BTreeMap<String, String>>;
const ROLES: [(&str, &str, &str); 4] = [
    ("window", "Colors:Window", "BackgroundNormal"),
    ("text", "Colors:Window", "ForegroundNormal"),
    ("selection", "Colors:Selection", "BackgroundNormal"),
    ("selectedText", "Colors:Selection", "ForegroundNormal"),
];

pub(super) fn parse(bytes: &[u8]) -> Result<Palette> {
    let text = std::str::from_utf8(bytes).map_err(|_| "format")?;
    let mut groups = Palette::new();
    let mut section = None;
    for line in text.trim_start_matches('\u{feff}').lines().map(str::trim) {
        if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
            continue;
        }
        if let Some(name) = line.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
            let root = name.strip_suffix("][Inactive").unwrap_or(name);
            if !(matches!(
                name,
                "General" | "KDE" | "WM" | "ColorEffects:Disabled" | "ColorEffects:Inactive"
            ) || root
                .strip_prefix("Colors:")
                .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphabetic())))
            {
                return Err("format");
            }
            section = Some(name);
            continue;
        }
        let (key, value) = line.split_once('=').ok_or("format")?;
        let key = key.trim();
        let group = section.ok_or("format")?;
        let simple = !key.is_empty() && key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_');
        let localized = group == "General"
            && key
                .strip_prefix("Name[")
                .and_then(|k| k.strip_suffix(']'))
                .is_some_and(|locale| {
                    !locale.is_empty()
                        && locale
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"_-@.".contains(&b))
                });
        if !(simple || localized) || value.chars().any(char::is_control) {
            return Err("format");
        }
        groups
            .entry(group.to_string())
            .or_default()
            .insert(key.to_string(), value.trim().to_string());
    }
    if groups
        .get("General")
        .and_then(|g| g.get("Name"))
        .is_none_or(|s| s.trim().is_empty())
        || !ROLES.iter().any(|(_, group, key)| {
            groups
                .get(*group)
                .and_then(|g| g.get(*key))
                .is_some_and(|s| {
                    let parts: Vec<_> = s.split(',').collect();
                    hex(s)
                        || ((3..=4).contains(&parts.len())
                            && parts.iter().all(|part| part.trim().parse::<u8>().is_ok()))
                })
        })
    {
        return Err("format");
    }
    Ok(groups)
}

pub(super) fn valid_name(name: &str) -> bool {
    valid_id(name)
        && name == name.trim()
        && name.len() <= 150
        && !name.starts_with(['.', '-'])
        && !name.contains(['[', ']', '=', '\\'])
}

pub(super) fn publish(id: &str, content: &[u8]) -> Result<Value> {
    if !valid_name(id) {
        return Err("name");
    }
    let dir = user_schemes().ok_or("write")?;
    let filename = format!("{id}.colors");
    if roots()
        .iter()
        .any(|root| root.join(&filename).symlink_metadata().is_ok())
    {
        return Err("exists");
    }
    fs::create_dir_all(&dir).map_err(|_| "write")?;
    let temp = dir.join(format!(".lumen-{}-palette.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temp)
        .map_err(|_| "write")?;
    let result = (|| {
        file.write_all(content)
            .and_then(|()| file.sync_all())
            .map_err(|_| "write")?;
        fs::hard_link(&temp, dir.join(filename)).map_err(|e| {
            if e.kind() == std::io::ErrorKind::AlreadyExists {
                "exists"
            } else {
                "write"
            }
        })?;
        Ok(json!({"scheme":id}))
    })();
    let _ = fs::remove_file(temp);
    result
}

fn serialize(groups: Palette) -> Vec<u8> {
    let mut out = String::new();
    for (name, entries) in groups {
        out.push_str(&format!("[{name}]\n"));
        for (key, value) in entries {
            out.push_str(&format!("{key}={value}\n"));
        }
        out.push('\n');
    }
    out.into_bytes()
}

pub async fn control(op: &str, req: &Value) -> Result<Value> {
    if op == "--scheme-import" {
        let path = Path::new(req["path"].as_str().ok_or("invalid")?);
        if !path.is_absolute() || path.extension().and_then(|s| s.to_str()) != Some("colors") {
            return Err("format");
        }
        let mut content = Vec::new();
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(path)
            .map_err(|_| "read")?;
        let meta = file.metadata().map_err(|_| "read")?;
        if !meta.is_file() || meta.len() > MAX_SCHEME {
            return Err("format");
        }
        file.take(MAX_SCHEME + 1)
            .read_to_end(&mut content)
            .map_err(|_| "read")?;
        if content.len() as u64 > MAX_SCHEME {
            return Err("format");
        }
        let groups = parse(&content)?;
        return publish(
            path.file_stem().and_then(|s| s.to_str()).ok_or("name")?,
            &serialize(groups),
        );
    }
    let scheme = lookup(req["scheme"].as_str().ok_or("invalid")?)?;
    if req["file"] != scheme.digest {
        return Err("changed");
    }
    if matches!(
        op,
        "--scheme-details" | "--scheme-edit" | "--scheme-edit-preview"
    ) {
        return super::editor::control(op, &scheme, req).await;
    }
    if op == "--scheme-export" {
        return super::library::export(&scheme, req);
    }
    if op == "--scheme-remove" {
        return super::library::trash(&scheme, req).await;
    }
    if op == "--scheme-palette" {
        let file = roots()
            .into_iter()
            .map(|d| d.join(format!("{}.colors", scheme.id)))
            .find(|p| p.is_file())
            .ok_or("missing")?;
        return platform(&json!({"op":"sample","path":file})).await;
    }
    let name = req["name"]
        .as_str()
        .filter(|s| valid_name(s))
        .ok_or("name")?;
    let edits = req["colors"].as_object().ok_or("invalid")?;
    let mut groups = parse(&scheme.content)?;
    for (key, value) in edits {
        let (_, group, entry) = ROLES
            .iter()
            .find(|(role, ..)| role == key)
            .ok_or("invalid")?;
        let rgb = value.as_str().filter(|v| hex(v)).ok_or("invalid")?;
        let mut parts = Vec::new();
        for start in [1, 3, 5] {
            parts.push(
                u8::from_str_radix(&rgb[start..start + 2], 16)
                    .map_err(|_| "invalid")?
                    .to_string(),
            );
        }
        groups
            .entry((*group).into())
            .or_default()
            .insert((*entry).into(), parts.join(","));
    }
    let general = groups.entry("General".into()).or_default();
    general.retain(|k, _| !k.starts_with("Name["));
    general.insert("Name".into(), name.into());
    general.insert("ColorScheme".into(), name.into());
    publish(name, &serialize(groups))
}
