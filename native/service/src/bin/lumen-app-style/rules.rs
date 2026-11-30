// Interpret KWin's ordered rulebook. Only losslessly representable rules enter the editor.
use super::{PLATFORM, theme_selection};
use dbus::{
    arg::{PropMap, RefArg},
    blocking::Connection,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::time::Duration;

#[derive(Debug, PartialEq, Copy, Clone, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Mode {
    Ignore,
    InitiallyOn,
    InitiallyOff,
    AlwaysOn,
    AlwaysOff,
}
impl Mode {
    fn read(fields: &Value, name: &str) -> Option<Self> {
        let policy = fields[format!("{name}rule")].as_str().unwrap_or("0");
        if policy == "0" {
            return Some(Self::Ignore);
        }
        match (policy, boolean(&fields[name], false)?) {
            ("3", true) => Some(Self::InitiallyOn),
            ("3", false) => Some(Self::InitiallyOff),
            ("2", true) => Some(Self::AlwaysOn),
            ("2", false) => Some(Self::AlwaysOff),
            _ => None,
        }
    }
    fn write(self, fields: &mut Value, name: &str) {
        let (policy, enabled) = match self {
            Self::Ignore => ("0", None),
            Self::InitiallyOn => ("3", Some(true)),
            Self::InitiallyOff => ("3", Some(false)),
            Self::AlwaysOn => ("2", Some(true)),
            Self::AlwaysOff => ("2", Some(false)),
        };
        fields[format!("{name}rule")] = json!(policy);
        if let Some(value) = enabled {
            fields[name] = json!(value.to_string());
        }
    }
}

fn boolean(value: &Value, fallback: bool) -> Option<bool> {
    match value.as_str().map(str::to_ascii_lowercase).as_deref() {
        None => Some(fallback),
        Some("true" | "1" | "yes" | "on") => Some(true),
        Some("false" | "0" | "no" | "off") => Some(false),
        _ => None,
    }
}
fn text_ok(text: &str, limit: usize) -> bool {
    !text.trim().is_empty()
        && text == text.trim()
        && text.len() <= limit
        && !text.chars().any(char::is_control)
}
#[derive(Debug, PartialEq, Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum TitleMode {
    Exact,
    Contains,
}

#[derive(Debug, PartialEq, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct TitleFilter {
    mode: TitleMode,
    text: String,
}

impl TitleFilter {
    fn read(fields: &Value) -> Option<Option<Self>> {
        let mode = match fields["titlematch"].as_str().unwrap_or("0") {
            "0" => return Some(None),
            "1" => TitleMode::Exact,
            "2" => TitleMode::Contains,
            _ => return None,
        };
        Some(Some(Self {
            mode,
            text: fields["title"].as_str()?.into(),
        }))
    }
    fn valid(&self) -> bool {
        !self.text.trim().is_empty()
            && self.text.len() <= 512
            && !self.text.chars().any(char::is_control)
    }
}

#[derive(Debug, PartialEq, Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum SizeMode {
    Initial,
    Fixed,
}

#[derive(Debug, PartialEq, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Dimensions {
    mode: SizeMode,
    width: u16,
    height: u16,
}
impl Dimensions {
    fn read(fields: &Value) -> Option<Option<Self>> {
        let mode = match fields["sizerule"].as_str().unwrap_or("0") {
            "0" => return Some(None),
            "3" => SizeMode::Initial,
            "2" => SizeMode::Fixed,
            _ => return None,
        };
        let (width, height) = fields["size"].as_str()?.split_once(',')?;
        Some(Some(Self {
            mode,
            width: width.trim().parse().ok()?,
            height: height.trim().parse().ok()?,
        }))
    }
    fn valid(&self) -> bool {
        (1..=32767).contains(&self.width) && (1..=32767).contains(&self.height)
    }
}

#[derive(Debug, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    app: String,
    name: String,
    maximize: Mode,
    above: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    title_filter: Option<TitleFilter>,
    #[serde(skip_serializing_if = "Option::is_none")]
    dimensions: Option<Dimensions>,
    enabled: bool,
    all_types: bool,
}

