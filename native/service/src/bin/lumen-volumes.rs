//! File manager actions on removable filesystems. UDisks owns authorization and I/O.
use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::{
    env,
    path::Path,
    process::{Command, ExitCode},
};

const SERVICE: &str = "org.freedesktop.UDisks2";
const ROOT: &str = "/org/freedesktop/UDisks2";
const DRIVE: &str = "org.freedesktop.UDisks2.Drive";
const BLOCK: &str = "org.freedesktop.UDisks2.Block";
const FS: &str = "org.freedesktop.UDisks2.Filesystem";
type Result<T> = std::result::Result<T, String>;

fn call(path: &str, interface: &str, method: &str, options: bool) -> Result<V> {
    let mut cmd = Command::new("/usr/bin/busctl");
    cmd.args([
        "--system",
        "--json=short",
        if options {
            "--timeout=120"
        } else {
            "--timeout=5"
        },
        "call",
        SERVICE,
        path,
        interface,
        method,
    ]);
    if options {
        cmd.args(["a{sv}", "0"]);
    } // No force and no caller-controlled mount options.
    let output = cmd.output().map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).trim().to_owned());
    }
    if output.stdout.is_empty() {
        return Ok(V::Null);
    }
    serde_json::from_slice(&output.stdout).map_err(|e| e.to_string())
}

fn prop<'a>(iface: &'a V, key: &str) -> &'a V {
    &iface[key]["data"]
}

fn mounts(fs: &V) -> Option<Vec<String>> {
    prop(fs, "MountPoints")
        .as_array()?
        .iter()
        .map(|v| {
            let bytes = v
                .as_array()?
                .iter()
                .map(|b| u8::try_from(b.as_u64()?).ok())
                .collect::<Option<Vec<_>>>()?;
            let path = std::str::from_utf8(bytes.strip_suffix(&[0])?).ok()?;
            (Path::new(path).is_absolute() && !path.contains('\0')).then(|| path.to_owned())
        })
        .collect()
}

fn managed_mount(path: &str) -> bool {
    ["/media", "/run/media"].iter().any(|root| {
        Path::new(path)
            .strip_prefix(root)
            .is_ok_and(|rest| !rest.as_os_str().is_empty())
    })
}

struct Volume {
    id: String,
    token: String,
    name: String,
    drive: String,
    mounted: Vec<String>,
    remove: Option<&'static str>,
}

