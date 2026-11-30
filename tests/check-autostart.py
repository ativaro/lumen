"""Verify lumen-autostart on real desktop entries under an isolated XDG profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper):
    apps = Path(os.environ['XDG_DATA_HOME']) / 'applications'
    local = Path(os.environ['XDG_CONFIG_HOME']) / 'autostart'
    system = Path(os.environ['XDG_CONFIG_DIRS']) / 'autostart'
    for root in (apps, local, system):
        root.mkdir(parents=True)
    app_id = 'org.lumen.fixture.desktop'
    app = apps / app_id
    original = '[Desktop Entry]\nType=Application\nName=Example\nName[de]=Beispiel\nExec=/bin/true\nIcon=application-x-desktop\n'
    app.write_text(original)
    hidden_id = 'org.lumen.shortcut-hidden.desktop'
    unavailable_id = 'org.lumen.shortcut-unavailable.desktop'
    dbus_only_id = 'org.lumen.ShortcutTest.desktop'
    (apps / hidden_id).write_text(original + 'NoDisplay=true\n')
    (apps / unavailable_id).write_text(original + 'TryExec=/lumen-qa/missing-program\n')
    (apps / dbus_only_id).write_text(original.replace('Exec=/bin/true', 'DBusActivatable=true'))
    system_id = 'system-example.desktop'
    (system/system_id).write_text(original)
    subprocess.run(['kbuildsycoca6'],check=True)

    def run(*args):
        return json.loads(subprocess.check_output([helper,*args],timeout=6))
    def row(id):
        return next(e for e in run('--list')['entries'] if e['id']==id)
    def change(action,id):
        return run('--'+action,id,row(id)['token'])
    def choose():
        return next(a for a in run('--apps')['apps'] if a['id']==app_id)
    assert not (local/system_id).exists()
    assert row(system_id)['enabled']
    assert change('disable',system_id)=={'saved':True}
    assert not row(system_id)['enabled'] and (system/system_id).read_text()==original
    assert change('enable',system_id)=={'saved':True}
    assert not (local/system_id).exists()
    (local/system_id).write_text('[Desktop Entry]\nHidden=true\n')
    assert change('enable',system_id)=={'saved':True}
    app_choice=choose()
    assert run('--add',app_id,app_choice['token'])=={'saved':True}
    # Login and keyboard launchers are independent. Choosing an app that already
    # starts at login must still resolve the original installed desktop entry.
    shortcut_ids = {entry['id'] for entry in run('--shortcut-applications')['apps']}
    assert app_id in shortcut_ids
    assert not {hidden_id, unavailable_id, dbus_only_id} & shortcut_ids
    assert run('--shortcut-application', app_id)['id'] == app_id
    for invalid in (hidden_id, unavailable_id, dbus_only_id, str(app), '../' + app_id):
        assert run('--shortcut-application', invalid) == {'error': 'missing'}
    assert app.read_text() == original
    file=local/app_id
    assert file.is_symlink() and file.resolve()==app
    assert run('--add',app_id,app_choice['token'])=={'error':'changed'}
    before=row(app_id)
    app.write_text(original+'Comment=Updated package\n')
    assert run('--disable',app_id,before['token'])=={'error':'changed'}
    assert change('disable',app_id)=={'saved':True}
    assert not file.is_symlink() and not row(app_id)['enabled']
    app.write_text(original+'Comment=Updated while off\n')
    assert change('enable',app_id)=={'saved':True} and file.is_symlink()
    assert app.read_text().endswith('Comment=Updated while off\n')
    assert change('remove',app_id)=={'saved':True} and app.is_file()
    # Preserve the literal target of user-owned relative links and catch aliases.
    alias = local/'alias.desktop'
    target = os.path.relpath(app,local)
    current_token = choose()['token']
    alias.symlink_to(target)
    assert app_id not in [a['id'] for a in run('--apps')['apps']]
    assert run('--add',app_id,current_token)=={'error':'changed'}
    assert change('disable',alias.name)=={'saved':True}
    assert change('enable',alias.name)=={'saved':True}
    assert os.readlink(alias)==target
    user=local/'local.desktop'
    user.write_text(original+'[Desktop Action Example]\nName=Action\nExec=/bin/true\n')
    assert change('disable',user.name)=={'saved':True}
    assert change('enable',user.name)=={'saved':True}
    assert 'Name[de]=Beispiel' in user.read_text() and '[Desktop Action Example]' in user.read_text()
    for key,extra,reason in [('absent','TryExec=/lumen-qa/absent','unavailable'),('other','OnlyShowIn=Other;','other-desktop'),('skip','X-systemd-skip=true','session')]:
        path=system/(key+'.desktop')
        path.write_text(original+extra+'\n')
        info=row(path.name)
        assert info['reason']==reason and not info['canToggle']
        assert change('disable',path.name)=={'error':'write'}
    (system/'conditional.desktop').write_text(original+'X-KDE-autostart-condition=example:General:key:true\n')
    assert row('conditional.desktop')['conditional']
    os.mkfifo(local/'pipe.desktop')
    (local/'broken.desktop').symlink_to('missing.desktop')
    assert not row('broken.desktop')['canToggle']
    assert not row('pipe.desktop')['canRemove']
    assert run('--add','../example.desktop','anything')=={'error':'invalid'}
    assert (system/system_id).read_text()==original
    print('PASS system masks, installed app add and remove, relative links, updated package, stale writes, conditional/missing entries, unrelated metadata and special files')


if __name__=='__main__':
    helper=str(Path(sys.argv[1]).resolve(strict=True))
    if sys.argv[2:]==['--private']:
        check(helper)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            runtime=root/'runtime'
            runtime.mkdir(mode=0o700)
            env=dict(os.environ,HOME=tmp,XDG_CONFIG_HOME=str(root/'config'),XDG_CONFIG_DIRS=str(root/'system'),
                     XDG_DATA_HOME=str(root/'data'),XDG_CACHE_HOME=str(root/'cache'),XDG_STATE_HOME=str(root/'state'),
                     XDG_RUNTIME_DIR=str(runtime),XDG_CURRENT_DESKTOP='KDE')
            subprocess.run(['dbus-run-session','--',sys.executable,__file__,helper,'--private'],env=env,check=True)