impl Rule {
    fn validate(&self) -> bool {
        text_ok(&self.app, 320)
            && text_ok(&self.name, 512)
            && self.title_filter.as_ref().is_none_or(TitleFilter::valid)
            && self.dimensions.as_ref().is_none_or(Dimensions::valid)
            && (self.dimensions.is_some()
                || self.maximize != Mode::Ignore
                || self.above != Mode::Ignore)
    }
    fn read(row: &Value) -> Option<Self> {
        let f = &row["fields"];
        if row["extra"] != false
            || f["wmclassmatch"] != "1"
            || boolean(&f["wmclasscomplete"], false)?
        {
            return None;
        }
        let maximize = Mode::read(f, "maximizevert")?;
        if maximize != Mode::read(f, "maximizehoriz")? {
            return None;
        }
        let rule = Self {
            all_types: match f["types"].as_str() {
                None | Some("4294967295") => true,
                Some("1") => false,
                _ => return None,
            },
            app: f["wmclass"].as_str()?.into(),
            name: title(f).into(),
            maximize,
            title_filter: TitleFilter::read(f)?,
            dimensions: Dimensions::read(f)?,
            above: Mode::read(f, "above")?,
            enabled: boolean(&f["Enabled"], true)?,
        };
        rule.validate().then_some(rule)
    }
    fn patch(&self, previous: Option<&Self>) -> Value {
        let mut fields = json!({});
        if previous.is_none() {
            fields["wmclassmatch"] = json!("1");
        }
        if previous.is_none_or(|p| p.all_types != self.all_types) {
            fields["types"] = json!(if self.all_types { "4294967295" } else { "1" });
        }
        if previous.is_none_or(|p| p.name != self.name) {
            fields["Description"] = json!(self.name);
        }
        if previous.is_none_or(|p| p.app != self.app) {
            fields["wmclass"] = json!(self.app);
        }
        if previous.is_none_or(|p| p.enabled != self.enabled) {
            fields["Enabled"] = json!(self.enabled.to_string());
        }
        if previous.is_none_or(|p| p.maximize != self.maximize) {
            self.maximize.write(&mut fields, "maximizevert");
            self.maximize.write(&mut fields, "maximizehoriz");
        }
        if previous.is_none_or(|p| p.above != self.above) {
            self.above.write(&mut fields, "above");
        }
        if previous.and_then(|r| r.title_filter.as_ref()) != self.title_filter.as_ref() {
            if let Some(filter) = &self.title_filter {
                fields["titlematch"] = json!(match filter.mode {
                    TitleMode::Exact => "1",
                    TitleMode::Contains => "2",
                });
                fields["title"] = json!(filter.text);
            } else {
                fields["titlematch"] = json!("0");
                fields["title"] = json!("");
            }
        }
        if previous.and_then(|r| r.dimensions.as_ref()) != self.dimensions.as_ref() {
            if let Some(size) = &self.dimensions {
                fields["sizerule"] = json!(match size.mode {
                    SizeMode::Initial => "3",
                    SizeMode::Fixed => "2",
                });
                fields["size"] = json!(format!("{},{}", size.width, size.height));
            } else {
                fields["sizerule"] = json!("0");
            }
        }
        fields
    }
}

fn title(fields: &Value) -> &str {
    ["Description", "description", "wmclass"]
        .into_iter()
        .filter_map(|key| fields[key].as_str())
        .find(|v| !v.is_empty())
        .unwrap_or("")
}
fn rows(book: &Value) -> Result<&Vec<Value>, &'static str> {
    book["rows"].as_array().ok_or("unavailable")
}
fn summary(book: &Value) -> Result<Value, &'static str> {
    let list: Vec<_> = rows(book)?
        .iter()
        .map(|row| {
            let fields = &row["fields"];
            json!({
                "id": row["id"],
                "name": title(fields),
                "app": fields["wmclass"],
                "enabled": boolean(&fields["Enabled"], true),
                "locked": row["locked"],
                "rule": Rule::read(row)
            })
        })
        .collect();
    Ok(json!({"rows":list,"stamp":book["stamp"],"locked":book["locked"]}))
}

