"""Local OCR and private image-description cache, shared with document tools."""
from lumen_i18n import person_language, system_locale, tr
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from lumen_store import state_path


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def cache_path(path):
    folder = state_path() / 'content-cache'; folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder / (hashlib.sha256(str(path).encode()).hexdigest() + '.json')


def cached(path, signature):
    try:
        value = json.loads(cache_path(path).read_text())
        return value if value.get('stamp') == signature else {}
    except (OSError, ValueError): return {}


def save_cache(path, signature, **values):
    value = cached(path, signature); value.update(stamp=signature, **values)
    target = cache_path(path)
    with tempfile.NamedTemporaryFile(dir=target.parent, mode='w', delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream); stream.flush(); os.fsync(stream.fileno()); os.replace(temp, target)
        finally: temp.unlink(missing_ok=True)


def tesseract_code():
    """Tesseract's name for the person's language: ISO 639-2/T, apart from the few it spells its own way."""
    from lumen_qt import QLocale
    language = person_language()
    if language == 'zh':
        return 'chi_tra' if system_locale().split('_')[-1] in ('TW', 'HK', 'MO') else 'chi_sim'
    code = QLocale.languageToCode(QLocale(language).language(), QLocale.LanguageCodeType.ISO639Part2T)
    return {'nob': 'nor', 'nno': 'nor', 'kur': 'kmr'}.get(code, code) or 'eng'


def _installed():
    result = subprocess.run(['tesseract', '--list-langs'], capture_output=True, text=True, timeout=10, check=True)
    return (result.stdout + result.stderr).splitlines()


@lru_cache(maxsize=None)
def pack_exists(code):
    """False only when pacman knows Tesseract's data and has none for this code."""
    try:
        names = subprocess.run(['pacman', '-Ssq', f'^tesseract-data-({code}|eng)$'],
                               capture_output=True, text=True, timeout=30).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return True
    return 'tesseract-data-' + code in names or 'tesseract-data-eng' not in names


def _pack_note(code):
    if not pack_exists(code): return tr('Für deine Sprache gibt es keine Texterkennung.')
    return tr('Für deine Sprache fehlt die Texterkennung. Installiere dafür das Paket {0}.', 'tesseract-data-' + code)


def missing_language():
    """Says so when the person's language cannot be read; '' otherwise, and without Tesseract at all."""
    try:
        available = _installed()
    except (OSError, subprocess.SubprocessError):
        return ''
    code = tesseract_code()
    return '' if code in available else _pack_note(code)


def languages():
    """Her language, what else is installed and English last. Tesseract prefers the first: with English ahead of
    German, German scans lose their umlauts."""
    available = _installed()
    code = tesseract_code()
    own = [code] if code != 'eng' and code in available else []
    more = sorted(name for name in set(available) - {code, 'eng', 'osd', 'equ'} if re.fullmatch(r'\w+', name))
    # every further language slows reading and a whole collection (the package group) would not finish
    # in time; beyond four more it is not her choice of languages. Raise the number if someone reads more.
    selected = own + (more if len(more) <= 4 else []) + (['eng'] if 'eng' in available else [])
    if not selected: raise ValueError(_pack_note(code if pack_exists(code) else 'eng'))
    return '+'.join(selected)


def reading_languages():
    """What would read now; '' when nothing can, so that what was read before stays."""
    try: return languages()
    except (OSError, ValueError, subprocess.SubprocessError): return ''


def image_text(path, language=None):
    result = subprocess.run(['tesseract', str(path), 'stdout', '-l', language or languages()],
                            capture_output=True, timeout=60, check=True)
    return result.stdout[:1024 * 1024].decode(errors='replace')


