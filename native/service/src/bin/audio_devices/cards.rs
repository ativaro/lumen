use super::{Result, digest, json_read, pactl};
use serde::Serialize;
use serde_json::{Value, json};
use std::{cmp::Reverse, collections::HashMap, time::Duration};

#[derive(Serialize)]
struct Profile {
    id: String,
    name: String,
    available: bool,
    #[serde(skip)]
    priority: u64,
}

#[derive(Serialize)]
struct Card {
    #[serde(skip)]
    address: String,
    key: String,
    stamp: String,
    name: String,
    active: Option<String>,
    profiles: Vec<Profile>,
}

fn valid_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= 1024 && !name.chars().any(char::is_control)
}

fn label<'a>(value: &'a Value, fallback: &'a str) -> &'a str {
    value.as_str().filter(|s| valid_name(s)).unwrap_or(fallback)
}

fn available(value: Option<&Value>) -> bool {
    match value {
        Some(Value::Bool(v)) => *v,
        Some(Value::String(v)) => matches!(v.as_str(), "yes" | "available" | "unknown"),
        // Older servers may list a profile without reporting availability.
        // The daemon must still accept it and independently confirm it as active.
        None | Some(Value::Null) => true,
        _ => false,
    }
}

fn profiles(value: &Value) -> Option<Vec<Profile>> {
    let entries: Vec<(&str, &Value)> = match value {
        Value::Object(obj) if obj.len() <= 1024 => obj
            .iter()
            .map(|(id, fields)| (id.as_str(), fields))
            .collect(),
        Value::Array(items) if items.len() <= 1024 => items
            .iter()
            .filter_map(|f| Some((f["name"].as_str()?, f)))
            .collect(),
        _ => return None,
    };
    let mut counts = HashMap::new();
    for (id, _) in &entries {
        *counts.entry(*id).or_insert(0) += 1;
    }
    let mut result = vec![];
    for (id, fields) in entries {
        if !valid_name(id) || !fields.is_object() || counts[id] != 1 {
            continue;
        }
        result.push(Profile {
            id: id.to_owned(),
            name: label(&fields["description"], id).to_owned(),
            available: available(fields.get("available")),
            priority: fields["priority"].as_u64().unwrap_or(0),
        });
    }
    // pactl's object is keyed by ID, without a preferred display order.
    result.sort_by(|a, b| {
        (a.id == "off", !a.available, Reverse(a.priority), &a.id).cmp(&(
            b.id == "off",
            !b.available,
            Reverse(b.priority),
            &b.id,
        ))
    });
    Some(result)
}

impl Card {
    fn parse(row: &Value, cookie: &str) -> Option<Self> {
        let index = u32::try_from(row["index"].as_u64()?).ok()?;
        let address = row["name"].as_str().filter(|s| valid_name(s))?;
        let props = &row["properties"];
        let key = digest(&json!([
            cookie,
            index,
            address,
            row["driver"],
            row["owner_module"],
            props["object.serial"],
            props["device.serial"],
            props["device.bus_path"]
        ]));
        let name = label(
            &props["device.description"],
            label(&props["device.nick"], address),
        )
        .to_owned();
        let profiles = profiles(&row["profiles"])?;
        let active = match row.get("active_profile") {
            None | Some(Value::Null) => None,
            Some(Value::String(id)) if valid_name(id) => Some(id.clone()),
            _ => return None,
        };
        let stamp = digest(&json!([key, name, active, profiles]));
        // pactl interprets numeric card names as indices. Address those cards
        // by the actual observed index; otherwise use the exact server name.
        let address = if address.starts_with(|c: char| c.is_ascii_digit() || c == '+' || c == '-') {
            index.to_string()
        } else {
            address.to_owned()
        };
        Some(Self {
            address,
            key,
            stamp,
            name,
            active,
            profiles,
        })
    }

    fn offers(&self, id: &str) -> bool {
        self.profiles.iter().any(|p| p.id == id && p.available)
    }
}

