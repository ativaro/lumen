"""Explicit user-selected files for the shared Server apps."""
from pathlib import Path
import os
import stat

from lumen_file_picker import choose_local_files, choose_local_path
from PySide6.QtWidgets import QInputDialog, QMessageBox
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEnginePermission
from interop_dialogs import run_job
from desktop_design import ask_permission
from lumen_i18n import tr
from lumen_qt import is_deleted


def context(window):
    return (window.page,window.profile,window.session,window._generation,window.session._generation)


def current(window, proof):
    page,profile,session,generation,session_generation=proof
    return bool(not is_deleted(window) and not window._disposed and not window._closing
        and window._live and window._loaded and window._binding.app in ('audio','code','vault','inbox','photos','chat')
        and page is window.page and profile is window.profile and profile is window._bound_profile
        and session is window.session and session.binding==window._binding
        and generation==window._generation and session_generation==session._generation
        and not is_deleted(page) and not is_deleted(profile) and window.view.page() is page and page.profile() is profile
        and session.usable and window._cookie_valid() and window._pilot_current())


def fresh(window, proof):
    if not current(window,proof):return False
    def check(job):
        job.check()
        okay=proof[2].check()
        job.check()
        return okay
    return run_job(window,window._app_title+' · '+tr('Gerätefreigabe wird geprüft …'),check) is True and current(window,proof)


def held(window, proof):
    """Chat's page stays while the Server is silent, and what she picks only waits in it: nothing is asked of the Server
    then, and window, page and pairing only have to be hers still, however often the session is read meanwhile."""
    page,profile,session,*_=proof
    return bool(not is_deleted(window) and window._binding.app=='chat' and not window._disposed and not window._closing
        and (window._away or window._live and session.missed and not session.answered)
        and page is window.page and profile is window.profile and session is window.session and session.can_renew
        and session.binding==window._binding and window._pilot_current() and not window._disconnected())


def choose(window, mode):
    if window._binding.app not in ('audio','vault','inbox','photos','chat'):return []
    audio=window._binding.app=='audio'
    inbox=window._binding.app=='inbox'
    photos=window._binding.app=='photos'
    chat=window._binding.app=='chat'
    multiple=mode==QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple
    if mode!=QWebEnginePage.FileSelectionMode.FileSelectOpen and not ((inbox or photos or chat) and multiple):return []
    proof=context(window)
    if not (current(window,proof) or held(window,proof)):return []
    if audio:
        path=choose_local_path(window,tr('Aufnahme für Lumen Audio Studio auswählen'),'',tr('Audio (*.wav *.mp3 *.ogg *.m4a *.flac *.webm)'))
    elif inbox or photos or chat:
        if multiple:
            paths=choose_local_files(window,tr('Lumen Photos · Fotos oder Videos auswählen') if photos else tr('Lumen Chat & Meet · Anhänge auswählen') if chat else tr('Lumen Inbox · Anhänge auswählen'),'')
        else:
            path=choose_local_path(window,tr('Lumen Photos · Foto oder Video auswählen') if photos else tr('Lumen Chat & Meet · Anhang auswählen') if chat else tr('Lumen Inbox · Anhang auswählen'),'')
            paths=[path] if path else []
        if chat:proof=context(window)  # while she chose, the connection may have gone or come back
        if not paths or not (fresh(window,proof) or held(window,proof)):return []
        try:
            if any(not stat.S_ISREG(Path(value).lstat().st_mode) for value in paths):raise ValueError
            return paths if current(window,proof) or held(window,proof) else []
        except (OSError,ValueError):
            QMessageBox.warning(window,window._app_title,tr('Bitte reguläre Dateien auswählen.'))
            return []
    else:
        path=choose_local_path(window,tr('Lumen Vault · Schlüsseldatei auswählen'),'')
    if not path or not fresh(window,proof):return []
    try:
        value=Path(path);info=value.lstat()
        if not stat.S_ISREG(info.st_mode) or (not inbox and info.st_size>(64*1024**2 if audio else 1024**2)):raise ValueError
        if audio and (not info.st_size or value.suffix.lower() not in ('.wav','.mp3','.ogg','.m4a','.flac','.webm')):raise ValueError
        return [path] if current(window,proof) else []
    except (OSError,ValueError):
        QMessageBox.warning(window,window._app_title,tr('Die Auswahl ist nicht geeignet. Bitte unterstützte Dateien innerhalb der Größenbegrenzung auswählen.'))
        return []


def permission(window, request):
    """For the own page of Chat & Meet the microphone, the camera and the screen picked in `share`, without a further
    question, as on the iPhone. For the own page of Audio Studio the microphone, after a question. Nothing else."""
    proof=context(window);app=window._binding.app
    types=QWebEnginePermission.PermissionType;microphone=types.MediaAudioCapture
    wanted=((microphone,) if app=='audio' else (microphone,types.MediaVideoCapture,types.MediaAudioVideoCapture,
            types.DesktopVideoCapture,types.DesktopAudioVideoCapture) if app=='chat' else ())
    kind=request.permissionType() if request.isValid() else None
    if (kind not in wanted or request.origin().toString().rstrip('/')!=window._binding.origin
            or not current(window,proof)):
        request.deny();return
    # The window loads no subframe (BoundPage.acceptNavigationRequest), so it is the main page that asks.
    if app=='chat' or (ask_permission(window,tr('Lumen Audio Studio'),
            tr('Mikrofon für diese Aufnahme verwenden? Die Aufnahme wird erst durch „Speichern“ hochgeladen.'))
            and request.isValid() and fresh(window,proof)):
        from topbar_context import install_audio
        install_audio(window)
        request.grant()
        if app=='chat':
            window._granted.append(request)
            if kind!=microphone:window._meeting=True
    else:request.deny()


def share(window, request):
    """A meeting of Chat & Meet asks to show the screen: nothing is shared but what the person picks here. Under
    Wayland the desktop asks with its own dialog as well."""
    proof=context(window)
    sources=[]
    for model,select in ((request.screensModel(),request.selectScreen),(request.windowsModel(),request.selectWindow)):
        for row in range(model.rowCount()):
            index=model.index(row,0);name=str(model.data(index) or tr('Bildschirm'))
            while name in [known for known,*_ in sources]:name+=' ·'
            sources.append((name,select,index))
    if not sources or not current(window,proof):request.cancel();return
    dialog=QInputDialog(window)
    dialog.setWindowTitle(window._app_title);dialog.setLabelText(tr('Was sollen die anderen sehen?'))
    dialog.setOption(QInputDialog.InputDialogOption.UseListViewForComboBoxItems)
    dialog.setComboBoxItems([name for name,*_ in sources])
    dialog.setOkButtonText(tr('Teilen'));dialog.setCancelButtonText(tr('Abbrechen'))
    if dialog.exec() and current(window,proof):
        for name,select,index in sources:
            if name==dialog.textValue():select(index);break
    else:request.cancel()
    dialog.deleteLater()