fn volumes(objects: &V) -> Result<Vec<Volume>> {
    let all = objects.as_object().ok_or("Invalid UDisks object list")?;
    let mut result = Vec::new();
    for (id, object) in all {
        let block = &object[BLOCK];
        let Some(drive_id) = prop(block, "Drive").as_str() else {
            continue;
        };
        let drive = &objects[drive_id][DRIVE];
        if drive.is_null()
            || prop(block, "HintSystem") != false
            || prop(block, "HintIgnore") != false
            || prop(block, "IdUsage") != "filesystem"
            || prop(block, "Configuration")
                .as_array()
                .is_some_and(|entries| entries.iter().any(|entry| entry[0] == "fstab"))
            || prop(drive, "MediaAvailable") != true
            || !(prop(drive, "Removable") == true
                || prop(drive, "MediaRemovable") == true
                || prop(drive, "ConnectionBus") == "usb")
        {
            continue;
        }
        let Some(mounted) = mounts(&object[FS]) else {
            continue;
        };
        if mounted.iter().any(|p| !managed_mount(p)) {
            continue;
        }
        let Some(time) = prop(drive, "TimeDetected").as_u64().filter(|v| *v != 0) else {
            continue;
        };
        let Some(device) = prop(block, "DeviceNumber").as_u64() else {
            continue;
        };
        let media = prop(drive, "TimeMediaDetected");
        let uuid = prop(block, "IdUUID");
        let token = Sha256::digest(json!([id, drive_id, time, media, device, uuid]).to_string())
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        let label: String = prop(block, "IdLabel")
            .as_str()
            .unwrap_or("")
            .trim()
            .chars()
            .filter(|c| !c.is_control())
            .collect();
        let suffix = id.rsplit('/').next().unwrap_or(id);
        let name = if label.is_empty() {
            format!(
                "{} ({suffix})",
                prop(drive, "Model").as_str().unwrap_or("").trim()
            )
            .trim()
            .to_owned()
        } else {
            label
        };
        let sibling = prop(drive, "SiblingId").as_str().unwrap_or("");
        let shared = !sibling.is_empty()
            && all
                .iter()
                .any(|(path, obj)| path != drive_id && prop(&obj[DRIVE], "SiblingId") == sibling);
        let occupied = all.iter().any(|(other, obj)| {
            let b = &obj[BLOCK];
            if prop(b, "Drive") != drive_id {
                return false;
            }
            let fs_busy =
                other != id && !obj[FS].is_null() && mounts(&obj[FS]).is_none_or(|m| !m.is_empty());
            let clear = prop(&obj["org.freedesktop.UDisks2.Encrypted"], "CleartextDevice");
            fs_busy
                || prop(&obj["org.freedesktop.UDisks2.Swapspace"], "Active") == true
                || clear.as_str().is_some_and(|p| p != "/")
                || ["MDRaidMember", "MDRaid"]
                    .iter()
                    .any(|key| prop(b, key).as_str().is_some_and(|p| p != "/"))
        });
        let remove = if shared || occupied {
            None
        } else if prop(drive, "Optical") == true && prop(drive, "Ejectable") == true {
            Some("Eject")
        } else if prop(drive, "CanPowerOff") == true {
            Some("PowerOff")
        } else if prop(drive, "Ejectable") == true {
            Some("Eject")
        } else {
            None
        };
        result.push(Volume {
            id: id.clone(),
            drive: drive_id.to_owned(),
            token,
            name,
            mounted,
            remove,
        });
    }
    Ok(result)
}

fn snapshot() -> Result<Vec<Volume>> {
    let reply = call(
        ROOT,
        "org.freedesktop.DBus.ObjectManager",
        "GetManagedObjects",
        false,
    )?;
    volumes(&reply["data"][0])
}

fn lookup(id: &str, token: &str) -> Result<Volume> {
    snapshot()?
        .into_iter()
        .find(|v| v.id == id && v.token == token)
        .ok_or_else(|| "DEVICE_CHANGED".into())
}

fn finish_removal(id: &str, token: &str, method: &str) -> Result<V> {
    let current = lookup(id, token)?;
    if current.remove != Some(method) || !current.mounted.is_empty() {
        return Err("DEVICE_IN_USE".into());
    }
    call(&current.drive, DRIVE, method, true)?;
    Ok(json!({"done":method}))
}

fn run(args: &[String]) -> Result<V> {
    if args == ["list"] {
        return Ok(V::Array(
            snapshot()?
                .into_iter()
                .map(|v| {
                    json!({"id":v.id,"token":v.token,
            "name":v.name,"mounts":v.mounted,"remove":v.remove})
                })
                .collect(),
        ));
    }
    let [action, id, token] = args else {
        return Err("Invalid arguments".into());
    };
    let vol = lookup(id, token)?;
    match action.as_str() {
        "open" => {
            if vol.mounted.is_empty() {
                call(id, FS, "Mount", true)?;
            }
            let current = lookup(id, token)?;
            Ok(json!({"path":current.mounted.first().ok_or("DEVICE_CHANGED")?}))
        }
        "unmount" if !vol.mounted.is_empty() => {
            call(id, FS, "Unmount", true)?;
            Ok(json!({"done":"Unmount"}))
        }
        "remove" => {
            let method = vol.remove.ok_or("DEVICE_IN_USE")?;
            if !vol.mounted.is_empty() {
                call(id, FS, "Unmount", true)?;
                return finish_removal(id, token, method).map_err(|e| format!("UNMOUNTED {e}"));
            }
            finish_removal(id, token, method)
        }
        _ => Err("DEVICE_CHANGED".into()),
    }
}