def visual_content(path, directory_fd=None, text='', ocr=False, thumbnail_dir=None, plan=None):
    from PIL import Image, ImageOps
    path = Path(path)
    fd = os.open(path.name if directory_fd is not None else path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, 'rb') as source:
        import stat
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 128 * 1024 * 1024:
            return text, True, None
        signature = stamp(info); cache = cached(path, signature); partial = False; thumbnail = None
        used = reading_languages() if ocr else ''
        # Read again only when a language has joined: fewer or reordered ones must not replace a fuller reading.
        # An entry without the field is from 278, which read German and English. The document core does the same.
        joined = used and not set(used.split('+')) <= set(cache.get('languages', 'deu+eng').split('+'))
        if ocr and ('ocr' not in cache or joined):
            with tempfile.TemporaryDirectory(prefix='lumen-ocr-') as tmp:
                if path.suffix.lower() == '.pdf':
                    import json, subprocess
                    from lumen_office import pdf_tool
                    # An inherited descriptor pins the checked file, even if its path changes.
                    pinned=f'/proc/self/fd/{source.fileno()}'
                    def tool(*arguments):
                        try:return subprocess.run(pdf_tool(*arguments),capture_output=True,stdin=subprocess.DEVNULL,pass_fds=(source.fileno(),),timeout=120,check=True).stdout
                        except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as error:raise ValueError(tr('OCR-Vorschau konnte nicht gespeichert werden.')) from error
                    # Cache the complete reading for search, independently of the caller's plan.
                    full = json.loads(tool('text', pinned, '--ocr-plan'))
                    if plan is None: plan = full
                    count=full['pages'];pages=full['text'].split('\f')
                    if pages and not pages[-1].strip():pages.pop()
                    pages=(pages+['']*count)[:count];partial=len(pages)>80
                    # bounded per-file OCR; split larger scans to search all pages.
                    for index in full['ocr']:
                        if index >= 80: break
                        target=Path(tmp)/'page.png';tool('render',pinned,'--page',str(index),'--scale-to','2200','--output',str(target),'--for-ocr')
                        pages[index]=image_text(target, used).replace('\f', '')
                    cache['ocr'] = '\f'.join(pages)
                else:
                    image = ImageOps.exif_transpose(Image.open(source)); image.thumbnail((3000, 3000))
                    image.convert('RGB').save(Path(tmp) / 'image.png')
                    cache['ocr'] = image_text(Path(tmp) / 'image.png', used)
                cache['partial'] = partial; cache['languages'] = used
        if thumbnail_dir and 'caption' not in cache and path.suffix.lower() != '.pdf':
            source.seek(0)
            image = ImageOps.exif_transpose(Image.open(source)); image.thumbnail((1400, 1400))
            thumbnail = str(Path(thumbnail_dir) / (hashlib.sha256(str(path).encode()).hexdigest() + '.jpg'))
            image.convert('RGB').save(thumbnail, quality=85)
        current = os.stat(path.name if directory_fd is not None else path, dir_fd=directory_fd, follow_symlinks=False)
        if signature != stamp(current) or signature != stamp(os.fstat(source.fileno())):
            raise ValueError(tr('Datei während der Inhaltssuche verändert.'))
        if cache: save_cache(path, signature, **{k: v for k, v in cache.items() if k != 'stamp'})
        content = cache.get('ocr', text)
        if plan:
            # Use only the recognised pages from the cache. The reader supplies the rest.
            pages, current = content.split('\f'), plan['text'].split('\f')
            for index in set(range(min(len(pages), plan['pages'], len(current)))).difference(plan['ocr']):
                pages[index] = current[index]
            for index in plan['keep']:
                if index < len(pages) and not pages[index].endswith(current[index]):
                    appendix = current[index].split('\n\n', 1)[-1]
                    pages[index] = '\n\n'.join(filter(None, (pages[index].rstrip(), appendix)))
            content = '\f'.join(pages)
        if cache.get('caption'): content += '\n' + cache['caption']
        return content, cache.get('partial', partial), (dict(path=str(path), thumbnail=thumbnail, stamp=signature) if thumbnail else None)
