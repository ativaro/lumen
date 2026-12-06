//! Edit saved NetworkManager profiles. NetworkManager owns storage and authorization.
use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions},
    path::{Path, PathBuf},
    process::Command,
};

#[path = "network_profiles/address.rs"]
mod address;
#[path = "network_profiles/creation.rs"]
mod creation;
#[path = "network_profiles/dns.rs"]
mod dns;
#[path = "network_profiles/ethernet.rs"]
mod ethernet;
#[path = "network_profiles/hotspot.rs"]
mod hotspot;
#[path = "network_profiles/ip_settings.rs"]
mod ip_settings;
#[path = "network_profiles/manager.rs"]
mod manager;
#[path = "network_profiles/removal.rs"]
mod removal;
#[path = "network_profiles/routes.rs"]
mod routes;
#[path = "network_profiles/vpn_links.rs"]
mod vpn_links;
#[path = "network_profiles/wireguard_import.rs"]
mod wireguard_import;
#[path = "network_profiles/wireless.rs"]
mod wireless;

const COLUMNS: &str = "UUID,TYPE,AUTOCONNECT,ACTIVE,READONLY,AUTOCONNECT-PRIORITY,NAME,FILENAME";
type Result<T> = std::result::Result<T, &'static str>;

fn nmcli(args: &[&str]) -> Result<String> {
    nmcli_with_wait(args, "5")
}

fn nmcli_with_wait(args: &[&str], seconds: &str) -> Result<String> {
    let output = Command::new("/usr/bin/nmcli")
        .env("LC_ALL", "C")
        .args([
            "--wait", seconds, "--colors", "no", "--escape", "yes", "--terse",
        ])
        .args(args)
        .output()
        .map_err(|_| "unavailable")?;
    if !output.status.success() {
        return Err(match output.status.code() {
            Some(3) => "timeout",
            Some(8) => "unavailable",
            Some(10) => "missing",
            _ => "failed",
        });
    }
    String::from_utf8(output.stdout).map_err(|_| "invalid")
}

fn uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        })
}

fn flag(s: &str) -> Result<bool> {
    match s {
        "yes" => Ok(true),
        "no" => Ok(false),
        _ => Err("invalid"),
    }
}

fn priority(s: &str) -> Result<i32> {
    s.parse::<i32>()
        .ok()
        .filter(|n| (-999..=999).contains(n))
        .ok_or("invalid")
}

fn check_name(name: &str) -> Result<()> {
    if name.trim().is_empty() || name.chars().any(char::is_control) {
        return Err("name");
    }
    Ok(())
}

fn profile_lock(file_name: &str) -> Result<File> {
    let runtime = env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or("unavailable")?;
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(runtime.join(file_name))
        .map_err(|_| "unavailable")?;
    lock.try_lock().map_err(|_| "busy")?;
    Ok(lock)
}

fn fields(record: &str) -> Result<Vec<String>> {
    let mut cols = Vec::new();
    let mut field = String::new();
    let mut chars = record.chars();
    while let Some(c) = chars.next() {
        match c {
            ':' => cols.push(std::mem::take(&mut field)),
            '\\' => match chars.next() {
                Some(escaped @ (':' | '\\')) => field.push(escaped),
                _ => return Err("invalid"),
            },
            _ => field.push(c),
        }
    }
    cols.push(field);
    Ok(cols)
}

struct Profile {
    id: String,
    kind: String,
    name: String,
    auto: bool,
    active: bool,
    readonly: bool,
    priority: i32,
}