fn parse_cards(info: &Value, rows: &Value) -> Result<Vec<Card>> {
    let cookie = info["cookie"]
        .as_str()
        .filter(|s| valid_name(s))
        .ok_or("invalid")?;
    let rows = rows.as_array().ok_or("invalid")?;
    if rows.len() > 256 {
        return Err("invalid");
    }
    let mut addresses = HashMap::new();
    let mut indices = HashMap::new();
    for row in rows {
        if let Some(id) = row["name"].as_str() {
            *addresses.entry(id).or_insert(0) += 1;
        }
        if let Some(index) = row["index"].as_u64() {
            *indices.entry(index).or_insert(0) += 1;
        }
    }
    let mut cards = vec![];
    let mut names = HashMap::new();
    for row in rows {
        if row["index"].as_u64().and_then(|i| indices.get(&i)) != Some(&1)
            || row["name"].as_str().and_then(|id| addresses.get(id)) != Some(&1)
        {
            continue;
        }
        if let Some(card) = Card::parse(row, cookie) {
            *names.entry(card.name.clone()).or_insert(0) += 1;
            cards.push(card);
        }
    }
    if !rows.is_empty() && cards.is_empty() {
        return Err("invalid");
    }
    for card in &mut cards {
        if names[&card.name] > 1 {
            card.name = format!("{} ({})", card.name, card.address);
        }
    }
    Ok(cards)
}

async fn snapshot() -> Result<Vec<Card>> {
    let (info, rows) = tokio::try_join!(
        json_read(&["-f", "json", "info"]),
        json_read(&["-f", "json", "list", "cards"])
    )?;
    parse_cards(&info, &rows)
}

pub(super) async fn list() -> Result<Value> {
    Ok(json!({"cards": snapshot().await?}))
}

fn valid_hash(hash: &str) -> bool {
    hash.len() == 64
        && hash
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn target<'a>(before: &'a [Card], key: &str, stamp: &str, profile: &str) -> Result<&'a Card> {
    before
        .iter()
        .find(|c| c.key == key && c.stamp == stamp && c.offers(profile))
        .ok_or("changed")
}

fn confirmed(after: &[Card], previous: &Card, profile: &str) -> Result<bool> {
    let card = after
        .iter()
        .find(|c| c.key == previous.key)
        .ok_or("changed")?;
    if card.active.as_deref() == Some(profile) {
        return Ok(true);
    }
    if card.active != previous.active || !card.offers(profile) {
        return Err("changed");
    }
    Ok(false)
}

