//! One interactive, non-persistent XDG ScreenCast session on this connection.
use dbus::arg::{AppendAll, OwnedFd, PropMap, RefArg, Variant, prop_cast};
use dbus::blocking::{Connection, Proxy};
use dbus::message::MatchRule;
use dbus::strings::Path;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
    mpsc,
};
use std::time::Duration;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const DEST: &str = "org.freedesktop.portal.Desktop";
const OBJECT: &str = "/org/freedesktop/portal/desktop";
const CAST: &str = "org.freedesktop.portal.ScreenCast";
const REQUEST: &str = "org.freedesktop.portal.Request";
const SESSION: &str = "org.freedesktop.portal.Session";
const TIMEOUT: Duration = Duration::from_secs(5);

fn value<T: RefArg + 'static>(v: T) -> Variant<Box<dyn RefArg>> {
    Variant(Box::new(v))
}

pub struct Portal {
    bus: Connection,
    owner: String,
    session: Path<'static>,
    pub closed: Arc<AtomicBool>,
}

impl Portal {
    pub fn connect() -> Result<Self> {
        let bus = Connection::new_session()?;
        let dbus = bus.with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", TIMEOUT);
        let _: (u32,) =
            dbus.method_call("org.freedesktop.DBus", "StartServiceByName", (DEST, 0u32))?;
        let (owner,): (String,) =
            dbus.method_call("org.freedesktop.DBus", "GetNameOwner", (DEST,))?;
        // Let the chooser show the installed app's name and icon.
        let registration: std::result::Result<(), dbus::Error> =
            bus.with_proxy(owner.as_str(), OBJECT, TIMEOUT).method_call(
                "org.freedesktop.host.portal.Registry",
                "Register",
                ("org.lumen.ScreenRecording", PropMap::new()),
            );
        if let Err(error) = registration
            && !matches!(
                error.name(),
                Some(
                    "org.freedesktop.DBus.Error.UnknownMethod"
                        | "org.freedesktop.DBus.Error.UnknownInterface"
                )
            )
        {
            return Err(error.into());
        }
        let client = bus.unique_name().trim_start_matches(':').replace('.', "_");
        let session = Path::new(format!("{OBJECT}/session/{client}/recording"))?;
        let closed = Arc::new(AtomicBool::new(false));
        let flag = closed.clone();
        let closed_rule = MatchRule::new_signal(SESSION, "Closed")
            .with_strict_sender(owner.clone())
            .with_path(session.clone());
        bus.add_match(closed_rule, move |_: (PropMap,), _, _| {
            flag.store(true, Ordering::Release);
            true
        })?;
        let watched = owner.clone();
        let flag = closed.clone();
        let owner_rule = MatchRule::new_signal("org.freedesktop.DBus", "NameOwnerChanged")
            .with_strict_sender("org.freedesktop.DBus")
            .with_path("/org/freedesktop/DBus");
        bus.add_match(
            owner_rule,
            move |(name, _, next): (String, String, String), _, _| {
                if name == watched && next.is_empty() {
                    flag.store(true, Ordering::Release);
                }
                true
            },
        )?;
        Ok(Self {
            bus,
            owner,
            session,
            closed,
        })
    }

    fn proxy(&self) -> Proxy<'_, &Connection> {
        self.bus.with_proxy(self.owner.as_str(), OBJECT, TIMEOUT)
    }

    pub fn poll(&self) -> Result<()> {
        self.bus.process(Duration::from_millis(80))?;
        Ok(())
    }

    fn request(
        &self,
        method: &str,
        args: impl AppendAll,
        token: &str,
        stop: &AtomicBool,
    ) -> Result<Option<PropMap>> {
        let client = self
            .bus
            .unique_name()
            .trim_start_matches(':')
            .replace('.', "_");
        let path = Path::new(format!("{OBJECT}/request/{client}/{token}"))?;
        let rule = MatchRule::new_signal(REQUEST, "Response")
            .with_path(path.clone())
            .with_strict_sender(self.owner.clone());
        let (tx, rx) = mpsc::sync_channel(1);
        let watch = self
            .bus
            .add_match(rule, move |result: (u32, PropMap), _, _| {
                let _ = tx.try_send(result);
                true
            })?;
        let (actual,): (Path,) = self.proxy().method_call(CAST, method, args)?;
        if actual != path {
            return Err("unexpected request path".into());
        }
        let result = loop {
            if stop.load(Ordering::Acquire) || self.closed.load(Ordering::Acquire) {
                let _: std::result::Result<(), _> = self
                    .bus
                    .with_proxy(self.owner.as_str(), path, TIMEOUT)
                    .method_call(REQUEST, "Close", ());
                break None;
            }
            self.poll()?;
            if let Ok((code, response)) = rx.try_recv() {
                match code {
                    0 => break Some(response),
                    1 => break None,
                    _ => return Err("capture request refused".into()),
                }
            }
        };
        self.bus.remove_match(watch)?;
        Ok(result)
    }

    pub fn select(&self, kind: u32, stop: &AtomicBool) -> Result<Option<u32>> {
        let options = PropMap::from([
            ("handle_token".into(), value("create".to_owned())),
            ("session_handle_token".into(), value("recording".to_owned())),
        ]);
        let Some(created) = self.request("CreateSession", (options,), "create", stop)? else {
            return Ok(None);
        };
        if prop_cast::<String>(&created, "session_handle").map(String::as_str)
            != Some(&*self.session)
        {
            return Err("unexpected capture session".into());
        }
        let options = PropMap::from([
            ("handle_token".into(), value("select".to_owned())),
            ("types".into(), value(kind)),
            ("multiple".into(), value(false)),
            ("persist_mode".into(), value(0u32)),
        ]);
        if self
            .request("SelectSources", (&self.session, options), "select", stop)?
            .is_none()
        {
            return Ok(None);
        }
        let options = PropMap::from([("handle_token".into(), value("start".to_owned()))]);
        let Some(started) = self.request("Start", (&self.session, "", options), "start", stop)?
        else {
            return Ok(None);
        };
        let streams = started.get("streams").ok_or("no stream list")?;
        let mut entries = streams.0.as_iter().ok_or("invalid stream list")?;
        let node = entries
            .next()
            .and_then(|item| item.as_iter()?.next()?.as_u64())
            .and_then(|id| u32::try_from(id).ok())
            .filter(|id| *id != 0)
            .ok_or("invalid stream ID")?;
        if entries.next().is_some() {
            return Err("unexpected extra stream".into());
        }
        Ok(Some(node))
    }

    pub fn remote(&self) -> Result<OwnedFd> {
        let (remote,): (OwnedFd,) = self.proxy().method_call(
            CAST,
            "OpenPipeWireRemote",
            (&self.session, PropMap::new()),
        )?;
        Ok(remote)
    }
}

impl Drop for Portal {
    fn drop(&mut self) {
        let _: std::result::Result<(), _> = self
            .bus
            .with_proxy(self.owner.as_str(), &self.session, TIMEOUT)
            .method_call(SESSION, "Close", ());
    }
}
