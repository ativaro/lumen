//! Import a local wg-quick file as one inactive, per-user NetworkManager profile.
use super::{Result, creation, ip_settings};
use rustix::fs::{MemfdFlags, Mode, OFlags, memfd_create, open};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    ffi::CString,
    fs::{self, DirBuilder, File},
    io::{Read, Write},
    net::IpAddr,
    os::{
        fd::AsRawFd,
        unix::fs::{DirBuilderExt, symlink},
    },
    path::Path,
};

const INVALID: &str = "invalid-wireguard";
const LIMIT: u64 = 1024 * 1024;

pub fn handle(id: &str) -> Result<Value> {
    // GDBus wire debugging dumps even secret fields to stdout. Fail closed if
    // that diagnostic is enabled; keep profile material out of crash reports.
    if std::env::var_os("G_DBUS_DEBUG").is_some_and(|flags| !flags.is_empty()) {
        return Err("unavailable");
    }
    rustix::process::set_dumpable_behavior(rustix::process::DumpableBehavior::NotDumpable)
        .map_err(|_| "unavailable")?;
    let request = ip_settings::request().map_err(|_| INVALID)?;
    let path = request["path"].as_str().ok_or(INVALID)?;
    let user = creation::user_name().map_err(|_| "unavailable")?;
    let profile = prepare(Path::new(path), id, &user)?;
    profile.save()?;
    Ok(json!({"saved":true, "id":id}))
}

fn prepare(path: &Path, id: &str, user: &str) -> Result<native::Profile> {
    if !path.is_absolute() || !super::uuid(id) {
        return Err(INVALID);
    }
    let filename = path
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("wireguard-name")?;
    let stem = filename.strip_suffix(".conf").ok_or("wireguard-name")?;
    native::check_name(stem)?;
    // Pin the selected inode and verify the type before opening it for reading.
    // This also prevents a FIFO or device substituted during selection from blocking us.
    let inode = File::from(
        open(path, OFlags::PATH | OFlags::CLOEXEC, Mode::empty()).map_err(|e| {
            if e == rustix::io::Errno::ACCESS {
                "denied"
            } else {
                INVALID
            }
        })?,
    );
    let info = inode.metadata().map_err(|_| INVALID)?;
    if !info.is_file() || info.len() == 0 || info.len() > LIMIT {
        return Err(INVALID);
    }
    let file = File::open(format!("/proc/self/fd/{}", inode.as_raw_fd())).map_err(|e| {
        if e.kind() == std::io::ErrorKind::PermissionDenied {
            "denied"
        } else {
            INVALID
        }
    })?;
    let mut bytes = Vec::new();
    file.take(LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| INVALID)?;
    if bytes.len() as u64 > LIMIT || bytes.contains(&0) {
        return Err(INVALID);
    }
    let options = check_directives(&bytes)?;
    // libnm derives the interface name from the basename. Give its pathname-only
    // API a named link to an anonymous RAM file containing exactly the bytes checked.
    let mut snapshot = File::from(
        memfd_create("lumen-wireguard", MemfdFlags::CLOEXEC).map_err(|_| "unavailable")?,
    );
    snapshot.write_all(&bytes).map_err(|_| "unavailable")?;
    let unique = fs::read_to_string("/proc/sys/kernel/random/uuid").map_err(|_| "unavailable")?;
    let directory = Path::new("/tmp").join(format!("lumen-wireguard-{}", unique.trim_end()));
    DirBuilder::new()
        .mode(0o700)
        .create(&directory)
        .map_err(|_| "unavailable")?;
    let link = directory.join(filename);
    let result = symlink(format!("/proc/self/fd/{}", snapshot.as_raw_fd()), &link)
        .map_err(|_| "unavailable")
        .and_then(|()| native::Profile::read(&link, id, user, &options));
    let _ = fs::remove_file(&link);
    let _ = fs::remove_dir(&directory);
    result
}

