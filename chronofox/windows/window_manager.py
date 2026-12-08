"""FoxCalendarApp의 창 생성, 탐색, 영속화를 관리합니다.

창 슬롯 속성은 기존 호출 계약을 위해 app에 유지하고 생성·탐색·저장만 위임받습니다.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from chronofox.core.app_constants import SAVE_DEBOUNCE_MS
from chronofox.detail_schedule import DetailScheduleWindow
from chronofox.ui.app_ui import clamp_window_position, geometry_string
from chronofox.windows.memo_window import StickyMemoWindow
from chronofox.windows.quick_input_window import QuickInputWindow
from chronofox.windows.schedule_window import ScheduleWindow

if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp


class WindowManager:
    """일정/설정/검색/세부일정/시계/할일/메모 창의 열기·복원·영속을 담당합니다."""

    def __init__(self, app: FoxCalendarApp) -> None:
        self.app = app
        self._memo_config_timer: QTimer | None = None
        self._memo_config_dirty = False

    # 일정
    def open_schedule_near(self, day) -> None:
        """가장 가까운 일정 창을 찾아 엽니다."""
        app = self.app
        app.selected_day = day
        app.render_calendar()
        width, height = 430, 360
        sender = app.sender()
        if isinstance(sender, QWidget):
            point = sender.mapToGlobal(QPoint(12, 28))
            screen = QApplication.screenAt(point) or QApplication.primaryScreen()
            x, y = clamp_window_position(width, height, point.x(), point.y(), screen.availableGeometry())
            geometry = f"{width}x{height}+{x}+{y}"
        else:
            geometry = None
        self.open_schedule(day, geometry)

    def open_schedule(self, day, geometry: str | None = None) -> None:
        """특정 날짜의 일정 창을 엽니다."""
        app = self.app
        key = day.isoformat()
        if key in app.schedule_windows and app.schedule_windows[key].isVisible():
            app.schedule_windows[key].raise_()
            app.schedule_windows[key].activateWindow()
            return
        if geometry is None:
            width, height = 430, 360
            anchor = app.geometry()
            screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
            x, y = clamp_window_position(width, height, anchor.x() + 32, anchor.y() + 64, screen.availableGeometry())
            geometry = f"{width}x{height}+{x}+{y}"
        window = ScheduleWindow(app, day, geometry)
        app.schedule_windows[key] = window
        window.show()

    # 허브 진입점
    def open_settings(self, page: str | None = None) -> None:
        """설정 창 대신 허브를 설정 섹션으로 엽니다.

        ``page``가 있으면 설정 탭 target으로 변환합니다.

        `isinstance` 가드: `QAction.triggered`/`QPushButton.clicked`에 이 메서드를
        람다 없이 직접 connect하면 Qt가 클릭 시의 `checked`(bool)를 이 자리에 채워
        넣는다 — 트레이·헤더 메뉴의 "설정" 항목이 그 패턴이라(체크 불가능한 액션이라
        항상 `False`), 문자열이 아닌 값은 target 계산에서 무시한다."""
        self.open_detail_schedule()
        target = f"page:{page}" if isinstance(page, str) and page else None
        self.app.detail_window.show_section("settings", target)

    def open_search(self, query: str = "") -> None:
        """허브 검색창으로 이동하고, 검색창이 없는 설정에서는 오늘 화면을 엽니다."""
        self.open_detail_schedule()
        hub = self.app.detail_window
        if hub.section == "settings":
            hub.show_section("today")
        hub.raise_()
        hub.activateWindow()
        if query:
            hub.search_input.setText(query)
        hub.search_input.setFocus()

    def open_detail_schedule(self) -> None:
        """세부 일정(월간/작업/보관함) 창을 엽니다."""
        app = self.app
        if app.detail_window and app.detail_window.isVisible():
            app.detail_window.raise_()
            app.detail_window.activateWindow()
            return
        app.detail_window = DetailScheduleWindow(app)
        app.detail_window.show()

    def open_clock(self) -> None:
        """단일 도구 창을 마지막 사용 탭으로 엽니다."""
        from chronofox.windows.clock_tools_window import ClockToolsWindow

        window = getattr(self.app, "clock_tools_window", None)
        if window is None:
            window = ClockToolsWindow(self.app)
            self.app.clock_tools_window = window
        window.show()
        window.raise_()
        window.activateWindow()

    def open_clock_tab(self, index: int) -> None:
        """기존 탭 인덱스를 독립 도구 또는 허브 알람으로 연결합니다."""
        if index == 3:
            self.open_detail_schedule()
            self.app.detail_window.show_section("alarms")
            return
        self.open_clock()
        self.app.clock_tools_window.select_tab({0: "clock", 1: "stopwatch", 2: "timer"}.get(index, "timer"))

    def open_repeat(self) -> None:
        """할 일 진입점을 허브의 tasks 섹션으로 연결합니다."""
        self.open_detail_schedule()
        self.app.detail_window.show_section("tasks")

    def open_quick_input(self) -> None:
        """빠른 입력창을 열고 이미 표시 중이면 재사용합니다.
        아니면 매번 새로 만든다 — 다른 창들(search/settings/repeat 등)과 같은 관례다."""
        app = self.app
        if app.quick_input_window and app.quick_input_window.isVisible():
            app.quick_input_window.raise_()
            app.quick_input_window.activateWindow()
            return
        app.quick_input_window = QuickInputWindow(app)
        app.quick_input_window.show()
        app.quick_input_window.raise_()
        app.quick_input_window.activateWindow()

    def reopen_settings(self) -> None:
        """설정 화면(허브 설정 섹션)을 다시 그려 최신 상태로 갱신합니다.

        허브 창을 닫지 않고 현재 자리에서 다시 구성합니다."""
        self.open_settings()
        if self.app.detail_window is not None:
            self.app.detail_window.build_ui()

    # 메모
    def create_memo(self) -> None:
        """새 메모 창을 만들고 엽니다."""
        memo_id = datetime.now().strftime("%Y%m%d%H%M%S%f")
        self.open_memo(memo_id)

    def open_memo(self, memo_id: str, geometry: str | None = None) -> None:
        """기존 메모 창을 엽니다."""
        app = self.app
        hub = getattr(app, "detail_window", None)
        if hub is not None and hub.has_archive_draft(memo_id):
            hub.show_section("archive", memo_id)
            hub.show()
            hub.raise_()
            hub.activateWindow()
            return
        if memo_id in app.memo_windows and app.memo_windows[memo_id].isVisible():
            app.memo_windows[memo_id].raise_()
            return
        window = StickyMemoWindow(app, memo_id, geometry)
        app.memo_windows[memo_id] = window
        if app.memo_has_content(memo_id):
            self.remember_open_memo(memo_id, geometry_string(window))
        window.show()
        window.raise_()
        app.store.notify("memo_windows")

    def restore_open_memos(self) -> None:
        """복원 목록에 남아 있고 내용이 있는 메모창만 다시 엽니다."""
        app = self.app
        for memo_id, geometry in list(app.store.get("open_memos", {}).items()):
            if app.memo_has_content(memo_id):
                self.open_memo(memo_id, geometry)
            else:
                self.forget_open_memo(memo_id)

    def delete_memo(self, memo_id: str) -> None:
        """열린 창의 종료 저장으로 되살아나지 않도록 메모와 메타데이터를 삭제합니다."""
        app = self.app
        window = app.memo_windows.get(memo_id)
        if window is not None:
            window.discard_and_close()
        app.memo_store.delete(memo_id)

        titles = dict(app.store.get("memo_titles", {}))
        titles.pop(memo_id, None)
        app.store.set("memo_titles", titles)
        self.forget_open_memo(memo_id, flush=True)

    def remember_open_memo(self, memo_id: str, geometry: str, *, flush: bool = False) -> None:
        """최신 창 위치를 반영하고 열린 메모들의 설정 쓰기를 함께 예약합니다."""
        app = self.app
        if getattr(app, "skip_exit_flush", False):
            return
        open_memos = app.store.get("open_memos", {})
        changed = open_memos.get(memo_id) != geometry
        if changed:
            app.store.set("open_memos", {**open_memos, memo_id: geometry}, notify_topic=None)
        if changed or flush:
            self._queue_memo_config(flush=flush)

    def forget_open_memo(self, memo_id: str, *, flush: bool = False) -> None:
        """닫힌 메모 창을 복원 목록에서 제거하고 즉시 기록합니다."""
        app = self.app
        if getattr(app, "skip_exit_flush", False):
            return
        open_memos = app.store.get("open_memos", {})
        if memo_id in open_memos:
            updated = dict(open_memos)
            del updated[memo_id]
            app.store.set("open_memos", updated, notify_topic=None)
            flush = True
        if flush:
            self._queue_memo_config(flush=True)

    def _queue_memo_config(self, *, flush: bool) -> None:
        self._memo_config_dirty = True
        if flush:
            self._flush_memo_config()
            return
        if self._memo_config_timer is None:
            self._memo_config_timer = QTimer(self.app)
            self._memo_config_timer.setSingleShot(True)
            self._memo_config_timer.timeout.connect(self._autosave_memo_config)
        self._memo_config_timer.start(SAVE_DEBOUNCE_MS)

    def _autosave_memo_config(self) -> None:
        try:
            self._flush_memo_config()
        except OSError:
            logging.getLogger(__name__).exception("deferred memo configuration save failed")

    def _flush_memo_config(self) -> None:
        if self._memo_config_dirty and not getattr(self.app, "skip_exit_flush", False):
            self.app.store.save_config()
        self._clear_memo_config_queue()

    def _clear_memo_config_queue(self) -> None:
        if self._memo_config_timer is not None and self._memo_config_timer.isActive():
            self._memo_config_timer.stop()
        self._memo_config_dirty = False

    def persist_open_memos(self) -> None:
        """종료 직전에 열린 메모의 내용과 위치를 한 번 더 저장합니다.

        복원 직후에는 열린 메모의 옛 내용이 복원본을 덮지 않도록 flush를 건너뜁니다.
        """
        app = self.app
        if getattr(app, "skip_exit_flush", False):
            return
        for _memo_id, window in list(app.memo_windows.items()):
            if window.isVisible():
                window.save_now()
        self._flush_memo_config()

    def persist_open_windows(self, *, include_hub_drafts: bool = True) -> None:
        """열린 편집창을 저장하며, 숨기기에서는 허브의 명시적 저장 초안을 제외합니다."""
        app = self.app
        if getattr(app, "skip_exit_flush", False):
            return
        tools_window = getattr(app, "clock_tools_window", None)
        if tools_window is not None:
            app.store.set("clock_tools_geometry", geometry_string(tools_window), notify_topic=None)
        first_error = None
        for window in [*app.memo_windows.values(), *app.schedule_windows.values()]:
            if not window.isVisible():
                continue
            try:
                if window.save_now() is False:
                    raise OSError(app.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다."))
            except OSError as error:
                # 한 창의 오류가 다른 창에서 저장할 수 있는 초안까지 버리게 해서는 안 된다.
                if first_error is None:
                    first_error = error
        hub = getattr(app, "detail_window", None)
        if include_hub_drafts and hub is not None:
            try:
                hub.persist_archive_drafts()
            except OSError as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error
        app.save()
        self._clear_memo_config_queue()

    def persist_open_schedules(self) -> None:
        """ICS에 포함할 일정창의 최신 편집만 저장합니다."""
        app = self.app
        if getattr(app, "skip_exit_flush", False):
            return
        first_error = None
        for window in list(app.schedule_windows.values()):
            if not window.isVisible():
                continue
            try:
                if window.save_now() is False:
                    raise OSError(app.tr("editor.save_failed.read_only", "저장 보호 모드에서는 편집 내용을 저장할 수 없습니다."))
            except OSError as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error

    def has_unsaved_editors(self) -> bool:
        """열린 메모·일정창 중 저장되지 못한 편집이 있는지 반환합니다."""
        app = self.app
        hub = getattr(app, "detail_window", None)
        if hub is not None and hub.has_unsaved_memos():
            return True
        windows = [*app.memo_windows.values(), *app.schedule_windows.values()]
        return any(window.isVisible() and window.has_unsaved_changes() for window in windows)

    def recall_hidden_memos(self) -> None:
        """복원 대상 메모를 달력 근처로 다시 모아 화면 밖 메모를 회수합니다."""
        app = self.app
        active_ids = [
            memo_id
            for memo_id in app.store.get("open_memos", {})
            if app.memo_has_content(memo_id)
        ]
        if not active_ids:
            return

        anchor = app.geometry()
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        available = screen.availableGeometry()
        base_x, base_y = clamp_window_position(280, 260, anchor.x() + 24, anchor.y() + 54, available, margin=12)

        for index, memo_id in enumerate(active_ids):
            window = app.memo_windows.get(memo_id)
            if window is None or not window.isVisible():
                self.open_memo(memo_id, app.store.get("open_memos", {}).get(memo_id))
                window = app.memo_windows.get(memo_id)
            if window is None:
                continue

            offset = index * 28
            x, y = clamp_window_position(window.width(), window.height(), base_x + offset, base_y + offset, available, margin=12)
            window.move(x, y)
            window.show()
            window.raise_()
            window.activateWindow()
            self.remember_open_memo(memo_id, geometry_string(window))
