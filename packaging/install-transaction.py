#!/usr/bin/python3
"""Keep a rollback of program files only; environments and user data stay in place."""
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

PAYLOAD = ('bin', 'files', 'agent-app', 'desktop', 'shell', 'opencode-command',
           'opencode-skill', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_LICENSES.txt', 'uninstall.sh', 'install.json')


def remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def copy(source, target):
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, target, symlinks=True)
    elif source.exists() or source.is_symlink():
        shutil.copy2(source, target, follow_symlinks=False)


def plasma_package(name):
    return data_home() / 'plasma/plasmoids' / ('org.lumen.' + name)


def data_home():
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')


def entry_base(relative):
    if relative.parts[0] in ('systemd', 'autostart'):
        return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return data_home()


def launcher_templates(include_session):
    templates = Path(__file__).resolve().parents[1] / 'data'
    for directory in ('applications', 'kglobalaccel'):
        for source in sorted((templates / directory).glob('*.desktop')):
            mode = None
            if directory == 'kglobalaccel':
                mode = 0o755
            elif source.name == 'org.lumen.ScreenRecording.desktop':
                mode = 0o644
            yield source, Path(directory, source.name), mode
    for source in sorted((templates / 'kio-servicemenus').glob('*.desktop')):
        yield source, Path('kio/servicemenus', source.name), 0o755
    for name in ('lumen-calculator.desktop', 'lumen-screenshot.desktop', 'lumen-system.desktop', 'org.lumen.ScreenRecording.desktop'):
        yield templates / 'applications' / name, Path('kglobalaccel', name), 0o755
    pin = Path('plasma_icons/lumen.desktop')
    if (data_home() / pin).is_file():
        yield templates / 'applications/lumen.desktop', pin, 0o755
    if include_session:
        for name in ('org.lumen.Desktop.service', 'org.lumen.runner.service'):
            yield templates / 'dbus-1-services' / name, Path('dbus-1/services', name), 0o644
        name = 'lumen-runner.desktop'
        yield templates / 'krunner-dbusplugins' / name, Path('krunner/dbusplugins', name), 0o644
        name = 'lumen-krunner-runner.desktop'
        yield templates.parent / 'desktop' / name, Path('autostart', name), 0o644
        for name in ('lumen-search-ready.service', 'lumen-topbar.service'):
            relative = Path('systemd/user', name)
            yield templates.parent / 'system' / relative, relative, 0o644


def render_exec(binary):
    # Desktop entries decode string escapes first, then Exec quoting and field codes.
    if re.fullmatch(r'[\w./+-]+', binary):
        return binary
    quoted = re.sub(r'(["`$\\])', r'\\\1', binary)
    value = quoted.replace('\\', r'\\').replace('%', '%%')
    value = value.replace('\n', r'\n').replace('\t', r'\t').replace('\r', r'\r')
    return f'"{value}"'


def render_entry(source, relative, bindir):
    text = source.read_text()
    if relative.suffix == '.desktop':
        return re.sub(r'%INSTALL_BIN%/([\w-]+)', lambda m: render_exec(str(bindir / m[1])), text)
    # Service templates already quote the executable. Only systemd expands specifiers.
    path = str(bindir).replace('\\', '\\\\').replace('"', '\\"')
    if relative.parts[0] == 'systemd':
        path = path.replace('%', '%%')
    else:
        path = path.replace('$', '\\$').replace('`', '\\`')
    return text.replace('%INSTALL_BIN%', path)


def install_launchers(prefix, backup, include_session=False):
    entries = list(launcher_templates(include_session))
    pending = backup / 'desktop-launchers.pending'
    pending.mkdir()
    for _, relative, _ in entries:
        target = entry_base(relative) / relative
        saved = pending / relative
        saved.mkdir(parents=True)
        if target.is_symlink() or target.is_file():
            copy(target, saved / 'original')
        elif target.exists():
            raise ValueError(f'Expected launcher file: {target}')
    # An absent original is meaningful only once every entry has been captured.
    journal = backup / 'desktop-launchers'
    pending.rename(journal)
    for source, relative, mode in entries:
        target = entry_base(relative) / relative
        saved = journal / relative
        if relative.parts[0] == 'autostart' and not stock_runner_autostart(saved / 'original', prefix, source):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            staged = Path(tmp) / 'entry'
            staged.write_text(render_entry(source, relative, prefix / 'bin'))
            if mode is None and not target.is_symlink() and target.is_file():
                mode = stat.S_IMODE(target.stat().st_mode) & 0o777
            if mode is not None:
                staged.chmod(mode)
            if not same_launcher(target, saved / 'original'):
                raise OSError(f'Launcher changed during installation: {target}')
            shutil.copy2(staged, saved / 'installed')
            staged.replace(target)


