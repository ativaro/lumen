"""How a tool step is named: by the `label` the Server gives it (its words for the tool, in the person's language), or by
the title the engine gave the step, or by "Werkzeug". Never by the name of the tool itself (`lumen_…`): that is no text for a
person, and the desktop keeps no table of names (`files/test_tool_title.py` holds it to that)."""
import re

from lumen_i18n import tr


def _is_name(text, tool):
    """What an engine writes where it has no words for a step: the name of the tool, the part of it after the key of the
    connection, or a name of Lumen's own (`lumen_…`)."""
    return text == tool or tool.endswith('_' + text) or re.fullmatch(r'lumen[_-][a-z0-9_-]+', text) is not None


def named(part):
    """The words that name this tool step, or None."""
    state, tool = part.get('state'), part.get('tool')
    for text in (part.get('label'), state.get('title') if isinstance(state, dict) else None):
        if isinstance(text, str) and (text := text.strip()) and not _is_name(text, tool if isinstance(tool, str) else ''):
            return text
    return None


def tool_title(part):
    return named(part) or tr('Werkzeug')


def running(parts):
    """What Lumen is doing just now: the title of each tool step that has not finished."""
    return [tool_title(part) for part in parts
            if part.get('type') == 'tool' and part.get('state', {}).get('status') in ('running', 'pending')]