// Different textual spellings of an IPv6 address or DNS search domain can
// denote the same value. Keep resolver addresses distinct from search domains.
#[derive(Debug, Eq, Ord, PartialEq, PartialOrd)]
enum DnsEntry {
    Server(IpAddr),
    Domain(String),
}

impl DnsEntry {
    fn domain(value: &str) -> Self {
        Self::Domain(value.trim_end_matches('.').to_ascii_lowercase())
    }
}

#[derive(Debug, Default, Eq, PartialEq)]
struct ImportOptions {
    dns: BTreeSet<DnsEntry>,
    explicit_table: bool,
}

fn check_directives(bytes: &[u8]) -> Result<ImportOptions> {
    // libnm silently drops wg-quick's shell and self-modification directives.
    // Refuse those profiles: dropping a firewall hook can change their meaning.
    let text = std::str::from_utf8(bytes).map_err(|_| INVALID)?;
    let mut private_key = false;
    let mut options = ImportOptions::default();
    for line in text.lines() {
        let Some((key, value)) = line.split('#').next().unwrap_or("").split_once('=') else {
            continue;
        };
        let key: String = key
            .chars()
            .filter(|c| !c.is_ascii_whitespace() && *c != '\x0b')
            .map(|c| c.to_ascii_lowercase())
            .collect();
        match key.as_str() {
            "preup" | "postup" | "predown" | "postdown" | "saveconfig" => {
                return Err("wireguard-hooks");
            }
            "table" => {
                options.explicit_table = !value
                    .chars()
                    .filter(|c| !c.is_ascii_whitespace() && *c != '\x0b')
                    .eq("auto".chars());
            }
            "dns" => {
                // libnm discards ASCII whitespace before parsing a wg-quick line.
                for token in value.split(',') {
                    let value: String = token
                        .chars()
                        .filter(|c| !c.is_ascii_whitespace() && *c != '\x0b')
                        .collect();
                    if !value.is_empty() {
                        options.dns.insert(match value.parse::<IpAddr>() {
                            Ok(ip) => DnsEntry::Server(ip),
                            Err(_) if value.contains(':') => return Err("wireguard-dns"),
                            Err(_) => DnsEntry::domain(&value),
                        });
                    }
                }
            }
            "privatekey" if !value.trim().is_empty() => private_key = true,
            _ => (),
        }
    }
    if private_key {
        Ok(options)
    } else {
        Err(INVALID)
    }
}

// Small synchronous adapter to libnm's wg-quick parser and the GVariant it
// produces. Keep ownership and all unsafe ABI calls inside this module.
#[allow(unsafe_code)]
mod native {
    use super::{BTreeSet, CString, DnsEntry, INVALID, ImportOptions, IpAddr, Path, Result};
    use std::{
        ffi::{CStr, c_char, c_int, c_uint, c_void},
        os::unix::ffi::OsStrExt,
        ptr::{self, NonNull},
    };

    #[repr(C)]
    struct Object {
        _opaque: [u8; 0],
    }
    #[repr(C)]
    struct Variant {
        _opaque: [u8; 0],
    }
    #[repr(C)]
    struct Error {
        _opaque: [u8; 0],
    }