pub(super) async fn change(key: &str, stamp: &str, profile: &str) -> Result<Value> {
    if !valid_hash(key) || !valid_hash(stamp) || !valid_name(profile) {
        return Err("invalid");
    }
    let before = snapshot().await?;
    let card = target(&before, key, stamp, profile)?;
    if card.active.as_deref() == Some(profile) {
        return Ok(json!({"cards":before}));
    }
    // Pass the exact profile from the fresh catalogue as an argument after --.
    let write = pactl(&["--", "set-card-profile", &card.address, profile]).await;
    for attempt in 0..5 {
        if attempt > 0 {
            tokio::time::sleep(Duration::from_millis(95)).await;
        }
        let after = snapshot().await?;
        if confirmed(&after, card, profile)? {
            return Ok(json!({"cards":after}));
        }
        if let Err(err) = &write {
            return Err(err);
        }
    }
    Err("rejected")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hda(index: u32) -> Value {
        json!({
            "index":index, "name":format!("alsa_card.fixture{index}"), "driver":"alsa",
            "owner_module":null, "properties":{"device.description":"Built-in Audio",
                "object.serial":index.to_string(),"device.bus_path":format!("pci-test-{index}")},
            "profiles":{
                "output:analog-stereo+input:analog-stereo":{"description":"Analog Stereo Duplex","available":true,"priority":6565},
                "output:hdmi-stereo":{"description":"HDMI","available":false,"priority":5900},
                "off":{"description":"Off","available":true,"priority":0}
            }, "active_profile":"output:analog-stereo+input:analog-stereo"
        })
    }

    #[test]
    fn reads_pactl_card_shapes_and_only_offers_declared_available_profiles() {
        let row = hda(51);
        let card = Card::parse(&row, "test:cookie").unwrap();
        assert!(card.offers("off") && card.offers("output:analog-stereo+input:analog-stereo"));
        assert!(!card.offers("output:hdmi-stereo"));
        assert_eq!(card.profiles[0].name, "Analog Stereo Duplex");
        assert_eq!(card.profiles.last().unwrap().id, "off");
        let view = json!(card);
        assert!(view.get("address").is_none() && view["profiles"][0].get("priority").is_none());
        let mut legacy = row.clone();
        legacy["active_profile"] = Value::Null;
        legacy["profiles"] = json!([
            {"name":"digi","available":"yes"},{"name":"unavailable","available":"no"},
            {"name":"automatic","available":"unknown"},{"name":"unreported"},
            {"name":"broken","available":"maybe"},{"name":"broken-type","available":7},
            {"name":"dup","available":true},{"name":"dup","available":false}, {"name":"line\nbreak"},
            {"name":"-example profile","description":"Alternate"}, {"description":"missing ID"}
        ]);
        let c = Card::parse(&legacy, "test:cookie").unwrap();
        assert!(c.active.is_none());
        for id in ["digi", "automatic", "unreported", "-example profile"] {
            assert!(c.offers(id));
        }
        for id in [
            "off",
            "unavailable",
            "broken",
            "broken-type",
            "dup",
            "line\nbreak",
        ] {
            assert!(!c.offers(id));
        }
        assert!(!valid_hash("no") && !valid_name("") && !valid_name(&"x".repeat(1025)));
    }

    #[test]
    fn skips_invalid_and_ambiguous_cards_while_disambiguating_usable_cards() {
        let info = json!({"cookie":"89:14"});
        let mut collision = hda(70);
        collision["name"] = hda(71)["name"].clone();
        let mut broken = hda(100);
        broken["profiles"] = json!("broken");
        let rows = json!([hda(51),hda(52),hda(71),collision,broken,{"garbage":true}]);
        let cards = parse_cards(&info, &rows).unwrap();
        assert_eq!(cards.len(), 2);
        assert_eq!(cards[0].name, "Built-in Audio (alsa_card.fixture51)");
        assert_eq!(cards[1].name, "Built-in Audio (alsa_card.fixture52)");
        assert_ne!(cards[0].key, cards[1].key);
        assert_eq!(
            parse_cards(&info, &json!([hda(51)])).unwrap()[0].name,
            "Built-in Audio"
        );
        assert!(parse_cards(&info, &json!([])).unwrap().is_empty());
        assert_eq!(parse_cards(&info, &json!([{}])).err(), Some("invalid"));
        assert_eq!(
            parse_cards(&info, &json!([hda(51), hda(51)])).err(),
            Some("invalid")
        );
        assert_eq!(parse_cards(&info, &json!({})).err(), Some("invalid"));
    }

    #[test]
    fn rejects_stale_selections_and_requires_same_card_and_actual_active_profile() {
        let info = json!({"cookie":"test:cookie"});
        let row = hda(51);
        let original = parse_cards(&info, &json!([row])).unwrap();
        let c = &original[0];
        assert!(target(&original, &c.key, &c.stamp, "off").is_ok());
        assert!(target(&original, &c.key, &c.stamp, "output:hdmi-stereo").is_err());
        assert_eq!(confirmed(&original, c, "off"), Ok(false));
        let mut changed = row.clone();
        changed["active_profile"] = "off".into();
        let after = parse_cards(&info, &json!([changed])).unwrap();
        assert_eq!(after[0].key, c.key);
        assert_ne!(after[0].stamp, c.stamp);
        assert!(target(&after, &c.key, &c.stamp, "off").is_err());
        assert_eq!(confirmed(&after, c, "off"), Ok(true));
        changed["active_profile"] = "output:hdmi-stereo".into();
        assert_eq!(
            confirmed(&parse_cards(&info, &json!([changed])).unwrap(), c, "off"),
            Err("changed")
        );
        changed = row.clone();
        changed["profiles"]["off"]["available"] = false.into();
        assert_eq!(
            confirmed(&parse_cards(&info, &json!([changed])).unwrap(), c, "off"),
            Err("changed")
        );
        changed = row.clone();
        changed["properties"]["object.serial"] = "replacement".into();
        assert_eq!(
            confirmed(&parse_cards(&info, &json!([changed])).unwrap(), c, "off"),
            Err("changed")
        );
        assert_eq!(confirmed(&[], c, "off"), Err("changed"));
        assert_ne!(c.key, Card::parse(&row, "another:server").unwrap().key);
    }
}
