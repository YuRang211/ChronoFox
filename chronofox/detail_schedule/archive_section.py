"""허브 메모 목록과 인라인 편집의 선택·초안 상태를 관리합니다."""

from __future__ import annotations

import logging
from datetime import datetime

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from chronofox.core import app_config
from chronofox.core.app_constants import APP_NAME
from chronofox.core.memo_draft import MemoChangedError, MemoDraft, load_memo
from chronofox.ui.app_corners import corner
from chronofox.ui.app_ui import app_font, clear_layout

from .memo_editor import MemoEditorPanel
from .widgets import ElidedLabel, stroke_icon


class MemoListRow(QFrame):
    selected = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.selected.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in {Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space}:
            self.selected.emit()
            return
        super().keyPressEvent(event)


class ArchiveSectionMixin:
    """기존 archive 진입 키에 연결되는 메모 섹션입니다."""

    def show_archive_view(self) -> None:
        """호환 위임: 기존 호출부가 그대로 동작하도록 show_section("archive")를 부른다."""
        self.show_section("archive")

    def saved_memos(self) -> list[tuple[str, str, str]]:
        """저장된 메모를 (id, 제목, 미리보기)로 최신순 반환합니다."""
        return self.archive_rows(self.read_archive_entries(), "")

    def read_archive_entries(self) -> dict[str, tuple[str, str]]:
        entries = {}
        for record in self.hub_search_memo_rows():
            title, body = str(record["title"]).strip(), record["content"].rstrip()
            if title or body:
                entries[record["id"]] = title, body
        return entries

    @staticmethod
    def archive_rows(entries, query: str) -> list[tuple[str, str, str]]:
        needle = query.strip().casefold()
        rows = []
        for memo_id, (title, body) in sorted(entries.items(), reverse=True):
            if needle and needle not in title.casefold() and needle not in body.casefold():
                continue
            preview = next((line.strip() for line in body.splitlines() if line.strip()), "")
            rows.append((memo_id, title, preview))
        return rows

    def build_archive_top_bar(self) -> QHBoxLayout:
        """보관함 화면 상단 바를 구성합니다."""
        c = self.colors
        self.view_buttons = {}
        bar = QHBoxLayout()
        bar.setSpacing(12)
        title = QLabel(self.tr("detail.archive.title", "메모"))
        title.setFont(app_font(15, QFont.Bold))
        title.setStyleSheet(f"color: {c['text']};")
        self.archive_badge = QLabel("")
        self.archive_badge.setFont(app_font(7, QFont.Bold))
        self.archive_badge.setStyleSheet(
            f"QLabel {{ background: {c['panel2']}; color: {c['muted']}; border-radius: {corner(5)}px; padding: 2px 7px; }}"
        )
        new_memo = QPushButton(self.tr("detail.archive.new", "새 메모"))
        new_memo.setObjectName("memoTabNew")
        new_memo.setCursor(Qt.PointingHandCursor)
        new_memo.setFixedHeight(32)
        new_memo.clicked.connect(self.create_archive_memo)
        new_memo.setStyleSheet(
            f"QPushButton {{ background: {c['pill']}; color: {c['pill_text']}; border: none; "
            f"border-radius: {corner(9)}px; padding: 0 16px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {c['hover']}; color: {c['text']}; }}"
        )
        close_button = self.icon_only_button("close", self.close)
        bar.addWidget(title)
        bar.addSpacing(6)
        bar.addWidget(self.archive_badge)
        bar.addStretch()
        bar.addWidget(new_memo)
        bar.addWidget(close_button)
        return bar

    def build_archive_view(self) -> QWidget:
        """목록과 편집기를 독립 영역으로 배치합니다."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        list_panel = QWidget()
        list_panel.setMinimumWidth(260)
        list_panel.setMaximumWidth(410)
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(7)
        self.archive_search = QLineEdit(self._archive_query)
        self.archive_search.setObjectName("memoTabSearch")
        self.archive_search.setPlaceholderText(self.tr("detail.memo.search", "메모 검색…"))
        self.archive_search.setAccessibleName(self.archive_search.placeholderText())
        self.archive_search.setFixedHeight(33)
        self.archive_search.setClearButtonEnabled(True)
        self.archive_search.setStyleSheet(self.search_input_style())
        self.archive_search.addAction(QIcon(stroke_icon("search", self.colors["muted"], 14)), QLineEdit.LeadingPosition)
        self.archive_search.textChanged.connect(self.filter_archive_view)
        list_layout.addWidget(self.archive_search)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(self.scroll_style())
        inner = QWidget()
        self.archive_box = QVBoxLayout(inner)
        self.archive_box.setContentsMargins(2, 2, 5, 2)
        self.archive_box.setSpacing(7)
        scroll.setWidget(inner)
        list_layout.addWidget(scroll, 1)
        layout.addWidget(list_panel, 1)
        self.archive_editor = MemoEditorPanel(self)
        layout.addWidget(self.archive_editor, 2)
        self.refresh_archive_view()
        self.consume_archive_target()
        if self._archive_selected in self._archive_drafts:
            self.show_archive_editor()
        return container

    def refresh_archive_view(self) -> None:
        if self.section != "archive" or not hasattr(self, "archive_box"):
            return
        self._archive_entries = self.read_archive_entries()
        entries = self._archive_entries.keys() | self._archive_drafts.keys()
        if self._archive_selected not in entries:
            self._archive_selected = max(entries, default=None)
        self.filter_archive_view(self._archive_query)
        if self._archive_selected not in self._archive_drafts:
            self.show_archive_editor()

    def filter_archive_view(self, query: str) -> None:
        self._archive_query = query
        entries = dict(self._archive_entries)
        for memo_id, draft in self._archive_drafts.items():
            if memo_id not in entries:
                entries[memo_id] = draft.title.strip(), draft.body
        clear_layout(self.archive_box)
        rows = self.archive_rows(entries, query)
        self.archive_badge.setText(self.tr("detail.archive.count", "{count}개", count=len(rows)))
        if not rows:
            message = (self.tr("search.empty.none", "검색 결과가 없습니다.") if query.strip()
                       else self.tr("detail.archive.empty", "저장된 메모가 없습니다."))
            empty = QLabel(message)
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {self.colors['muted2']}; padding: 10px 4px;")
            self.archive_box.addWidget(empty)
            self.archive_box.addStretch()
            return
        for memo_id, title, preview in rows:
            self.archive_box.addWidget(self.make_archive_row(memo_id, title, preview))
        self.archive_box.addStretch()

    def make_archive_row(self, memo_id: str, title: str, preview: str) -> QFrame:
        """보관함 목록의 한 줄 위젯을 만듭니다."""
        c = self.colors
        row = MemoListRow()
        row.setObjectName("archiveRow")
        row.setProperty("memoId", memo_id)
        row.setCursor(Qt.PointingHandCursor)
        row.setFocusPolicy(Qt.StrongFocus)
        row.setAccessibleName(title or self.tr("detail.archive.untitled", "제목 없는 메모"))
        row.setStyleSheet(
            f"QFrame#archiveRow {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: {corner(10)}px; }}"
            f"QFrame#archiveRow[selected='true'] {{ background: {c['panel2']}; border-color: {c['accent']}; }}"
            f"QFrame#archiveRow:hover, QFrame#archiveRow:focus {{ border-color: {c['accent']}; }}"
        )
        layout = QHBoxLayout(row)
        layout.setContentsMargins(13, 10, 12, 10)
        layout.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(stroke_icon("memo", c["muted"], 16))
        icon.setFixedWidth(20)
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        title_label = ElidedLabel(title or self.tr("detail.archive.untitled", "제목 없는 메모"))
        title_label.setObjectName("archiveMemoTitle")
        title_label.setFont(app_font(11, QFont.Bold))
        title_label.setStyleSheet(f"color: {c['text_soft']}; background: transparent;")
        preview_label = ElidedLabel(preview or self.tr("detail.archive.no_preview", "내용 없음"))
        preview_label.setObjectName("archiveMemoPreview")
        preview_label.setFont(app_font(8))
        preview_label.setStyleSheet(f"color: {c['muted2']}; background: transparent;")
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(7)
        title_label.setMaximumWidth(title_label.fontMetrics().horizontalAdvance(title_label.toolTip()) + 2)
        active = QLabel(self.tr("detail.archive.active", "● 활성"), row)
        active.setObjectName("archiveMemoActive")
        active.setProperty("memoId", memo_id)
        active.setFont(app_font(8))
        active.setAttribute(Qt.WA_TransparentForMouseEvents)
        active.setStyleSheet(
            f"QLabel {{ background: {c['panel2']}; color: {c['accent']}; "
            f"border: none; border-radius: {corner(4)}px; padding: 2px 6px; }}"
        )
        active.setVisible(self.archive_memo_is_active(memo_id))
        heading.addWidget(title_label, 1)
        heading.addWidget(active, 0)
        heading.addStretch()
        texts.addLayout(heading)
        texts.addWidget(preview_label)
        delete_button = QPushButton()
        delete_button.setObjectName("archiveMemoDeleteButton")
        delete_button.setIcon(QIcon(stroke_icon("trash", c["muted"], 16)))
        delete_button.setFixedSize(30, 30)
        delete_button.setCursor(Qt.PointingHandCursor)
        delete_button.setToolTip(self.tr("detail.archive.delete", "메모 삭제"))
        delete_button.setStyleSheet(
            f"QPushButton#archiveMemoDeleteButton {{ background: transparent; border: none; border-radius: {corner(7)}px; }}"
            f"QPushButton#archiveMemoDeleteButton:hover {{ background: {c['panel2']}; }}"
        )
        delete_button.clicked.connect(lambda _checked=False, mid=memo_id: self.delete_archived_memo(mid))
        layout.addWidget(icon)
        layout.addLayout(texts, 1)
        layout.addWidget(delete_button, 0, Qt.AlignRight | Qt.AlignVCenter)
        row.selected.connect(lambda mid=memo_id: self.open_archived_memo(mid))
        row.setProperty("selected", memo_id == self._archive_selected)
        return row

    def archive_memo_is_active(self, memo_id: str) -> bool:
        """복원 설정이 아닌 현재 열린 메모 창으로 활성 상태를 판정합니다."""
        window = getattr(self.app, "memo_windows", {}).get(memo_id)
        return window is not None and window.isVisible()

    def refresh_archive_activity(self) -> None:
        """열기/닫기 때 목록을 재생성하지 않고 상태 표시만 갱신합니다."""
        if self.section != "archive" or not hasattr(self, "archive_box"):
            return
        for index in range(self.archive_box.count()):
            row = self.archive_box.itemAt(index).widget()
            if row is None:
                continue
            active = row.findChild(QLabel, "archiveMemoActive")
            if active is not None:
                active.setVisible(self.archive_memo_is_active(active.property("memoId")))
        if self._archive_selected not in self._archive_drafts:
            self.show_archive_editor()

    def open_archived_memo(self, memo_id: str) -> None:
        self._archive_selected = memo_id
        self._archive_error = ""
        for index in range(self.archive_box.count()):
            row = self.archive_box.itemAt(index).widget()
            if not isinstance(row, MemoListRow):
                continue
            selected = row.property("memoId") == memo_id
            if row.property("selected") != selected:
                row.setProperty("selected", selected)
                row.style().unpolish(row)
                row.style().polish(row)
                row.update()
        self.show_archive_editor()

    def consume_archive_target(self) -> None:
        if self.pending_target is None:
            return
        memo_id = str(self.pending_target)
        if memo_id not in self._archive_entries and memo_id not in self._archive_drafts:
            return
        self.pending_target = None
        if self._archive_query:
            self.archive_search.clear()
        self.open_archived_memo(memo_id)

    def create_archive_memo(self) -> None:
        if app_config.runtime_saves_blocked():
            self._archive_error = self.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다.")
            self.show_archive_editor()
            return
        memo_id = datetime.now().strftime("%Y%m%d%H%M%S%f")
        self._archive_drafts[memo_id] = MemoDraft("", "", "", "")
        with QSignalBlocker(self.archive_search):
            self.archive_search.clear()
        self.filter_archive_view("")
        self.open_archived_memo(memo_id)
        self.archive_editor.title.setFocus()

    def show_archive_editor(self) -> None:
        memo_id = self._archive_selected
        draft = self._archive_drafts.get(memo_id)
        note = (draft.title, draft.body) if draft else self._archive_entries.get(memo_id)
        locked = memo_id is not None and self.archive_memo_is_active(memo_id)
        status = self._archive_error
        if not status and locked:
            status = self.tr("detail.memo.sticker_active", "스티커 창에서 편집 중입니다.")
        if not status and draft is not None and draft.dirty:
            status = self.tr("detail.memo.dirty", "저장하지 않은 변경")
        self.archive_editor.display(note, draft, edit_allowed=not locked, status=status)

    def edit_archived_memo(self) -> None:
        memo_id = self._archive_selected
        if memo_id is None or self.archive_memo_is_active(memo_id):
            return
        if memo_id not in self._archive_drafts:
            title, body = load_memo(self.app.store, self.app.memo_store, memo_id)
            self._archive_drafts[memo_id] = MemoDraft(title, body, title, body)
        self._archive_drafts[memo_id].viewing = False
        self.show_archive_editor()
        self.archive_editor.body.setFocus()

    def preview_archive_draft(self) -> None:
        draft = self._archive_drafts.get(self._archive_selected)
        if draft is not None:
            draft.viewing = True
        self.show_archive_editor()

    def update_archive_draft(self) -> None:
        draft = self._archive_drafts[self._archive_selected]
        draft.title = self.archive_editor.title.text()
        draft.body = self.archive_editor.body.toPlainText()
        self._archive_error = ""
        status = self.tr("detail.memo.dirty", "저장하지 않은 변경") if draft.dirty else ""
        self.archive_editor.set_status(status)

    def cancel_archive_draft(self) -> None:
        self._archive_drafts.pop(self._archive_selected)
        self._archive_error = ""
        self.refresh_archive_view()

    def open_archive_sticker(self) -> None:
        if self._archive_selected is not None:
            self.app.open_memo(self._archive_selected)

    def has_archive_draft(self, memo_id: str) -> bool:
        return memo_id in self._archive_drafts

    def has_unsaved_memos(self) -> bool:
        return any(draft.dirty for draft in self._archive_drafts.values())

    def _save_archive_draft(self, memo_id: str) -> None:
        draft = self._archive_drafts[memo_id]
        if draft.dirty and app_config.runtime_saves_blocked():
            raise OSError(self.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다."))
        try:
            draft.save(self.app.store, self.app.memo_store, memo_id)
        except MemoChangedError as error:
            raise MemoChangedError(self.tr(
                "detail.memo.conflict", "저장된 메모가 바뀌었습니다. 현재 편집 내용을 복사한 뒤 다시 열어 주세요."
            )) from error
        del self._archive_drafts[memo_id]

    def save_selected_archive_memo(self) -> None:
        try:
            self._save_archive_draft(self._archive_selected)
        except MemoChangedError as error:
            self._archive_error = str(error)
        except OSError:
            logging.getLogger(__name__).exception("memo tab save failed")
            self._archive_error = (
                self.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다.")
                if app_config.runtime_saves_blocked()
                else self.tr("detail.memo.save_failed", "메모를 저장하지 못했습니다. 다시 저장하거나 계속 편집하세요.")
            )
        else:
            self._archive_error = ""
            self.app.store.notify("memo_content")
            return
        self.show_archive_editor()

    def persist_archive_drafts(self) -> None:
        first_error = None
        saved = False
        for memo_id, draft in list(self._archive_drafts.items()):
            if not draft.dirty:
                continue
            try:
                self._save_archive_draft(memo_id)
            except OSError as error:
                if first_error is None:
                    first_error = error
            else:
                saved = True
        if saved:
            self.app.store.notify("memo_content")
        if first_error is not None:
            raise first_error

    def delete_archived_memo(self, memo_id: str) -> None:
        """확인 후 메모 파일과 복원 메타데이터를 함께 삭제합니다."""
        if app_config.runtime_saves_blocked():
            self._archive_error = self.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다.")
            self.show_archive_editor()
            return
        answer = QMessageBox.question(
            self,
            APP_NAME,
            self.tr("detail.archive.delete.confirm", "이 메모를 삭제할까요? 삭제한 메모는 복구할 수 없습니다."),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        deleter = getattr(self.app, "delete_memo", None)
        if deleter is None:
            return
        try:
            deleter(memo_id)
        except OSError:
            logging.getLogger(__name__).exception("memo tab deletion failed")
            self._archive_error = self.tr("detail.memo.delete_failed", "메모를 삭제하지 못했습니다.")
            self.show_archive_editor()
            return
        self._archive_drafts.pop(memo_id, None)
        self._archive_error = ""
        self.refresh_archive_view()
