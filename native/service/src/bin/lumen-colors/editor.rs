//! Edit selected, typed entries in a static KConfig color scheme.
use super::{Result, Scheme, library, lookup, schemes};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const SETS: &[&str] = &[
    "View",
    "Window",
    "Button",
    "Selection",
    "Tooltip",
    "Complementary",
    "Header",
];
const ROLES: &[&str] = &[
    "BackgroundNormal",
    "BackgroundAlternate",
    "ForegroundNormal",
    "ForegroundInactive",
    "ForegroundActive",
    "ForegroundLink",
    "ForegroundVisited",
    "ForegroundNegative",
    "ForegroundNeutral",
    "ForegroundPositive",
    "DecorationFocus",
    "DecorationHover",
];
const TITLES: &[&str] = &[
    "activeBackground",
    "activeForeground",
    "activeBlend",
    "inactiveBackground",
    "inactiveForeground",
    "inactiveBlend",
];
type Patch = BTreeMap<String, BTreeMap<String, Option<String>>>;

fn kind(group: &str, key: &str) -> Option<&'static str> {
    if let Some(set) = group.strip_prefix("Colors:") {
        return (SETS.contains(&set.strip_suffix("][Inactive").unwrap_or(set))
            && ROLES.contains(&key))
        .then_some("rgb");
    }
    match (group, key) {
        ("WM", key) if TITLES.contains(&key) => Some("rgb"),
        ("General", "shadeSortColumn" | "TitlebarIsAccentColored") => Some("bool"),
        ("General", "TintFactor") | ("KDE", "frameContrast") => Some("fraction"),
        ("KDE", "contrast") => Some("contrast"),
        ("ColorEffects:Inactive", "Enable" | "ChangeSelectionColor") => Some("bool"),
        ("ColorEffects:Disabled" | "ColorEffects:Inactive", key) => match key {
            "Color" => Some("rgb"),
            "IntensityEffect" | "ColorEffect" => Some("mode"),
            "ContrastEffect" => Some("contrastMode"),
            "IntensityAmount" | "ColorAmount" => Some("signed"),
            "ContrastAmount" => Some("fraction"),
            _ => None,
        },
        _ => None,
    }
}

fn validate(group: &str, key: &str, value: &Value) -> Result<Option<String>> {
    let kind = kind(group, key).ok_or("invalid")?;
    if value.is_null() {
        return Ok(None);
    }
    let s = value.as_str().ok_or("invalid")?;
    let valid = match kind {
        "rgb" => {
            let mut parts = s.split(',');
            let count = parts.clone().count();
            (3..=4).contains(&count) && parts.all(|c| c.parse::<u8>().is_ok())
        }
        "bool" => matches!(s, "true" | "false"),
        "contrast" | "mode" | "contrastMode" => s.parse::<u8>().is_ok_and(|n| {
            n <= match kind {
                "contrast" => 10,
                "mode" => 3,
                _ => 2,
            }
        }),
        _ => s
            .parse::<f64>()
            .is_ok_and(|n| ((if kind == "signed" { -1.0 } else { 0.0 })..=1.0).contains(&n)),
    };
    if !valid || s.len() > 32 {
        return Err("invalid");
    }
    Ok(Some(s.to_string()))
}

// Preserve untouched lines, including translations, comments, CRLFs and vendor metadata.
fn patched(source: &str, mut edits: Patch) -> String {
    let mut output = String::with_capacity(source.len());
    let end = if source.contains("\r\n") {
        "\r\n"
    } else {
        "\n"
    };
    let source = if let Some(rest) = source.strip_prefix('\u{feff}') {
        output.push('\u{feff}');
        rest
    } else {
        source
    };
    let mut group = "";
    for raw in source.split_inclusive('\n') {
        let line = raw.trim();
        if let Some(section) = line.strip_prefix('[').and_then(|v| v.strip_suffix(']')) {
            group = section;
        } else if let Some((key, _)) = line.split_once('=')
            && let Some(value) = edits.get_mut(group).and_then(|g| g.get_mut(key.trim()))
        {
            if let Some(v) = value.take() {
                output.push_str(key.trim());
                output.push('=');
                output.push_str(&v);
                if raw.ends_with('\n') {
                    output.push_str(end);
                }
            }
            continue;
        }
        output.push_str(raw);
    }
    // Insert new keys in their original section, or append a new section.
    for (group, fields) in edits {
        let mut lines = String::new();
        for (key, value) in fields {
            if let Some(v) = value {
                lines.push_str(&format!("{key}={v}{end}"));
            }
        }
        if lines.is_empty() {
            continue;
        }
        let header = format!("[{group}]");
        let mut offset = 0;
        let mut pos = None;
        for line in output.split_inclusive('\n') {
            offset += line.len();
            if line.trim_start_matches('\u{feff}').trim() == header && line.ends_with('\n') {
                pos = Some(offset);
                break;
            }
        }
        if let Some(pos) = pos {
            output.insert_str(pos, &lines);
        } else {
            if !output.ends_with('\n') {
                output.push_str(end);
            }
            output.push_str(&header);
            output.push_str(end);
            output.push_str(&lines);
        }
    }
    output
}