    #[link(name = "nm")]
    unsafe extern "C" {
        fn nm_utils_is_valid_iface_name(name: *const c_char, error: *mut *mut Error) -> c_int;
        fn nm_conn_wireguard_import(path: *const c_char, error: *mut *mut Error) -> *mut Object;
        fn nm_connection_get_setting_by_name(
            profile: *mut Object,
            name: *const c_char,
        ) -> *mut Object;
        fn nm_connection_get_setting_connection(profile: *mut Object) -> *mut Object;
        fn nm_setting_connection_add_permission(
            setting: *mut Object,
            kind: *const c_char,
            user: *const c_char,
            detail: *const c_char,
        ) -> c_int;
        fn nm_connection_get_setting_ip4_config(profile: *mut Object) -> *mut Object;
        fn nm_connection_get_setting_ip6_config(profile: *mut Object) -> *mut Object;
        fn nm_setting_ip_config_get_num_dns(setting: *mut Object) -> c_uint;
        fn nm_setting_ip_config_get_dns(setting: *mut Object, index: c_int) -> *const c_char;
        fn nm_setting_ip_config_get_num_dns_searches(setting: *mut Object) -> c_uint;
        fn nm_setting_ip_config_get_dns_search(setting: *mut Object, index: c_int)
        -> *const c_char;
        fn nm_connection_verify(profile: *mut Object, error: *mut *mut Error) -> c_int;
        fn nm_connection_to_dbus(profile: *mut Object, flags: c_uint) -> *mut Variant;
    }
    #[link(name = "gobject-2.0")]
    unsafe extern "C" {
        fn g_object_set(object: *mut Object, property: *const c_char, ...);
        fn g_object_unref(object: *mut Object);
    }
    #[link(name = "glib-2.0")]
    unsafe extern "C" {
        fn g_variant_new(format: *const c_char, ...) -> *mut Variant;
        fn g_variant_unref(variant: *mut Variant);
        fn g_error_free(error: *mut Error);
        fn g_error_matches(error: *const Error, domain: c_uint, code: c_int) -> c_int;
        fn g_free(ptr: *mut c_void);
    }
    #[link(name = "gio-2.0")]
    unsafe extern "C" {
        fn g_bus_get_sync(
            bus_type: c_int,
            cancellable: *mut c_void,
            error: *mut *mut Error,
        ) -> *mut Object;
        fn g_dbus_connection_call_sync(
            bus: *mut Object,
            dest: *const c_char,
            path: *const c_char,
            interface: *const c_char,
            method: *const c_char,
            parameters: *mut Variant,
            reply_type: *const c_char,
            flags: c_uint,
            timeout_ms: c_int,
            cancellable: *mut c_void,
            error: *mut *mut Error,
        ) -> *mut Variant;
        fn g_dbus_error_get_remote_error(error: *const Error) -> *mut c_char;
        fn g_io_error_quark() -> c_uint;
    }

    const G_BUS_TYPE_SYSTEM: c_int = 1;
    const G_IO_ERROR_TIMED_OUT: c_int = 24;
    const TO_DISK_AND_BLOCK_AUTOCONNECT: c_uint = 0x01 | 0x20;

    struct OwnedObject(NonNull<Object>);
    impl Drop for OwnedObject {
        fn drop(&mut self) {
            unsafe {
                g_object_unref(self.0.as_ptr());
            }
        }
    }

    pub(super) struct Profile(OwnedObject);

    pub(super) fn check_name(name: &str) -> Result<()> {
        let c_name = CString::new(name).map_err(|_| "wireguard-name")?;
        if !(1..=15).contains(&name.len())
            || unsafe { nm_utils_is_valid_iface_name(c_name.as_ptr(), ptr::null_mut()) } == 0
        {
            return Err("wireguard-name");
        }
        Ok(())
    }

    impl Profile {
        // NetworkManager can silently drop DNS servers when that IP family has
        // no interface address. Check the actual libnm result before persisting.
        fn contains_dns(&self, expected: &BTreeSet<DnsEntry>) -> Result<()> {
            if expected.is_empty() {
                return Ok(());
            }
            let mut found = BTreeSet::new();
            unsafe {
                let profile = self.0.0.as_ptr();
                for setting in [
                    nm_connection_get_setting_ip4_config(profile),
                    nm_connection_get_setting_ip6_config(profile),
                ] {
                    if setting.is_null() {
                        continue;
                    }
                    for i in 0..nm_setting_ip_config_get_num_dns(setting) {
                        let item = nm_setting_ip_config_get_dns(setting, i as c_int);
                        if !item.is_null()
                            && let Some(ip) = CStr::from_ptr(item)
                                .to_str()
                                .ok()
                                .and_then(|s| s.parse::<IpAddr>().ok())
                        {
                            found.insert(DnsEntry::Server(ip));
                        }
                    }
                    for i in 0..nm_setting_ip_config_get_num_dns_searches(setting) {
                        let item = nm_setting_ip_config_get_dns_search(setting, i as c_int);
                        if !item.is_null()
                            && let Ok(domain) = CStr::from_ptr(item).to_str()
                        {
                            found.insert(DnsEntry::domain(domain));
                        }
                    }
                }
            }
            if expected.is_subset(&found) {
                Ok(())
            } else {
                Err("wireguard-dns")
            }
        }