fn parse(list: &str) -> Result<Vec<Profile>> {
    let mut profiles = Vec::new();
    let mut records = Vec::<String>::new();
    if list.is_empty() {
        return Ok(profiles);
    }
    for line in list.strip_suffix('\n').unwrap_or(list).split('\n') {
        // Only a new record has five unescaped separators after its UUID.
        // A physical line inside NAME or FILENAME can have at most one.
        let mut prefix = line.splitn(6, ':');
        if uuid(prefix.next().unwrap_or_default())
            && prefix
                .next()
                .is_some_and(|kind| !kind.is_empty() && !kind.contains('\\'))
            && (0..3).all(|_| matches!(prefix.next(), Some("yes" | "no")))
            && prefix.next().is_some()
        {
            records.push(line.to_owned());
        } else {
            let last = records.last_mut().ok_or("invalid")?;
            last.push('\n');
            last.push_str(line);
        }
    }
    for record in records {
        let [id, kind, auto, active, readonly, order, name, file]: [String; 8] =
            fields(&record)?.try_into().map_err(|_| "invalid")?;
        // Temporary NetworkManager state is not a saved user profile. Generated
        // configuration below /run can be viewed but would be lost on reboot.
        if file.is_empty() || file == "--" {
            continue;
        }
        let generated = Path::new(&file).starts_with("/run");
        if generated && kind == "loopback" {
            continue;
        }
        profiles.push(Profile {
            id,
            kind,
            name,
            auto: flag(&auto)?,
            priority: priority(&order)?,
            active: flag(&active)?,
            readonly: flag(&readonly)? || generated || Path::new(&file).starts_with("/usr"),
        });
    }
    Ok(profiles)
}

fn list() -> Result<Vec<Profile>> {
    parse(&nmcli(&["-f", COLUMNS, "connection", "show"])?)
}

