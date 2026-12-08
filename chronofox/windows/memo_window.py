"""바탕화면에 떠 있는 낱장 메모(스티키 메모) 창 StickyMemoWindow를 구현하는 모듈."""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QCursor, QFont, QFontMetricsF, QImageReader, QTextCursor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QTextEdit, QVBoxLayout

from chronofox.core import app_config
from chronofox.core.app_constants import APP_NAME, DEFAULT_MEMO_HEIGHT, DEFAULT_MEMO_WIDTH, SAVE_DEBOUNCE_MS
from chronofox.ui import app_ui
from chronofox.ui.app_corners import corner
from chronofox.ui.app_i18n import TrMixin
from chronofox.ui.app_styles import fancy_scrollbar_style
from chronofox.ui.app_theme import resolve_note_theme
from chronofox.ui.app_ui import app_font, geometry_string, parse_geometry
from chronofox.ui.app_widgets import RoundedWindow
from chronofox.ui.memo_preview import fit_memo_preview_images, memo_preview_markdown, render_memo_preview

if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp

class StickyMemoWindow(TrMixin, RoundedWindow):
    """스티커 메모 창입니다. 내용은 Markdown 파일로 즉시 저장됩니다."""

    def __init__(self, app: FoxCalendarApp, memo_id: str, geometry: str | None = None) -> None:
        self.app = app
        self.memo_id = memo_id
        self.preview_mode = False
        self._discard_on_close = False
        self._saved_title = self.memo_title()
        colors = resolve_note_theme(app.config)
        super().__init__(colors)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self.save_timer.timeout.connect(self._autosave)
        self.setWindowTitle(f"{APP_NAME} Memo")
        self.setWindowIcon(app.icon)
        width, height, x, y = parse_geometry(geometry or self.default_geometry(), (DEFAULT_MEMO_WIDTH, DEFAULT_MEMO_HEIGHT, 420, 120))
        self.setGeometry(x, y, width, height)
        self.build_ui()

    def default_geometry(self) -> str:
        """메모 창의 기본 위치/크기를 반환합니다."""
        offset = 28 * len(self.app.memo_windows)
        return f"{DEFAULT_MEMO_WIDTH}x{DEFAULT_MEMO_HEIGHT}+{420 + offset}+{120 + offset}"

    def build_ui(self) -> None:
        """창/페이지의 위젯 레이아웃을 구성합니다."""
        c = resolve_note_theme(self.app.store)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = QFrame()
        self.header.setStyleSheet(f"QFrame {{ background: {c['memo_bar']}; border-top-left-radius: {corner(14)}px; border-top-right-radius: {corner(14)}px; }}")
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(8, 5, 8, 5)
        self.close_button = QPushButton("x")
        self.close_button.setFixedSize(24, 24)
        self.close_button.clicked.connect(self.close)
        self.close_button.setStyleSheet(self.memo_close_style(c))
        header_layout.addSpacing(24)
        self.title_label = QLabel(self.memo_title())
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setFont(app_font(9, QFont.Bold))
        self.title_label.setStyleSheet(self.memo_title_style(c))
        self.title_label.setToolTip(self.tr("memo.title.tooltip", "더블클릭해 제목 수정"))
        self.title_label.setCursor(QCursor(Qt.PointingHandCursor))
        self.title_label.installEventFilter(self)
        self.title_edit = QLineEdit(self.memo_title())
        self.title_edit.setAlignment(Qt.AlignCenter)
        self.title_edit.setFont(app_font(9, QFont.Bold))
        self.title_edit.setStyleSheet(self.memo_title_edit_style(c))
        self.title_edit.returnPressed.connect(self.finish_title_edit)
        self.title_edit.installEventFilter(self)
        self.title_edit.hide()
        header_layout.addWidget(self.title_label, 1)
        header_layout.addWidget(self.title_edit, 1)
        header_layout.addWidget(self.close_button)

        self.text = QTextEdit()
        # 저장이 평문이므로 붙여넣을 때도 HTML 대신 클립보드의 텍스트를 사용한다.
        self.text.setAcceptRichText(False)
        self.text.setPlainText(self.app.memo_store.load(self.memo_id))
        self._saved_text = self.text.toPlainText().rstrip()
        self.text.textChanged.connect(self.queue_save)
        self.text.textChanged.connect(self.refresh_markdown_preview)
        self.text.setStyleSheet(self.note_editor_style(c))
        self.text.installEventFilter(self)
        self.text.viewport().installEventFilter(self)
        self.preview = QTextBrowser()
        self.preview.setAcceptDrops(True)
        self.preview.setOpenExternalLinks(False)
        self.preview.setStyleSheet(self.note_preview_style(c))
        self.preview.setCursor(QCursor(Qt.PointingHandCursor))
        self.preview.setToolTip(self.tr("memo.preview.tooltip", "클릭해 편집"))
        self.preview.installEventFilter(self)
        self.preview.viewport().installEventFilter(self)

        layout.addWidget(self.header)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.preview, 1)
        if self.text.toPlainText().strip():
            self.show_preview_mode()
        else:
            self.show_edit_mode()

    def note_editor_style(self, colors: dict[str, str]) -> str:
        """메모 편집기 QSS 스타일 문자열을 만듭니다."""
        return (
            f"QTextEdit {{ background: {colors['memo_bg']}; color: {colors['memo_text']}; border: none; "
            f"selection-background-color: {colors['memo_selection_bg']}; selection-color: {colors['memo_selection_text']}; "
            f"border-bottom-left-radius: {corner(self.radius)}px; border-bottom-right-radius: {corner(self.radius)}px; padding: 10px; }}"
            + self.memo_scrollbar_style(colors)
        )

    def memo_title(self) -> str:
        """메모 창에 표시할 제목 문자열을 반환합니다."""
        return self.app.store.get("memo_titles", {}).get(self.memo_id, "")

    def clean_title(self) -> str:
        """제목 문자열에서 불필요한 공백/기호를 정리합니다."""
        title = self.title_edit.text().strip()
        return title if title and title != "제목 없음" else ""

    def memo_title_style(self, colors: dict[str, str]) -> str:
        """메모 제목 라벨 QSS 스타일 문자열을 만듭니다."""
        return f"QLabel {{ color: {colors['memo_text']}; background: transparent; }}"

    def memo_title_edit_style(self, colors: dict[str, str]) -> str:
        """메모 제목 편집창 QSS 스타일 문자열을 만듭니다."""
        return (
            f"QLineEdit {{ color: {colors['memo_text']}; background: {colors['memo_hover']}; border: none; "
            f"selection-background-color: {colors['memo_selection_bg']}; selection-color: {colors['memo_selection_text']}; "
            f"border-radius: {corner(5)}px; padding: 2px 6px; font-weight: 700; }}"
        )

    def note_preview_style(self, colors: dict[str, str]) -> str:
        """메모 미리보기(Markdown 렌더링) QSS 스타일 문자열을 만듭니다."""
        return (
            f"QTextBrowser {{ background: {colors['memo_bg']}; color: {colors['memo_text']}; border: none; "
            f"selection-background-color: {colors['memo_selection_bg']}; selection-color: {colors['memo_selection_text']}; "
            f"border-bottom-left-radius: {corner(self.radius)}px; border-bottom-right-radius: {corner(self.radius)}px; padding: 10px; }}"
            f"QTextBrowser a {{ color: {colors['accent']}; }}"
            + self.memo_scrollbar_style(colors)
        )

    def memo_scrollbar_style(self, colors: dict[str, str]) -> str:
        """메모 창 스크롤바 QSS 스타일 문자열을 만듭니다."""
        return (
            fancy_scrollbar_style(
                colors["memo_scroll_track"], colors["memo_scroll_handle"], colors["memo_scroll_handle_hover"], colors["memo_scroll_handle"]
            )
            + f"QScrollBar:horizontal {{ background: {colors['memo_scroll_track']}; height: 12px; margin: 0 13px 0 13px; }}"
            f"QScrollBar::handle:horizontal {{ background: {colors['memo_scroll_handle']}; min-width: 28px; border-radius: {corner(5)}px; margin: 3px 1px; }}"
            f"QScrollBar::handle:horizontal:hover {{ background: {colors['memo_scroll_handle_hover']}; }}"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; height: 0; background: transparent; }"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }"
        )

    def refresh_markdown_preview(self) -> None:
        """Markdown 미리보기를 현재 내용으로 다시 렌더링합니다."""
        if self.preview_mode:
            self.render_preview()

    def show_preview_mode(self) -> None:
        """메모를 미리보기 모드로 전환합니다."""
        self.preview_mode = True
        self.render_preview()
        self.text.hide()
        self.preview.show()

    def render_preview(self) -> None:
        StickyMemoWindow.update_tab_stops(self)
        render_memo_preview(self.preview, self.text.toPlainText())

    def update_tab_stops(self) -> None:
        """편집·보기의 Tab 폭을 각 현재 글꼴의 공백 네 칸에 맞춘다."""
        for widget in (self.text, self.preview):
            widget.setTabStopDistance(QFontMetricsF(widget.font()).horizontalAdvance("    "))

    def fit_preview_images(self) -> None:
        fit_memo_preview_images(self.preview)

    def dropped_image_urls(self, mime) -> list[QUrl]:
        """실제 로컬 이미지 파일만 받으며 파일을 복사하거나 이동하지 않습니다."""
        images = []
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_file() and QImageReader(str(path)).canRead():
                images.append(QUrl.fromLocalFile(str(path.resolve())))
        return images

    def insert_image_references(self, urls: list[QUrl], position=None) -> None:
        cursor = self.text.cursorForPosition(position) if position is not None else self.text.textCursor()
        if position is None:
            cursor.movePosition(QTextCursor.End)
        alt = self.tr("memo.image.alt", "이미지")
        references = "\n\n".join(f"![{alt}](<{url.toString(QUrl.FullyEncoded)}>)" for url in urls)
        cursor.beginEditBlock()
        cursor.insertText(f"\n\n{references}\n\n")
        cursor.endEditBlock()
        self.text.setTextCursor(cursor)
        self.show_preview_mode()

    def preview_markdown(self) -> str:
        return memo_preview_markdown(self.text.toPlainText())

    def show_edit_mode(self) -> None:
        """메모를 편집 모드로 전환합니다."""
        self.preview_mode = False
        self.update_tab_stops()
        self.preview.hide()
        self.text.show()
        self.text.setFocus()

    def _show_body_menu(self, body: QTextEdit, pos: QPoint, global_pos: QPoint) -> None:
        document_pos = pos + QPoint(body.horizontalScrollBar().value(), body.verticalScrollBar().value())
        menu = body.createStandardContextMenu(document_pos)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addSeparator()
        pin = menu.addAction(self.tr("memo.window.always_on_top", "최상단 고정"))
        pin.setCheckable(True)
        pin.setChecked(bool(self.windowFlags() & Qt.WindowStaysOnTopHint))
        pin.triggered.connect(self._set_always_on_top)
        menu.popup(global_pos)

    def _set_always_on_top(self, enabled: bool) -> None:
        # Qt hides the top-level widget when its window flags change.
        self.setWindowFlag(Qt.WindowStaysOnTopHint, enabled)
        self.show()

    def eventFilter(self, watched, event) -> bool:
        if hasattr(self, "preview") and watched in (self.text, self.text.viewport(), self.preview, self.preview.viewport()):
            if event.type() == QEvent.ContextMenu and watched in (self.text.viewport(), self.preview.viewport()):
                body = self.text if watched is self.text.viewport() else self.preview
                self._show_body_menu(body, event.pos(), event.globalPos())
                return True
            if event.type() in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop) and event.mimeData().hasUrls():
                images = self.dropped_image_urls(event.mimeData())
                if images:
                    event.setDropAction(Qt.CopyAction)
                    event.accept()
                    if event.type() == QEvent.Drop:
                        position = event.position().toPoint() if watched in (self.text, self.text.viewport()) else None
                        self.insert_image_references(images, position)
                else:
                    event.ignore()
                return True
            if watched is self.preview.viewport() and event.type() == QEvent.Resize:
                self.fit_preview_images()
        if watched is self.title_label and event.type() == QEvent.MouseButtonDblClick:
            self.start_title_edit()
            return True
        if watched is self.title_edit and event.type() == QEvent.FocusOut:
            self.finish_title_edit()
            return False
        if (hasattr(self, "preview") and watched in (self.preview, self.preview.viewport())
                and event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton):
            self.show_edit_mode()
            return True
        if (hasattr(self, "text") and watched is self.text and event.type() == QEvent.FocusOut
                and event.reason() != Qt.PopupFocusReason and self.text.toPlainText().strip()):
            self.show_preview_mode()
        return super().eventFilter(watched, event)

    def memo_close_style(self, colors: dict[str, str]) -> str:
        """메모 창 닫기 버튼 QSS 스타일 문자열을 만듭니다."""
        return (
            f"QPushButton {{ color: {colors['memo_text']}; background: transparent; border: none; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {colors['memo_hover']}; border-radius: {corner(5)}px; }}"
        )

    def start_title_edit(self) -> None:
        """메모 제목 편집을 시작합니다."""
        self.title_edit.setText(self.clean_title())
        self.title_label.hide()
        self.title_edit.show()
        self.title_edit.setFocus()
        self.title_edit.selectAll()

    def finish_title_edit(self) -> None:
        """메모 제목 편집을 마치고 저장합니다."""
        self.title_label.setText(self.clean_title())
        self.title_edit.hide()
        self.title_label.show()
        self._autosave()

    def apply_note_theme(self) -> None:
        """메모 창들에 현재 테마를 다시 적용합니다."""
        c = resolve_note_theme(self.app.store)
        self.colors.update(c)
        self.header.setStyleSheet(f"QFrame {{ background: {c['memo_bar']}; border-top-left-radius: {corner(14)}px; border-top-right-radius: {corner(14)}px; }}")
        self.title_label.setFont(app_font(9, QFont.Bold))
        self.title_edit.setFont(app_font(9, QFont.Bold))
        self.title_label.setStyleSheet(self.memo_title_style(c))
        self.title_edit.setStyleSheet(self.memo_title_edit_style(c))
        self.close_button.setStyleSheet(self.memo_close_style(c))
        self.text.setStyleSheet(self.note_editor_style(c))
        self.preview.setStyleSheet(self.note_preview_style(c))
        self.refresh_markdown_preview()
        self.update()

    def save_now(self, *, keep_open: bool = True) -> None:
        """바뀐 본문과 제목을 확정하고 복원 목록에 반영합니다."""
        if self.save_timer.isActive():
            self.save_timer.stop()
        if self._discard_on_close or getattr(self.app, "skip_exit_flush", False):
            return
        text = self.text.toPlainText().rstrip()
        title = self.clean_title()
        text_changed = text != self._saved_text
        title_changed = title != self._saved_title
        if app_config.runtime_saves_blocked():
            if text_changed or title_changed:
                raise OSError(self.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다."))
            return
        has_content = bool(text or title)

        if has_content:
            if text_changed or not self.app.memo_store.exists(self.memo_id):
                self.app.memo_store.save(self.memo_id, text)
        else:
            self.app.memo_store.delete(self.memo_id)
        self._saved_text = text

        titles_before = self.app.store.get("memo_titles", {})
        open_before = self.app.store.get("open_memos", {})
        try:
            if title_changed:
                titles = dict(titles_before)
                if title:
                    titles[self.memo_id] = title
                else:
                    titles.pop(self.memo_id, None)
                self.app.store.set("memo_titles", titles, notify_topic=None)

            if has_content and keep_open:
                first_save = self.memo_id not in open_before
                self.app.remember_open_memo(self.memo_id, geometry_string(self), flush=title_changed or first_save)
            else:
                self.app.forget_open_memo(self.memo_id, flush=title_changed)
        except OSError:
            # 두 설정은 새 dict로 교체된다. 실패하면 이전 참조를 복구해 다음 저장에 섞이지 않게 한다.
            self.app.store.set("memo_titles", titles_before, notify_topic=None)
            self.app.store.set("open_memos", open_before, notify_topic=None)
            if text_changed:
                self.app.store.notify("memo_content")
            raise
        self._saved_title = title
        if text_changed or title_changed:
            self.app.store.notify("memo_content")

    def has_unsaved_changes(self) -> bool:
        """화면의 본문이나 제목이 마지막으로 저장된 값과 다른지 반환합니다."""
        return self.text.toPlainText().rstrip() != self._saved_text or self.clean_title() != self._saved_title

    def _autosave(self) -> None:
        # 자동 저장 실패는 편집을 유지하고, 닫을 때 사용자에게 선택을 묻는다.
        try:
            self.save_now()
        except OSError:
            logging.getLogger(__name__).exception("memo autosave failed")

    def queue_save(self) -> None:
        """짧은 디바운스 후 저장되도록 예약합니다."""
        if getattr(self.app, "skip_exit_flush", False):
            self.save_timer.stop()
            return
        self.save_timer.start()

    def _remember_geometry(self) -> None:
        if self._discard_on_close or getattr(self.app, "skip_exit_flush", False):
            return
        if hasattr(self, "_saved_text") and (self._saved_text or self.memo_title()):
            self.app.remember_open_memo(self.memo_id, geometry_string(self))

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._remember_geometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._remember_geometry()

    def closeEvent(self, event) -> None:
        if self._discard_on_close or getattr(self.app, "skip_exit_flush", False):
            self.save_timer.stop()
            self.app.memo_windows.pop(self.memo_id, None)
            super().closeEvent(event)
            self.app.store.notify("memo_windows")
            return
        # QApplication.quit()도 closeEvent를 보내므로 앱 종료는 사용자의 메모 닫기와 구분한다.
        quitting = getattr(self.app, "force_quit", False)
        try:
            self.save_now(keep_open=quitting)
        except OSError:
            logging.getLogger(__name__).exception("memo save failed while closing")
            # 앱 종료 경로는 트레이 종료에서 이미 물었고, 세션 종료는 기다려 주지 않는다.
            if not quitting:
                if not app_ui.confirm_discard_unsaved(self.tr, "editor.save_failed.discard", "저장하지 않고 닫기"):
                    event.ignore()
                    return
                self._discard_on_close = True
                # 복원 목록 기록이 실패해도 사용자가 고른 닫기는 진행한다.
                with contextlib.suppress(OSError):
                    self.app.forget_open_memo(self.memo_id, flush=True)
        self.app.memo_windows.pop(self.memo_id, None)
        super().closeEvent(event)
        self.app.store.notify("memo_windows")

    def discard_and_close(self) -> None:
        """삭제 흐름에서 대기 중 저장을 버리고 창을 닫습니다."""
        self._discard_on_close = True
        self.close()