pub(super) async fn handle(op: &str) -> Result<Value, &'static str> {
    if op == "--pick-window-class" {
        return pick();
    }
    if op == "--window-rules" {
        return summary(&theme_selection::platform(PLATFORM, &["--rulebook"]).await?);
    }
    let req = theme_selection::read_request()?;
    let _lock = theme_selection::session_lock("lumen-window-rules.lock")?;
    let book = theme_selection::platform(PLATFORM, &["--rulebook"]).await?;
    if req["stamp"] != book["stamp"] {
        return Err("changed");
    }
    if book["locked"] != false {
        return Err("locked");
    }
    let action = req["op"].as_str().ok_or("invalid")?;
    let moving = matches!(action, "earlier" | "later");
    let mut order = rows(&book)?.iter().map(|r| &r["id"]).collect::<Vec<_>>();
    if moving {
        let index = order
            .iter()
            .position(|id| **id == req["id"])
            .ok_or("changed")?;
        let next = if action == "earlier" {
            index.checked_sub(1)
        } else {
            (index + 1 < order.len()).then_some(index + 1)
        }
        .ok_or("changed")?;
        if rows(&book)?[index]["locked"] != false || rows(&book)?[next]["locked"] != false {
            return Err("locked");
        }
        order.swap(index, next);
    }
    let previous = match action {
        "add" if req["id"].is_null() => None,
        "earlier" | "later" => None,
        "remove" | "update" => {
            let row = rows(&book)?
                .iter()
                .find(|row| row["id"] == req["id"])
                .ok_or("changed")?;
            if row["locked"] != false {
                return Err("locked");
            }
            Some(Rule::read(row).ok_or("advanced")?)
        }
        _ => return Err("invalid"),
    };
    let mut patch = json!({"op":action,"id":req["id"],"stamp":book["stamp"]});
    let requested = if matches!(action, "add" | "update") {
        let input = &req["rule"];
        let mut rule: Rule = serde_json::from_value(input.clone()).map_err(|_| "invalid")?;
        // Older clients omit these fields. Only an explicit null clears an existing setting.
        if let Some(old) = &previous {
            if input.get("title_filter").is_none() {
                rule.title_filter.clone_from(&old.title_filter);
            }
            if input.get("dimensions").is_none() {
                rule.dimensions.clone_from(&old.dimensions);
            }
        }
        if !rule.validate() {
            return Err("invalid");
        }
        if previous.as_ref() == Some(&rule) {
            return Err("unchanged");
        }
        patch["set"] = rule.patch(previous.as_ref());
        Some(rule)
    } else {
        None
    };
    let result =
        theme_selection::platform(PLATFORM, &["--write-rulebook", &patch.to_string()]).await?;
    let saved = rows(&result)?.iter().find(|r| r["id"] == result["id"]);
    if let Some(wanted) = requested {
        if saved.and_then(Rule::read) != Some(wanted) {
            return Err("write");
        }
    } else if moving {
        if !rows(&result)?.iter().map(|r| &r["id"]).eq(order) {
            return Err("write");
        }
    } else if saved.is_some() {
        return Err("write");
    }
    let mut view = summary(&result)?;
    view["id"] = result["id"].clone();
    view["notified"] = result["notified"].clone();
    Ok(view)
}

fn pick() -> Result<Value, &'static str> {
    let _lock = theme_selection::session_lock("lumen-window-rule-picker.lock")?;
    let bus = Connection::new_session().map_err(|_| "unavailable")?;
    let proxy = bus.with_proxy("org.kde.KWin", "/KWin", Duration::from_secs(90));
    let (info,): (PropMap,) = proxy
        .method_call("org.kde.KWin", "queryWindowInfo", ())
        .map_err(|e: dbus::Error| {
            if e.name().is_some_and(|s| s.ends_with("UserCancel")) {
                "cancelled"
            } else {
                "pick"
            }
        })?;
    let app = info
        .get("resourceClass")
        .and_then(|v| v.0.as_str())
        .filter(|s| text_ok(s, 320))
        .ok_or("pick")?;
    let kind = info.get("type").and_then(|v| {
        v.0.as_i64()
            .or_else(|| v.0.as_u64().and_then(|n| i64::try_from(n).ok()))
    });
    if kind != Some(0) {
        return Err("pick");
    }
    let caption = info
        .get("caption")
        .and_then(|v| v.0.as_str())
        .filter(|s| s.len() <= 512 && !s.chars().any(char::is_control));
    let measure = |key| {
        info.get(key)
            .and_then(|v| v.0.as_f64().or_else(|| v.0.as_i64().map(|n| n as f64)))
            .map(f64::round)
            .filter(|n| (1.0..=32767.0).contains(n))
            .map(|n| n as u16)
    };
    Ok(json!({"app":app,"caption":caption,"width":measure("width"),"height":measure("height")}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn early_matching_and_advanced_semantics_survive() {
        let row = json!({"extra":false,"fields":{"types":"1","wmclass":"Mixed.Case","wmclassmatch":"1","above":"true","aboverule":"2"}});
        let rule = Rule::read(&row).unwrap();
        assert_eq!(rule.above, Mode::AlwaysOn);
        assert_eq!(rule.app, "Mixed.Case");
        for (key, val) in [
            ("maximizevertrule", "3"),
            ("aboverule", "4"),
            ("wmclasscomplete", "true"),
            ("types", "4"),
            ("wmclassmatch", "3"),
        ] {
            let mut advanced = row.clone();
            advanced["fields"][key] = json!(val);
            assert!(Rule::read(&advanced).is_none());
        }
        let mut edited = rule;
        edited.name = "Personal rule".into();
        assert_eq!(
            edited.patch(Rule::read(&row).as_ref()),
            json!({"Description":"Personal rule"})
        );
    }
}
