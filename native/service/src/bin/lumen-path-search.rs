//! Inspect a typed local path outside the UI process. Only its parent (or the
//! named directory after a slash) is listed; document contents are never read.
use serde_json::{Value, json};
use std::{
    fs,
    io::{self, Read},
    path::Path,
};

const LIMIT: usize = 12;

fn is_directory(path: &Path) -> io::Result<bool> {
    match fs::metadata(path) {
        Ok(meta) => Ok(meta.is_dir()),
        Err(error)
            if error.kind() == io::ErrorKind::NotFound
                && fs::symlink_metadata(path).is_ok_and(|m| m.is_symlink()) =>
        {
            Ok(false)
        }
        Err(error) => Err(error),
    }
}

fn lookup(input: &str) -> Value {
    let path = Path::new(input);
    if !path.is_absolute() || input.starts_with("//") || input.len() > 4096 || input.contains('\0')
    {
        return json!({"error":"invalid"});
    }
    let exact = match is_directory(path) {
        Ok(directory) => Some(json!({"path":input,"directory":directory})),
        Err(error) if error.kind() == io::ErrorKind::NotFound => None,
        Err(_) => return json!({"error":"unavailable"}),
    };
    let (parent, prefix) = if input.ends_with('/') {
        (path, "")
    } else {
        let (base, name) = input.rsplit_once('/').expect("absolute path");
        (Path::new(if base.is_empty() { "/" } else { base }), name)
    };
    let mut options = Vec::new();
    match fs::read_dir(parent) {
        Ok(entries) => {
            let needle = prefix.to_lowercase();
            for entry in entries.take(4096).flatten() {
                let Ok(name) = entry.file_name().into_string() else {
                    continue;
                };
                if name == prefix || (!prefix.starts_with('.') && name.starts_with('.')) {
                    continue;
                }
                let folded = name.to_lowercase();
                if folded.starts_with(&needle) {
                    options.push((folded, name));
                }
            }
        }
        Err(e) if exact.is_none() && e.kind() == io::ErrorKind::PermissionDenied => {
            return json!({"error":"unavailable"});
        }
        Err(_) => {}
    }
    options.sort_unstable();
    let matches: Vec<_> = options
        .into_iter()
        .take(LIMIT)
        .filter_map(|(_, name)| {
            let child = parent.join(name);
            Some(json!({"path":child.to_str()?, "directory":is_directory(&child).ok()?}))
        })
        .collect();
    json!({"exact":exact,"matches":matches})
}

fn main() {
    let mut bytes = Vec::new();
    let reply = if io::stdin().take(32_769).read_to_end(&mut bytes).is_ok() && bytes.len() <= 32_768
    {
        serde_json::from_slice::<String>(&bytes)
            .map(|path| lookup(&path))
            .unwrap_or(json!({"error":"invalid"}))
    } else {
        json!({"error":"invalid"})
    };
    println!("{reply}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{os::unix::fs::symlink, time::SystemTime};

    #[test]
    fn only_local_absolute_paths() {
        for value in [
            "",
            "file:///tmp",
            "../media",
            "//host/share",
            "/bad\0name",
            &"/".repeat(4100),
        ] {
            assert_eq!(lookup(value)["error"], "invalid");
        }
    }

    #[test]
    fn matches_names_without_reading_files_or_following_subtrees() {
        let nonce = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root =
            std::env::temp_dir().join(format!("lumen-path-test-{}-{nonce}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let path = |s: &str| root.join(s).to_str().unwrap().to_owned();
        fs::create_dir(path("Überblick")).unwrap();
        fs::write(path("Überblick/inside"), "").unwrap();
        fs::write(path(".hidden"), "").unwrap();
        fs::write(path("Brief.pdf"), "").unwrap();
        symlink(path("Überblick"), path("Link")).unwrap();
        symlink(path("absent"), path("Broken")).unwrap();
        assert_eq!(
            lookup(&path("über"))["matches"][0],
            json!({"path":path("Überblick"),"directory":true})
        );
        assert_eq!(lookup(&path("Link"))["exact"]["directory"], true);
        for name in ["Broken", "Brief.pdf"] {
            assert_eq!(lookup(&path(name))["exact"]["directory"], false);
        }
        assert!(
            lookup(&path("inside"))["matches"]
                .as_array()
                .unwrap()
                .is_empty()
        );
        let ordinary = lookup(&format!("{}/", root.display()));
        assert_eq!(ordinary["matches"].as_array().unwrap().len(), 4);
        assert_eq!(lookup(&path(".h"))["matches"][0]["path"], path(".hidden"));
        for i in 0..20 {
            fs::write(path(&format!("item-{i:02}")), "").unwrap();
        }
        let multiple = lookup(&path("item"));
        assert_eq!(multiple["matches"].as_array().unwrap().len(), LIMIT);
        assert_eq!(multiple["matches"][0]["path"], path("item-00"));
        fs::remove_dir_all(root).unwrap();
    }
}