fn main() -> ExitCode {
    match run(&env::args().skip(1).collect::<Vec<_>>()) {
        Ok(value) => {
            println!("{value}");
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const D: &str = "/drives/d";
    const B: &str = "/blocks/b";

    fn snapshot_fixture() -> V {
        json!({D:{DRIVE:{"MediaAvailable":{"data":true},"Removable":{"data":true},
              "TimeDetected":{"data":1},"TimeMediaDetected":{"data":2},"CanPowerOff":{"data":true}}},
              B:{BLOCK:{"Drive":{"data":D},"IdUsage":{"data":"filesystem"},"HintSystem":{"data":false},
              "HintIgnore":{"data":false},"DeviceNumber":{"data":3},"IdUUID":{"data":"one"}},
              FS:{"MountPoints":{"data":[]}}}})
    }
    fn mount(path: &str) -> V {
        let bytes: Vec<_> = path.bytes().chain([0]).collect();
        json!([bytes])
    }

    #[test]
    fn internal_system_ignored_and_nonstandard_mounts_are_excluded() {
        let mut data = snapshot_fixture();
        assert_eq!(volumes(&data).unwrap()[0].remove, Some("PowerOff"));
        for prop in ["HintIgnore", "HintSystem"] {
            data[B][BLOCK][prop]["data"] = json!(true);
            assert!(volumes(&data).unwrap().is_empty());
            data[B][BLOCK][prop]["data"] = json!(false);
        }
        data[B][FS]["MountPoints"]["data"] = mount("/");
        assert!(volumes(&data).unwrap().is_empty());
        data[B][FS]["MountPoints"]["data"] = mount("/media/usb");
        data[B][BLOCK]["Configuration"]["data"] = json!([["fstab", {}]]);
        assert!(volumes(&data).unwrap().is_empty());
        data[B][BLOCK]["Configuration"]["data"] = json!([]);
        data[D][DRIVE]["Removable"]["data"] = json!(false);
        assert!(volumes(&data).unwrap().is_empty());
    }

    #[test]
    fn reinsertion_and_changed_media_invalidate_the_selected_identity() {
        let mut data = snapshot_fixture();
        let identity = volumes(&data).unwrap().remove(0).token;
        data[D][DRIVE]["TimeMediaDetected"]["data"] = json!(3);
        assert_ne!(volumes(&data).unwrap()[0].token, identity);
        data[D][DRIVE]["TimeMediaDetected"]["data"] = json!(2);
        data[B][BLOCK]["IdUUID"]["data"] = json!("other");
        assert_ne!(volumes(&data).unwrap()[0].token, identity);
    }

    #[test]
    fn shares_respect_other_mounts_swap_encryption_and_sibling_drives() {
        let base = snapshot_fixture();
        for extra in [
            json!({FS:{"MountPoints":{"data":mount("/run/media/test/other")}}}),
            json!({"org.freedesktop.UDisks2.Swapspace":{"Active":{"data":true}}}),
            json!({"org.freedesktop.UDisks2.Encrypted":{"CleartextDevice":{"data":"/blocks/crypt"}}}),
        ] {
            let mut data = base.clone();
            data["/other"] = extra;
            data["/other"][BLOCK] = json!({"Drive":{"data":D}});
            assert_eq!(volumes(&data).unwrap()[0].remove, None);
        }
        let mut data = base;
        data[D][DRIVE]["SiblingId"]["data"] = json!("shared");
        data["/other_drive"][DRIVE]["SiblingId"]["data"] = json!("shared");
        assert_eq!(volumes(&data).unwrap()[0].remove, None);
    }

    #[test]
    fn optical_eject_is_distinct_from_power_off() {
        let mut data = snapshot_fixture();
        data[D][DRIVE]["Optical"]["data"] = json!(true);
        data[D][DRIVE]["Ejectable"]["data"] = json!(true);
        assert_eq!(volumes(&data).unwrap()[0].remove, Some("Eject"));
    }
}
