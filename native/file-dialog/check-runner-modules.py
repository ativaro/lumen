"""Integration check for the installed KDE libraries using a private session bus and profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def run_checks(helper):
    data = Path(os.environ["XDG_DATA_HOME"]) / "krunner/dbusplugins"
    data.mkdir(parents=True)
    for name, extra in (("example", ""), ("policy", ""), ("favorite", ""), ("second", ""),
                        ("third", ""), ("fourth", ""), ("hidden", "Hidden=true")):
        (data / f"{name}.desktop").write_text(
            f"[Desktop Entry]\nType=Service\nName={name}\nX-KDE-PluginInfo-Name={name}\n"
            f"X-KDE-PluginInfo-EnabledByDefault=true\nX-Plasma-API=DBus\n{extra}\n"
        )
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "krunnerrc"
    config.write_text("[Plugins][Favorites]\nplugins=favorite\n\n[Unrelated]\nkeep=present\n")
    (Path(os.environ["XDG_CONFIG_DIRS"]) / "krunnerrc").write_text(
        "[Plugins]\npolicyEnabled[$i]=false\nexampleEnabled=false\n"
    )

    def call(*args):
        return json.loads(subprocess.check_output([helper, *args], timeout=5))

    def modules(reply):
        return {item["id"]: item for item in reply["modules"]}

    initial = config.read_bytes()
    rows = modules(call("--list"))
    assert not rows["example"]["enabled"] and not rows["example"]["defaultEnabled"]
    assert rows["policy"]["lockedReason"] == "policy" and rows["favorite"]["lockedReason"] == "favorite"
    assert "hidden" not in rows
    for name in ("favorite", "policy"):
        assert call("--set", name, "true", "false") == {"error": "locked"}
    assert call("--set", "hidden", "true", "false") == {"error": "not-found"}
    assert config.read_bytes() == initial
    args = [helper, "--set", "example", "false", "true"]
    with subprocess.Popen(args, stdout=subprocess.PIPE) as first, subprocess.Popen(args, stdout=subprocess.PIPE) as second:
        replies = [json.loads(process.communicate(timeout=5)[0]) for process in (first, second)]
        assert all(process.returncode == 0 for process in (first, second))
    assert sum("modules" in reply for reply in replies) == 1 and {"error": "stale"} in replies
    assert modules(call("--list"))["example"]["enabled"]
    restored = modules(call("--set", "example", "true", "false"))
    assert not restored["example"]["enabled"] and b"exampleEnabled=" not in config.read_bytes()
    assert b"keep=present" in config.read_bytes() and b"plugins=favorite" in config.read_bytes()

    check_favorites(helper, call, config)


def check_favorites(helper, call, config):
    def change(name, action, order):
        return call("--favorite", name, action, json.dumps(order))

    private_group = "[Unrelated]\nprivate=unchanged\n\n"

    def seed(order):
        config.write_text(private_group + "[Plugins][Favorites]\nplugins=" + ",".join(order) + "\n")

    initial = ["missing", "favorite", "hidden", "missing", "second", "absent", "third"]
    seed(initial)
    listing = call("--list")
    assert listing["favoritesWritable"] and listing["favorites"] == initial
    untouched = config.read_bytes()
    assert change("favorite", "up", initial) == {"error": "boundary"}
    assert change("third", "down", initial) == {"error": "boundary"}
    assert change("hidden", "remove", initial) == {"error": "not-found"}
    assert change("example", "add", initial) == {"error": "disabled"}
    assert change("second", "add", initial) == listing
    assert change("third", "up", list(reversed(initial))) == {"error": "stale"}
    invalid = subprocess.run([helper, "--favorite", "second", "up", '[false]'], capture_output=True, timeout=5)
    assert invalid.returncode == 2 and json.loads(invalid.stdout) == {"error": "invalid"}
    assert config.read_bytes() == untouched
    moved = ["missing", "second", "hidden", "missing", "favorite", "absent", "third"]
    assert change("second", "up", initial)["favorites"] == moved
    assert change("fourth", "add", initial) == {"error": "stale"}
    assert change("second", "down", moved)["favorites"] == initial
    added = initial + ["fourth"]
    pinned = change("fourth", "add", initial)
    assert pinned["favorites"] == added
    assert next(row for row in pinned["modules"] if row["id"] == "fourth")["lockedReason"] == "favorite"
    assert change("fourth", "remove", added)["favorites"] == initial
    assert b"private=unchanged" in config.read_bytes()

    duplicates = ["second", "missing", "second", "third"]
    seed(duplicates)
    untouched = config.read_bytes()
    assert change("second", "remove", duplicates) == {"error": "ambiguous"}
    assert change("third", "up", duplicates) == {"error": "ambiguous"}
    assert config.read_bytes() == untouched
    assert change("fourth", "add", duplicates)["favorites"] == duplicates + ["fourth"]

    seed(["third"])
    assert change("third", "remove", ["third"])["favorites"] == []
    assert call("--list")["favorites"] == []
    seed([])
    assert call("--list")["favorites"] == []
    args = [helper, "--favorite"]
    with subprocess.Popen(args + ["second", "add", "[]"], stdout=subprocess.PIPE) as first, \
         subprocess.Popen(args + ["third", "add", "[]"], stdout=subprocess.PIPE) as second:
        replies = [json.loads(process.communicate(timeout=5)[0]) for process in (first, second)]
    assert sum("modules" in reply for reply in replies) == 1 and {"error": "stale"} in replies
    assert call("--list")["favorites"] in (["second"], ["third"])

    base = Path(os.environ["XDG_CONFIG_DIRS"])
    config.write_text(private_group)
    inherited = ["second", "missing", "favorite"]
    (base / "krunnerrc").write_text("[Plugins][Favorites]\nplugins=second,missing,favorite\n")
    assert call("--list")["favorites"] == inherited
    assert change("third", "add", inherited)["favorites"] == inherited + ["third"]
    assert change("third", "remove", inherited + ["third"])["favorites"] == inherited
    assert b"plugins=" not in config.read_bytes()
    for name in ("krunnerrc", "kdeglobals"):
        (base / "krunnerrc").unlink(missing_ok=True)
        (base / name).write_text("[Plugins][Favorites]\nplugins[$i]=favorite\n")
        protected = call("--list")
        assert protected["favorites"] == ["favorite"] and not protected["favoritesWritable"]
        unchanged = config.read_bytes()
        assert change("favorite", "remove", ["favorite"]) == {"error": "locked"}
        assert config.read_bytes() == unchanged
        (base / name).unlink()
    if os.geteuid() != 0:
        config.chmod(0o444)
        listing = call("--list")
        assert not listing["favoritesWritable"]
        assert change("favorite", "add", listing["favorites"]) == {"error": "locked"}
        config.chmod(0o644)
    assert call("--list")["favorites"] == [
        "krunner_sessions", "krunner_powerdevil", "krunner_services", "krunner_systemsettings"
    ]


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    if sys.argv[2:] == ["--private"]:
        run_checks(binary)
    else:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {"PATH": os.defpath, "LANG": "C.UTF-8", "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={root}/absent"}
            for key in ("HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS",
                        "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_DATA_DIRS", "XDG_STATE_HOME"):
                path = root / key
                path.mkdir(mode=0o700)
                env[key] = str(path)
            subprocess.run(["dbus-run-session", "--", sys.executable, __file__, binary, "--private"],
                           env=env, check=True, timeout=20)
