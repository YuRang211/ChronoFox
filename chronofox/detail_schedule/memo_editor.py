"""Right-hand memo panel. The hub owns the selection and the drafts."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from chronofox.core.memo_draft import MemoDraft
from chronofox.ui.app_corners import corner
from chronofox.ui.app_ui import app_font
from chronofox.ui.memo_preview import fit_memo_preview_images, render_memo_preview


class _Preview(QTextBrowser):
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            fit_memo_preview_images(self)


class MemoEditorPanel(QFrame):
    def __init__(self, hub) -> None:
        super().__init__()
        c = hub.colors
        tr = hub.tr
        self._form_draft: MemoDraft | None = None
        self.untitled = tr("detail.archive.untitled", "제목 없는 메모")
        self.setObjectName("memoTabPanel")
        self.setStyleSheet(
            f"QFrame#memoTabPanel {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: {corner(10)}px; }}"
            f"QPushButton {{ color: {c['text']}; border: 1px solid {c['border']}; border-radius: {corner(6)}px; "
            "padding: 0 9px; }"
            f"QPushButton:hover, QPushButton:checked {{ background: {c['panel2']}; }}"
            f"QPushButton:focus {{ border-color: {c['accent']}; }}"
            f"QPushButton:disabled {{ color: {c['muted2']}; }}"
            f"QPushButton#memoTabSave {{ background: {c['pill']}; color: {c['pill_text']}; }}"
            f"QLineEdit, QTextEdit {{ color: {c['text']}; background: {c['panel2']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(7)}px; padding: 7px; }}"
            f"QLineEdit:focus, QTextEdit:focus {{ border-color: {c['accent']}; }}"
            f"QTextBrowser#memoTabPreview {{ background: transparent; border: none; color: {c['text']}; padding: 0; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.buttons = {}
        for name, key, label, action in (
            ("View", "view", "보기", hub.preview_archive_draft),
            ("Edit", "edit", "편집", hub.edit_archived_memo),
            ("OpenSticker", "sticker", "스티커 창으로 열기", hub.open_archive_sticker),
            ("Cancel", "cancel", "취소", hub.cancel_archive_draft),
            ("Save", "save", "저장", hub.save_selected_archive_memo),
        ):
            if name == "OpenSticker":
                bar.addStretch()
            button = QPushButton(tr(f"detail.memo.{key}", label))
            button.setObjectName(f"memoTab{name}")
            button.setFont(app_font(9))
            button.setFixedHeight(29)
            button.setCursor(Qt.PointingHandCursor)
            button.setCheckable(name in {"View", "Edit"})
            button.clicked.connect(action)
            bar.addWidget(button)
            self.buttons[name] = button
        layout.addLayout(bar)

        self.pages = QStackedWidget()
        empty = QLabel(tr("detail.memo.choose", "메모를 선택하거나 새 메모를 만드세요."))
        empty.setAlignment(Qt.AlignCenter)
        empty.setWordWrap(True)
        empty.setStyleSheet(f"color: {c['muted2']};")
        self.pages.addWidget(empty)
        layout.addWidget(self.pages, 1)

        self.reader = QWidget()
        read_layout = QVBoxLayout(self.reader)
        read_layout.setContentsMargins(4, 6, 4, 0)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.PlainText)
        self.heading.setWordWrap(True)
        self.heading.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.heading.setFont(app_font(16, QFont.Bold))
        read_layout.addWidget(self.heading)
        self.preview = _Preview()
        self.preview.setObjectName("memoTabPreview")
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        self.preview.setFont(app_font(11))
        read_layout.addWidget(self.preview, 1)
        self.pages.addWidget(self.reader)

        self.form = QWidget()
        edit_layout = QVBoxLayout(self.form)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLineEdit()
        self.title.setObjectName("memoTabTitle")
        self.title.setFont(app_font(13, QFont.Bold))
        self.title.setFixedHeight(40)
        self.title.setPlaceholderText(tr("detail.memo.title", "제목"))
        self.title.setAccessibleName(self.title.placeholderText())
        self.title.textChanged.connect(hub.update_archive_draft)
        edit_layout.addWidget(self.title)
        self.body = QTextEdit()
        self.body.setObjectName("memoTabBody")
        self.body.setFont(app_font(11))
        self.body.setTabStopDistance(QFontMetricsF(self.body.font()).horizontalAdvance("    "))
        self.body.setAcceptRichText(False)
        self.body.setPlaceholderText(tr("detail.memo.body", "메모를 입력하세요"))
        self.body.setAccessibleName(self.body.placeholderText())
        self.body.textChanged.connect(hub.update_archive_draft)
        edit_layout.addWidget(self.body, 1)
        self.pages.addWidget(self.form)

        self.status = QLabel()
        self.status.setObjectName("memoTabStatus")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setFont(app_font(9))
        self.status.setStyleSheet(f"color: {c['muted']};")
        layout.addWidget(self.status)

    def display(self, note: tuple[str, str] | None, draft: MemoDraft | None, *, edit_allowed: bool, status: str) -> None:
        edit_mode = draft is not None and not draft.viewing
        self.buttons["View"].setVisible(note is not None)
        self.buttons["Edit"].setVisible(note is not None)
        self.buttons["View"].setChecked(not edit_mode)
        self.buttons["Edit"].setChecked(edit_mode)
        self.buttons["Edit"].setEnabled(edit_allowed)
        self.buttons["OpenSticker"].setVisible(note is not None and draft is None)
        self.buttons["Save"].setVisible(draft is not None)
        self.buttons["Cancel"].setVisible(draft is not None)
        self.set_status(status)
        if note is None:
            self._form_draft = None
            self.pages.setCurrentIndex(0)
            return
        title, body = note
        if edit_mode:
            self.pages.setCurrentWidget(self.form)
            changed_draft = draft is not self._form_draft
            with QSignalBlocker(self.title), QSignalBlocker(self.body):
                if changed_draft or self.title.text() != title:
                    self.title.setText(title)
                if changed_draft or self.body.toPlainText() != body:
                    self.body.setPlainText(body)
            self._form_draft = draft
        else:
            if draft is None:
                self._form_draft = None
            self.pages.setCurrentWidget(self.reader)
            self.heading.setText(title or self.untitled)
            render_memo_preview(self.preview, body)

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