fn run(args: &[String]) -> Result<Value> {
    match args {
        [op, id] if uuid(id) && matches!(op.as_str(), "--prepare-removal" | "--remove") => {
            removal::handle(id, op == "--remove")
        }
        [op, id] if matches!(op.as_str(), "--vpn-links" | "--save-vpn-links") && uuid(id) => {
            vpn_links::handle(id, op == "--save-vpn-links")
        }
        [op, id] if op == "--create-ethernet" && uuid(id) => creation::create_ethernet(id),
        [op, id] if op == "--ethernet-devices" && uuid(id) => ethernet::devices(id),
        [op, id, device, expected] if op == "--connect-ethernet" && uuid(id) => {
            ethernet::connect(id, device, expected)
        }
        [op, id] if op == "--import-wireguard" && uuid(id) => wireguard_import::handle(id),
        [op] if op == "--hotspots" => hotspot::catalog(),
        [op, ids @ ..] if op == "--hotspot-ids" => Ok(json!({"ids":hotspot::ids(ids)?})),
        [op, id]
            if uuid(id)
                && matches!(
                    op.as_str(),
                    "--hotspot" | "--create-hotspot" | "--save-hotspot"
                ) =>
        {
            hotspot::control(op, id)
        }
        [option, id] if matches!(option.as_str(), "--dns" | "--save-dns") && uuid(id) => {
            ip_settings::handle(id, option == "--save-dns", dns::family, dns::change)
        }
        [option, id] if matches!(option.as_str(), "--ip" | "--save-ip") && uuid(id) => {
            ip_settings::handle(id, option == "--save-ip", address::family, address::change)
        }
        [option, id] if matches!(option.as_str(), "--routes" | "--save-routes") && uuid(id) => {
            routes::handle(id, option == "--save-routes")
        }
        [option, name] if option == "--check-route" && matches!(name.as_str(), "ipv4" | "ipv6") => {
            routes::check(name)
        }
        [option] if option == "--wifi-adapters" => Ok(json!({"adapters": wireless::adapters()?})),
        [option, id, ssid, security, adapter] if option == "--add-hidden" => {
            wireless::create(id, ssid, security, adapter)
        }
        [option, id] if option == "--connect-wifi" && uuid(id) => {
            let profile = list()?.into_iter().find(|p| &p.id == id).ok_or("missing")?;
            if !matches!(profile.kind.as_str(), "wifi" | "802-11-wireless") {
                return Err("unsupported");
            }
            nmcli_with_wait(&["connection", "up", "uuid", id], "45")
                .map_err(|e| if e == "failed" { "activation" } else { e })?;
            Ok(json!({"connected":id}))
        }
        [list_arg] if list_arg == "--list" => {
            let rows: Vec<_> = list()?
                .into_iter()
                .map(|p| {
                    json!({
                        "id":p.id, "name":p.name, "type":p.kind, "auto":p.auto,
                        "active":p.active, "readonly":p.readonly, "priority":p.priority
                    })
                })
                .collect();
            Ok(json!({"profiles":rows}))
        }
        [
            set,
            id,
            old_name,
            new_name,
            old_auto,
            new_auto,
            old_priority,
            new_priority,
        ] if set == "--save" && uuid(id) => {
            use dbus::arg::Variant;
            let (old_auto, new_auto) = (flag(old_auto)?, flag(new_auto)?);
            let (old_priority, new_priority) = (priority(old_priority)?, priority(new_priority)?);
            if old_priority != new_priority && !new_auto {
                return Err("invalid");
            }
            ip_settings::transaction(id, |_, settings| {
                let group = settings.get_mut("connection").ok_or("invalid")?;
                let name = group
                    .get("id")
                    .and_then(|v| v.0.as_str())
                    .ok_or("invalid")?;
                let auto =
                    !group.contains_key("autoconnect") || ip_settings::flag(group, "autoconnect");
                let order = group
                    .get("autoconnect-priority")
                    .map(|v| v.0.as_i64().ok_or("invalid"))
                    .transpose()?
                    .unwrap_or(0);
                let rename = old_name != new_name && name != new_name;
                let toggle = old_auto != new_auto && auto != new_auto;
                let reorder = old_priority != new_priority && order != i64::from(new_priority);
                if rename && name != old_name
                    || reorder && order != i64::from(old_priority)
                    || old_priority != new_priority && old_auto && !auto
                {
                    return Err("changed");
                }
                if rename {
                    check_name(new_name)?;
                    group.insert("id".into(), Variant(Box::new(new_name.clone())));
                }
                if toggle {
                    group.insert("autoconnect".into(), Variant(Box::new(new_auto)));
                }
                if reorder {
                    group.insert(
                        "autoconnect-priority".into(),
                        Variant(Box::new(new_priority)),
                    );
                }
                Ok((json!({"saved":true}), rename || toggle || reorder))
            })
        }
        [set, id, old_name, new_name, old_auto, new_auto] if set == "--save" && uuid(id) => {
            let _lock = profile_lock("lumen-network-profiles.lock")?;
            let profile = list()?.into_iter().find(|p| &p.id == id).ok_or("missing")?;
            if profile.readonly {
                return Err("readonly");
            }
            let (old_auto, new_auto) = (flag(old_auto)?, flag(new_auto)?);
            let mut command = vec!["connection", "modify", "uuid", id];
            if new_name != old_name && *new_name != profile.name {
                check_name(new_name)?;
                if profile.name != *old_name {
                    return Err("changed");
                }
                command.extend(["connection.id", new_name]);
            }
            if new_auto != old_auto && new_auto != profile.auto {
                // NetworkManager activates VPNs as secondary connections.
                if profile.kind == "vpn" {
                    return Err("unsupported");
                }
                if profile.auto != old_auto {
                    return Err("changed");
                }
                command.extend([
                    "connection.autoconnect",
                    if new_auto { "yes" } else { "no" },
                ]);
            }
            if command.len() > 4 {
                nmcli(&command)?;
            }
            Ok(json!({"saved":true}))
        }
        _ => Err("invalid"),
    }
}

fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    println!(
        "{}",
        run(&args).unwrap_or_else(|error| json!({"error":error}))
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn escaped_and_multiline_names_keep_their_identity() {
        let id = "00000000-0000-0000-0000-000000000001";
        let data = format!(
            "{id}:wifi:no:yes:no:-5:A\\:b\\\\c\n{id}\\:not another profile\n:/etc/NetworkManager/system-connections/qa\\:wi.nmconnection\n"
        );
        let rows = parse(&data).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].name, format!("A:b\\c\n{id}:not another profile\n"));
        assert_eq!(rows[0].id, id);
        assert_eq!(rows[0].priority, -5);
    }
    #[test]
    fn incomplete_data_is_an_error() {
        assert!(parse("").unwrap().is_empty());
        assert!(parse("NAME:unknown").is_err());
        assert!(parse("00000000-0000-0000-0000-000000000001:wifi:unknown:yes:no:Home\n").is_err());
    }
}
