"""Shared Desktop chrome: app heading and existing menu surfaces, no app launcher."""
from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLayout, QVBoxLayout, QLabel, QMessageBox
from lumen_i18n import tr
from studio_design import font

PAGE_MARGIN = 24
PAGE_SPACING = 16
NAV_WIDTH = 224
HEADER_HEIGHT = 76
# Rows of a list inside a small window: the same padding, rounding and quiet selection everywhere.
# `outline:none` keeps the system style from drawing a second frame inside the row; the focus ring is the row's own border.
LIST_ROWS = ("QListWidget { border:1px solid palette(mid); border-radius:8px; outline:none; }"
             " QListWidget::item { padding:8px; margin:2px 4px; border:1px solid transparent; border-radius:8px; }"
             " QListWidget::item:selected { background:palette(midlight); color:palette(text); }"
             " QListWidget::item:focus { border-color:palette(link); }")
WEB_TOKENS = {'desktop-page-margin': str(PAGE_MARGIN)+'px','desktop-spacing': str(PAGE_SPACING)+'px','desktop-nav-width': str(NAV_WIDTH)+'px','desktop-header-height': str(HEADER_HEIGHT)+'px'}


def ask_permission(parent, title, text):
    dialog = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Yes | QMessageBox.No, parent)
    dialog.button(QMessageBox.Yes).setText(tr('Erlauben'))
    dialog.button(QMessageBox.No).setText(tr('Ablehnen'))
    dialog.setDefaultButton(QMessageBox.No)
    return dialog.exec() == QMessageBox.Yes


class FlowRow(QLayout):
    """A row of controls that goes on in the next line when the page is too narrow."""
    def __init__(self, parent=None, spacing=8):
        super().__init__(parent); self.items = []; self.setContentsMargins(0, 0, 0, 0); self.setSpacing(spacing)
    def addItem(self, item): self.items.append(item)
    def count(self): return len(self.items)
    def itemAt(self, index): return self.items[index] if 0 <= index < len(self.items) else None
    def takeAt(self, index): return self.items.pop(index) if 0 <= index < len(self.items) else None
    def expandingDirections(self): return Qt.Orientations(Qt.Orientation(0))
    def hasHeightForWidth(self): return True
    def heightForWidth(self, width): return self.arrange(QRect(0, 0, width, 0), False)
    def setGeometry(self, rect): super().setGeometry(rect); self.arrange(rect, True)
    def sizeHint(self): return self.minimumSize()

    def minimumSize(self):
        sizes = [item.minimumSize() for item in self.items if not item.isEmpty()]
        return QSize(max((size.width() for size in sizes), default=0), max((size.height() for size in sizes), default=0))

    def arrange(self, rect, apply):
        lines, used, space = [[]], 0, self.spacing()
        for item in self.items:
            if item.isEmpty(): continue
            widget, width = item.widget(), min(max(0, rect.width()), item.sizeHint().width())
            height = widget.heightForWidth(width) if widget and widget.hasHeightForWidth() else item.sizeHint().height()
            if lines[-1] and used + space + width > rect.width(): lines.append([]); used = 0
            used += (space if lines[-1] else 0) + width
            lines[-1].append((item, width, height))
        y = rect.y()
        for line in filter(None, lines):
            x, tallest = rect.x(), max(height for _, _, height in line)
            for item, width, height in line:
                if apply: item.setGeometry(QRect(x, y + (tallest - height) // 2, width, height))
                x += width + space
            y += tallest + space
        return max(0, y - space - rect.y())


class _WheelPasses(QObject):
    def eventFilter(self, control, event):
        if event.type() != QEvent.Wheel or control.hasFocus(): return False
        event.ignore()  # goes on to the page, which scrolls
        return True


def scroll_past(control):
    """The wheel scrolls the page; it changes a choice or a number only after a click or Tab into it."""
    control.setFocusPolicy(Qt.StrongFocus)
    control.installEventFilter(_WheelPasses(control))


class AppHeader(QFrame):
    def __init__(self, title, subtitle='', parent=None):
        super().__init__(parent)
        self.setObjectName('desktopAppHeader')
        self.setMinimumHeight(HEADER_HEIGHT)
        self.setFont(font(14))
        self.setStyleSheet('''
QFrame#desktopAppHeader { background:transparent;border:0;border-bottom:1px solid palette(mid); }
QLabel#desktopAppTitle { background:transparent;color:palette(text);font-size:26px;font-weight:500; }
QLabel#desktopAppSubtitle { background:transparent;color:palette(placeholder-text);font-size:12px; }
''')
        row = QHBoxLayout(self); row.setContentsMargins(0, 0, 0, PAGE_SPACING); row.setSpacing(PAGE_SPACING)
        text = QVBoxLayout(); text.setContentsMargins(0, 0, 0, 0); text.setSpacing(4)
        self.title = QLabel(title); self.title.setObjectName('desktopAppTitle'); self.title.setWordWrap(True)
        self.subtitle = QLabel(subtitle); self.subtitle.setObjectName('desktopAppSubtitle'); self.subtitle.setWordWrap(True); self.subtitle.setVisible(bool(subtitle))
        text.addWidget(self.title); text.addWidget(self.subtitle); row.addLayout(text, 1)
        self.actions = QHBoxLayout(); self.actions.setContentsMargins(0, 0, 0, 0); self.actions.setSpacing(8); row.addLayout(self.actions)


MENU_STYLE = '''
QMenu { background:palette(base);color:palette(text);border:1px solid palette(mid);border-radius:8px;padding:6px;font-size:14px; }
QMenu::item { padding:8px 24px 8px 12px;min-height:20px;border:1px solid transparent;border-radius:6px; }
QMenu::item:selected { background:palette(midlight);color:palette(text);border-color:palette(highlight); }
QMenu::item:disabled { color:palette(placeholder-text); }
QMenu::separator { height:1px;background:palette(mid);margin:6px 12px; }
QMenuBar { background:palette(window);color:palette(text);border:0;padding:4px; }
QMenuBar::item { background:transparent;padding:8px 12px;border-radius:6px; }
QMenuBar::item:selected { background:palette(midlight); }
QComboBox QAbstractItemView { background:palette(base);color:palette(text);border:1px solid palette(mid);padding:6px;selection-background-color:palette(midlight);selection-color:palette(text);outline:none; }
QComboBox QAbstractItemView::item { min-height:28px;padding:4px 12px; }
'''
