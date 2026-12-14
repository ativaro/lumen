//! V2 stores accounts with sessions. Only the managed database is shared.
//! A locked directory records ownership before session creation. If the
//! service dies the kernel releases its lock for the next engine start.
use crate::engine::{Env, data_home, random_token};
use lumen_engine::Client;
use std::fs::{self, File};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::PathBuf;
use std::time::Duration;

pub(crate) struct Lease {
    pub id: String,
    pub path: PathBuf,
    _lock: File,
}

fn root(env: &Env) -> PathBuf {
    data_home(env).join("opencode/lumen-learning-turns")
}

fn owned_id(id: &str) -> bool {
    id.strip_prefix("ses_")
        .is_some_and(|s| s.len() == 32 && s.bytes().all(|c| c.is_ascii_hexdigit()))
}

impl Lease {
    pub fn create(env: &Env) -> std::io::Result<Self> {
        let root = root(env);
        crate::notebook::make_dirs(&root, 0o700)?;
        let id = format!("ses_{}", &random_token()?[..32]);
        let path = root.join(&id);
        fs::DirBuilder::new().mode(0o700).create(&path)?;
        let pending = path.join("pending");
        let lock = File::options()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&pending)?;
        lock.try_lock()?;
        fs::rename(pending, path.join("owner"))?;
        Ok(Self {
            id,
            path,
            _lock: lock,
        })
    }

    // A locked owner file must be present. Never follow symlinks, delete by
    // title, or use a directory returned by the model or the engine.
    fn abandoned(path: PathBuf) -> Option<Self> {
        let id = path.file_name()?.to_str()?.to_owned();
        if !owned_id(&id) || !path.symlink_metadata().ok()?.is_dir() {
            return None;
        }
        let owner = path.join("owner");
        if !owner.symlink_metadata().ok()?.is_file() {
            return None;
        }
        let lock = File::open(owner).ok()?;
        lock.try_lock().ok()?;
        Some(Self {
            id,
            path,
            _lock: lock,
        })
    }

    pub async fn finish(self, client: &Client) -> Result<(), ()> {
        tokio::time::timeout(Duration::from_secs(3), async {
            match client.session(&self.id).await {
                Err(e) if e.0.as_u16() == 404 => (),
                Ok(answer) => {
                    let row = answer.json().map_err(|_| ())?;
                    if row["id"] != self.id
                        || row["metadata"]["client"] != "lumen-learning"
                        || row["metadata"]["lumen_access"] != "learning"
                        || row["directory"].as_str() != self.path.to_str()
                    {
                        return Err(());
                    }
                    client
                        .delete_session(&self.id)
                        .await
                        .and_then(|a| a.json())
                        .map_err(|_| ())?;
                }
                Err(_) => return Err(()),
            }
            fs::remove_dir_all(&self.path).map_err(|_| ())
        })
        .await
        .map_err(|_| ())?
    }
}

pub(crate) async fn recover(client: &Client, env: &Env) {
    let base = root(env);
    if !base.symlink_metadata().is_ok_and(|m| m.is_dir()) {
        return;
    }
    let Ok(entries) = fs::read_dir(base) else {
        return;
    };
    for entry in entries.flatten() {
        if let Some(lease) = Lease::abandoned(entry.path()) {
            let _ = lease.finish(client).await;
        }
    }
}
