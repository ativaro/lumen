use super::{GLOBAL, Info, Keys, Result, Session, Wire};
use serde_json::{Value, json};

#[derive(Clone, Copy)]
pub(super) struct LaunchRoute {
    keys: &'static [i32],
    source: [&'static str; 4],
    target: [&'static str; 4],
}

pub(super) const DISPLAY: LaunchRoute = LaunchRoute {
    // Qt::META | Qt::Key_P and Qt::Key_Display.
    keys: &[0x1000_0050, 0x0100_00d1],
    source: [
        "org.kde.kscreen.desktop",
        "ShowOSD",
        "Display Configuration",
        "Switch Display",
    ],
    target: [
        "lumen-display-switch.desktop",
        "_launch",
        "Lumen",
        "Switch Display",
    ],
};

pub(super) const SETTINGS: LaunchRoute = LaunchRoute {
    // Qt::META | Qt::Key_I and Qt::Key_Tools.
    keys: &[0x1000_0049, 0x0100_00f1],
    source: [
        "systemsettings.desktop",
        "_launch",
        "System Settings",
        "System Settings",
    ],
    target: [
        "lumen-settings.desktop",
        "_launch",
        "Lumen",
        "Lumen Settings",
    ],
};

const SEARCH: LaunchRoute = LaunchRoute {
    keys: &[0x1000_0020], // Qt::META | Qt::Key_Space
    source: ["lumen-search.desktop", "_launch", "Lumen", "Lumen"],
    target: [
        "org.lumen.Desktop.desktop",
        "_launch",
        "Lumen Search",
        "Lumen Search",
    ],
};

pub(super) fn search_shortcut_assigned(session: &Session) -> Result<bool> {
    for action in [SEARCH.source, SEARCH.target] {
        for seq in session.keys(&action.map(String::from), "shortcutKeys")? {
            let (hits,): (Vec<Info>,) = session
                .global()
                .method_call(GLOBAL, "globalShortcutsByKey", ((seq,), (0_i32,)))
                .map_err(|_| "read")?;
            if hits
                .iter()
                .any(|hit| hit.2 == action[0] && hit.0 == action[1] && hit.4 == "default")
            {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn screenshot_route(
    action: &'static str,
    keys: &'static [i32],
    label: &'static str,
) -> LaunchRoute {
    LaunchRoute {
        keys,
        source: ["org.kde.spectacle.desktop", action, "Spectacle", label],
        target: ["lumen-screenshot.desktop", action, "Lumen", label],
    }
}

#[derive(serde::Deserialize)]
pub(super) struct SoundKey<'a> {
    pub(super) id: &'a str,
    keys: Vec<i32>,
    source: &'a str,
    en: &'a str,
}

pub(super) fn sound_keys() -> &'static [SoundKey<'static>] {
    static KEYS: std::sync::OnceLock<Vec<SoundKey<'static>>> = std::sync::OnceLock::new();
    KEYS.get_or_init(|| {
        serde_json::from_str(include_str!("../../../../topbar/soundkeys.json"))
            .expect("built-in sound keys")
    })
}

pub(super) fn media_keys() -> &'static [SoundKey<'static>] {
    static KEYS: std::sync::OnceLock<Vec<SoundKey<'static>>> = std::sync::OnceLock::new();
    KEYS.get_or_init(|| {
        serde_json::from_str(include_str!("../../../../topbar/mediakeys.json"))
            .expect("built-in media keys")
    })
}

pub(super) fn find(name: &str) -> Result<LaunchRoute> {
    match name {
        "search-activation" => Ok(SEARCH),
        "settings" => Ok(SETTINGS),
        "clipboard" => Ok(LaunchRoute {
            // Qt::META | Qt::Key_V
            keys: &[0x1000_0056],
            source: [
                "plasmashell",
                "show-on-mouse-pos",
                "Plasma",
                "Show Clipboard Items at Mouse Position",
            ],
            target: ["lumen-clipboard.desktop", "_launch", "Lumen", "Clipboard"],
        }),
        "calculator" => Ok(LaunchRoute {
            // Qt::Key_Calculator
            keys: &[0x0100_00cb],
            source: ["org.kde.kcalc.desktop", "_launch", "KCalc", "KCalc"],
            target: ["lumen-calculator.desktop", "_launch", "Lumen", "Calculator"],
        }),
        "system" => Ok(LaunchRoute {
            // Qt::META | Qt::Key_Escape
            keys: &[0x1100_0000],
            source: [
                "org.kde.plasma-systemmonitor.desktop",
                "_launch",
                "System Monitor",
                "System Monitor",
            ],
            target: [
                "lumen-system.desktop",
                "activity",
                "Lumen System",
                "System activity",
            ],
        }),
        // Print, Meta+Shift+S, Shift+Print and Meta+Shift+Print.
        "screenshot" => Ok(screenshot_route(
            "_launch",
            &[0x0100_0009, 0x1200_0053],
            "Screenshot",
        )),
        "screenshot-full" => Ok(screenshot_route(
            "FullScreenScreenShot",
            &[0x0300_0009],
            "Capture Entire Desktop",
        )),
        "screenshot-region" => Ok(screenshot_route(
            "RectangularRegionScreenShot",
            &[0x1300_0009],
            "Capture Rectangular Region",
        )),
        "screenshot-active" => Ok(screenshot_route(
            "ActiveWindowScreenShot",
            &[0x1100_0009],
            "Capture Active Window",
        )),
        "screenshot-pointer" => Ok(screenshot_route(
            "WindowUnderCursorScreenShot",
            &[0x1500_0009],
            "Capture Window Under Pointer",
        )),
        "record-screen" | "record-window" | "record-region" => {
            let (action, label, key) = match name {
                "record-screen" => (
                    "RecordScreen",
                    "Start/Stop Screen Recording",
                    &[0x1800_0052][..],
                ),
                "record-window" => (
                    "RecordWindow",
                    "Start/Stop Window Recording",
                    &[0x1400_0052][..],
                ),
                _ => (
                    "RecordRegion",
                    "Start/Stop Region Recording",
                    &[0x1200_0052, 0x1000_0052][..],
                ),
            };
            Ok(LaunchRoute {
                keys: key,
                source: ["org.kde.spectacle.desktop", action, "Spectacle", label],
                target: ["org.lumen.ScreenRecording.desktop", action, "Lumen", label],
            })
        }
        "display-switch" => Ok(DISPLAY),
        _ => {
            let (catalog, provider, provider_label, target, target_label) =
                if name.starts_with("media-") {
                    (
                        media_keys(),
                        "mediacontrol",
                        "Media Controller",
                        "lumen-media",
                        "Lumen Media",
                    )
                } else {
                    (
                        sound_keys(),
                        "kmix",
                        "Audio Volume",
                        "lumen-sound",
                        "Lumen Sound",
                    )
                };
            let key = catalog.iter().find(|key| key.id == name).ok_or("invalid")?;
            Ok(LaunchRoute {
                keys: &key.keys,
                source: [provider, key.source, provider_label, key.en],
                target: [target, key.id, target_label, key.en],
            })
        }
    }
}

fn owner(session: &Session, key: i32) -> Result<Option<(String, String)>> {
    let (hits,): (Vec<Info>,) = session
        .global()
        .method_call(GLOBAL, "globalShortcutsByKey", ((vec![key],), (0_i32,)))
        .map_err(|_| "read")?;
    match hits.as_slice() {
        [] => Ok(None),
        [hit] if hit.4 == "default" => Ok(Some((hit.2.clone(), hit.0.clone()))),
        _ => Err("conflict"),
    }
}

fn owns(value: &Option<(String, String)>, action: &[&str; 4]) -> bool {
    value
        .as_ref()
        .is_some_and(|(app, name)| app == action[0] && name == action[1])
}

fn external_clipboard(session: &Session, route: &LaunchRoute) -> Result<bool> {
    if route.target[0] != "lumen-clipboard.desktop" {
        return Ok(false);
    }
    // The embedded applet can use a separate connection in the Plasma process.
    // Ask the bus daemon for existing owners without activating either service.
    let bus = session.bus.with_proxy(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        std::time::Duration::from_secs(1),
    );
    let pid = |name: &str| -> Result<Option<u32>> {
        match bus.method_call(
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            (name,),
        ) {
            Ok((pid,)) => Ok(Some(pid)),
            Err(e) if e.name() == Some("org.freedesktop.DBus.Error.NameHasNoOwner") => Ok(None),
            Err(_) => Err("read"),
        }
    };
    let Some(manager) = pid("org.kde.klipper")? else {
        return Ok(false);
    };
    Ok(pid("org.kde.plasmashell")? != Some(manager))
}

fn search_activation_available(session: &Session, route: &LaunchRoute) -> Result<bool> {
    if route.target[0] != "org.lumen.Desktop.desktop" {
        return Ok(true);
    }
    const BUS: &str = "org.freedesktop.DBus";
    const DESKTOP: &str = "org.lumen.Desktop";
    let timeout = std::time::Duration::from_secs(1);
    let daemon = session
        .bus
        .with_proxy(BUS, "/org/freedesktop/DBus", timeout);
    let (names,): (Vec<String>,) = daemon
        .method_call(BUS, "ListActivatableNames", ())
        .map_err(|_| "read")?;
    if !names.iter().any(|s| s == DESKTOP) {
        return Ok(false);
    }
    // A mixed-version session keeps its original shortcut. Query the unique owner to avoid
    // starting a process or replacing an older running conversation during this check.
    let (owner,): (String,) = match daemon.method_call(BUS, "GetNameOwner", (DESKTOP,)) {
        Ok(owner) => owner,
        Err(e) if e.name() == Some("org.freedesktop.DBus.Error.NameHasNoOwner") => {
            return Ok(false);
        }
        Err(_) => return Err("read"),
    };
    let desktop = session
        .bus
        .with_proxy(owner, "/Lumen", std::time::Duration::from_secs(8));
    let ready: std::result::Result<(bool,), _> =
        desktop.method_call(DESKTOP, "SearchActivationReady", ());
    Ok(matches!(ready, Ok((true,))))
}

// The provider that muted a group owns its restore list until the user releases it.
fn mute_handoff(session: &Session, action: &str, restoring: bool) -> Result<Option<&'static str>> {
    let (config_key, marker) = match action {
        "volume-mute" => ("GlobalMuteSinks", "lumen-global-mute-outputs.json"),
        "volume-mic-mute" => ("GlobalMuteSources", "lumen-global-mute-inputs.json"),
        _ => return Ok(None),
    };
    if restoring {
        let runtime = std::env::var_os("XDG_RUNTIME_DIR").ok_or("unavailable")?;
        let active = std::path::Path::new(&runtime)
            .join(marker)
            .try_exists()
            .map_err(|_| "read")?;
        return Ok(active.then_some("lumen-mute-active"));
    }
    let config = std::process::Command::new("/usr/bin/kreadconfig6")
        .args([
            "--file",
            "plasmaparc",
            "--group",
            "General",
            "--key",
            config_key,
            "--default",
            "false",
        ])
        .output()
        .map_err(|_| "read")?;
    match (config.status.success(), config.stdout.as_slice()) {
        (true, b"true\n") => return Ok(Some("plasma-mute-active")),
        (true, b"false\n") => (),
        _ => return Err("read"),
    }
    if action == "volume-mic-mute" {
        let ptt = ["kmix", "push_to_talk", "Audio Volume", "Push to Talk"].map(String::from);
        if !session.keys(&ptt, "shortcutKeys")?.is_empty() {
            return Ok(Some("plasma-push-to-talk-assigned"));
        }
    }
    Ok(None)
}

pub(super) fn plan(session: &Session, route: &LaunchRoute) -> Result<Value> {
    let mut keys = vec![];
    for &key in route.keys {
        match owner(session, key) {
            Ok(current) if owns(&current, &route.source) => keys.push(key),
            Ok(_) | Err("conflict") => {}
            Err(err) => return Err(err),
        }
    }
    if !keys.is_empty() && external_clipboard(session, route)? {
        return Ok(json!({"keys":[],"owner":session.owner,"deferred":"external-clipboard"}));
    }
    if !keys.is_empty() && !search_activation_available(session, route)? {
        return Ok(
            json!({"keys":[],"owner":session.owner,"deferred":"search-activation-unavailable"}),
        );
    }
    if !keys.is_empty() && matches!(route.target[0], "lumen-sound" | "lumen-media") {
        if let Some(reason) = mute_handoff(session, route.target[1], false)? {
            return Ok(json!({"keys":[],"owner":session.owner,"deferred":reason}));
        }
        sound_ready(session, route.target[1])?;
    }
    if !keys.is_empty() && !capture_available(session, route)? {
        return Ok(json!({"keys":[],"owner":session.owner,"deferred":"capture-unavailable"}));
    }
    Ok(json!({"keys":keys,"owner":session.owner}))
}

fn capture_available(session: &Session, route: &LaunchRoute) -> Result<bool> {
    if route.target[0] == "org.lumen.ScreenRecording.desktop" {
        use dbus::blocking::stdintf::org_freedesktop_dbus::Properties;
        let portal = session.bus.with_proxy(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            std::time::Duration::from_secs(3),
        );
        let types: u32 = portal
            .get("org.freedesktop.portal.ScreenCast", "AvailableSourceTypes")
            .unwrap_or_default();
        let kind = if route.target[1] == "RecordWindow" {
            2
        } else {
            1
        };
        if types & kind == 0 {
            return Ok(false);
        }
        let helper = std::env::current_exe()
            .map_err(|_| "capture-unavailable")?
            .with_file_name("lumen-recording");
        return Ok(std::process::Command::new(helper)
            .arg(if route.target[1] == "RecordRegion" {
                "--available-region"
            } else {
                "--available"
            })
            .status()
            .is_ok_and(|s| s.success()));
    }
    if route.target[0] != "lumen-screenshot.desktop" {
        return Ok(true);
    }
    // On X11, area and full-screen capture can use XRandR directly.
    let x11 = std::env::var("XDG_SESSION_TYPE").as_deref() != Ok("wayland")
        && std::env::var_os("WAYLAND_DISPLAY").is_none_or(|value| value.is_empty())
        && std::env::var_os("DISPLAY").is_some_and(|value| !value.is_empty());
    if x11
        && !matches!(
            route.target[1],
            "ActiveWindowScreenShot" | "WindowUnderCursorScreenShot"
        )
    {
        return Ok(true);
    }
    let bus = session.bus.with_proxy(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        std::time::Duration::from_secs(1),
    );
    let (available,): (bool,) = bus
        .method_call(
            "org.freedesktop.DBus",
            "NameHasOwner",
            ("org.kde.KWin.ScreenShot2",),
        )
        .map_err(|_| "read")?;
    Ok(available)
}

fn sound_ready(session: &Session, action: &str) -> Result<()> {
    let receiver = session.bus.with_proxy(
        "org.lumen.Topbar",
        "/SoundKeys",
        std::time::Duration::from_secs(1),
    );
    let supported: std::result::Result<(bool,), _> =
        receiver.method_call("org.lumen.SoundKeys", "Supports", (action,));
    let (ready,) = match supported {
        Ok(value) => value,
        Err(error)
            if error.name() == Some("org.freedesktop.DBus.Error.UnknownMethod")
                && matches!(action, "volume-up" | "volume-down") =>
        {
            receiver
                .method_call("org.lumen.SoundKeys", "Ready", ())
                .map_err(|_| "topbar-unavailable")?
        }
        Err(_) => return Err("topbar-unavailable"),
    };
    if ready {
        Ok(())
    } else {
        Err("topbar-unavailable")
    }
}

fn write(session: &Session, action: &[String], before: &Keys, after: &Keys) -> Result<()> {
    if session.keys(action, "shortcutKeys")? != *before {
        return Err("stale");
    }
    let wire: Wire = after.iter().cloned().map(|seq| (seq,)).collect();
    let (actual,): (Wire,) = session
        .global()
        .method_call(GLOBAL, "setShortcutKeys", (action, wire, 6_u32))
        .map_err(|_| "write")?;
    // KGlobalAccel may enumerate alternatives in a different order across reads
    // and after restarting the session. Stroke order inside each sequence matters.
    if super::from_wire(actual) != *after || session.keys(action, "shortcutKeys")? != *after {
        return Err("changed");
    }
    Ok(())
}

pub(super) fn transfer(
    session: &Session,
    route: &LaunchRoute,
    input: &Value,
    restoring: bool,
) -> Result<Value> {
    let requested: Vec<i32> =
        serde_json::from_value(input["keys"].clone()).map_err(|_| "invalid")?;
    if requested.len() > route.keys.len()
        || (requested.len() == 2 && requested[0] == requested[1])
        || requested.iter().any(|key| !route.keys.contains(key))
    {
        return Err("invalid");
    }
    session.lock()?;
    if !restoring && input["owner"] != session.owner {
        return Err("changed");
    }
    let (from, to) = if restoring {
        (route.target, route.source)
    } else {
        (route.source, route.target)
    };
    let mut moved = vec![];
    for key in route.keys.iter().copied().filter(|k| requested.contains(k)) {
        let current = owner(session, key);
        match current {
            Ok(current) if owns(&current, &from) => moved.push(vec![key]),
            Ok(current) if owns(&current, &to) => {}
            Ok(_) | Err("conflict") if restoring => {}
            Ok(_) => return Err("changed"),
            Err(err) => return Err(err),
        }
    }
    if moved.is_empty() {
        return Ok(json!({"moved":[]}));
    }
    if !restoring && external_clipboard(session, route)? {
        return Ok(json!({"moved":[],"deferred":"external-clipboard"}));
    }
    if !restoring && !search_activation_available(session, route)? {
        return Ok(json!({"moved":[],"deferred":"search-activation-unavailable"}));
    }
    if let Some(reason) = mute_handoff(session, route.target[1], restoring)? {
        return Err(reason);
    }
    if matches!(to[0], "lumen-sound" | "lumen-media") {
        sound_ready(session, route.target[1])?;
    }
    if !restoring && !capture_available(session, route)? {
        return Err("capture-unavailable");
    }
    let source = from.map(String::from);
    let dest = to.map(String::from);
    let id = [dest[0].clone(), "default".into(), dest[1].clone()];
    if session.locate(&id).is_err() {
        if restoring || matches!(to[0], "lumen-sound" | "lumen-media") {
            return Err("missing");
        }
        session
            .global()
            .method_call::<(), _, _, _>(GLOBAL, "doRegister", (&dest[..],))
            .map_err(|_| "register")?;
        session.locate(&id)?;
    }
    let old_source = session.keys(&source, "shortcutKeys")?;
    let old_dest = session.keys(&dest, "shortcutKeys")?;
    if moved
        .iter()
        .any(|seq| !old_source.contains(seq) || old_dest.contains(seq))
    {
        return Err("changed");
    }
    let keep: Keys = old_source
        .iter()
        .filter(|seq| !moved.contains(seq))
        .cloned()
        .collect();
    let mut next = old_dest.clone();
    next.extend(moved.iter().cloned());
    next.sort();
    let release = write(session, &source, &old_source, &keep);
    if release == Err("stale") {
        return Err("changed");
    }
    let mut assigned = false;
    let result = release
        .and_then(|_| {
            let write_result = write(session, &dest, &old_dest, &next);
            assigned = write_result != Err("stale");
            write_result
        })
        .and_then(|_| {
            for seq in &moved {
                if !owns(&owner(session, seq[0])?, &to) {
                    return Err("changed");
                }
            }
            Ok(())
        });
    if let Err(err) = result {
        // Keep foreign edits. Recover only this transfer's accepted or released keys.
        let actual = session.keys(&dest, "shortcutKeys")?;
        let retained: Keys = actual
            .iter()
            .filter(|seq| !moved.contains(seq))
            .cloned()
            .collect();
        if assigned && actual != retained {
            write(session, &dest, &actual, &retained)?;
        }
        let actual = session.keys(&source, "shortcutKeys")?;
        let mut repaired = actual.clone();
        for seq in &moved {
            if owner(session, seq[0])?.is_none() && !repaired.contains(seq) {
                repaired.push(seq.clone());
            }
        }
        repaired.sort();
        if actual != repaired {
            write(session, &source, &actual, &repaired)?;
        }
        return Err(err);
    }
    Ok(json!({"moved":moved.iter().map(|seq|seq[0]).collect::<Vec<_>>()}))
}