pub(super) async fn control(op: &str, scheme: &Scheme, req: &Value) -> Result<Value> {
    let entries = schemes::parse(&scheme.content)?;
    if op == "--scheme-details" {
        return Ok(json!({"entries":entries}));
    }
    let preview = op == "--scheme-edit-preview";
    let name = if preview {
        &scheme.id
    } else {
        req["name"].as_str().ok_or("name")?
    };
    let mut edits = Patch::new();
    for (group, fields) in req["changes"].as_object().ok_or("invalid")? {
        for (key, val) in fields.as_object().ok_or("invalid")? {
            edits
                .entry(group.clone())
                .or_default()
                .insert(key.clone(), validate(group, key, val)?);
        }
    }
    let existing = name == scheme.id;
    if !existing {
        if !schemes::valid_name(name) {
            return Err("name");
        }
        let general = edits.entry("General".into()).or_default();
        for key in entries["General"].keys().filter(|k| k.starts_with("Name[")) {
            general.insert(key.clone(), None);
        }
        for key in ["Name", "ColorScheme"] {
            general.insert(key.into(), Some(name.into()));
        }
    }
    let content = patched(
        std::str::from_utf8(&scheme.content).map_err(|_| "format")?,
        edits,
    );
    if content.len() as u64 > super::MAX_SCHEME {
        return Err("format");
    }
    schemes::parse(content.as_bytes())?;
    if preview {
        let set = req["set"]
            .as_str()
            .filter(|s| SETS.contains(s))
            .ok_or("invalid")?;
        let state = req["state"]
            .as_str()
            .filter(|s| matches!(*s, "active" | "inactive" | "disabled"))
            .ok_or("invalid")?;
        return super::platform_input(&["--role-sample", set, state], content.as_bytes()).await;
    }
    let _lock = library::lock()?;
    if existing {
        let path = library::owned_path(scheme, req).await?;
        let token = req["removal"].as_str().ok_or("changed")?;
        library::write_at(&path, Some(token), content.as_bytes(), name)?;
        Ok(json!({"scheme":name}))
    } else {
        if lookup(&scheme.id)?.digest != scheme.digest {
            return Err("changed");
        }
        schemes::publish(name, content.as_bytes())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_unedited_bytes_and_remove_every_override() {
        let source = "\u{feff}[General]\r\nName=Example\r\nName[de]=Beispiel\r\n; comment\r\n[Colors:View]\r\nForegroundLink=1,2,3\r\nVendorValue=42\r\n[Colors:View]\r\nForegroundLink=1,1,1";
        assert_eq!(patched(source, Patch::new()), source);
        let changes = BTreeMap::from([(
            "Colors:View".into(),
            BTreeMap::from([
                ("ForegroundLink".into(), None),
                ("ForegroundVisited".into(), Some("4,5,6".into())),
            ]),
        )]);
        let result = patched(source, changes);
        assert!(!result.contains("ForegroundLink"));
        assert!(result.contains("Name[de]=Beispiel\r\n; comment\r\n"));
        assert!(result.contains("[Colors:View]\r\nForegroundVisited=4,5,6\r\nVendorValue=42\r\n"));
        assert!(result.starts_with('\u{feff}'));
    }

    #[test]
    fn explicit_roles_and_value_ranges_only() {
        for (group, key, value) in [
            ("Colors:Header][Inactive", "ForegroundLink", "0,10,100,128"),
            ("ColorEffects:Inactive", "ColorAmount", "-0.25"),
            ("KDE", "frameContrast", "0.4"),
        ] {
            assert!(validate(group, key, &json!(value)).is_ok());
        }
        for (group, key, value) in [
            ("Colors:Other", "ForegroundLink", "1,2,3"),
            ("Colors:View", "ForegroundLink", "1,2,256"),
            ("KDE", "frameContrast", "NaN"),
            ("ColorEffects:Inactive", "ContrastEffect", "3"),
            ("General", "Name", "Rename"),
        ] {
            assert!(validate(group, key, &json!(value)).is_err());
        }
    }
}
