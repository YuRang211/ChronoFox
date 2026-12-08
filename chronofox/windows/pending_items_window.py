"""Sliding period list and conversion of pending items into dated schedules."""

from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import QDate, QEasingCurve, QEvent, QMimeData, QObject, QPropertyAnimation, QRect, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QRubberBand,
    QVBoxLayout,
    QWidget,
)

from chronofox.core.app_config import runtime_saves_blocked
from chronofox.ui.app_corners import corner
from chronofox.ui.app_ui import app_font

MIME_TYPE = "application/x-chronofox-pending-item"
_log = logging.getLogger(__name__)


class PeriodHeading(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.parts = QHBoxLayout(self)
        self.parts.setContentsMargins(0, 0, 0, 0)
        self.parts.setSpacing(0)
        self.year = self._button("year")
        self.month = self._button("month")
        self.space = QLabel(" ")
        self.suffix = QLabel()
        for widget in (self.year, self.month, self.space, self.suffix):
            self.parts.addWidget(widget)

    def _button(self, scope):
        button = QPushButton()
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(lambda: self.app.toggle_pending_items(scope))
        return button

    def set_period(self, *, year="", month="", suffix="", month_first=False):
        ordered = (self.month, self.space, self.year) if month_first else (self.year, self.space, self.month)
        for index, widget in enumerate(ordered):
            if self.parts.itemAt(index).widget() is not widget:
                self.parts.removeWidget(widget)
                self.parts.insertWidget(index, widget)
        for widget, text in ((self.year, year), (self.month, month), (self.suffix, suffix)):
            widget.setText(text)
            widget.setVisible(bool(text))
        self.space.setVisible(bool(year and month))
        self.year.setAccessibleName(self.app.tr("pending.open", "{period} 미정 사안", period=year))
        self.month.setAccessibleName(self.app.tr("pending.open", "{period} 미정 사안", period=month))

    def text(self):
        return "".join(
            widget.text() for index in range(self.parts.count())
            if not (widget := self.parts.itemAt(index).widget()).isHidden()
        )

    def setFont(self, font):
        super().setFont(font)
        # Native button styles can resolve their own font instead of inheriting the heading font.
        for widget in (self.year, self.month, self.space, self.suffix):
            widget.setFont(font)

    def setStyleSheet(self, style):
        accent = self.app.calendar_colors["accent"]
        super().setStyleSheet(
            f"QLabel {{ {style} background: transparent; }}"
            f"QPushButton {{ {style} background: transparent; padding: 0; border: 0; }}"
            f"QPushButton:hover, QPushButton:focus-visible {{ color: {accent}; }}"
        )


class PendingList(QListWidget):
    def startDrag(self, supported_actions):
        panel = self.window()
        row = self.currentRow()
        if row < 0:
            return
        panel.dragged = panel.period, row, self.item(row).text()
        mime = QMimeData()
        mime.setData(MIME_TYPE, b"1")
        drag = QDrag(self)
        drag.setMimeData(mime)
        try:
            drag.exec(Qt.MoveAction)
        finally:
            panel.dragged = None


class PendingItemsWindow(QWidget):
    CORNER_RADIUS = 14

    def __init__(self, app):
        super().__init__(app, Qt.Tool | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.app = app
        self.scope = None
        self.period = ""
        self.dragged = None
        self.editor = None
        self.body = QFrame(self)
        self.body.setObjectName("pendingBody")
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setFont(app_font(10))
        self.close_button = QPushButton("×")
        self.close_button.setFixedWidth(26)
        self.close_button.clicked.connect(self.hide)
        header.addWidget(self.title, 1)
        header.addWidget(self.close_button)
        layout.addLayout(header)
        self.items = PendingList()
        self.items.setDragEnabled(True)
        self.items.setDragDropMode(QAbstractItemView.DragOnly)
        self.items.itemDoubleClicked.connect(lambda _: self.open_editor())
        self.items.itemActivated.connect(self._activate_from_keyboard)
        layout.addWidget(self.items, 1)
        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setMaxLength(120)
        self.input.returnPressed.connect(self.add_item)
        self.add_button = QPushButton("+")
        self.add_button.clicked.connect(self.add_item)
        row.addWidget(self.input, 1)
        row.addWidget(self.add_button)
        layout.addLayout(row)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.animation = QPropertyAnimation(self, b"geometry", self)
        self.animation.setDuration(190)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        app.installEventFilter(self)
        self.apply_theme()

    def _activate_from_keyboard(self, _):
        # On Windows itemActivated can also follow a mouse double-click.
        if self.editor is None:
            self.open_editor()

    def apply_theme(self):
        c = self.app.dialog_colors()
        self.hint.setStyleSheet(f"color: {c['muted']};")
        self.body.setStyleSheet(
            f"QFrame#pendingBody {{ background: {c['bg']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(self.CORNER_RADIUS)}px; }}"
            f"QLabel {{ color: {c['text']}; }}"
            f"QListWidget, QLineEdit, QPushButton {{ background: {c['panel']}; color: {c['text']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(5)}px; padding: 4px; }}"
            f"QListWidget::item {{ padding: 6px; }}"
            f"QListWidget::item:selected, QPushButton:hover {{ background: {c['panel2']}; color: {c['text']}; }}"
        )

    def sync_period(self):
        if not self.scope:
            return
        app = self.app
        month = app.visible_month
        period = f"{month:%Y}" if self.scope == "year" else f"{month:%Y-%m}"
        label = app.tr("pending.year", "{year}년", year=month.year) if self.scope == "year" else app.month_title_text(month)
        self.title.setText(app.tr("pending.open", "{period} 미정 사안", period=label))
        self.setWindowTitle(self.title.text())
        self.input.setPlaceholderText(app.tr("pending.add", "새 미정 사안"))
        self.input.setAccessibleName(self.input.placeholderText())
        self.add_button.setAccessibleName(self.input.placeholderText())
        self.close_button.setAccessibleName(app.tr("common.close", "닫기"))
        self.hint.setText(app.tr("pending.hint", "더블클릭해 날짜 지정 · 날짜 칸에 끌어 바로 등록"))
        if period != self.period:
            self.period = period
            self.input.clear()
            self.status.hide()
            self.refresh_items()

    def refresh_items(self):
        self.items.clear()
        self.items.addItems(self.app.store.pending_items(self.period))

    def toggle(self, scope):
        if self.isVisible() and self.scope == scope:
            self.hide()
            return
        animate = not self.isVisible()
        self.scope = scope
        self.sync_period()
        target, left = self.target_geometry()
        self.body.setGeometry(0, 0, target.width(), target.height())
        if animate:
            start_x = target.right() if left else target.left()
            self.setGeometry(start_x, target.y(), 1, target.height())
            self.show()
            self.animation.setStartValue(self.geometry())
            self.animation.setEndValue(target)
            self.animation.start()
        self.raise_()
        self.input.setFocus()

    def target_geometry(self):
        anchor = self.app.frameGeometry()
        area = self.app.screen().availableGeometry()
        width = min(280, area.width())
        height = min(340, area.height())
        x = anchor.right() + 9
        left = x + width > area.right() + 1 and anchor.left() - width - 8 >= area.left()
        if left:
            x = anchor.left() - width - 8
        x = max(area.left(), min(x, area.right() - width + 1))
        y = max(area.top(), min(anchor.top(), area.bottom() - height + 1))
        return QRect(x, y, width, height), left

    def hideEvent(self, event):
        self.animation.stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if self.isVisible():
            if event.type() in (QEvent.Hide, QEvent.Close):
                self.hide()
            elif event.type() in (QEvent.Move, QEvent.Resize, QEvent.ScreenChangeInternal):
                self.animation.stop()
                target, _ = self.target_geometry()
                self.setGeometry(target)
                self.body.setGeometry(0, 0, target.width(), target.height())
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)

    def _show_status(self, text):
        self.status.setText(text)
        self.status.show()

    def _write_failed(self):
        self._show_status(self.app.tr("pending.failed", "저장하지 못했습니다. 잠시 후 다시 시도하세요."))

    def add_item(self):
        title = self.input.text().strip()
        if not title:
            return
        if runtime_saves_blocked():
            self._write_failed()
            return
        try:
            self.app.store.add_pending_item(self.period, title)
        except (OSError, ValueError):
            _log.exception("Could not save pending item")
            self._write_failed()
            return
        self.input.clear()
        self.status.hide()
        self.refresh_items()

    def open_editor(self):
        row = self.items.currentRow()
        if row < 0 or self.editor is not None:
            return
        original = self.items.item(row).text()
        item = self.period, row, original
        dlg = QDialog(self)
        self.editor = dlg
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setWindowTitle(self.app.tr("pending.schedule", "일정 입력"))
        c = self.app.dialog_colors()
        dlg.setStyleSheet(
            f"QDialog {{ background: {c['bg']}; }} QLabel {{ color: {c['text']}; }}"
            f"QLineEdit, QDateEdit, QPushButton {{ background: {c['panel']}; color: {c['text']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(5)}px; padding: 5px 8px; }}"
            f"QPushButton:hover {{ background: {c['panel2']}; }}"
        )
        layout = QFormLayout(dlg)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)
        dlg.setMinimumWidth(270)
        title = QLineEdit(original)
        title.setMaxLength(120)
        month = self.app.visible_month
        selected = self.app.selected_day
        initial = selected if selected.replace(day=1) == month else month
        day = QDateEdit(QDate(initial.year, initial.month, initial.day))
        day.setCalendarPopup(True)
        error = QLabel()
        error.setWordWrap(True)
        error.hide()
        layout.addRow(self.app.tr("pending.title", "일정 제목"), title)
        layout.addRow(self.app.tr("pending.date", "날짜"), day)
        layout.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        register = buttons.button(QDialogButtonBox.Ok)
        register.setText(self.app.tr("pending.register", "일정 등록"))
        register.setStyleSheet(f"border-color: {c['accent']};")
        buttons.button(QDialogButtonBox.Cancel).setText(self.app.tr("common.cancel", "취소"))
        layout.addRow(buttons)
        buttons.rejected.connect(dlg.reject)

        def submit():
            if title.text().strip() and self.register_item(item, day.date().toPython(), title.text().strip()):
                dlg.accept()
            else:
                error.setText(self.app.tr("pending.failed", "저장하지 못했습니다. 잠시 후 다시 시도하세요."))
                error.show()

        buttons.accepted.connect(submit)
        dlg.finished.connect(self._editor_closed)
        dlg.open()
        day.setFocus()

    def _editor_closed(self, _):
        self.editor = None

    def register_item(self, item, day: date, title: str) -> bool:
        if runtime_saves_blocked():
            self._write_failed()
            return False
        try:
            window = self.app.schedule_windows.get(day.isoformat())
            if window is not None:
                window.save_now()
            if not self.app.store.register_pending_item(*item, day, title):
                self.refresh_items()
                return False
        except (OSError, ValueError):
            _log.exception("Could not register pending item")
            self._write_failed()
            return False
        self.refresh_items()
        self._show_status(self.app.tr("pending.registered", "{date} · 일정 등록됨", date=day.isoformat()))
        return True


def bind_pending_drop(widget, app, target_day):
    """Accept only a live drag from this calendar's pending list."""
    filter_ = _PendingDrop(widget, app, target_day)
    widget.installEventFilter(filter_)
    widget.setAcceptDrops(True)


class _PendingDrop(QObject):
    def __init__(self, widget, app, target_day):
        super().__init__(widget)
        self.app = app
        self.target_day = target_day
        self.outline = None

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.DragLeave, QEvent.Drop) and self.outline is not None:
            self.outline.hide()
        if kind not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            return False
        panel = getattr(self.app, "pending_items_window", None)
        if not panel or panel.dragged is None or not event.mimeData().hasFormat(MIME_TYPE):
            return False
        if kind == QEvent.Drop:
            item = panel.dragged
            panel.dragged = None
            if not panel.register_item(item, self.target_day(), item[2]):
                event.ignore()
                return True
        else:
            if self.outline is None:
                self.outline = QRubberBand(QRubberBand.Rectangle, watched)
                self.outline.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.outline.setGeometry(watched.rect())
            self.outline.show()
        event.setDropAction(Qt.MoveAction)
        event.accept()
        return True
