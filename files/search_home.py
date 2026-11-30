"""Search overview using native tasks, app routes and desktop recent documents."""
import json
from pathlib import Path
import subprocess
import sys
from PySide6.QtCore import QObject, Property, Signal, Slot, QTimer, QProcess, QUrl
from PySide6.QtGui import QDesktopServices
from lumen_i18n import tr, worker_process


from recent_documents import recent_documents


def snapshot(include_recent=True):
    from lumen_panel import snapshot as task_snapshot
    result=task_snapshot(task_limit=40)
    return dict(tasks=result['active']+result['recent'],recent=recent_documents() if include_recent else [],error=result['error'])


class SearchHome(QObject):
    changed=Signal(); failed=Signal(str)
    def __init__(self,parent=None):
        super().__init__(parent);self._tasks=[];self._recent=[];self._error='';self.process=None
        self._recent_enabled = True
        self.timer=QTimer(self);self.timer.setInterval(5000);self.timer.timeout.connect(self.refresh)
        self.timeout=QTimer(self);self.timeout.setSingleShot(True);self.timeout.timeout.connect(self.cancel)
        from lumen_app_catalogue import catalogue
        rows={key:dict(id=key,title=title.removeprefix('Lumen '),icon='lumen-'+key) for key,title,detail,icon in catalogue()}
        self.all_apps = [value for key,value in rows.items() if key != 'lumen']; self.expanded_apps = False
        self._apps=[rows[key] for key in ('files','wissen','workbench','vault','inbox')]+[dict(id='apps',title=tr('Alle Apps'),icon='view-grid')]
    tasks=Property('QVariantList',lambda s:s._tasks,notify=changed)
    recent=Property('QVariantList',lambda s:s._recent,notify=changed)
    recentEnabled=Property(bool,lambda s:s._recent_enabled,notify=changed)
    apps=Property('QVariantList',lambda s:s._apps,notify=changed)

    @Slot()
    def show_all_apps(self):
        self.expanded_apps = True
        self._apps = self.all_apps + [dict(id='apps',title=tr('Weniger Apps'),icon='go-up')]
        self.changed.emit()

    status=Property(str,lambda s:tr('Übersicht nicht vollständig verfügbar') if s._error else tr('Bereit'),notify=changed)
    detail=Property(str,lambda s:s._error or tr('{0} aktive Aufträge',sum(t['status'] not in ('completed','cancelled','failed') for t in s._tasks)),notify=changed)

    @Slot()
    def start(self):self.refresh();self.timer.start()
    @Slot()
    def stop(self):self.timer.stop();self.cancel()
    def cancel(self):
        if self.process:self.process.kill()

    def set_recent_enabled(self, enabled):
        if enabled == self._recent_enabled: return
        self._recent_enabled = enabled
        self._recent = []
        self.changed.emit()
        if self.process:
            self.process.setProperty('sourcesChanged', True)
            self.cancel()
        elif self.timer.isActive(): self.refresh()

    def shutdown(self):
        self.timer.stop(); self.timeout.stop()
        proc, self.process = self.process, None
        if proc:
            # No result may schedule another refresh or delete this child while
            # its owner is synchronously stopping the last process.
            proc.finished.disconnect()
            proc.readyReadStandardOutput.disconnect()
            proc.errorOccurred.disconnect()
            proc.kill()
            proc.waitForFinished(1000)
    @Slot()
    def refresh(self):
        if self.process:return
        proc=worker_process(self);self.process=proc;buffer=bytearray()
        def read():
            buffer.extend(bytes(proc.readAllStandardOutput()))
            if len(buffer)>512000:proc.kill()
        def done(code=0,*_):
            if self.process is not proc:return
            read();self.timeout.stop();self.process=None
            if proc.property('sourcesChanged'):
                proc.deleteLater()
                if self.timer.isActive(): self.refresh()
                return
            try:
                if code:raise ValueError(tr('Übersicht konnte nicht aktualisiert werden.'))
                data=json.loads(buffer);self._tasks=data['tasks'];self._recent=data['recent'];self._error=data['error']
            except (ValueError,KeyError):self._error=tr('Übersicht konnte nicht aktualisiert werden.')
            self.changed.emit();proc.deleteLater()
        proc.readyReadStandardOutput.connect(read);proc.finished.connect(done)
        proc.errorOccurred.connect(lambda error:done(-1) if error==QProcess.FailedToStart else None)
        args = [str(Path(__file__).resolve()), '--snapshot']
        if not self._recent_enabled: args.append('--without-recent')
        proc.start(sys.executable,args);self.timeout.start(4000)

    @Slot(str)
    def launch_app(self,key):
        if key == 'apps':
            if not self.expanded_apps: self.show_all_apps()
            else:
                self.expanded_apps = False
                self._apps = [row for row in self.all_apps if row['id'] in ('files','wissen','workbench','vault','inbox')] + [dict(id='apps',title=tr('Alle Apps'),icon='view-grid')]
                self.changed.emit()
            return
        try:
            from lumen_apps import launch
            launch(key)
        except (OSError,ValueError) as e:self.failed.emit(str(e))
    @Slot(str)
    def open_task(self,key):
        if not any(t['id']==key for t in self._tasks):return
        self.launch_desktop(['--task',key])
    @Slot(str)
    def open_page(self,page):
        if page in ('tasks','system','files'):self.launch_desktop(['--page',page])
    def launch_desktop(self,args):
        try:
            from lumen_launch import executable
            subprocess.Popen([executable('lumen-agent-app'),*args],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        except OSError as e:self.failed.emit(str(e))
    @Slot(str)
    def dismiss(self,key):
        if not any(t['id']==key and t['status'] in ('completed','cancelled') for t in self._tasks):return
        try:
            from lumen_store import Store
            Store().dismiss_task(key);self.refresh()
        except (OSError,ValueError) as e:self.failed.emit(str(e))
    @Slot(str)
    def open_recent(self,path):
        if any(r['path']==path for r in self._recent):
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):self.failed.emit(tr('Datei konnte nicht geöffnet werden.'))


if __name__=='__main__':
    print(json.dumps(snapshot('--without-recent' not in sys.argv),ensure_ascii=False))
