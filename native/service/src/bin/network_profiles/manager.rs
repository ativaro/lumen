//! Bind requests to one NetworkManager daemon and a bounded operation deadline.
use super::Result;
use dbus::{
    Path,
    blocking::{Connection, Proxy, stdintf::org_freedesktop_dbus::Properties},
};
use std::time::{Duration, Instant};
const ROOT: &str = "/org/freedesktop/NetworkManager";
const ACTIVE: &str = "org.freedesktop.NetworkManager.Connection.Active";
const NM: &str = "org.freedesktop.NetworkManager";
pub(super) struct Manager {
    bus: Connection,
    pub(super) owner: String,
    deadline: Instant,
}

impl Manager {
    pub(super) fn open(timeout: Duration) -> Result<Self> {
        let deadline = Instant::now() + timeout;
        let bus = Connection::new_system().map_err(|_| "unavailable")?;
        let (owner,): (String,) = bus
            .with_proxy(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                Duration::from_secs(3),
            )
            .method_call("org.freedesktop.DBus", "GetNameOwner", (NM,))
            .map_err(super::ip_settings::failure)?;
        Ok(Self {
            bus,
            owner,
            deadline,
        })
    }

    pub(super) fn proxy<'a>(
        &'a self,
        path: impl Into<Path<'a>>,
    ) -> Result<Proxy<'a, &'a Connection>> {
        self.proxy_with_timeout(path, Duration::from_secs(5))
    }

    pub(super) fn proxy_with_timeout<'a>(
        &'a self,
        path: impl Into<Path<'a>>,
        timeout: Duration,
    ) -> Result<Proxy<'a, &'a Connection>> {
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("timeout");
        }
        Ok(self
            .bus
            .with_proxy(&*self.owner, path, remaining.min(timeout)))
    }

    pub(super) fn already_active(&self, profile: &Path<'_>) -> Result<bool> {
        let active: Vec<Path<'static>> = self
            .proxy(ROOT)?
            .get(NM, "ActiveConnections")
            .map_err(super::ip_settings::failure)?;
        for conn in active {
            let saved: Path = self
                .proxy(&conn)?
                .get(ACTIVE, "Connection")
                .map_err(super::ip_settings::failure)?;
            if &saved == profile {
                return Ok(true);
            }
        }
        Ok(false)
    }

    pub(super) fn bus_id(&self) -> Result<String> {
        let proxy = self.bus.with_proxy(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            Duration::from_secs(3),
        );
        let (id,): (String,) = proxy
            .method_call("org.freedesktop.DBus", "GetId", ())
            .map_err(super::ip_settings::failure)?;
        Ok(id)
    }

    pub(super) fn still_owner(&self) -> Result<bool> {
        let proxy = self.bus.with_proxy(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            Duration::from_secs(3),
        );
        let (owner,): (String,) = proxy
            .method_call("org.freedesktop.DBus", "GetNameOwner", (NM,))
            .map_err(super::ip_settings::failure)?;
        Ok(owner == self.owner)
    }
}
