//! Exercise the actual installer → service handoff. Only the installer should own
//! the lock between commands, so unrelated child processes must not inherit it.
#[test]
fn retry_only_reclaims_abandoned_downloads() {
    use std::fs::{self, File};
    use std::os::unix::fs::symlink;
    use std::path::Path;
    use std::process::Command;

    let root = std::env::temp_dir().join(format!("lumen-stage-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let command = || {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_lumen-service"));
        cmd.env_clear().env("HOME", &root).arg("engine-package");
        cmd
    };
    let output = command().output().unwrap();
    assert!(output.status.success());
    let package: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    let target = Path::new(package["managed"].as_str().unwrap());
    assert!(target.starts_with(&root));
    let stage = |dir: &Path, owner: &File| {
        command()
            .arg("stage")
            .arg(dir)
            .stdin(owner.try_clone().unwrap())
            .output()
            .unwrap()
            .status
            .success()
    };
    let parent = target.parent().unwrap();
    fs::create_dir_all(parent).unwrap();
    fs::write(target, "previous").unwrap();
    let attempt = |name: &str| {
        let dir = parent.join(format!(".lumen-install-{name}"));
        fs::create_dir(&dir).unwrap();
        let owner = File::create_new(dir.join("pending")).unwrap();
        (dir, owner)
    };
    let (active, owner) = attempt("active");
    assert!(stage(&active, &owner));
    fs::write(active.join("part"), "unfinished").unwrap();
    let (starting, pending) = attempt("starting");
    let (unknown, _) = attempt("unknown");
    symlink(target, unknown.join(".lumen-download-owner")).unwrap();
    let external = root.join("unrelated");
    fs::create_dir(&external).unwrap();
    File::create(external.join(".lumen-download-owner")).unwrap();
    symlink(&external, parent.join(".lumen-install-link")).unwrap();
    let (second, lease) = attempt("second");
    assert!(!stage(&starting, &lease));
    assert!(stage(&second, &lease));
    assert_eq!(fs::read(active.join("part")).unwrap(), b"unfinished");
    drop(owner);
    assert!(stage(&starting, &pending));
    assert!(!active.exists());
    assert!(second.exists() && unknown.exists() && external.exists());
    assert!(parent.join(".lumen-install-link").is_symlink());
    assert_eq!(fs::read(target).unwrap(), b"previous");
    fs::remove_dir_all(root).unwrap();
}
