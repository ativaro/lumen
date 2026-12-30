"""Allow formatted model text without implicit image/file/network loads."""
import html
from html.parser import HTMLParser
from PySide6.QtCore import QUrl
from PySide6.QtGui import QTextDocument
from tool_title import running


class SafeDocument(QTextDocument):
    def loadResource(self, kind, url): return None


class SafeHtml(HTMLParser):
    allowed = {'p', 'br', 'span', 'b', 'strong', 'i', 'em', 'u', 's', 'pre', 'code', 'blockquote',
               'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'hr', 'table', 'tr', 'td', 'th', 'a'}

    def __init__(self): super().__init__(convert_charrefs=True); self.output = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.allowed: return
        safe = []
        for key, value in attrs:
            if key == 'href' and tag == 'a' and QUrl(value or '').isValid() and QUrl(value or '').scheme() in ('https', 'http'):
                safe.append('href="'+html.escape(value, quote=True)+'"')
            elif key == 'style' and 'url(' not in (value or '').lower():
                safe.append('style="'+html.escape(value or '', quote=True)+'"')
        self.output.append('<'+tag+(' '+' '.join(safe) if safe else '')+'>')

    def handle_endtag(self, tag):
        if tag in self.allowed: self.output.append('</'+tag+'>')

    def handle_data(self, data): self.output.append(html.escape(data))


def render(text):
    doc = SafeDocument()
    doc.setMarkdown(text, QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML)
    from ui_typography import format_document
    format_document(doc)
    body = doc.toHtml().split('<body', 1)[1].split('>', 1)[1].rsplit('</body>', 1)[0]
    safe = SafeHtml(); safe.feed(body)
    return ''.join(safe.output)


def written(messages):
    """The whole answer: everything Lumen wrote since the last question, in order, a blank line between
    (as the Server's `taskexec_engine::written`). What copying, saving and remembering take."""
    answers, asked = [], 0
    for message in messages:
        info = message.get('info', {})
        if info.get('role') == 'user':
            asked += 1
        elif info.get('role') == 'assistant' and not info.get('summary'):
            text = '\n\n'.join(p.get('text', '') for p in message.get('parts', [])
                               if p.get('type') == 'text' and not p.get('synthetic') and p.get('text', '').strip())
            # Replies name their question; an engine that compacts may repeat it in between.
            if text: answers.append((info.get('parentID') or asked, text))
    return '\n\n'.join(text for turn, text in answers if turn == answers[-1][0])


def message_rows(messages, include_files=False):
    from answer_blocks import blocks
    rows = []
    answer = None  # the last row Lumen answered in; a summary or a mark is none
    from rich_result import display_messages
    for index, message in enumerate(display_messages(messages, include_files)):
        role = message.get('info', {}).get('role')
        if role not in ('assistant', 'user'): continue
        parts = message.get('parts', [])
        text = '\n\n'.join(p.get('text', '') for p in parts if p.get('type') == 'text' and not p.get('synthetic'))
        activity = running(parts)
        if text or activity or message.get('presentation'):
            rows.append(dict(presentation=bool(message.get('presentation')), key=message.get('info', {}).get('id', str(index)), role=role, text=text, body=render(text) if role == 'user' else '', blocks=blocks(text) if role == 'assistant' else [], activity=' · '.join(activity), actions=False))
            if role == 'assistant' and text and not message.get('info', {}).get('summary'): answer = rows[-1]
    if answer: answer['actions'] = True
    return rows, written(messages)
