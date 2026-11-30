//! Assign the first launch shortcut to an installed GUI application.
use super::{
    BusPath, COMPONENT, GLOBAL, Id, Info, Keys, Result, Session, Wire, from_wire, requested,
};
use serde_json::{Value, json};
use std::{env, process::Command};

fn resolver(args: &[&str]) -> Result<Value> {
    let helper = env::current_exe()
        .map_err(|_| "unavailable")?
        .with_file_name("lumen-autostart");
    let output = Command::new(helper)
        .args(args)
        .output()
        .map_err(|_| "unavailable")?;
    if !output.status.success() {
        return Err("unavailable");
    }
    let reply: Value = serde_json::from_slice(&output.stdout).map_err(|_| "read")?;
    match reply.get("error").and_then(Value::as_str) {
        Some("missing") => Err("missing"),
        Some(_) => Err("read"),
        None => Ok(reply),
    }
}

pub(super) fn catalogue(session: &Session<'_>) -> Result<Value> {
    let mut reply = resolver(&["--shortcut-applications"])?;
    let rows = reply["apps"].as_array_mut().ok_or("read")?;
    let mut choices = Vec::with_capacity(rows.len());
    for mut row in rows.drain(..) {
        let app = row["id"].as_str().ok_or("read")?;
        if row["defaults"].as_bool().ok_or("read")?
            && !present(session, &[app.into(), "default".into(), "_launch".into()])?
        {
            continue;
        }
        row.as_object_mut().ok_or("read")?.remove("defaults");
        choices.push(row);
    }
    *rows = choices;
    reply["owner"] = json!(session.owner);
    Ok(reply)
}

fn valid_id(id: &Id) -> bool {
    let [app, context, action] = id;
    context == "default"
        && action == "_launch"
        && app.ends_with(".desktop")
        && app.len() > ".desktop".len()
        && !app.starts_with('.')
        && !app.contains(['/', '\\', '|'])
        && !app.chars().any(char::is_control)
}

// Differentiate a missing identity from a failed read. Never register on a bus error.
fn present(session: &Session<'_>, id: &Id) -> Result<bool> {
    let path: std::result::Result<(BusPath,), _> =
        session
            .global()
            .method_call(GLOBAL, "getComponent", (&id[0],));
    let path = match path {
        Ok((path,)) => path,
        Err(e) if e.name() == Some("org.kde.kglobalaccel.NoSuchComponent") => return Ok(false),
        Err(_) => return Err("read"),
    };
    let (infos,): (Vec<Info>,) = session
        .component(path.into_static())
        .method_call(COMPONENT, "allShortcutInfos", (&id[1],))
        .map_err(|_| "read")?;
    Ok(infos
        .iter()
        .any(|row| row.2 == id[0] && row.4 == id[1] && row.0 == id[2]))
}

pub(super) fn add(session: &Session<'_>, id: &Id, req: &Value) -> Result<Value> {
    if !valid_id(id) {
        return Err("missing");
    }
    let next = requested(&req["keys"])?;
    if next.is_empty() || !requested(&req["before"])?.is_empty() {
        return Err("invalid");
    }
    session.lock()?;
    if req["owner"] != session.owner {
        return Err("changed");
    }
    let app = resolver(&["--shortcut-application", &id[0]])?;
    let label = app["name"]
        .as_str()
        .filter(|_| app["id"].as_str() == Some(&id[0]))
        .ok_or("missing")?;
    if present(session, id)? {
        let action = session.locate(id)?;
        let saved = session.keys(&action, "shortcutKeys")?;
        if saved == next {
            return Ok(json!({"keys":saved}));
        }
        if !saved.is_empty() {
            return Err("changed");
        }
        // An earlier interrupted attempt can already have registered an unbound
        // launch action. The empty before value still exactly matches its state.
    } else {
        if app["defaults"] != false {
            return Err("app-defaults");
        }
        if let Some(conflict) = session.conflict(id, &Keys::new(), &next)? {
            return Ok(conflict);
        }
        // KDE's shortcuts KCM registers and removes a blank placeholder. Its
        // daemon resolves the service and owns _launch beyond our process lifetime.
        let stub = [id[0].as_str(), "", label, ""];
        session
            .global()
            .method_call::<(), _, _, _>(GLOBAL, "doRegister", (&stub[..],))
            .map_err(|_| "write")?;
        let _: (bool,) = session
            .global()
            .method_call(GLOBAL, "unregister", (&id[0], ""))
            .map_err(|_| "write")?;
    }
    let action = session.locate(id)?;
    if let Some(conflict) = session.conflict(id, &Keys::new(), &next)? {
        return Ok(conflict);
    }
    // Conflict checks involve multiple round trips. Check the target itself
    // once more immediately before assignment, also for external KDE editors.
    if !session.keys(&action, "shortcutKeys")?.is_empty() {
        return Err("changed");
    }

    // NoAutoloading, without SetPresent: the _launch action belongs to the daemon.
    // Its own conflict checks also reject individual keys acquired in the interim.
    let wire: Wire = next.iter().cloned().map(|s| (s,)).collect();
    let (actual,): (Wire,) = session
        .global()
        .method_call(GLOBAL, "setShortcutKeys", (&action, wire, 4u32))
        .map_err(|_| "write")?;
    let actual = from_wire(actual);
    let stored = session.keys(&action, "shortcutKeys")?;
    if actual == next && stored == next {
        return Ok(json!({"keys":stored}));
    }
    if !actual.is_empty() && stored == actual && actual.iter().all(|seq| next.contains(seq)) {
        // Undo only our partial assignment. Never clear another writer's revision
        // or deregister the service, which may expose independent desktop actions.
        let (cleared,): (Wire,) = session
            .global()
            .method_call(GLOBAL, "setShortcutKeys", (&action, Wire::new(), 4u32))
            .map_err(|_| "write")?;
        if !from_wire(cleared).is_empty() || !session.keys(&action, "shortcutKeys")?.is_empty() {
            return Err("write");
        }
    }
    Err("changed")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_canonical_service_launch_identities_can_be_registered() {
        for app in [
            "/tmp/app.desktop",
            "../foo.desktop",
            ".desktop",
            ".hidden.desktop",
            "foo|x.desktop",
            "x\ny.desktop",
            "x\\\\y.desktop",
            "some-service",
        ] {
            assert!(
                !valid_id(&[app.into(), "default".into(), "_launch".into()]),
                "{app:?}"
            );
        }
        assert!(valid_id(&[
            "org.example.App.desktop".into(),
            "default".into(),
            "_launch".into()
        ]));
        assert!(!valid_id(&[
            "org.example.App.desktop".into(),
            "other".into(),
            "_launch".into()
        ]));
        assert!(!valid_id(&[
            "org.example.App.desktop".into(),
            "default".into(),
            "new-window".into()
        ]));
    }
}
