"""Replace only Lumen's upper panels and keep a single history host."""
from pathlib import Path
import unittest
from PySide6.QtCore import QCoreApplication
from PySide6.QtQml import QJSEngine


class TopbarLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QCoreApplication.instance() or QCoreApplication([])

    def test_replacement_is_idempotent_and_preserves_dock_and_other_panels(self):
        engine=QJSEngine()
        result=engine.evaluate('''
var all=[{id:98,location:"top",widgets:()=>[{type:"org.lumen.system"}]},
{id:121,location:"bottom",widgets:()=>[{type:"org.kde.plasma.icontasks"}]},
{id:99,location:"top",widgets:()=>[{type:"org.kde.plasma.digitalclock"}]}];
all.forEach(p=>p.remove=()=>all=all.filter(row=>row!==p));
var widgets=[],next=1;
var desktop={screen:0,widgets:()=>widgets,addWidget:type=>{var w={type:type,id:next++};widgets.push(w);return w;}};
var desktops=()=>[desktop],panels=()=>all,knownWidgetTypes=["org.lumen.notificationhost"];
'''+(Path(__file__).parents[1]/'desktop/topbar.js').read_text()+'''
var first=installLumenNotificationHost(),removed=removeLumenTopPanels();
var second=installLumenNotificationHost(),again=removeLumenTopPanels();
JSON.stringify({same:first===second,hosts:widgets.length,removed:removed,again:again,panels:all.map(p=>p.id)});
''')
        self.assertFalse(result.isError(),result.toString())
        import json
        self.assertEqual(json.loads(result.toString()),dict(same=True,hosts=1,removed=[98],again=[],panels=[121,99]))


class DesktopLayoutTest(unittest.TestCase):
    PLASMA = """
var widgetId=100,nextId=10,printed=[],fail=false;
function make(id,screen,location,types){var config={},p={id:id,screen:screen,location:location,
widgets:()=>types.map(t=>({type:t})),currentConfigGroup:[],
writeConfig:(k,v)=>config[k]=v,readConfig:(k,d)=>k in config?config[k]:d,
addWidget:t=>{if(fail)return null;types.push(t);return {currentConfigGroup:[],writeConfig:()=>{},reloadConfig:()=>{},id:widgetId++};},
remove:()=>all=all.filter(row=>row!==p)};return p;}
var all=[make(1,0,"bottom",["org.kde.plasma.kickoff","org.kde.plasma.icontasks","org.kde.plasma.systemtray"]),
         make(2,0,"left",["org.kde.plasma.icontasks"]),make(3,-1,"bottom",["org.kde.plasma.icontasks"])];
function Panel(){var p=make(nextId++,0,"top",[]);all.push(p);return p;}
var panels=()=>all.slice(),panelById=id=>all.find(p=>p.id===id),screenCount=1,screenGeometry=()=>({width:1280});
var host=[],desktop={screen:0,widgets:()=>host,addWidget:t=>{var w={type:t,id:widgetId++};host.push(w);return w;},writeConfig:()=>{}};
var desktops=()=>[desktop],print=v=>printed.push(v),options={wallpaper:""},hasBattery=false,keyboards="";
var ConfigFile=()=>({readEntry:()=>keyboards});
var knownWidgetTypes=["org.kde.plasma.icontasks","org.kde.plasma.pager","org.lumen.notificationhost"];
"""

    @classmethod
    def setUpClass(cls):
        cls.app=QCoreApplication.instance() or QCoreApplication([])

    def script(self):
        folder=Path(__file__).parents[1]/'desktop'
        return (folder/'topbar.js').read_text()+'\n'+(folder/'layout.js').read_text()

    def state(self,engine):
        import json
        return json.loads(engine.evaluate('JSON.stringify(all.map(p=>[p.id,p.screen,p.location]))').toString())

    def test_setup_replaces_the_panels_that_were_there_and_keeps_its_own(self):
        engine=QJSEngine();engine.evaluate(self.PLASMA)
        for _ in range(2):
            result=engine.evaluate(self.script());self.assertFalse(result.isError(),result.toString())
            # Lumen's dock; a panel of a screen that is not connected is not touched.
            self.assertEqual(self.state(engine),[[3,-1,'bottom'],[10,0,'bottom']])

    def dock(self,engine):
        import json
        return json.loads(engine.evaluate('JSON.stringify(panelById(10).widgets().map(w=>w.type.split(".").pop()))').toString())

    def test_the_switcher_for_virtual_desktops_sits_inside_the_dock(self):
        # Under Wayland Plasma centres a centred panel whatever its offset, so a second one covers the dock.
        engine=QJSEngine();engine.evaluate(self.PLASMA)
        result=engine.evaluate(self.script());self.assertFalse(result.isError(),result.toString())
        self.assertEqual(self.dock(engine),['icontasks','pager'])

    def test_the_dock_keeps_the_battery_and_keyboard_layout_the_replaced_panel_showed(self):
        known='knownWidgetTypes.push("org.kde.plasma.battery","org.kde.plasma.keyboardlayout");'
        two='keyboards="us,de";'
        for setup,extra in ((known+two+'hasBattery=true;',['keyboardlayout','battery']),(known+'keyboards="us";',[]),
                            (known+'hasBattery=true;',['battery']),
                            (two+'hasBattery=true;',[])):  # a Plasma without these parts is still set up
            engine=QJSEngine();engine.evaluate(self.PLASMA+setup)
            result=engine.evaluate(self.script());self.assertFalse(result.isError(),result.toString())
            self.assertEqual(self.dock(engine),['icontasks','pager',*extra],setup)

    def test_a_dock_that_cannot_be_built_leaves_the_panels_that_were_there(self):
        engine=QJSEngine();engine.evaluate(self.PLASMA+'fail=true;')
        self.assertTrue(engine.evaluate(self.script()).isError())
        self.assertEqual([row[0] for row in self.state(engine)],[1,2,3])


