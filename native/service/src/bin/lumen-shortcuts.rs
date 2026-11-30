//! Edit the current session's global shortcuts through the same daemon as the
//! window manager. Desktop setup also transfers the stock display and settings launch keys.
#[path = "lumen-shortcuts/applications.rs"]
mod applications;
#[path = "lumen-shortcuts/launch.rs"]
mod launch;
use dbus::{
    Path as BusPath,
    blocking::{Connection, Proxy, stdintf::org_freedesktop_dbus::RequestNameReply},
};
use serde_json::{Value, json};
use std::{
    env,
    io::{self, Read},
    time::Duration,
};
const SERVICE: &str = "org.kde.kglobalaccel";
const GLOBAL: &str = "org.kde.KGlobalAccel";
const COMPONENT: &str = "org.kde.kglobalaccel.Component";
type Result<T> = std::result::Result<T, &'static str>;
type Info = (
    String,
    String,
    String,
    String,
    String,
    String,
    Vec<i32>,
    Vec<i32>,
);
type Keys = Vec<Vec<i32>>;
type Wire = Vec<(Vec<i32>,)>;
type Id = [String; 3]; // component, context, action
fn clean(seq: &mut Vec<i32>) {
    while seq.last() == Some(&0) {
        seq.pop();
    }
}
fn from_wire(keys: Wire) -> Keys {
    let mut out = vec![];
    for (mut seq,) in keys {
        clean(&mut seq);
        if !seq.is_empty() {
            out.push(seq);
        }
    }
    out.sort();
    out
}
// KGlobalAccel stores Shift+Tab and modifier-only combinations canonically.
// Compare and check ownership using the same representation it will store.
fn canonical_stroke(stroke: i32) -> Result<i32> {
    const KEY_MASK: i32 = 0x01ff_ffff;
    const SHIFT: i32 = 0x0200_0000;
    const CTRL: i32 = 0x0400_0000;
    const ALT: i32 = 0x0800_0000;
    const META: i32 = 0x1000_0000;
    const MODIFIER_KEYS: [(i32, i32); 4] = [
        (SHIFT, 0x0100_0020),
        (ALT, 0x0100_0023),
        (CTRL, 0x0100_0021),
        (META, 0x0100_0022),
    ];
    let key = stroke & KEY_MASK;
    let mut modifiers = stroke & !KEY_MASK;
    if stroke <= 0 || key == KEY_MASK {
        return Err("invalid");
    }
    if key == 0x0100_0002 {
        // Backtab
        return Ok(modifiers | SHIFT | 0x0100_0001);
    }
    if let Some((flag, _)) = MODIFIER_KEYS.iter().find(|(_, symbol)| *symbol == key) {
        modifiers |= flag;
    } else if key != 0 {
        return Ok(stroke);
    }
    MODIFIER_KEYS
        .iter()
        .find(|(flag, _)| modifiers & flag != 0)
        .map(|(flag, symbol)| (modifiers & !flag) | symbol)
        .ok_or("invalid")
}
fn requested(value: &Value) -> Result<Keys> {
    let mut keys: Keys = serde_json::from_value(value.clone()).map_err(|_| "invalid")?;
    for seq in &mut keys {
        if seq.is_empty() || seq.len() > 4 {
            return Err("invalid");
        }
        for stroke in seq {
            *stroke = canonical_stroke(*stroke)?;
        }
    }
    keys.sort();
    if keys.windows(2).any(|w| w[0] == w[1]) {
        return Err("duplicate");
    }
    Ok(keys)
}
fn overlap(a: &[i32], b: &[i32]) -> bool {
    let (short, long) = if a.len() <= b.len() { (a, b) } else { (b, a) };
    !short.is_empty() && long.windows(short.len()).any(|w| w == short)
}
struct Session<'a> {
    bus: &'a Connection,
    owner: String,
}
impl<'a> Session<'a> {
    fn new(bus: &'a Connection) -> Result<Self> {
        let dbus = bus.with_proxy(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            Duration::from_secs(2),
        );
        let (owner,): (String,) = dbus
            .method_call("org.freedesktop.DBus", "GetNameOwner", (SERVICE,))
            .map_err(|_| "unavailable")?;
        Ok(Self { bus, owner })
    }
    fn global(&self) -> Proxy<'_, &Connection> {
        self.bus
            .with_proxy(&*self.owner, "/kglobalaccel", Duration::from_secs(2))
    }
    fn component(&self, path: BusPath<'static>) -> Proxy<'_, &Connection> {
        self.bus
            .with_proxy(&*self.owner, path, Duration::from_secs(2))
    }
    fn keys(&self, action: &[String], method: &str) -> Result<Keys> {
        let (keys,): (Wire,) = self
            .global()
            .method_call(GLOBAL, method, (action,))
            .map_err(|_| "read")?;
        Ok(from_wire(keys))
    }
    fn catalogue(&self) -> Result<Value> {
        let (paths,): (Vec<BusPath>,) = self
            .global()
            .method_call(GLOBAL, "allComponents", ())
            .map_err(|_| "read")?;
        let mut rows = vec![];
        for path in paths {
            let cmp = self.component(path.into_static());
            let (contexts,): (Vec<String>,) = cmp
                .method_call(COMPONENT, "getShortcutContexts", ())
                .map_err(|_| "read")?;
            for context in contexts {
                let (infos,): (Vec<Info>,) = cmp
                    .method_call(COMPONENT, "allShortcutInfos", (&context,))
                    .map_err(|_| "read")?;
                for (id, label, app, name, ctx, scope, heads, _) in infos {
                    // The bulk wire format exposes only the first stroke. Fetch
                    // the complete sequences for bound actions, omit unbound reads.
                    let keys = if heads.iter().all(|k| *k == 0) {
                        vec![]
                    } else {
                        self.keys(
                            &[
                                format!("{app}|{ctx}"),
                                id.clone(),
                                name.clone(),
                                label.clone(),
                            ],
                            "shortcutKeys",
                        )?
                    };
                    rows.push(json!({"id":[app,ctx,id],"app":name,"scope":scope,"label":label,"keys":keys}));
                }
            }
        }
        Ok(json!({"owner":self.owner,"rows":rows}))
    }
    fn locate(&self, id: &Id) -> Result<Vec<String>> {
        let [app, ctx, name] = id;
        if app.is_empty()
            || ctx.is_empty()
            || name.is_empty()
            || app.contains('|')
            || ctx.contains('|')
        {
            return Err("missing");
        }
        let (path,): (BusPath,) = self
            .global()
            .method_call(GLOBAL, "getComponent", (app,))
            .map_err(|_| "missing")?;
        let (infos,): (Vec<Info>,) = self
            .component(path.into_static())
            .method_call(COMPONENT, "allShortcutInfos", (ctx,))
            .map_err(|_| "missing")?;
        let info = infos
            .into_iter()
            .find(|i| &i.0 == name && &i.2 == app && &i.4 == ctx)
            .ok_or("missing")?;
        Ok(vec![format!("{app}|{ctx}"), info.0, info.3, info.1])
    }
    fn lock(&self) -> Result<()> {
        match self
            .bus
            .request_name("org.lumen.Shortcuts.SettingsWriter", false, false, true)
        {
            Ok(RequestNameReply::PrimaryOwner) => Ok(()),
            _ => Err("busy"),
        }
    }
    fn conflict(&self, id: &Id, before: &Keys, next: &Keys) -> Result<Option<Value>> {
        for seq in next.iter().filter(|s| !before.contains(s)) {
            if next.iter().any(|s| s != seq && overlap(s, seq)) {
                return Err("duplicate");
            }
            for match_type in 0..=2 {
                let (hits,): (Vec<Info>,) = self
                    .global()
                    .method_call(GLOBAL, "globalShortcutsByKey", ((seq,), (match_type,)))
                    .map_err(|_| "read")?;
                // Different contexts of the same component are mutually exclusive.
                if let Some(hit) = hits
                    .iter()
                    .find(|i| i.2 != id[0] || (i.4 == id[1] && i.0 != id[2]))
                {
                    return Ok(Some(json!({"error":"conflict","app":hit.3,"action":hit.1})));
                }
            }
        }
        Ok(None)
    }
    fn change(&self, id: &Id, request: &Value) -> Result<Value> {
        self.lock()?;
        if request["owner"] != self.owner {
            return Err("changed");
        }
        let action = self.locate(id)?;
        let before = self.keys(&action, "shortcutKeys")?;
        if requested(&request["before"])? != before {
            return Err("changed");
        }
        let next = requested(&request["keys"])?;
        if next == before {
            return Ok(json!({"keys":next}));
        }
        if let Some(conflict) = self.conflict(id, &before, &next)? {
            return Ok(conflict);
        }
        if self.keys(&action, "shortcutKeys")? != before {
            return Err("changed");
        }
        let wire: Wire = next.iter().cloned().map(|s| (s,)).collect();
        self.global()
            .method_call::<(), _, _, _>(GLOBAL, "setForeignShortcutKeys", (&action, wire))
            .map_err(|_| "write")?;
        let readback = self.keys(&action, "shortcutKeys")?;
        if readback != next {
            return Err("changed");
        }
        Ok(json!({"keys":readback}))
    }
}
fn run(args: &[String]) -> Result<Value> {
    if args == ["--volume-routes"] || args == ["--media-routes"] {
        let catalog = if args[0] == "--media-routes" {
            launch::media_keys()
        } else {
            launch::sound_keys()
        };
        return Ok(json!({"routes": catalog.iter().map(|key| key.id).collect::<Vec<_>>()}));
    }
    let bus = Connection::new_session().map_err(|_| "unavailable")?;
    let session = Session::new(&bus)?;
    if args == ["--applications"] {
        return applications::catalogue(&session);
    }
    if args == ["--list"] {
        return session.catalogue();
    }
    let [command] = args else {
        return Err("invalid");
    };
    let transfer = match command.as_str() {
        "--get" | "--save" | "--add-application" => None,
        _ => {
            let (verb, name) = command
                .strip_prefix("--")
                .and_then(|s| s.split_once('-'))
                .ok_or("invalid")?;
            let route = launch::find(name)?;
            match verb {
                "plan" => return launch::plan(&session, &route),
                "route" | "restore" => Some((route, verb == "restore")),
                _ => return Err("invalid"),
            }
        }
    };
    let mut bytes = Vec::new();
    io::stdin()
        .take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| "invalid")?;
    if bytes.len() > 65536 {
        return Err("invalid");
    }
    let req: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid")?;
    if let Some((route, restoring)) = transfer {
        return launch::transfer(&session, &route, &req, restoring);
    }
    let id: Id = serde_json::from_value(req["id"].clone()).map_err(|_| "invalid")?;
    if args == ["--add-application"] {
        return applications::add(&session, &id, &req);
    }
    if args == ["--save"] {
        return session.change(&id, &req);
    }
    if req.get("owner").is_some() && req["owner"] != session.owner {
        return Err("changed");
    }
    let action = session.locate(&id)?;
    Ok(
        json!({"owner":session.owner,"keys":session.keys(&action,"shortcutKeys")?,"defaults":session.keys(&action,"defaultShortcutKeys")?}),
    )
}
fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    if args == ["--search-shortcut-assigned"] {
        // systemd ExecCondition. Never start either the shortcut daemon or the search UI.
        let assigned = Connection::new_session()
            .map_err(|_| "unavailable")
            .and_then(|bus| launch::search_shortcut_assigned(&Session::new(&bus)?));
        std::process::exit(match assigned {
            Ok(true) => 0,
            Ok(false) => 1,
            Err(_) => 2,
        });
    }
    println!("{}", run(&args).unwrap_or_else(|e| json!({"error":e})));
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn full_sequences_and_alternatives_survive_the_wire() {
        assert_eq!(
            from_wire(vec![(vec![9, 8, 0, 0],), (vec![1, 0, 0, 0],)]),
            vec![vec![1], vec![9, 8]]
        );
    }
    #[test]
    fn aliases_match_daemon_storage_before_writing() {
        assert_eq!(canonical_stroke(0x0100_0002), Ok(0x0300_0001));
        assert_eq!(canonical_stroke(0x0700_0021), Ok(0x0500_0020));
        assert_eq!(canonical_stroke(0x1000_0000), Ok(0x0100_0022));
        assert_eq!(
            requested(&json!([[0x0100_0002], [0x0300_0001]])),
            Err("duplicate")
        );
    }
    #[test]
    fn reject_invalid_and_shadowing_sequences() {
        for s in [json!([[0]]), json!([[1], [1]]), json!([[1, 2, 3, 4, 5]])] {
            assert!(requested(&s).is_err());
        }
        assert!(overlap(&[1, 2, 3], &[2, 3]));
        assert!(!overlap(&[1, 2], &[1, 3]));
    }
}
