"""Explicit product translations; documents and machine identifiers never pass here."""
from functools import lru_cache
import configparser
import json
import os
from pathlib import Path


def saved_language():
    # CalDAV runs in an isolated Python environment without Qt. The preference is
    # a plain string in QSettings' Linux INI file, shared with the native apps.
    try:
        from lumen_qt import QSettings
    except ImportError:
        config = configparser.ConfigParser(interpolation=None)
        root = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
        try:
            config.read(root / 'Lumen' / 'Assistant.conf', encoding='utf-8')
            return config.get('General', 'uiLanguage', fallback='system')
        except (OSError, configparser.Error):
            return 'system'
    return QSettings('Lumen', 'Assistant').value('uiLanguage', 'system')


def system_locale():
    """The system's language and territory, such as 'fr_CA'; 'en' when none is set."""
    try:
        from lumen_qt import QLocale
        name = QLocale.system().name()
    except ImportError:
        name = next((os.environ[key] for key in ('LC_ALL', 'LC_MESSAGES', 'LANG')
                     if os.environ.get(key)), '').split('.')[0]
    return name if name.lower() not in ('', 'c', 'posix') else 'en'


def person_language():
    """What the person speaks and reads ('de', 'fr', ...): Lumen's language setting, else the system's.
    Speech and text recognition know more languages than the interface."""
    selected = saved_language()
    return selected if selected in ('de', 'en') else system_locale().split('_')[0].lower()


def system_language():
    return 'de' if system_locale().split('_')[0].lower() == 'de' else 'en'


@lru_cache(maxsize=1)
def language():
    """Choose once per process; preferences apply on the next application launch."""
    selected = os.environ.get('LUMEN_LANGUAGE')
    if selected not in ('de', 'en'):
        selected = saved_language()
    if selected in ('de', 'en'):
        return selected
    return system_language()


@lru_cache(maxsize=1)
def catalog():
    result = {}
    for path in sorted(Path(__file__).with_name('translations').joinpath('en').glob('*.json')):
        try:
            values = json.loads(path.read_text(encoding='utf-8'))
            result.update({key: value for key, value in values.items()
                           if isinstance(key, str) and isinstance(value, str) and value})
        except (OSError, ValueError, AttributeError):
            # An incomplete installation must still show the original readable text.
            continue
    return result


def tr(source, *args, **values):
    """Translate an authored template, then insert untouched runtime values."""
    translated = catalog().get(source, source) if language() == 'en' else source
    if not args and not values:
        return translated
    try:
        return translated.format(*args, **values)
    except (ValueError, IndexError, KeyError):
        return source.format(*args, **values)


# ONNX Runtime (Piper and Qwen speech) otherwise writes a device identifier and an upload queue to
# ~/.cache/Microsoft/DeveloperTools/.onnxruntime, even with telemetry switched off in code.
NO_TELEMETRY = {'ORT_DISABLE_TELEMETRY': '1'}


def worker_environment(**values):
    """Keep job output in its window's language without changing the global env."""
    return dict(os.environ, LUMEN_LANGUAGE=language(), **NO_TELEMETRY, **values)


def worker_process(parent):
    from lumen_qt import QProcess, QProcessEnvironment
    process = QProcess(parent)
    environment = QProcessEnvironment.systemEnvironment()
    environment.insert('LUMEN_LANGUAGE', language())
    for name, value in NO_TELEMETRY.items():
        environment.insert(name, value)
    process.setProcessEnvironment(environment)
    return process


def install(app):
    """Use the same language for Qt's standard buttons and dialogs."""
    from lumen_qt import QLibraryInfo, QLocale, QTranslator
    selected = language()
    app.setProperty('lumenLanguage', selected)
    locale = QLocale.system()
    if (locale.language() == QLocale.German) != (selected == 'de'):
        locale = QLocale('de_DE' if selected == 'de' else 'en_US')
    QLocale.setDefault(locale)
    translator = QTranslator(app)
    if selected == 'de':
        translator.load('qtbase_de', QLibraryInfo.path(QLibraryInfo.TranslationsPath))
        app.installTranslator(translator)
    app.translator = translator