        pub(super) fn read(
            path: &Path,
            id: &str,
            user: &str,
            options: &ImportOptions,
        ) -> Result<Self> {
            if user.is_empty() || user.contains(':') {
                return Err("denied");
            }
            let path = CString::new(path.as_os_str().as_bytes()).map_err(|_| INVALID)?;
            let id = CString::new(id).map_err(|_| INVALID)?;
            let user = CString::new(user).map_err(|_| "denied")?;
            unsafe {
                // Fresh connection is owned here; its setting is borrowed from it.
                let object = OwnedObject(
                    NonNull::new(nm_conn_wireguard_import(path.as_ptr(), ptr::null_mut()))
                        .ok_or(INVALID)?,
                );
                let connection =
                    NonNull::new(nm_connection_get_setting_connection(object.0.as_ptr()))
                        .ok_or(INVALID)?;
                g_object_set(
                    connection.as_ptr(),
                    c"uuid".as_ptr(),
                    id.as_ptr(),
                    c"autoconnect".as_ptr(),
                    0 as c_int,
                    ptr::null::<c_char>(),
                );
                // Otherwise NetworkManager can still put an AllowedIPs=/0 route
                // in its own fwmark table despite wg-quick's explicit Table.
                if options.explicit_table {
                    let wg = NonNull::new(nm_connection_get_setting_by_name(
                        object.0.as_ptr(),
                        c"wireguard".as_ptr(),
                    ))
                    .ok_or(INVALID)?;
                    g_object_set(
                        wg.as_ptr(),
                        c"ip4-auto-default-route".as_ptr(),
                        0 as c_int,
                        c"ip6-auto-default-route".as_ptr(),
                        0 as c_int,
                        ptr::null::<c_char>(),
                    );
                }
                if nm_setting_connection_add_permission(
                    connection.as_ptr(),
                    c"user".as_ptr(),
                    user.as_ptr(),
                    ptr::null(),
                ) == 0
                    || nm_connection_verify(object.0.as_ptr(), ptr::null_mut()) == 0
                {
                    return Err(INVALID);
                }
                let profile = Self(object);
                profile.contains_dns(&options.dns)?;
                Ok(profile)
            }
        }

