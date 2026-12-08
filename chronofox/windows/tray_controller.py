"""FoxCalendarApp의 트레이 아이콘과 메뉴를 관리합니다.

TrayController는 ``app``(FoxCalendarApp)을 받아 트레이 관련 상태(``app.tray``,
``app.tray_menu``)를 그대로 app 객체 위에 만든다 — clock/alarms.py의
``getattr(self.app, "tray", None)`` 같은 기존 호출부가 무수정으로 계속 동작해야
하기 때문이다(D8). app은 이 클래스의 메서드를 얇게 위임만 한다.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from chronofox.ui import app_ui
from chronofox.ui.app_corners import corner

if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp


class TrayController:
    """트레이 아이콘 생성, 메뉴 구성/갱신, 활성화 이벤트를 담당합니다."""

    def __init__(self, app: FoxCalendarApp) -> None:
        self.app = app

    def setup_tray(self) -> None:
        """시스템 트레이 아이콘과 메뉴를 초기화합니다."""
        app = self.app
        app.tray = QSystemTrayIcon(app.icon, app)
        app.tray.setToolTip(app.app_display_name())

        app.tray_menu = QMenu()
        app.tray_menu.setAttribute(Qt.WA_TranslucentBackground, True)
        app.tray_menu.setWindowFlags(
            app.tray_menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        app.tray_menu.setStyleSheet(self.tray_menu_style())
        app.tray_menu.aboutToShow.connect(self.update_tray_menu)

        app.tray.setContextMenu(app.tray_menu)
        app.tray.activated.connect(self.handle_tray_activated)
        app.tray.show()

    def tray_menu_style(self, *, item_vertical_padding: int = 5) -> str:
        """트레이 메뉴 QSS 스타일 문자열을 만듭니다."""
        c = self.app.colors

        def hex_to_rgba(hex_str: str, alpha: float) -> str:
            """'#RRGGBB' 색상 문자열을 지정한 alpha의 rgba() CSS 값으로 변환합니다."""
            hex_str = hex_str.lstrip('#')
            if len(hex_str) == 6:
                r = int(hex_str[0:2], 16)
                g = int(hex_str[2:4], 16)
                b = int(hex_str[4:6], 16)
                return f"rgba({r}, {g}, {b}, {int(alpha * 255)})"
            return hex_str

        is_dark = c.get("bg", "#ffffff") in ["#1c1c1e", "#161617"]
        bg_alpha = 0.94 if is_dark else 0.96
        bg_color = hex_to_rgba(c["panel"], bg_alpha)
        text_color = c["text"]
        border_color = c["border"]
        accent_color = c["accent"]

        return (
            f"QMenu {{ "
            f"  background-color: {bg_color}; "
            f"  color: {text_color}; "
            f"  border: 1px solid {border_color}; "
            f"  border-radius: {corner(10)}px; "
            f"  padding: 4px; "
            f"  font-size: 13px; "
            f"}} "
            f"QMenu::item {{ "
            f"  padding: {item_vertical_padding}px 36px {item_vertical_padding}px 6px; "
            f"  margin: 1px 2px; "
            f"  border-radius: {corner(5)}px; "
            f"  background: transparent; "
            f"}} "
            f"QMenu::item:selected {{ "
            f"  background-color: {accent_color}; "
            f"  color: #ffffff; "
            f"}} "
            f"QMenu::separator {{ "
            f"  height: 1px; "
            f"  background-color: {border_color}; "
            f"  margin: 4px 8px; "
            f"}} "
        )

    def update_tray_menu(self) -> None:
        """트레이 메뉴 항목을 현재 상태로 갱신합니다."""
        app = self.app
        app.tray_menu.setStyleSheet(self.tray_menu_style())
        # clear()는 메뉴가 소유한 액션만 지우므로 액션을 메뉴에 붙여 재구성마다 쌓이지 않게 한다.
        app.tray_menu.clear()

        # 1. Alarm status (only when an upcoming alarm exists)
        status_item_added = False
        best_alarm = app.next_alarm_occurrence()
        if best_alarm:
            today = date.today()
            if best_alarm.date() == today:
                day_text = app.tr("detail.when.today", "오늘")
            elif best_alarm.date() == today + timedelta(days=1):
                day_text = app.tr("detail.when.tomorrow", "내일")
            else:
                weekday_keys = [
                    ("calendar.weekday.mon", "월"),
                    ("calendar.weekday.tue", "화"),
                    ("calendar.weekday.wed", "수"),
                    ("calendar.weekday.thu", "목"),
                    ("calendar.weekday.fri", "금"),
                    ("calendar.weekday.sat", "토"),
                    ("calendar.weekday.sun", "일"),
                ]
                key, fallback = weekday_keys[best_alarm.weekday()]
                day_text = app.tr(key, fallback)
            alarm_text = app.tr("clock.next_alarm", "다음 알람 · {day} {time}").format(day=day_text, time=f"{best_alarm:%H:%M}")

            alarm_action = QAction(alarm_text, app.tray_menu)
            alarm_action.triggered.connect(lambda: app.open_clock_tab(3))  # Alarm tab
            app.tray_menu.addAction(alarm_action)
            status_item_added = True

        # 2. Timer status (only while actively running)
        if app.timer_running:
            timer_text = app.tr("clock.tray.timer_running", "타이머 · {time} 남음").format(time=app.format_timer_tray(app.current_timer_remaining_ms()))
            timer_action = QAction(timer_text, app.tray_menu)
            timer_action.triggered.connect(lambda: app.open_clock_tab(2))  # Timer tab
            app.tray_menu.addAction(timer_action)
            status_item_added = True

        # 3. Stopwatch status (only while actively running)
        if app.stopwatch_running:
            stopwatch_text = app.tr("clock.tray.stopwatch_running", "스톱워치 · {time}").format(time=app.format_stopwatch_tray(app.current_stopwatch_elapsed()))
            stopwatch_action = QAction(stopwatch_text, app.tray_menu)
            stopwatch_action.triggered.connect(lambda: app.open_clock_tab(1))  # Stopwatch tab
            app.tray_menu.addAction(stopwatch_action)
            status_item_added = True

        if status_item_added:
            app.tray_menu.addSeparator()

        # 4. Standard items
        clock_action = QAction(app.tr("clock.tools.title", "시계 도구"), app.tray_menu)
        clock_action.triggered.connect(app.open_clock)
        app.tray_menu.addAction(clock_action)

        show_action = QAction(app.tr("tray.open", "크로노폭스 열기"), app.tray_menu)
        show_action.triggered.connect(app.show_calendar)
        app.tray_menu.addAction(show_action)

        todo_action = QAction(app.tr("menu.todo", "해야 할 일"), app.tray_menu)
        todo_action.triggered.connect(app.open_repeat)
        app.tray_menu.addAction(todo_action)

        memo_action = QAction(app.tr("tray.new_memo", "새 메모"), app.tray_menu)
        memo_action.triggered.connect(app.create_memo)
        app.tray_menu.addAction(memo_action)

        settings_action = QAction(app.tr("tray.settings", "설정"), app.tray_menu)
        settings_action.triggered.connect(app.open_settings)
        app.tray_menu.addAction(settings_action)

        # 전역 단축키 등록에 실패해도 트레이에서 빠른 입력을 열 수 있다.
        quick_input_action = QAction(app.tr("quick.tray.label", "빠른 입력"), app.tray_menu)
        quick_input_action.triggered.connect(app.open_quick_input)
        app.tray_menu.addAction(quick_input_action)

        # 메뉴를 열 때마다 store에서 읽으므로 핀 상태 구독은 필요 없다.
        app.tray_menu.addSeparator()
        pin_action = QAction(app.tr("pin.tray.label", "핀 모드"), app.tray_menu)
        pin_action.setCheckable(True)
        pin_action.setChecked(bool(app.store.get("pin_mode", False)))
        pin_action.toggled.connect(self.toggle_pin_mode)
        app.tray_menu.addAction(pin_action)

        app.tray_menu.addSeparator()

        quit_action = QAction(app.tr("tray.quit", "종료"), app.tray_menu)
        quit_action.triggered.connect(app.quit_from_tray)
        app.tray_menu.addAction(quit_action)

    def toggle_pin_mode(self, checked: bool) -> None:
        """트레이에서 메인 창의 핀 모드를 전환합니다."""
        self.app.set_pin_mode(checked)

    def refresh_tray_texts(self) -> None:
        """언어가 바뀐 뒤 트레이 아이콘 툴팁을 다시 그립니다."""
        app = self.app
        if hasattr(app, "tray"):
            app.tray.setToolTip(app.app_display_name())

    def handle_tray_activated(self, reason) -> None:
        """트레이 아이콘 클릭/더블클릭 이벤트를 처리합니다."""
        app = self.app
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if app.isVisible() and app.isActiveWindow():
                app.hide()
            else:
                app.show_calendar()

    def quit_from_tray(self) -> None:
        """트레이 메뉴에서 앱을 종료합니다."""
        app = self.app
        if not getattr(app, "skip_exit_flush", False):
            failed = False
            try:
                app.persist_open_windows()
            except OSError:
                logging.getLogger(__name__).exception("save before quit failed")
                failed = True
            if failed or app.window_manager.has_unsaved_editors():
                if not app_ui.confirm_discard_unsaved(app.tr, "editor.save_failed.quit", "저장하지 않고 종료"):
                    return
                # Qt는 이 뒤에도 각 창의 closeEvent와 aboutToQuit에서 저장을 시도한다.
                app.skip_exit_flush = True
        app.force_quit = True
        QApplication.quit()