def stock_runner_autostart(original, prefix, template):
    if original.is_symlink():
        return False
    if not original.exists():
        return True
    contents = original.read_bytes()
    if contents == template.read_bytes():
        return True
    # The old installer defaulted to ~/.local/share/opencode-lumen even with a
    # custom XDG_DATA_HOME. The later launcher migration also used the XDG path.
    for base in (prefix, Path.home() / '.local/share/opencode-lumen', data_home() / 'opencode-lumen'):
        command = os.fsencode(base / 'bin/lumen_krunner.py')
        if command in contents:
            normalized = contents.replace(command, b'%INSTALL_BIN%/lumen_krunner.py')
            if hashlib.sha256(normalized).hexdigest() == '6d2433b141e1bbba775ead6a9d814e733b7f5f66f71b8ebe68120d3da196dbaf':
                return True
    return False


def same_launcher(left, right):
    if left.is_symlink() or right.is_symlink():
        return left.is_symlink() and right.is_symlink() and left.readlink() == right.readlink()
    if not left.exists() or not right.exists():
        return not left.exists() and not right.exists()
    return (left.is_file() and right.is_file() and left.stat().st_mode == right.stat().st_mode
            and left.read_bytes() == right.read_bytes())


def restore_launcher(original, target):
    if original.exists() or original.is_symlink():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            staged = Path(tmp) / 'entry'
            copy(original, staged)
            staged.replace(target)
    else:
        target.unlink(missing_ok=True)


def snapshot(prefix, backup):
    backup.mkdir(mode=0o700)
    packages = backup / "plasma-packages"
    packages.mkdir()
    (packages / "includes-notificationhost").touch()
    (packages / "includes-jobs").touch()
    for name in ("clipboard", "jobs", "notificationhost"):
        copy(plasma_package(name), packages / name)
    scripts = backup / 'kwin-scripts'
    scripts.mkdir()
    copy(data_home() / 'kwin/scripts/lumen-window-placement', scripts / 'lumen-window-placement')
    for name in PAYLOAD:
        copy(prefix / name, backup / name)


def restore(prefix, backup):
    if not backup.is_dir():
        raise FileNotFoundError(backup)
    launchers = backup / 'desktop-launchers'
    if launchers.is_dir():
        for directory, pattern in (('applications', '*.desktop'), ('kglobalaccel', '*.desktop'),
                                   ('plasma_icons', '*.desktop'), ('kio/servicemenus', '*.desktop'),
                                   ('dbus-1/services', '*.service'), ('systemd/user', '*.service'),
                                   ('krunner/dbusplugins', '*.desktop'), ('autostart', '*.desktop')):
            for saved in (launchers / directory).glob(pattern):
                relative = Path(directory, saved.name)
                target = entry_base(relative) / relative
                installed = saved / 'installed'
                if installed.is_file() and same_launcher(target, installed):
                    restore_launcher(saved / 'original', target)
                elif installed.is_file() and not same_launcher(target, saved / 'original'):
                    print(f'Keeping independently changed launcher: {target}', file=sys.stderr)
    legacy = backup / 'recording-launchers'
    if legacy.is_dir():
        for directory in ('applications', 'kglobalaccel'):
            restore_launcher(legacy / directory, data_home() / directory / 'org.lumen.ScreenRecording.desktop')
    packages = backup / "plasma-packages"
    names = ["clipboard"]
    if (packages / "includes-jobs").exists(): names.append("jobs")
    if (packages / "includes-notificationhost").exists(): names.append("notificationhost")
    for name in names if packages.is_dir() else ():
        package = plasma_package(name)
        remove(package)
        if (packages / name).exists() or (packages / name).is_symlink():
            package.parent.mkdir(parents=True, exist_ok=True)
            copy(packages / name, package)
    scripts = backup / 'kwin-scripts'
    if scripts.is_dir():
        package = data_home() / 'kwin/scripts/lumen-window-placement'
        remove(package)
        saved = scripts / 'lumen-window-placement'
        if saved.exists() or saved.is_symlink():
            package.parent.mkdir(parents=True, exist_ok=True)
            copy(saved, package)
    for name in PAYLOAD:
        remove(prefix / name)
        copy(backup / name, prefix / name)
    (prefix / 'install.json.next').unlink(missing_ok=True)


if __name__ == '__main__':
    action, prefix, backup = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    if action == 'install-session-launchers':
        install_launchers(prefix, backup, include_session=True)
    else:
        {'snapshot': snapshot, 'restore': restore, 'install-launchers': install_launchers}[action](prefix, backup)