        pub(super) fn save(&self) -> Result<()> {
            unsafe {
                let bus = OwnedObject(
                    NonNull::new(g_bus_get_sync(
                        G_BUS_TYPE_SYSTEM,
                        ptr::null_mut(),
                        ptr::null_mut(),
                    ))
                    .ok_or("unavailable")?,
                );
                // SERIALIZE_ALL includes the tunnel keys. The nested @ consumes
                // the floating settings, and call_sync consumes the floating tuple.
                let settings =
                    NonNull::new(nm_connection_to_dbus(self.0.0.as_ptr(), 0)).ok_or(INVALID)?;
                let packet = g_variant_new(
                    c"(@a{sa{sv}}ua{sv})".as_ptr(),
                    settings.as_ptr(),
                    TO_DISK_AND_BLOCK_AUTOCONNECT,
                    ptr::null::<c_void>(),
                );
                let mut error = ptr::null_mut();
                let reply = g_dbus_connection_call_sync(
                    bus.0.as_ptr(),
                    c"org.freedesktop.NetworkManager".as_ptr(),
                    c"/org/freedesktop/NetworkManager/Settings".as_ptr(),
                    c"org.freedesktop.NetworkManager.Settings".as_ptr(),
                    c"AddConnection2".as_ptr(),
                    packet,
                    c"(oa{sv})".as_ptr(),
                    0,
                    6000,
                    ptr::null_mut(),
                    &mut error,
                );
                if reply.is_null() {
                    if error.is_null() {
                        return Err("unavailable");
                    }
                    let remote = g_dbus_error_get_remote_error(error);
                    let reason = if remote.is_null() {
                        if g_error_matches(error, g_io_error_quark(), G_IO_ERROR_TIMED_OUT) != 0 {
                            "timeout"
                        } else {
                            "unavailable"
                        }
                    } else {
                        let reason = match CStr::from_ptr(remote).to_bytes() {
                            b"org.freedesktop.NetworkManager.Settings.UuidExists" => "changed",
                            b"org.freedesktop.NetworkManager.Settings.PermissionDenied"
                            | b"org.freedesktop.NetworkManager.PermissionDenied"
                            | b"org.freedesktop.DBus.Error.AccessDenied"
                            | b"org.freedesktop.DBus.Error.AuthFailed" => "denied",
                            b"org.freedesktop.DBus.Error.NoReply"
                            | b"org.freedesktop.DBus.Error.Timeout" => "timeout",
                            b"org.freedesktop.NetworkManager.Settings.InvalidConnection" => INVALID,
                            _ => "unavailable",
                        };
                        g_free(remote.cast());
                        reason
                    };
                    g_error_free(error);
                    return Err(reason);
                }
                g_variant_unref(reply);
                Ok(())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::OpenOptionsExt;
    const ID: &str = "642e8250-bc5a-401c-af20-f68cea1a0c06";

    #[test]
    fn wg_quick_hooks_are_refused_before_import() {
        assert!(check_directives(b"[Interface]\nPrivateKey=abc\n#PostUp=ignored").is_ok());
        for key in ["PostUp", "pRE down", "SaveConfig", "PostDown", "PreUp"] {
            assert_eq!(
                check_directives(format!("PrivateKey=test\n{key} = action").as_bytes()),
                Err("wireguard-hooks")
            );
        }
        assert_eq!(
            check_directives(b"[Interface]\n# PrivateKey=abc"),
            Err(INVALID)
        );
    }

    #[test]
    fn an_explicit_table_disables_policy_routing_for_default_peers() {
        for (table, explicit) in [
            ("auto", false),
            ("off", true),
            ("123", true),
            ("0x7b", true),
        ] {
            let options =
                check_directives(format!("PrivateKey=test\nTable = {table}").as_bytes()).unwrap();
            assert_eq!(options.explicit_table, explicit);
        }
    }

    #[test]
    fn system_parser_validates_before_contacting_networkmanager() {
        let unique = fs::read_to_string("/proc/sys/kernel/random/uuid").unwrap();
        let directory = Path::new("/tmp").join(unique.trim());
        DirBuilder::new().mode(0o700).create(&directory).unwrap();
        let path = directory.join("wg-test.conf");
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&path)
            .unwrap();
        writeln!(file, "[Interface]\nPrivateKey=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE=\nAddress=192.0.2.1/30").unwrap();
        assert!(prepare(&path, ID, "qa").is_ok());
        writeln!(file, "DNS=192.0.2.8,corp.example.test").unwrap();
        assert!(prepare(&path, ID, "qa").is_ok());
        writeln!(file, "DNS=2001:0db8::53").unwrap();
        assert!(matches!(prepare(&path, ID, "qa"), Err("wireguard-dns")));
        writeln!(file, "Address=2001:db8::12/64").unwrap();
        assert!(prepare(&path, ID, "qa").is_ok());
        writeln!(file, "Address=invalid").unwrap();
        assert!(matches!(prepare(&path, ID, "qa"), Err(INVALID)));
        assert!(matches!(
            prepare(&directory.join("toolongforakernelinterface.conf"), ID, "qa"),
            Err("wireguard-name")
        ));
        assert!(matches!(
            prepare(Path::new("relative.conf"), ID, "qa"),
            Err(INVALID)
        ));
        drop(file);
        fs::remove_file(path).unwrap();
        fs::remove_dir(directory).unwrap();
    }
}