class TopbarCodeRetirementTest(unittest.TestCase):
    def test_restore_from_the_text_console_brings_the_panels_and_shortcuts_back(self):
        import io,os,tempfile,json
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from types import SimpleNamespace
        import lumen_desktop_setup as setup
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);config=root/'config';config.mkdir();state=root/'state';backup=state/'lumen/settings-backups/desktop-1';backup.mkdir(parents=True)
            names=['plasma-org.kde.plasma.desktop-appletsrc','plasmarc','kwinrc','kglobalshortcutsrc']
            for name in names:
                (backup/name).write_text('before '+name);(config/name).write_text('lumen '+name)
            (backup/'missing.json').write_text(json.dumps(['Lumen/Assistant.conf']))
            (backup/'launch-shortcuts.json').write_text(json.dumps({'actions':[],'meta':''}))
            (backup/'display-switch.json').write_text(json.dumps({'keys':[1]}))
            # After signing out neither Plasma nor the window manager's shortcut service answers.
            gone=RuntimeError('unavailable')
            with patch.dict(os.environ,XDG_CONFIG_HOME=str(config),XDG_STATE_HOME=str(state),XDG_DATA_HOME=str(root/'data')),\
                 patch.object(setup.subprocess,'run',return_value=SimpleNamespace(returncode=1)),\
                 patch.object(setup,'launch_shortcuts',side_effect=gone),patch('desktop_settings.restore_launch_shortcuts',side_effect=gone),\
                 redirect_stdout(io.StringIO()):
                setup.restore(str(backup))
                self.assertEqual([(config/name).read_text() for name in names],['before '+name for name in names])
                (backup/'kglobalshortcutsrc').unlink();(config/'kglobalshortcutsrc').write_text('kept')
                setup.restore(str(backup))  # a backup made before the shortcuts were saved
                self.assertEqual((config/'kglobalshortcutsrc').read_text(),'kept')

    def test_a_refused_restore_has_handed_nothing_back(self):
        import os,tempfile,json
        from unittest.mock import patch
        from types import SimpleNamespace
        import lumen_desktop_setup as setup
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);data=root/'data';backup=root/'backup';backup.mkdir()
            (backup/'missing.json').write_text('[]')
            (backup/'launch-shortcuts.json').write_text(json.dumps({'actions':[],'meta':''}))
            (backup/'display-switch.json').write_text(json.dumps({'keys':[1]}))
            conflict=data/'plasma/plasmoids/org.lumen.agent'
            def refused(plasma):
                run=lambda command,**_:SimpleNamespace(returncode=0 if command[1]=='org.kde.kglobalaccel' else int(not plasma))
                with patch.dict(os.environ,XDG_DATA_HOME=str(data),XDG_CONFIG_HOME=str(root/'config'),XDG_STATE_HOME=str(root/'state')),\
                     patch.object(setup.subprocess,'run',side_effect=run),patch.object(setup,'launch_shortcuts') as keys,\
                     patch('desktop_settings.restore_launch_shortcuts') as launchers,self.assertRaises(ValueError):
                    setup.restore(str(backup))
                keys.assert_not_called();launchers.assert_not_called()
                self.assertTrue((backup/'display-switch.json').is_file())
            with self.subTest('still signed in'): refused(plasma=True)
            (backup/'retired-code/org.lumen.agent').mkdir(parents=True);conflict.mkdir(parents=True)
            with self.subTest('a retired package is back'): refused(plasma=False)

    def test_the_setup_saves_what_it_changes_and_an_older_backup_leaves_the_rest(self):
        import io,os,tempfile,json,shlex
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from types import SimpleNamespace
        import lumen_desktop_setup as setup
        names=['plasma-org.kde.plasma.desktop-appletsrc','plasmashellrc','plasmarc','kwinrc']
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);config=root/'config';config.mkdir();state=root/'state'
            for name in names: (config/name).write_text('before '+name)
            with patch.dict(os.environ,XDG_CONFIG_HOME=str(config),XDG_STATE_HOME=str(state),XDG_DATA_HOME=str(root/'data')),\
                 patch.object(setup.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='disabled')),\
                 redirect_stdout(io.StringIO()):
                # The setup stops right after its backup, then everything it would have changed changes.
                commands=[]
                with patch('desktop_settings.run',return_value='[0]'),\
                     patch.object(setup,'install_resources',side_effect=RuntimeError('stop')),self.assertRaises(RuntimeError):
                    setup.configure_desktop('glass',commands.append)
                backup,=(state/'lumen/settings-backups').glob('desktop-*')
                # The way back is a whole line for a text console, also where the starter is not on the search path.
                starter,option,folder=shlex.split(commands[0])
                self.assertTrue(os.path.isabs(starter) and os.access(starter,os.X_OK),starter)
                self.assertEqual((Path(starter).name,option,folder),('lumen-desktop-setup','--restore',str(backup)))
                for name in names: (config/name).write_text('lumen '+name)
                setup.restore(str(backup))
                self.assertEqual([(config/name).read_text() for name in names],['before '+name for name in names])
                # A backup of an older version knows nothing of the panels' sizes: that file stays as it is.
                (backup/'plasmashellrc').unlink()
                for name in names: (config/name).write_text('lumen '+name)
                setup.restore(str(backup))
                self.assertEqual([(config/name).read_text() for name in names],
                                 ['lumen '+name if name=='plasmashellrc' else 'before '+name for name in names])
                # Anything else that is missing is a damaged backup and still says so.
                (backup/'kwinrc').unlink()
                with self.assertRaises(FileNotFoundError): setup.restore(str(backup))

    def test_backup_and_restore_preserve_other_packages_and_symlink_targets(self):
        import os,tempfile,json
        from unittest.mock import patch
        from types import SimpleNamespace
        import lumen_desktop_setup as setup
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);data=root/'data';art=root/'art';art.mkdir();backup=root/'backup';backup.mkdir()
            plugins=data/'plasma/plasmoids';plugins.mkdir(parents=True)
            legacy=plugins/'org.lumen.islands';legacy.mkdir();(legacy/'metadata.json').write_text('old code')
            other=plugins/'org.kde.example';other.mkdir();(other/'metadata.json').write_text('preserve')
            target=root/'user-material';target.mkdir();(target/'photo').write_text('preserve data')
            (plugins/'org.lumen.agent').symlink_to(target,target_is_directory=True)
            (art/'appmenu.js').write_text('old integration')
            names=['plasma-org.kde.plasma.desktop-appletsrc','plasmarc','kwinrc','Lumen/Assistant.conf']
            (backup/'missing.json').write_text(json.dumps(names))
            shortcut_state={'actions':[], 'meta':''}
            (backup/'launch-shortcuts.json').write_text(json.dumps(shortcut_state))
            with patch.dict(os.environ,XDG_DATA_HOME=str(data),XDG_CONFIG_HOME=str(root/'config')),patch.object(setup,'ARTWORK',art),patch.object(setup.subprocess,'run',side_effect=lambda command,**_:SimpleNamespace(returncode=int(command[1]!='org.kde.kglobalaccel'))):
                setup.retire_topbar_code(backup)
                self.assertFalse(legacy.exists());self.assertTrue((backup/'retired-code/org.lumen.agent').is_symlink())
                with patch('desktop_settings.restore_launch_shortcuts') as restore_keys:
                    setup.restore(backup)
                    restore_keys.assert_called_once_with(shortcut_state)
            self.assertEqual((legacy/'metadata.json').read_text(),'old code')
            self.assertEqual((other/'metadata.json').read_text(),'preserve')
            self.assertEqual((target/'photo').read_text(),'preserve data')
            self.assertTrue((plugins/'org.lumen.agent').is_symlink())


class BarSurfaceTest(unittest.TestCase):
    def test_the_bar_is_a_dock_so_the_window_keys_leave_it(self):
        # KWin takes the window type from the layer scope; with any other scope Alt+F4 removes the bar.
        main=(Path(__file__).parents[1]/'native/topbar/main.cpp').read_text()
        self.assertIn('layer->setScope("dock")',main)


if __name__=='__main__':unittest.main()
