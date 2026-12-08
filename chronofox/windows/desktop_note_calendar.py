"""ChronoFox 데스크톱 앱의 진입점. 바탕화면 캘린더 메인 창 FoxCalendarApp을 정의하고
서비스(PlanService/TrayController/WindowManager/AppStore)를 조립해 실행한다."""

from __future__ import annotations

import logging
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from subprocess import Popen
from typing import TYPE_CHECKING

try:
    from PySide6.QtCore import QEvent, QLocale, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QFont, QFontInfo, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMenu,
        QMessageBox,
        QSlider,
        QSystemTrayIcon,
        QVBoxLayout,
        QWidget,
        QWidgetAction,
    )
except ImportError as exc:
    raise SystemExit(
        "PySide6가 설치되어 있지 않습니다.\n"
        "터미널에서 아래 명령을 먼저 실행해 주세요:\n\n"
        "python -m pip install PySide6"
    ) from exc

from chronofox.clock.alarms import ClockAlarmMixin
from chronofox.core import app_constants, clock_domain
from chronofox.core.app_config import (
    RecoveryNotice,
    backup_snapshot,
    consume_recovery_notices,
    create_backup_archive,
    load_config,
    load_data,
    save_config,
    save_data,
)
from chronofox.core.app_constants import (
    APP_ICON_PATH,
    APP_NAME,
    DEFAULT_CALENDAR_GEOMETRY,
    DEFAULT_FONT_FAMILY,
    LEGACY_STARTUP_PATH,
    REPO_ROOT,
    STARTUP_PATH,
)
from chronofox.core.app_crash import install_crash_handler
from chronofox.core.app_domain import PlanService, TaskService
from chronofox.core.app_hotkey import DEFAULT_QUICK_HOTKEY
from chronofox.core.app_instance import RESTART_WAIT_ARGUMENT, RESTART_WAIT_MS, acquire_instance_lock
from chronofox.core.app_integrations import export_ics
from chronofox.core.app_logging import setup_logging
from chronofox.core.app_models import MemoStore
from chronofox.core.app_scheduler import NotificationScheduler
from chronofox.core.app_startup import (
    build_startup_command,
    set_startup_registration,
    startup_registration_enabled,
)
from chronofox.core.app_store import AppStore
from chronofox.core.calendar_arrangement import (
    calendar_date_label,
    calendar_dates_for_arrangement,
    calendar_week_numbers,
    normalized_calendar_arrangement,
    shift_calendar_anchor,
)
from chronofox.core.holiday_cache import cache_key as holiday_cache_key
from chronofox.core.holiday_cache import entry_from_holidays as holiday_entry_from_holidays
from chronofox.core.holiday_cache import entry_to_holidays as holiday_entry_to_holidays
from chronofox.core.holiday_cache import prune as prune_holiday_cache
from chronofox.core.holiday_cache import read_cache_file as read_holiday_cache_file
from chronofox.core.holiday_cache import write_cache_file as write_holiday_cache_file
from chronofox.core.holiday_country import detect_country_windows, resolve_country, resolve_language
from chronofox.core.task_logic import naive_local_datetime
from chronofox.detail_schedule import DetailScheduleWindow
from chronofox.ui.app_corners import corner, normalized_corner_style, sync_corner_style
from chronofox.ui.app_i18n import TrMixin, normalize_language, translate
from chronofox.ui.app_styles import (
    calendar_agenda_entries,
    calendar_bar_summary,
    calendar_cell_style,
    calendar_dot_summary,
    calendar_geometry_for_style,
    calendar_layout_preset,
    calendar_text_summary,
    calendar_week_dates,
    desktop_bar_height,
    desktop_cell_text_flow,
    holiday_name_rect,
    normalized_calendar_style,
)
from chronofox.ui.app_theme import contrast_text_color, prettify_holiday_name, resolve_calendar_theme, resolve_note_theme, resolve_theme
from chronofox.ui.app_ui import (
    app_font,
    clear_layout,
    geometry_string,
    load_app_font,
    parse_geometry,
    set_active_font_family,
    visible_window_position,
)
from chronofox.ui.app_widgets import IconButton, RoundedContentFrame, RoundedWindow
from chronofox.windows.global_hotkey import GlobalHotkeyController
from chronofox.windows.immersive_ink import ImmersiveInkController
from chronofox.windows.pending_items_window import PendingItemsWindow, PeriodHeading, bind_pending_drop
from chronofox.windows.schedule_window import ScheduleWindow
from chronofox.windows.tray_controller import TrayController
from chronofox.windows.update_controller import UpdateController
from chronofox.windows.window_manager import WindowManager

if TYPE_CHECKING:
    from chronofox.windows.memo_window import StickyMemoWindow
    from chronofox.windows.quick_input_window import QuickInputWindow


class _CalendarSelectionFilter(QObject):
    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.MouseButtonPress:
            self.parent().handle_calendar_pointer(watched, event)
        return False


class DayCell(QWidget):
    """달력의 날짜 한 칸을 직접 그리는 위젯입니다."""

    clicked = Signal(date)
    double_clicked = Signal(date)
    move_requested = Signal(date)
    add_requested = Signal(date)
    # (드래그를 시작한 날짜, 현재 포인터의 전역 좌표) — 어느 셀 위인지는 앱이 판정한다.
    range_drag_moved = Signal(date, QPoint)
    range_drag_finished = Signal(date, QPoint)

    ADD_BUTTON_SIZE = 18

    def __init__(self, colors: dict[str, str]) -> None:
        super().__init__()
        self.colors = colors
        # calendar_cell_style()이 계산한 구조 토큰만 소비하고 프리셋 이름으로 분기하지 않는다.
        self.style: dict = {}
        self.day = date.today()
        self.date_label = str(self.day.day)
        self.lines: list[str] = []
        self.line_overflow = 0
        self.plan_bars: list[dict] = []
        self.plan_bars_full: list[dict] = []
        self.holiday = ""
        self.state = "normal"
        self.hovered = False
        self.keyboard_focus = False
        self.range_marked = False
        self._press_pos: QPoint | None = None
        self._range_dragging = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(86)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_data(
        self,
        day: date,
        lines: list[str],
        state: str,
        holiday: str = "",
        plan_bars: list[dict] | None = None,
        line_overflow: int = 0,
        date_label: str | None = None,
    ) -> None:
        """달력 날짜 셀에 표시할 날짜/일정 요약/상태/공휴일/계획 막대 데이터를 채웁니다."""
        self.day = day
        self.date_label = date_label if date_label is not None else str(day.day)
        self.setAccessibleName(day.isoformat())
        # text 모드는 셀의 현재 높이로 paint 시점에 표시량을 정한다. 여기서 먼저
        # 3줄로 자르면 창을 늘려도 복구할 원본이 없으므로 전체 요약을 보관한다.
        self.lines = list(lines)
        self.line_overflow = max(0, int(line_overflow))
        bars = plan_bars or []
        # 미니멀 모드의 "+N"은 잘라내기 전 전체 목록을 기준으로 계산한다.
        self.plan_bars_full = bars
        self.plan_bars = bars[:3]
        self.holiday = holiday
        self.state = state
        self.update()

    def add_button_rect(self) -> QRect:
        size = self.ADD_BUTTON_SIZE
        if self.style.get("date_alignment") == "right":
            return QRect(6, 5, size, size)
        return QRect(self.width() - size - 6, 5, size, size)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        self.keyboard_focus = False
        point = event.position().toPoint()
        if self.hovered and self.add_button_rect().contains(point):
            self.add_requested.emit(self.day)
            event.accept()
            return
        self._press_pos = point
        self._range_dragging = False
        self.clicked.emit(self.day)
        # 셀 드래그는 기간 선택이므로 창 이동용으로 부모에 넘기지 않는다.
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is not None and not event.buttons() & Qt.LeftButton:
            # 놓기 이벤트를 받지 못한 드래그(창 전환·알림 창 등)가 남지 않게 한다.
            self.cancel_range_drag()
        if self._press_pos is not None and event.buttons() & Qt.LeftButton:
            point = event.position().toPoint()
            if not self._range_dragging and (point - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                self._range_dragging = True
            if self._range_dragging:
                self.range_drag_moved.emit(self.day, event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._press_pos is not None:
            dragging = self._range_dragging
            self._press_pos = None
            self._range_dragging = False
            if dragging:
                self.range_drag_finished.emit(self.day, event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            # QWidget 기본 구현은 mousePressEvent를 다시 불러 두 번째 클릭이 드래그를
            # 시작하므로, 더블클릭은 여기서 끝낸다.
            self.cancel_range_drag()
            self.double_clicked.emit(self.day)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def cancel_range_drag(self) -> None:
        if self._press_pos is None and not self._range_dragging:
            return
        self._press_pos = None
        self._range_dragging = False
        self.update()

    def event(self, event) -> bool:
        if event.type() == QEvent.UngrabMouse:
            self.cancel_range_drag()
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        self.keyboard_focus = True
        self.update()
        offsets = {Qt.Key_Left: -1, Qt.Key_Right: 1, Qt.Key_Up: -7, Qt.Key_Down: 7}
        if event.key() in offsets:
            self.move_requested.emit(self.day + timedelta(days=offsets[event.key()]))
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.double_clicked.emit(self.day)
        elif event.key() == Qt.Key_Space:
            self.clicked.emit(self.day)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def focusInEvent(self, event) -> None:
        self.keyboard_focus = event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def enterEvent(self, event) -> None:
        self.hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        colors = self.colors
        style = self.style
        # build_ui가 style dict를 연결하기 전에도 안전하게 그릴 방어 기본값이다.
        today_style = style.get("today_style", "outline")
        tile = style.get("cell_tile", False)
        tile_radius = corner(style.get("tile_radius", 10))
        tile_margin = style.get("tile_margin", 3)
        # 이머시브 잉크는 앱 테마가 아니라
        # ImmersiveInkController가 벽지 밝기로 고른 style["ink"]/"ink_soft"/"ink_faint"/
        # "ink_accent" 토큰을 쓴다.
        ink_mode = bool(style.get("ink_mode", False))

        bg = style.get("normal_bg", colors["cell"])
        fg = colors["text"]
        if ink_mode:
            fg = style.get("ink", fg)
            if self.state == "other":
                fg = style.get("ink_faint", fg)
            elif self.state == "holiday":
                fg = style.get("ink_accent", fg)
            bg = None  # cell_fill/state_fill이 항상 False라 아래 fillRect에서 쓰이지 않는다.
        elif self.state == "other":
            bg, fg = colors["other"], colors["other_text"]
        elif self.state == "today":
            if today_style == "tile":
                bg, fg = colors["accent"], "#ffffff"
            elif today_style == "circle":
                fg = colors["today_text"]
            else:
                bg, fg = colors["today_bg"], colors["today_text"]
        elif self.state == "selected":
            bg, fg = colors["selected_bg"], colors["selected_text"]
        elif self.state == "holiday":
            bg, fg = bg, colors["holiday"]

        painter = QPainter(self)
        rect = self.rect()
        if tile:
            paint_rect = rect.adjusted(tile_margin, tile_margin, -tile_margin, -tile_margin)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(bg))
            painter.drawRoundedRect(paint_rect, tile_radius, tile_radius)
        else:
            paint_rect = rect
            # cell_fill은 일반 셀, state_fill은 오늘·선택 셀의 배경을 제어한다.
            if style.get("cell_fill", True) or (
                style.get("state_fill", True) and self.state in {"today", "selected"}
            ):
                painter.fillRect(rect, QColor(bg))

        if self.hovered and self.state not in {"selected", "today"}:
            hover_base = style.get("chip", colors.get("button_hover", colors["panel2"])) if ink_mode else colors.get("button_hover", colors["panel2"])
            hover = QColor(hover_base)
            hover.setAlpha(68)
            if tile:
                painter.setPen(Qt.NoPen)
                painter.setBrush(hover)
                painter.drawRoundedRect(paint_rect, tile_radius, tile_radius)
            else:
                painter.fillRect(rect, hover)

        if self.range_marked:
            mark = QColor(style.get("ink_accent", colors["accent"]) if ink_mode else colors["accent"])
            mark.setAlpha(64)
            if tile:
                painter.setPen(Qt.NoPen)
                painter.setBrush(mark)
                painter.drawRoundedRect(paint_rect, tile_radius, tile_radius)
            else:
                painter.fillRect(rect, mark)

        if style.get("draw_grid", True):
            grid_color = QColor(colors["grid"])
            grid_color.setAlpha(int(style.get("grid_alpha", 255)))
            painter.setPen(QPen(grid_color, float(style.get("grid_width", 0.55))))
            painter.setBrush(Qt.NoBrush)
            if style.get("grid_mode") == "horizontal":
                painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
            else:
                painter.drawRect(rect.adjusted(0, 0, -1, -1))

        painter.setBrush(Qt.NoBrush)
        if ink_mode:
            pass  # 오늘/선택 밑줄은 날짜 숫자를 그린 뒤에 그 아래로 긋는다(아래 참조).
        elif self.state == "selected":
            painter.setPen(QPen(QColor(colors["selected_border"]), 2.0))
            if tile:
                painter.drawRoundedRect(paint_rect.adjusted(1, 1, -1, -1), tile_radius, tile_radius)
            else:
                painter.drawRect(rect.adjusted(1, 1, -2, -2))
        elif self.state == "today" and today_style == "outline":
            painter.setPen(QPen(QColor(colors["today_border"]), 2.0))
            painter.drawRect(rect.adjusted(1, 1, -2, -2))
        elif self.state == "today" and today_style == "top_marker":
            painter.fillRect(
                QRect(int(style.get("date_x", 10)), 0, int(style.get("today_marker_width", 28)), int(style.get("today_marker_height", 3))),
                QColor(colors["accent"]),
            )

        if self.hasFocus() and self.keyboard_focus:
            painter.setPen(QPen(QColor(style.get("ink_accent", colors["accent"])), 2, Qt.DotLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.rect().adjusted(3, 3, -4, -4))

        date_color = fg
        if ink_mode:
            # 목업(v1): 토요일은 별도 색이 없고, 일요일·공휴일만 ink_accent다. holiday
            # 상태는 위에서 이미 fg=ink_accent로 정해졌다.
            if self.state != "other" and self.state != "holiday" and self.day.weekday() == 6:
                date_color = style.get("ink_accent", fg)
        else:
            if self.state != "other":
                if self.day.weekday() == 5:
                    date_color = colors["saturday"]
                elif self.day.weekday() == 6:
                    date_color = colors["sunday"]
                if self.state == "holiday":
                    date_color = colors["holiday"]
            if self.state == "today" and today_style in {"tile", "circle"}:
                date_color = "#ffffff"
            elif self.state == "today" and today_style == "top_marker":
                date_color = colors["accent"]

        date_x = int(style.get("date_x", 10))
        date_baseline = int(style.get("date_baseline", 20))
        num_font = app_font(int(style.get("date_font_size", 9)), QFont.Weight(int(style.get("date_font_weight", QFont.Bold))))
        painter.setFont(num_font)
        date_text = self.date_label
        date_width = painter.fontMetrics().horizontalAdvance(date_text)
        if self.state == "today" and today_style == "circle":
            metrics_num = painter.fontMetrics()
            digits = date_text
            text_width = metrics_num.horizontalAdvance(digits)
            diameter = max(text_width + 10, 18)
            cx = 10 + text_width / 2
            cy = 20 - metrics_num.ascent() / 2
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["accent"]))
            if "/" in date_text:
                # 월/일 너비로 원을 키우면 윗변과 일정 영역을 침범하므로 높이는 유지한다.
                marker_height = 18
                marker = QRectF(cx - diameter / 2, cy - marker_height / 2, diameter, marker_height)
                painter.drawRoundedRect(marker, marker_height / 2, marker_height / 2)
            else:
                circle_rect = QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter)
                painter.drawEllipse(circle_rect)
            painter.setBrush(Qt.NoBrush)
        scrim_active = ink_mode and bool(style.get("scrim_active", False))
        if scrim_active and style.get("date_alignment") != "right":
            # 혼합 밝기 벽지에서는 QPainterPath 획으로 저비용 헤일로를 먼저 그린다.
            self._draw_ink_text(painter, 10, 20, date_text, date_color, style.get("veil", "#00000080"))
        else:
            painter.setPen(QColor(date_color))
            if style.get("date_alignment") == "right":
                painter.drawText(QRect(8, 4, max(10, self.width() - 16), 18), Qt.AlignRight | Qt.AlignVCenter, date_text)
            else:
                painter.drawText(date_x, date_baseline, date_text)

        if ink_mode and self.state in {"today", "selected"}:
            # 목업의 `border-bottom`을 셀 밑변에 그대로 옮기면, 실제 셀은 높이가 120px라
            # 밑줄이 날짜에서 한참 떨어져 뜬다 — 사용자가 "이 가로 막대는 뭐냐"고 물은
            # 지점이다(2026-08-02). CSS 선언이 아니라 의도("이 날짜가 오늘")를 옮겨,
            # 숫자 바로 아래에 숫자 너비만큼만 긋는다.
            digits = date_text
            painter.setFont(num_font)
            text_width = painter.fontMetrics().horizontalAdvance(digits)
            underline_y = 24
            if style.get("date_alignment") == "right":
                right_edge = max(10, self.width() - 8)
                x_start, x_end = right_edge - text_width, right_edge
            else:
                x_start, x_end = 10, 10 + text_width
            painter.setPen(QPen(QColor(style.get("ink", fg)), 2.0 if self.state == "today" else 1.0))
            painter.drawLine(x_start, underline_y, x_end, underline_y)

        if self.holiday:
            if ink_mode:
                holiday_color = style.get("ink_faint", fg) if self.state == "other" else style.get("ink_soft", fg)
            else:
                holiday_color = colors["other_text"] if self.state == "other" else colors["holiday"]
            holiday_font = app_font(8)
            painter.setFont(holiday_font)
            painter.setPen(QColor(holiday_color))
            metrics = painter.fontMetrics()
            # 날짜와 공휴일 이름의 겹침 방지는 순수 좌표 함수 한 곳에서 책임진다.
            hx, hy, hw, hh, halign = holiday_name_rect(
                self.width(), str(style.get("date_alignment", "left")), date_width,
            )
            if "holiday_y" in style:
                hx += max(0, date_x - 10)
                hw = max(0, hw - max(0, date_x - 10))
                hy = int(style["holiday_y"])
            holiday_rect = QRect(hx, hy, hw, hh)
            add_rect = self.add_button_rect()
            if self.hovered and holiday_rect.intersects(add_rect):
                # 호버 중에는 + 버튼이 공휴일 이름을 가리지 않도록 버튼 쪽을 비운다.
                if add_rect.center().x() > holiday_rect.center().x():
                    holiday_rect.setRight(add_rect.left() - 4)
                else:
                    holiday_rect.setLeft(add_rect.right() + 4)
            holiday_align = (Qt.AlignLeft if halign == "left" else Qt.AlignRight) | Qt.AlignVCenter
            painter.drawText(
                holiday_rect,
                holiday_align,
                metrics.elidedText(self.holiday, Qt.ElideRight, holiday_rect.width()),
            )

        chip_mode = style.get("chip_mode", "bar")
        visible_lines = self.lines[:3]
        visible_overflow = self.line_overflow
        line_step = 16
        base_y = int(style.get("text_base_y", 34))
        text_x = int(style.get("text_x", 10))
        if chip_mode == "dot":
            painter.setFont(app_font(9))
            metrics = painter.fontMetrics()
            y = self._paint_plan_dots(painter, colors, style, base_y)
            # _paint_plan_dots는 "+N" 배지를 위해 폰트를 7pt로 바꿔둘 수 있으므로,
            # 아래 일정 텍스트가 그 폰트를 물려받지 않도록 되돌린다.
            painter.setFont(app_font(9))
        elif chip_mode == "bar":
            painter.setFont(app_font(9))
            metrics = painter.fontMetrics()
            # capacity는 셀 높이가 실제로 그릴 수 있는 줄 수다.
            # calendar_bar_summary가 lane이 낮은 막대부터 capacity개를 고르고, 선택된
            # 막대는 원래 lane이 아니라 순번(rank)으로 그려 항상 셀에 맞도록 한다.
            shown_bars, remaining = self.bar_mode_summary(base_y)
            for rank, plan in enumerate(shown_bars):
                y = base_y + rank * 18
                color = QColor(plan.get("color", colors["accent"]))
                color.setAlpha(180)
                # 실제 행 경계에서는 다음 행의 막대와 떨어져 있음을 드러낸다.
                first_weekday = int(style.get("first_weekday", 6))
                week_start = self.day.weekday() == first_weekday
                week_end = self.day.weekday() == (first_weekday + 6) % 7
                x = (2 if week_start else -2) if plan.get("from_prev") else 10
                right_margin = (2 if week_end else -2) if plan.get("to_next") else 10
                rect_bar = QRect(x, y, max(8, self.width() - x - right_margin), 15)
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(rect_bar, corner(2), corner(2))
                surface = QColor(bg or colors["cell"])
                alpha = color.alphaF()
                composite = tuple(
                    channel * alpha + base * (1 - alpha)
                    for channel, base in zip(color.getRgb()[:3], surface.getRgb()[:3], strict=True)
                )
                painter.setPen(QColor(contrast_text_color(composite)))
                painter.setFont(app_font(8, QFont.Bold))
                metrics = painter.fontMetrics()
                text_rect = rect_bar.adjusted(4, -1, -3, 0)
                title = plan.get("title", "") if plan.get("show_title") else ""
                painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, metrics.elidedText(title, Qt.ElideRight, text_rect.width()))

            if remaining > 0:
                # 미니멀(dot) 모드의 "+N" 배지와 같은 스타일(7pt bold, muted 색)로 통일한다.
                painter.setPen(QColor(colors["muted"]))
                painter.setFont(app_font(7, QFont.Bold))
                badge_y = base_y + len(shown_bars) * 18
                badge_rect = QRect(self.width() - 28, badge_y, 24, 14)
                painter.drawText(badge_rect, Qt.AlignRight | Qt.AlignVCenter, f"+{remaining}")

            # "+N" 배지가 7pt bold 폰트를 남겨둘 수 있으므로, 아래 일정 텍스트가 그 폰트를
            # 물려받지 않도록 되돌린다.
            painter.setFont(app_font(9))
            metrics = painter.fontMetrics()
            y = max(base_y + len(shown_bars) * 18 + 8, 48)
        else:
            painter.setFont(app_font(int(style.get("text_font_size", 8))))
            metrics = painter.fontMetrics()
            long_bars = self.plan_bars_full[:1]
            bar_height = desktop_bar_height(metrics.height())
            plan = long_bars[0] if long_bars else None
            # CAL1: 막대 제목과 평문 줄이 같은 베이스라인 규약을 쓰도록 수직 흐름을
            # desktop_cell_text_flow()가 한 곳에서 계산한다(예전에는 rect 상단 기준과
            # 베이스라인 기준이 섞여 서로 겹쳤다).
            _title_baseline, y = desktop_cell_text_flow(
                base_y,
                bar_height=bar_height,
                ascent=metrics.ascent(),
                line_height=metrics.height(),
                has_bar=plan is not None,
                has_title=bool(plan and plan.get("show_title")),
            )
            if plan is not None:
                # 이머시브에서는 기간 막대도
                # 계획별 색이 아니라 이머시브 팔레트의 중립 chip 토큰(반투명 잉크)을
                # 쓴다 — 목업 `.bar { background: var(--chip) }`와 동일하다.
                if ink_mode:
                    color = QColor(style.get("chip", colors["accent"]))
                else:
                    color = QColor(plan.get("color", colors["accent"]))
                    color.setAlpha(180)
                x = -2 if plan.get("from_prev") else text_x
                right_margin = -2 if plan.get("to_next") else text_x
                rect_bar = QRect(x, base_y, max(8, self.width() - x - right_margin), bar_height)
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(rect_bar, corner(2), corner(2))
                if plan.get("show_title"):
                    if ink_mode:
                        title_color = QColor(style.get("ink", colors["text"]))
                    else:
                        # 반투명 막대가 셀 배경과 섞인 실제 색 위에서 대비를 고른다(bar 모드와 같은 규칙).
                        surface = QColor(bg or colors["cell"])
                        alpha = color.alphaF()
                        composite = tuple(
                            channel * alpha + base * (1 - alpha)
                            for channel, base in zip(color.getRgb()[:3], surface.getRgb()[:3], strict=True)
                        )
                        title_color = QColor(contrast_text_color(composite))
                    painter.setPen(title_color)
                    title_left = max(rect_bar.left(), 0) + 4
                    title_rect = QRect(
                        title_left, base_y, max(8, min(rect_bar.right(), self.width()) - title_left - 3), bar_height,
                    )
                    painter.drawText(
                        title_rect,
                        Qt.AlignVCenter | Qt.AlignLeft,
                        metrics.elidedText(str(plan.get("title", "")), Qt.ElideRight, title_rect.width()),
                    )
            visible_lines, visible_overflow = self.text_mode_summary(base_y)
            line_step = metrics.height() + 1

        available = max(10, self.width() - text_x * 2)
        line_color = style.get("ink_soft", colors["text"]) if ink_mode else colors["text"]
        if not scrim_active:
            painter.setPen(QColor(line_color))
        for line in visible_lines:
            if chip_mode in ("bar", "dot") and y + metrics.height() > self.height() - 4:
                break
            elided = metrics.elidedText(line, Qt.ElideRight, available)
            if scrim_active:
                self._draw_ink_text(painter, 10, y, elided, line_color, style.get("veil", "#00000080"))
            else:
                painter.drawText(text_x, y, elided)
            y += line_step
        if visible_overflow > 0:
            painter.setPen(QColor(style.get("ink_faint", colors["muted"]) if ink_mode else colors["muted"]))
            painter.setFont(app_font(7, QFont.Bold))
            painter.drawText(
                QRect(self.width() - 34, self.height() - 18, 28, 14),
                Qt.AlignRight | Qt.AlignVCenter,
                f"+{visible_overflow}",
            )

        if self.hovered and not self._range_dragging:
            self._paint_add_button(painter, colors, style, ink_mode)

    def _paint_add_button(self, painter: QPainter, colors: dict[str, str], style: dict, ink_mode: bool) -> None:
        """마우스를 올린 셀에만 메모 추가 버튼을 그린다(누르면 add_requested)."""
        button = QRectF(self.add_button_rect())
        accent = QColor(style.get("ink_accent", colors["accent"]) if ink_mode else colors["accent"])
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        radius = corner(button.width() / 2)
        painter.drawRoundedRect(button, radius, radius)
        painter.setPen(QPen(QColor(contrast_text_color(accent.getRgb()[:3])), 1.6, Qt.SolidLine, Qt.RoundCap))
        center = button.center()
        arm = button.width() * 0.26
        painter.drawLine(QPointF(center.x() - arm, center.y()), QPointF(center.x() + arm, center.y()))
        painter.drawLine(QPointF(center.x(), center.y() - arm), QPointF(center.x(), center.y() + arm))
        painter.restore()

    def _draw_ink_text(
        self,
        painter: QPainter,
        x: int,
        y: int,
        text: str,
        ink_color: str,
        veil_color: str,
    ) -> None:
        """이머시브 스크림이 켜졌을 때 글자 뒤에 얇은 반투명 헤일로를
        먼저 그린 뒤 잉크색으로 채운다. 목업의 다중 text-shadow 블러를 매 프레임
        그대로 재현하는 대신(비용이 큼), `QPainterPath` 스트로크 한 번으로 저비용
        근사한다 — 혼합 밝기 벽지에서도 대비를 보장한다는 목적은 동일하다."""
        path = QPainterPath()
        path.addText(x, y, painter.font(), text)
        halo_pen = QPen(QColor(veil_color), 3.0)
        halo_pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(Qt.NoPen)
        painter.strokePath(path, halo_pen)
        painter.fillPath(path, QColor(ink_color))

    def bar_mode_summary(self, base_y: int = 34) -> tuple[list[dict], int]:
        """bar 모드(card 스타일)에서 실제로 그릴 막대와 넘침 개수를 계산합니다.

        paintEvent와 셀 재검수(회귀 테스트)가 같은 capacity 계산을 공유하도록 별도
        메서드로 뽑아뒀다 — 셀 높이(self.height())가 실제로 그릴 수 있는 줄 수를
        결정하고, calendar_bar_summary()가 lane이 낮은 막대부터 그만큼만 고른다.
        """
        max_rows = max(0, (self.height() - 33 - base_y) // 18 + 1)
        return calendar_bar_summary(self.plan_bars_full, max_rows)

    def text_mode_summary(self, base_y: int | None = None) -> tuple[list[str], int]:
        """text 모드에서 현재 셀 높이에 들어가는 평문과 정확한 넘침 수를 반환한다.

        날짜와 공휴일은 ``base_y`` 위의 고정 헤더를 사용한다. 장기 일정 막대/제목이
        있으면 ``desktop_cell_text_flow``와 같은 폰트 metrics로 첫 평문 기준선을
        내린다. 넘침이 있을 때는 하단 ``+N`` QRect도 별도 행으로 비워 footer 경계를
        침범하거나 마지막 평문과 포개지지 않게 한다.
        """
        if base_y is None:
            base_y = int(self.style.get("text_base_y", 34))
        metrics = QFontMetrics(app_font(int(self.style.get("text_font_size", 8))))
        plan = self.plan_bars_full[0] if self.plan_bars_full else None
        _title_baseline, first_line = desktop_cell_text_flow(
            base_y,
            bar_height=desktop_bar_height(metrics.height()),
            ascent=metrics.ascent(),
            line_height=metrics.height(),
            has_bar=plan is not None,
            has_title=bool(plan and plan.get("show_title")),
        )
        line_step = metrics.height() + 1

        def capacity_for(bottom: int) -> int:
            first_bottom = first_line + metrics.descent()
            if first_bottom > bottom:
                return 0
            return 1 + (bottom - first_bottom) // line_step

        full_capacity = capacity_for(self.height() - 4)
        total_count = len(self.lines) + self.line_overflow
        # overflow 배지는 y=height-18, h=14로 그린다. 2px 간격까지 먼저 확보한다.
        capacity = capacity_for(self.height() - 20) if total_count > full_capacity else full_capacity
        shown = self.lines[: max(0, capacity)]
        remaining = self.line_overflow + len(self.lines) - len(shown)
        return shown, max(0, remaining)

    def _paint_plan_dots(self, painter: QPainter, colors: dict[str, str], style: dict, base_y: int) -> int:
        """R16 C3: 미니멀 달력 모양의 dot chip 행을 그리고, 그 아래 일정 텍스트가 시작할
        y좌표를 반환합니다. 넘침 개수는 잘라내기 전 전체 목록(plan_bars_full) 기준이다."""
        bars = self.plan_bars_full
        if not bars:
            return 48
        max_dots = style.get("max_dots", 4)
        shown, remaining = calendar_dot_summary(bars, max_dots)
        radius = 4.0
        gap = 4.0
        dot_y = float(base_y)
        x = 12.0
        right_edge = self.width() - 10
        painter.setPen(Qt.NoPen)
        drawn = 0
        for plan in shown:
            if x + radius * 2 > right_edge:
                break
            color = QColor(plan.get("color", colors["accent"]))
            painter.setBrush(color)
            painter.drawEllipse(QRectF(x, dot_y, radius * 2, radius * 2))
            x += radius * 2 + gap
            drawn += 1
        if remaining > 0:
            painter.setPen(QColor(colors["muted"]))
            painter.setFont(app_font(7, QFont.Bold))
            label_rect = QRect(int(x), int(dot_y) - 2, max(16, self.width() - int(x) - 6), int(radius * 2) + 6)
            painter.drawText(label_rect, Qt.AlignVCenter | Qt.AlignLeft, f"+{remaining}")
        painter.setBrush(Qt.NoBrush)
        return int(dot_y + radius * 2 + 10) if (drawn or remaining) else 48

def _format_notices(notices: list[RecoveryNotice], tr) -> str:
    """복구 알림 목록을 사용자에게 보여줄 한 개의 메시지 문자열로 합칩니다."""
    messages = []
    for notice in notices:
        if notice.kind == "corrupt_reset":
            template = tr("recovery.corrupt_reset", "저장 파일이 손상되어 초기화했습니다. 원본은 다음 위치에 보관했습니다:\n{quarantine}")
            messages.append(template.format(path=notice.path, quarantine=notice.quarantine))
        elif notice.kind == "newer_schema":
            template = tr(
                "recovery.newer_schema",
                "더 새로운 버전의 ChronoFox가 만든 데이터입니다. 안전을 위해 이 세션의 변경은 저장되지 않을 수 있습니다: {path}",
            )
            messages.append(template.format(path=notice.path, quarantine=notice.quarantine))
        elif notice.kind == "task_migration_failed":
            # 마이그레이션 실패를 숨기면 사용자가 데이터 손실로 오해할 수 있다.
            template = tr(
                "recovery.task_migration_failed",
                "해야 할 일 데이터를 새 형식으로 옮기지 못했습니다. 기존 데이터는 그대로 있고 "
                "백업도 만들어 두었습니다. 이번 실행에서는 할 일을 수정할 수 없으며, 다음 실행에서 "
                "다시 시도합니다.",
            )
            messages.append(template.format(path=notice.path, quarantine=notice.quarantine))
    return "\n\n".join(messages)


class FoxCalendarApp(TrMixin, ClockAlarmMixin, RoundedWindow):
    """달력, 트레이 아이콘, 일정, 메모창을 관리하는 메인 앱입니다."""

    def __init__(self) -> None:
        config = load_config()
        data = load_data(config)
        self.store = AppStore(config, data, save_config, save_data)
        sync_corner_style(self.store)
        self.colors = resolve_theme(self.store)
        self.calendar_colors = resolve_calendar_theme(self.store, self.colors)
        super().__init__(self.colors)
        self.draw_window_border = False
        # drag_locked()와 set_pin_mode()가 공유하는 런타임 핀 상태다.
        self._pin_mode = False
        self.enable_corner_resize()
        self.icon = QIcon(str(APP_ICON_PATH)) if APP_ICON_PATH.exists() else QIcon()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(self.icon)
        self.memo_store = MemoStore(Path(self.store.get("notes_dir")))
        self.visible_month = date.today().replace(day=1)
        self.selected_day = date.today()
        self.calendar_selection_visible = True
        # 날짜 선택과 5주 화면의 기준일을 분리한다. 셀을 클릭하는 행위는 선택만
        # 바꾸며, 주간 화면 이동은 탐색 버튼·오늘 이동·딥링크만 담당한다.
        self.calendar_anchor_day = self.selected_day
        self.day_cells: list[DayCell] = []
        self.memo_windows: dict[str, StickyMemoWindow] = {}
        self.schedule_windows: dict[str, ScheduleWindow] = {}
        self.detail_window: DetailScheduleWindow | None = None
        self.quick_input_window: QuickInputWindow | None = None
        self.clock_tools_window = None
        self.calendar_quick_popover = None
        self.calendar_range_span: tuple[date, date] | None = None
        self._calendar_drag_span: tuple[date, date] | None = None
        self.holiday_cache: dict[int, dict[date, str]] = {}
        # None은 미조회, 빈 dict는 조회 완료를 뜻해 반복 디스크 읽기를 막는다.
        self._holiday_disk_cache: dict[str, dict[str, str]] | None = None
        self._holiday_lib_version: str | None = None
        self.force_quit = False
        # 복원 또는 명시적 편집 폐기 뒤에는 늦게 도착하는 창별 저장도 건너뛴다.
        self.skip_exit_flush = False
        # 컨트롤러 생성은 상태만 준비하며, 네트워크 요청은 사용자가 확인할 때만 시작한다.
        self.update_controller = UpdateController(self)

        # 데이터 변경은 store 구독으로 받아 수동 화면 갱신 경로를 만들지 않는다.
        self.store.subscribe("plans", self.render_calendar)
        self.store.subscribe("schedules", self.render_calendar)
        self.store.subscribe("day", self.render_calendar)
        self.store.subscribe("tasks", self.render_calendar)

        self.app = self
        self.active_alert_alarm = None
        self._alert_queue: list[tuple[dict, str]] = []
        self._alert_active = False
        self.alert_player = None
        self.alert_audio = None
        self.stopwatch_running = False
        self.stopwatch_start_time = None
        self.stopwatch_elapsed_before_pause = 0.0
        self.timer_running = False
        self.timer_start_time = None
        self.timer_total_duration = 0.0
        self.timer_remaining_before_pause_ms = 0
        self.timer_remaining_ms = 0

        initial_style = normalized_calendar_style(self.store)
        initial_geometry = calendar_geometry_for_style(self.store, initial_style, DEFAULT_CALENDAR_GEOMETRY)
        width, height, x, y = parse_geometry(initial_geometry, (980, 620, 180, 40))
        x, y = self._on_screen_position(width, height, x, y)
        self.setGeometry(x, y, width, height)
        self.setWindowOpacity(self.store.get("calendar_opacity", 56) / 100)
        # 실제 벽지 판독은 첫 표시 뒤 한 번만 비동기로 실행한다.
        self._immersive_shown_once = False
        self.immersive_ink = ImmersiveInkController(self)
        self.build_ui()
        self.setup_tray()
        self.render_calendar()
        self.restore_open_memos()

        # 알람, 리마인더, 날짜 롤오버는 하나의 Qt 타이머 어댑터로 구동한다.
        # 코어(NotificationScheduler)는 Qt 비의존이며, scheduler_timer는 얇은 QTimer 어댑터다.
        self.scheduler = NotificationScheduler(now_fn=self.current_clock_datetime, alarms_fn=self.alarms_for_scheduler)
        self.scheduler.on_alarm_due.append(self.on_scheduler_alarm_due)
        self.scheduler.on_alarms_missed.append(self.on_scheduler_alarms_missed)
        self.scheduler.on_reminder_scan.append(self.check_plan_reminders)
        # 할 일 알림도 같은 30초 스캔과 10분 catch-up 계약을 사용한다.
        self.scheduler.on_reminder_scan.append(self.check_task_reminders)
        self.scheduler.on_day_changed.append(self.on_scheduler_day_changed)
        self.scheduler_timer = QTimer(self)
        self.scheduler_timer.setInterval(1000)
        self.scheduler_timer.timeout.connect(self.on_scheduler_tick)
        self.scheduler_timer.start()
        # 일정 알림은 시계창과 무관하게 메인 앱이 상주 검사한다 (UX14). 앱 시작 직후
        # 첫 30초를 기다리지 않도록 즉시 한 번 검사한다.
        self.check_plan_reminders()
        self.check_task_reminders()

        # 핀 플래그는 창을 재생성하므로 첫 show() 전에 적용해 전환 깜빡임을 막는다.
        if self.store.get("pin_mode", False):
            self.set_pin_mode(True)

        # 등록 실패를 알릴 트레이가 준비된 뒤 전역 단축키를 연결한다.
        self.global_hotkey.attach()

        self._calendar_selection_filter = _CalendarSelectionFilter(self)
        QApplication.instance().installEventFilter(self._calendar_selection_filter)

        notices = consume_recovery_notices()
        if notices:
            QMessageBox.warning(self, self.tr("recovery.title", "데이터 복구 안내"), _format_notices(notices, self.tr))

    @property
    def config(self) -> dict:
        """app.store를 거치지 않는 레거시 코드 호환용 config dict 접근자입니다."""
        return self.store._config

    @property
    def data(self) -> dict:
        """app.store를 거치지 않는 레거시 코드 호환용 data dict 접근자입니다."""
        return self.store._data

    # 서비스는 지연 생성해 __init__을 생략하는 최소 테스트 객체에서도 안전하게 쓴다.
    @property
    def tray_controller(self) -> TrayController:
        """지연 초기화된 TrayController 인스턴스를 반환합니다."""
        controller = self.__dict__.get("_tray_controller")
        if controller is None:
            controller = TrayController(self)
            self.__dict__["_tray_controller"] = controller
        return controller

    @property
    def window_manager(self) -> WindowManager:
        """지연 초기화된 WindowManager 인스턴스를 반환합니다."""
        manager = self.__dict__.get("_window_manager")
        if manager is None:
            manager = WindowManager(self)
            self.__dict__["_window_manager"] = manager
        return manager

    @property
    def plan_service(self) -> PlanService:
        """지연 초기화된 PlanService 인스턴스를 반환합니다."""
        service = self.__dict__.get("_plan_service")
        if service is None:
            service = PlanService(self)
            self.__dict__["_plan_service"] = service
        return service

    @property
    def task_service(self) -> TaskService:
        """지연 초기화된 TaskService 인스턴스를 반환합니다(T3/T4 — todo-v3 `tasks: []` 평면 모델)."""
        service = self.__dict__.get("_task_service")
        if service is None:
            service = TaskService(self)
            self.__dict__["_task_service"] = service
        return service

    @property
    def global_hotkey(self) -> GlobalHotkeyController:
        """지연 초기화된 GlobalHotkeyController 인스턴스를 반환합니다(Q3/U1)."""
        controller = self.__dict__.get("_global_hotkey")
        if controller is None:
            controller = GlobalHotkeyController(self)
            self.__dict__["_global_hotkey"] = controller
        return controller

    def save(self) -> None:
        """현재 config/data를 디스크에 저장합니다."""
        # 지오메트리 저장은 구독자를 깨우지 않는 silent set이다.
        current_geometry = geometry_string(self)
        style = normalized_calendar_style(self.store)
        geometries = self.store.get("calendar_geometries", {})
        geometries = dict(geometries) if isinstance(geometries, dict) else {}
        geometries[style] = current_geometry
        self.store.set("calendar_geometries", geometries, notify_topic=None)
        self.store.set("calendar_geometry", current_geometry, notify_topic=None)
        self.store.save()

    # 핀 모드
    def drag_locked(self) -> bool:
        """핀 모드 중에는 메인 창의 드래그 이동과 크기 변경을 막습니다."""
        return self._pin_mode

    def set_pin_mode(self, enabled: bool) -> None:
        """핀 상태를 적용하고 저장합니다.

        Qt 창 플래그 변경은 네이티브 창을 재생성할 수 있으므로 지오메트리를 보존하고
        다시 show합니다. 핀 상태에서는 리사이즈 핸들도 숨깁니다.
        """
        self._pin_mode = enabled
        geometry = self.geometry()
        self.setWindowFlag(Qt.WindowStaysOnBottomHint, enabled)
        self.setGeometry(geometry)
        self.position_resize_handle()
        self.show()
        self.store.set("pin_mode", enabled)
        self.save()

    # 전역 빠른 입력 단축키
    def set_quick_hotkey_enabled(self, enabled: bool) -> None:
        """전역 단축키 활성/비활성 스위치 콜백 — store 저장 후 재등록한다."""
        self.store.set("quick_hotkey_enabled", enabled)
        self.save()
        self.global_hotkey.reregister()

    def reset_quick_hotkey(self) -> None:
        """조합을 기본값(Ctrl+Alt+Space)으로 되돌리고 재등록한다."""
        self.store.set("quick_hotkey", DEFAULT_QUICK_HOTKEY)
        self.save()
        self.global_hotkey.reregister()

    def app_display_name(self) -> str:
        """현재 언어에 맞는 앱 표시 이름을 반환합니다."""
        return self.tr("app.name", APP_NAME)

    def dialog_colors(self) -> dict[str, str]:
        """다이얼로그에서 사용할 현재 테마 색상 dict를 반환합니다."""
        return resolve_theme(self.store)

    def build_ui(self) -> None:
        """선택된 전체 디자인 프리셋으로 메인 달력을 다시 구성합니다."""
        self.calendar_colors.update(resolve_calendar_theme(self.store, self.colors))
        c = self.calendar_colors
        preset = calendar_layout_preset(self.store, c)
        self.layout_preset = preset
        # 창은 처음부터 반투명 표면이므로 패널을 그릴지만 토글한다.
        self.draw_window_panel = preset["key"] != "immersive"
        self.setMinimumSize(*preset["minimum_size"])
        existing = self.layout()
        if existing is None:
            layout = QVBoxLayout(self)
        else:
            clear_layout(existing)
            layout = existing
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.day_cells = []
        self.weekboard = None
        root_names = {
            "desktop": "calendarDesktopRoot",
            "minimal": "calendarWeekFocusRoot",
            "card": "calendarAgendaRoot",
            "immersive": "calendarImmersiveRoot",
            "mono": "calendarMonoRoot",
            "weekboard": "calendarWeekboardRoot",
        }
        root = RoundedContentFrame(self.radius)
        root.setObjectName(root_names[preset["key"]])
        root.setAttribute(Qt.WA_StyledBackground, True)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.calendar_root = root

        body = QFrame()
        body.setObjectName("calendarBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        calendar_column = QFrame()
        calendar_column.setObjectName("calendarColumn")
        column_layout = QVBoxLayout(calendar_column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(preset["header_spacing"])
        prev_button = IconButton("prev", c)
        next_button = IconButton("next", c)
        menu_button = IconButton("menu", c)
        self.clock_tools_button = IconButton("clock", c)
        self.clock_tools_button.setToolTip(self.tr("clock.tools.title", "시계 도구"))
        self.clock_tools_button.setAccessibleName(self.tr("clock.tools.title", "시계 도구"))
        self.clock_tools_button.clicked.connect(self.open_clock_from_header)
        self.clock_status_label = QLabel("")
        self.clock_status_label.setFont(app_font(9))
        self.clock_status_label.hide()
        today_button = IconButton("today", c)
        if preset["arrangement_key"] == "month" and preset["key"] != "weekboard":
            prev_button.setToolTip(self.tr("calendar.tooltip.prev", "이전 달"))
            next_button.setToolTip(self.tr("calendar.tooltip.next", "다음 달"))
        else:
            prev_button.setToolTip(self.tr("calendar.tooltip.prev_week", "이전 주"))
            next_button.setToolTip(self.tr("calendar.tooltip.next_week", "다음 주"))
        menu_button.setToolTip(self.tr("calendar.tooltip.menu", "메뉴"))
        today_button.setToolTip(self.tr("calendar.tooltip.today", "오늘로 이동"))
        self.header_buttons = []
        prev_button.clicked.connect(self.previous_month)
        next_button.clicked.connect(self.next_month)
        menu_button.clicked.connect(self.open_header_menu)
        today_button.clicked.connect(self.go_to_today)

        self.icon_buttons = [prev_button, next_button, menu_button, today_button, self.clock_tools_button]
        self.month_label = PeriodHeading(self)
        self.month_label.setFont(app_font(preset["month_font_size"], QFont.Weight(preset["month_font_weight"])))
        self.month_meta_label = PeriodHeading(self)
        self.month_meta_label.setObjectName("calendarMonthMetadata")
        self.month_meta_label.setFont(app_font(preset["metadata_font_size"]))
        self.month_meta_label.setVisible(preset["header_mode"] == "editorial")

        self.search_input = QLineEdit()
        self.search_input.setObjectName("calendarSearchInput")
        self.search_input.setPlaceholderText(self.tr("calendar.search.placeholder", "일정 검색..."))
        if preset["search_width"]:
            self.search_input.setMinimumWidth(80)
            self.search_input.setMaximumWidth(preset["search_width"])
        self.search_input.setClearButtonEnabled(True)
        self.search_action = self.search_input.addAction(self.search_icon(), QLineEdit.LeadingPosition)
        self.search_input.returnPressed.connect(self.open_search_from_header)
        self.search_input.setStyleSheet(self.calendar_search_style())

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)
        right.addWidget(self.search_input)
        right.addWidget(menu_button)
        right.addWidget(self.clock_tools_button)
        right.addWidget(self.clock_status_label)
        right.addWidget(today_button)
        separator = QFrame()
        separator.setObjectName("headerSeparator")
        separator.setFixedSize(1, 18)
        separator.setStyleSheet(f"background: {c['border']};")
        self.header_separator = separator
        right.addWidget(separator)
        right.addWidget(prev_button)
        right.addWidget(next_button)
        if preset["header_mode"] == "editorial":
            title_stack = QVBoxLayout()
            title_stack.setContentsMargins(0, 0, 0, 0)
            title_stack.setSpacing(preset["metadata_spacing"])
            title_stack.addWidget(self.month_meta_label)
            title_stack.addWidget(self.month_label)
            header.addLayout(title_stack)
        else:
            header.addWidget(self.month_label)
        header.addStretch(1)
        header.addLayout(right)
        header_frame = QFrame()
        header_frame.setObjectName("calendarHeader")
        header_frame.setStyleSheet(self.calendar_header_style())
        header_frame.setFixedHeight(preset["header_height"])
        header_frame_layout = QVBoxLayout(header_frame)
        header_frame_layout.setContentsMargins(*preset["header_margin"])
        header_frame_layout.addLayout(header)
        self.header_frame = header_frame
        column_layout.addWidget(header_frame)

        if preset["key"] == "weekboard":
            from chronofox.ui.weekboard import WeekboardWidget

            self.weekday_labels = []
            self.week_number_labels = []
            self.week_strip = None
            self.week_day_labels = []
            self.week_event_labels = []
            self.agenda_panel = None
            self.agenda_items_layout = None
            self.cell_style = calendar_cell_style(self.store, c)
            self.grid_frame = QFrame(calendar_column)
            self.grid_frame.setObjectName("calendarGridFrame")
            board_layout = QVBoxLayout(self.grid_frame)
            board_layout.setContentsMargins(0, 0, 0, 0)
            self.weekboard = WeekboardWidget(self, self.grid_frame)
            self.weekboard.daySelected.connect(self.on_day_cell_clicked)
            self.weekboard.dayActivated.connect(self.open_schedule)
            board_layout.addWidget(self.weekboard)
            column_layout.addWidget(self.grid_frame, 1)
            self.footer_frame = QFrame(calendar_column)
            self.footer_frame.hide()
            body_layout.addWidget(calendar_column, 1)
            root_layout.addWidget(body, 1)
            layout.addWidget(root, 1)
            self.refresh_theme_styles()
            self.position_resize_handle()
            return

        self.grid = QGridLayout()
        self.grid.setSpacing(preset["grid_spacing"])
        grid_margin = preset["grid_margin"]
        self.grid.setContentsMargins(grid_margin, grid_margin, grid_margin, grid_margin)
        self.grid_frame = QFrame()
        self.grid_frame.setObjectName("calendarGridFrame")
        self.grid_frame.setStyleSheet(self.calendar_grid_style())
        grid_frame_layout = QVBoxLayout(self.grid_frame)
        grid_frame_layout.setContentsMargins(0, 0, 0, 0)
        grid_frame_layout.setSpacing(0)
        self.weekday_labels = []
        weekday_items = [
            (6, self.tr("calendar.weekday.sun", "일")),
            (0, self.tr("calendar.weekday.mon", "월")),
            (1, self.tr("calendar.weekday.tue", "화")),
            (2, self.tr("calendar.weekday.wed", "수")),
            (3, self.tr("calendar.weekday.thu", "목")),
            (4, self.tr("calendar.weekday.fri", "금")),
            (5, self.tr("calendar.weekday.sat", "토")),
        ]
        if preset["first_weekday"] == 0:
            weekday_items = weekday_items[1:] + weekday_items[:1]
        column_offset = 1 if preset["show_week_numbers"] else 0
        self.week_number_labels: list[QLabel] = []
        if preset["show_week_numbers"]:
            week_heading = QLabel(self.tr("calendar.week_number.short", "주"))
            week_heading.setObjectName("calendarWeekNumberHeading")
            week_heading.setAlignment(Qt.AlignCenter)
            week_heading.setFixedWidth(34)
            week_heading.setFixedHeight(preset["weekday_height"])
            self.grid.addWidget(week_heading, 0, 0)
        for col, (weekday_index, text) in enumerate(weekday_items):
            label = QLabel(text)
            label.setProperty("weekday_index", weekday_index)
            label.setAlignment((Qt.AlignLeft if preset["weekday_alignment"] == "left" else Qt.AlignCenter) | Qt.AlignVCenter)
            label.setFont(app_font(preset["weekday_font_size"], QFont.Bold))
            label.setFixedHeight(preset["weekday_height"])
            label.setStyleSheet(self.weekday_label_style(weekday_index))
            self.weekday_labels.append(label)
            self.grid.addWidget(label, 0, col + column_offset)

        # 모든 DayCell이 같은 dict를 참조해 in-place 테마 갱신을 즉시 공유한다.
        self.cell_style = calendar_cell_style(self.store, c)
        self.cell_style["date_alignment"] = preset["date_alignment"]
        self.cell_style["first_weekday"] = preset["first_weekday"]
        # 프리셋을 왕복할 때 이미 계산된 잉크를 복원해 벽지를 다시 읽지 않는다.
        self.immersive_ink.reapply_if_computed()
        if preset["key"] == "immersive":
            # 헤더 아이콘도 벽지 기반 잉크를 쓰고 패널 구분선은 숨긴다.
            for button in self.icon_buttons:
                button.ink_override = self.cell_style.get("ink")
            self.header_separator.setVisible(False)
        else:
            for button in self.icon_buttons:
                button.ink_override = None
            self.header_separator.setVisible(True)
        # 검색창은 build_header()에서 cell_style이 정해지기 전에 만들어지므로, 잉크가
        # 확정된 지금 다시 칠한다 — 안 하면 패널 없는 화면에 불투명한 상자 하나만 남는다.
        if hasattr(self, "search_input"):
            self.search_input.setStyleSheet(self.calendar_search_style())
        for row in range(preset["week_count"]):
            if preset["show_week_numbers"]:
                week_number = QLabel()
                week_number.setObjectName("calendarWeekNumber")
                week_number.setAlignment(Qt.AlignCenter)
                week_number.setFixedWidth(34)
                self.week_number_labels.append(week_number)
                self.grid.addWidget(week_number, row + 1, 0)
            for col in range(7):
                cell = DayCell(c)
                bind_pending_drop(cell, self, lambda cell=cell: cell.day)
                cell.setMinimumHeight(preset["cell_minimum_height"])
                cell.style = self.cell_style
                cell.clicked.connect(self.on_day_cell_clicked)
                cell.double_clicked.connect(self.on_day_cell_double_clicked)
                cell.move_requested.connect(self.on_calendar_key_navigation)
                cell.add_requested.connect(self.on_day_cell_add_requested)
                cell.range_drag_moved.connect(self.on_calendar_range_drag_moved)
                cell.range_drag_finished.connect(self.on_calendar_range_drag_finished)
                self.day_cells.append(cell)
                self.grid.addWidget(cell, row + 1, col + column_offset)
        grid_frame_layout.addLayout(self.grid, 1)
        column_layout.addWidget(self.grid_frame, 1)

        footer_frame = QFrame()
        footer_frame.setObjectName("calendarFooter")
        footer_frame.setFixedHeight(preset["footer_height"])
        footer_frame.setVisible(preset["footer_height"] > 0)
        footer_frame.setStyleSheet(self.calendar_footer_style())
        self.footer_frame = footer_frame
        column_layout.addWidget(footer_frame)

        self.week_strip = None
        self.week_day_labels: list[QLabel] = []
        self.week_event_labels: list[QLabel] = []
        if preset["show_week_strip"]:
            week_strip = self.build_week_strip()
            self.week_strip = week_strip
            column_layout.addWidget(week_strip)

        body_layout.addWidget(calendar_column, 1)
        self.agenda_panel = None
        self.agenda_items_layout = None
        if preset["show_agenda"]:
            agenda_panel = self.build_agenda_panel()
            self.agenda_panel = agenda_panel
            body_layout.addWidget(agenda_panel)

        root_layout.addWidget(body, 1)
        layout.addWidget(root, 1)
        self.refresh_theme_styles()
        self.position_resize_handle()

    def build_week_strip(self) -> QFrame:
        """선택 날짜가 속한 한 주의 상세 요약 스트립을 만든다."""
        strip = QFrame()
        strip.setObjectName("calendarWeekStrip")
        strip.setFixedHeight(self.layout_preset["auxiliary_size"])
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(10, 8, 10, 8)
        strip_layout.setSpacing(0)
        title = QLabel(self.tr("calendar.week_focus.title", "선택한 주"))
        title.setObjectName("calendarWeekTitle")
        title.setFixedWidth(78)
        title.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        strip_layout.addWidget(title)
        for _ in range(7):
            day_frame = QFrame()
            day_frame.setObjectName("calendarWeekDay")
            day_layout = QVBoxLayout(day_frame)
            day_layout.setContentsMargins(7, 3, 7, 3)
            day_layout.setSpacing(4)
            day_label = QLabel()
            day_label.setObjectName("calendarWeekDayLabel")
            event_label = QLabel()
            event_label.setObjectName("calendarWeekEventLabel")
            event_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            event_label.setWordWrap(True)
            day_layout.addWidget(day_label)
            day_layout.addWidget(event_label, 1)
            strip_layout.addWidget(day_frame, 1)
            self.week_day_labels.append(day_label)
            self.week_event_labels.append(event_label)
        return strip

    def build_agenda_panel(self) -> QFrame:
        """선택 날짜의 일정과 메모를 고정 표시하는 오른쪽 아젠다를 만든다."""
        panel = QFrame()
        panel.setObjectName("calendarAgendaPanel")
        panel.setFixedWidth(self.layout_preset["auxiliary_size"])
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 14, 14, 12)
        panel_layout.setSpacing(7)
        self.agenda_title = QLabel()
        self.agenda_title.setObjectName("calendarAgendaTitle")
        self.agenda_count = QLabel()
        self.agenda_count.setObjectName("calendarAgendaCount")
        panel_layout.addWidget(self.agenda_title)
        panel_layout.addWidget(self.agenda_count)
        items = QFrame()
        items.setObjectName("calendarAgendaItems")
        self.agenda_items_layout = QVBoxLayout(items)
        self.agenda_items_layout.setContentsMargins(0, 4, 0, 4)
        self.agenda_items_layout.setSpacing(0)
        panel_layout.addWidget(items, 1)
        return panel

    def build_header_menu(self) -> QMenu:
        """캘린더 헤더 메뉴를 만들고 현재 핀·투명도 상태를 반영합니다."""
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_TranslucentBackground, True)
        menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        menu.setStyleSheet(self.tray_controller.tray_menu_style(item_vertical_padding=3))
        menu.ensurePolished()
        detail_action = menu.addAction(self.tr("menu.details", "세부 일정"))
        clock_action = menu.addAction(self.tr("menu.clock", "시계"))
        repeat_action = menu.addAction(self.tr("menu.todo", "해야 할 일"))
        menu.addSeparator()
        memo_action = menu.addAction(self.tr("menu.new_memo", "새 메모"))
        if sys.platform == "win32" and not getattr(sys, "frozen", False):
            test_memo = menu.addAction(self.tr("menu.test_memo", "테스트 메모"))
            test_memo.triggered.connect(self.open_rust_test_memo)
        recall_memos_action = menu.addAction(self.tr("menu.recall_memos", "숨은 메모 불러오기"))
        settings_action = menu.addAction(self.tr("menu.settings", "설정"))
        menu.addSeparator()
        pin_action = menu.addAction(self.tr("pin.tray.label", "핀 모드"))
        pin_action.setCheckable(True)
        pin_action.setChecked(bool(self.store.get("pin_mode", False)))

        opacity_widget = QWidget(menu)
        opacity_widget.setObjectName("calendarOpacityMenuControl")
        menu_font_px = QFontInfo(menu.font()).pixelSize()
        opacity_widget.setStyleSheet(
            f"QWidget#calendarOpacityMenuControl {{ background: transparent; color: {self.colors['text']}; }}"
            f"QLabel {{ background: transparent; color: {self.colors['text']}; font-size: {menu_font_px}px; }}"
            "QSlider { background: transparent; }"
            f"QSlider::groove:horizontal {{ height: 3px; background: {self.colors['panel2']}; border-radius: {corner(1)}px; }}"
            f"QSlider::sub-page:horizontal {{ background: {self.colors['accent']}; border-radius: {corner(1)}px; }}"
            f"QSlider::handle:horizontal {{ background: {self.colors['panel']}; border: 2px solid {self.colors['accent']}; "
            "width: 12px; height: 12px; margin: -6px 0; border-radius: 7px; }"
        )
        opacity_layout = QHBoxLayout(opacity_widget)
        opacity_layout.setContentsMargins(22, 1, 10, 1)
        opacity_layout.setSpacing(6)
        opacity_title = QLabel(self.tr("menu.opacity", "투명도"), opacity_widget)
        opacity_slider = QSlider(Qt.Horizontal, opacity_widget)
        opacity_slider.setObjectName("calendarOpacityMenuSlider")
        opacity_slider.setRange(20, 100)
        opacity_slider.setFixedWidth(80)
        opacity_slider.setValue(int(self.store.get("calendar_opacity", 56)))
        opacity_value = QLabel(f"{opacity_slider.value()}%", opacity_widget)
        opacity_value.setObjectName("calendarOpacityMenuValue")
        opacity_value.setMinimumWidth(30)
        opacity_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        opacity_layout.addWidget(opacity_title)
        opacity_layout.addWidget(opacity_slider, 1)
        opacity_layout.addWidget(opacity_value)

        opacity_action = QWidgetAction(menu)
        opacity_action.setDefaultWidget(opacity_widget)
        menu.addAction(opacity_action)
        menu.addSeparator()
        hide_action = menu.addAction(self.tr("menu.hide", "숨기기"))

        detail_action.triggered.connect(self.open_detail_schedule)
        clock_action.triggered.connect(self.open_clock)
        repeat_action.triggered.connect(self.open_repeat)
        memo_action.triggered.connect(self.create_memo)
        recall_memos_action.triggered.connect(self.recall_hidden_memos)
        settings_action.triggered.connect(self.open_settings)
        pin_action.triggered.connect(self.set_pin_mode)
        opacity_slider.valueChanged.connect(lambda value: opacity_value.setText(f"{value}%"))
        opacity_slider.valueChanged.connect(self.set_calendar_opacity)
        hide_action.triggered.connect(self.close)

        return menu

    def open_header_menu(self) -> None:
        """캘린더 헤더의 메뉴를 엽니다."""
        menu = self.build_header_menu()
        try:
            sender = self.sender()
            if isinstance(sender, QWidget):
                menu.exec(sender.mapToGlobal(QPoint(0, sender.height() + 2)))
        finally:
            menu.deleteLater()

    # 트레이 구현은 위임하되 기존 app.tray 접근 계약은 유지한다.
    def setup_tray(self) -> None:
        """시스템 트레이 아이콘과 메뉴를 초기화합니다."""
        self.tray_controller.setup_tray()

    def tray_menu_style(self) -> str:
        """트레이 메뉴 QSS 스타일 문자열을 만듭니다."""
        return self.tray_controller.tray_menu_style()

    def update_tray_menu(self) -> None:
        """트레이 메뉴 항목을 현재 상태로 갱신합니다."""
        self.tray_controller.update_tray_menu()

    def refresh_tray_texts(self) -> None:
        """언어가 바뀐 뒤 트레이 메뉴 텍스트를 다시 그립니다."""
        self.tray_controller.refresh_tray_texts()

    def handle_tray_activated(self, reason) -> None:
        """트레이 아이콘 클릭/더블클릭 이벤트를 처리합니다."""
        self.tray_controller.handle_tray_activated(reason)

    def _on_screen_position(self, width: int, height: int, x: int, y: int) -> tuple[int, int]:
        """모니터 분리 등으로 저장 위치가 화면 밖이면 보이는 화면 안 좌표로 바꿉니다."""
        qt_app = QApplication.instance()
        if qt_app is None:
            return x, y
        areas = [screen.availableGeometry() for screen in QApplication.screens()]
        primary_screen = QApplication.primaryScreen()
        primary = primary_screen.availableGeometry() if primary_screen is not None else None
        return visible_window_position(width, height, x, y, areas, primary)

    def show_calendar(self) -> None:
        """메인 캘린더 창을 화면에 보여줍니다."""
        x, y = self._on_screen_position(self.width(), self.height(), self.x(), self.y())
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def clear_calendar_selection(self) -> None:
        # 보조 패널의 기준 날짜는 보존하고 클릭 강조만 해제한다.
        if not self.day_cells or not self.calendar_selection_visible:
            return
        self.calendar_selection_visible = False
        for cell in self.day_cells:
            if cell.hasFocus():
                cell.clearFocus()
        self.render_calendar()

    def handle_calendar_pointer(self, watched, event) -> None:
        if self.day_cells and event.type() == QEvent.MouseButtonPress:
            # 셀의 클릭은 창 드래그를 위해 부모에도 전달되므로 좌표로 원래 셀을 찾는다.
            target = watched.childAt(event.position().toPoint()) if isinstance(watched, QWidget) else None
            target = target or watched
            while target is not None and target not in self.day_cells:
                target = target.parent()
            if target is None:
                self.clear_calendar_selection()

    def event(self, event) -> bool:
        """달력 활성 상태와 화면 변경에 따른 표시를 갱신합니다."""
        if event.type() == QEvent.WindowDeactivate and hasattr(self, "calendar_selection_visible"):
            self.cancel_calendar_range_drag()
            self.clear_calendar_selection()
        if event.type() == QEvent.ScreenChangeInternal and hasattr(self, "immersive_ink"):
            self.immersive_ink.request_recalc("screen_change")
        return super().event(event)

    def showEvent(self, event) -> None:
        """P-3b W-D10: 창이 처음 실제로 보인 다음에만(동기 시작 경로가 아니라) 이머시브
        잉크를 비동기로 1회 계산한다 — 다음 이벤트 루프 틱까지 미뤄 show()를 막지 않는다."""
        super().showEvent(event)
        if not self._immersive_shown_once:
            self._immersive_shown_once = True
            QTimer.singleShot(0, self._ensure_immersive_ink_computed)

    def moveEvent(self, event) -> None:
        """P-3b W-D13: 창 이동 트리거 — 이머시브가 아니면 컨트롤러가 즉시 무시한다."""
        if hasattr(self, "immersive_ink"):
            self.immersive_ink.request_recalc_debounced("move")
        super().moveEvent(event)

    def resizeEvent(self, event) -> None:
        """P-3b W-D13: 창 리사이즈 트리거. RoundedWindow.resizeEvent(리사이즈 핸들
        재배치)는 super()로 그대로 이어간다."""
        if hasattr(self, "immersive_ink"):
            self.immersive_ink.request_recalc_debounced("resize")
        super().resizeEvent(event)
        self.refresh_clock_header_status()

    def _ensure_immersive_ink_computed(self) -> None:
        if hasattr(self, "immersive_ink"):
            self.immersive_ink.ensure_computed_once()

    def on_immersive_ink_applied(self) -> None:
        """ImmersiveInkController가 cell_style을 갱신한 뒤 호출한다 — 셀만 다시
        칠하면 되므로(데이터는 그대로) render_calendar() 전체를 다시 돌리지 않는다.
        월 라벨/요일 라벨/주차 라벨도 잉크색을 쓰므로 함께 갱신한다."""
        for cell in self.day_cells:
            cell.update()
        if self.layout_preset.get("key") != "immersive":
            return
        if hasattr(self, "month_label"):
            self.month_label.setStyleSheet(f"color: {self.cell_style.get('ink', self.colors['text'])};")
        if hasattr(self, "clock_status_label"):
            self.clock_status_label.setStyleSheet(f"color: {self.cell_style.get('ink', self.colors['text'])};")
        for label in getattr(self, "weekday_labels", []):
            weekday_index = int(label.property("weekday_index") or 0)
            label.setStyleSheet(self.weekday_label_style(weekday_index))
        for button in getattr(self, "icon_buttons", []):
            button.ink_override = self.cell_style.get("ink")
            button.update()
        if hasattr(self, "search_input"):
            self.search_input.setStyleSheet(self.calendar_search_style())
        if hasattr(self, "calendar_root"):
            root_name = self.calendar_root.objectName()
            self.calendar_root.setStyleSheet(
                f"QFrame#{root_name} {{ background: transparent; border: none; }}" + self.calendar_auxiliary_style()
            )

    def apply_immersive_scrim_setting(self) -> None:
        """W-D8: 설정에서 스크림 토글만 바뀌었을 때 — 벽지를 다시 읽지 않고 즉시
        재판정해 반영한다."""
        if hasattr(self, "immersive_ink"):
            self.immersive_ink.apply_scrim_setting()

    def quit_from_tray(self) -> None:
        """트레이 메뉴에서 앱을 종료합니다."""
        self.tray_controller.quit_from_tray()

    def header_button_style(self) -> str:
        """캘린더 헤더 버튼 QSS 스타일 문자열을 만듭니다."""
        c = self.calendar_colors
        return (
            f"QPushButton {{ color: {c['text']}; background: transparent; border: none; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {c.get('button_hover', c['panel2'])}; border-radius: {corner(6)}px; }}"
        )

    def calendar_header_style(self) -> str:
        """캘린더 헤더 영역 QSS 스타일 문자열을 만듭니다."""
        c = self.calendar_colors
        preset = getattr(self, "layout_preset", {})
        if preset.get("key") == "immersive":
            # 이머시브 헤더는 별도 패널을 그리지 않는다.
            return "QFrame#calendarHeader { background: transparent; border: none; }"
        mode = preset.get("header_mode", "classic")
        if mode == "editorial":
            return (
                f"QFrame#calendarHeader {{ background: {c['header']}; border: none; "
                f"border-bottom: 1px solid {c['border']}; }}"
            )
        if mode == "desktop":
            return (
                f"QFrame#calendarHeader {{ background: {c['weekday']}; "
                f"border: 1px solid {c['grid']}; border-radius: 0px; }}"
            )
        if mode == "agenda":
            return (
                f"QFrame#calendarHeader {{ background: {c['panel']}; "
                f"border: 1px solid {c['border']}; border-bottom: none; border-radius: 0px; }}"
            )
        return (
            f"QFrame#calendarHeader {{ background: {c.get('header', c['panel'])}; "
            f"border: 1px solid {c['border']}; border-bottom: none; "
            f"border-top-left-radius: {corner(self.radius)}px; border-top-right-radius: {corner(self.radius)}px; }}"
        )

    def calendar_grid_style(self) -> str:
        """캘린더 날짜 그리드 QSS 스타일 문자열을 만듭니다."""
        c = self.calendar_colors
        key = getattr(self, "layout_preset", {}).get("key")
        if key == "immersive":
            return "QFrame#calendarGridFrame { background: transparent; border: none; }"
        if key == "weekboard":
            return f"QFrame#calendarGridFrame {{ background: {c['bg']}; border: none; }}"
        if self.layout_preset.get("grid_mode") == "horizontal":
            return f"QFrame#calendarGridFrame {{ background: {c['cell']}; border: none; }}"
        if key == "desktop":
            return (
                f"QFrame#calendarGridFrame {{ background: {c['cell']}; "
                f"border: 1px solid {c['grid']}; border-top: none; border-radius: 0px; }}"
            )
        return (
            f"QFrame#calendarGridFrame {{ background: {c['cell']}; border: 1px solid {c['border']}; "
            "border-top: none; border-bottom: none; border-radius: 0px; }}"
        )

    def calendar_footer_style(self) -> str:
        """캘린더 하단 영역 QSS 스타일 문자열을 만듭니다."""
        c = self.calendar_colors
        if getattr(self, "layout_preset", {}).get("key") == "immersive":
            return "QFrame#calendarFooter { background: transparent; border: none; }"
        return (
            f"QFrame#calendarFooter {{ background: {c.get('header', c['panel'])}; "
            f"border: 1px solid {c['border']}; border-top: none; "
            f"border-bottom-left-radius: {corner(self.radius)}px; border-bottom-right-radius: {corner(self.radius)}px; }}"
        )

    def calendar_search_style(self) -> str:
        """캘린더 검색창 QSS 스타일 문자열을 만듭니다."""
        c = self.calendar_colors
        if getattr(self, "layout_preset", {}).get("key") == "immersive":
            # 이머시브는 패널이 없는데 검색창만 불투명하면, 위젯을 지운다는 이 프리셋의
            # 전제를 그 상자 하나가 깬다(2026-08-02 검수: 어두운 벽지에서 밝은 사각형이
            # 떠 보였다). 배경을 지우고 잉크색 테두리만 남겨 입력 가능하다는 신호는
            # 유지한다 — 요일 헤더·아이콘 버튼과 같은 판단이다.
            ink = getattr(self, "cell_style", {}) or {}
            line = ink.get("ink", c["text"])
            return (
                f"QLineEdit#calendarSearchInput {{ background: transparent; color: {line}; "
                f"border: 1px solid {ink.get('chip', c['border'])}; border-radius: {corner(6)}px; "
                "padding: 5px 10px; }}"
                f"QLineEdit#calendarSearchInput:focus {{ border-color: {line}; }}"
                f"QLineEdit#calendarSearchInput::placeholder {{ color: {ink.get('ink_faint', c['muted'])}; }}"
            )
        return (
            f"QLineEdit#calendarSearchInput {{ background: {c.get('input_bg', c['panel2'])}; color: {c['text']}; "
            f"border: 1px solid {c.get('input_border', c['border'])}; border-radius: {corner(getattr(self, 'layout_preset', {}).get('search_radius', 6))}px; "
            "padding: 5px 10px; }"
            f"QLineEdit#calendarSearchInput:focus {{ border-color: {c['accent']}; }}"
            f"QLineEdit#calendarSearchInput::placeholder {{ color: {c['muted']}; }}"
        )

    def weekday_label_style(self, weekday_index: int) -> str:
        """요일 열과 프리셋에 맞는 절제된 요일 라벨 스타일을 반환한다."""
        c = self.calendar_colors
        if getattr(self, "layout_preset", {}).get("key") == "immersive":
            # 요일 헤더도 벽지 기반 잉크를 쓰며 일요일만 강조한다.
            ink = getattr(self, "cell_style", {}) or {}
            weekday_color = ink.get("ink_accent", c["sunday"]) if weekday_index == 6 else ink.get("ink", c["text"])
            return f"background: transparent; color: {weekday_color}; border: none;"
        weekday_color = c["text"]
        if weekday_index == 5:
            weekday_color = c["saturday"]
        elif weekday_index == 6:
            weekday_color = c["sunday"]
        background = c["weekday"]
        if self.layout_preset.get("grid_mode") == "horizontal":
            return (
                f"background: {background}; color: {weekday_color}; border: none; "
                f"border-bottom: 1px solid {c['grid']}; padding-left: 14px;"
            )
        return (
            f"background: {background}; color: {weekday_color};"
            f"border: 0.5px solid {c['grid']};"
        )

    def calendar_auxiliary_style(self) -> str:
        """주간 스트립과 아젠다 패널 공용 QSS를 반환한다."""
        c = self.calendar_colors
        if self.layout_preset.get("key") == "immersive":
            # 이머시브 주차 라벨 열도 투명 표면과 벽지 기반 잉크를 쓴다.
            ink = getattr(self, "cell_style", {}) or {}
            ink_color = ink.get("ink", c["text"])
            ink_faint = ink.get("ink_faint", c["muted"])
            return (
                f"QLabel#calendarWeekNumberHeading, QLabel#calendarWeekNumber {{ background: transparent; "
                f"color: {ink_faint}; border: none; font-size: 8pt; }}"
                f"QLabel#calendarWeekTitle, QLabel#calendarWeekDayLabel, QLabel#calendarAgendaTitle {{ color: {ink_color}; font-weight: 700; }}"
            )
        return (
            f"QFrame#calendarWeekStrip {{ background: {c['panel']}; border: 1px solid {c['border']}; border-top: none; }}"
            f"QFrame#calendarWeekDay {{ background: transparent; border-left: 1px solid {c['grid']}; }}"
            f"QFrame#calendarWeekDay[selected=\"true\"] {{ background: {c['selected_bg']}; }}"
            f"QLabel#calendarWeekNumberHeading, QLabel#calendarWeekNumber {{ background: {c['weekday']}; "
            f"color: {c['muted']}; border: 0.5px solid {c['grid']}; font-size: 8pt; }}"
            f"QLabel#calendarWeekTitle, QLabel#calendarWeekDayLabel, QLabel#calendarAgendaTitle {{ color: {c['text']}; font-weight: 700; }}"
            f"QLabel#calendarWeekEventLabel, QLabel#calendarAgendaCount {{ color: {c['muted']}; }}"
            f"QFrame#calendarAgendaPanel {{ background: {c['weekday']}; border-left: 1px solid {c['border']}; }}"
            f"QLabel#calendarAgendaItem {{ color: {c['text']}; border-top: 1px solid {c['grid']}; padding: 7px 2px; }}"
            f"QLabel#calendarAgendaEmpty {{ color: {c['muted']}; padding: 10px 2px; }}"
        )

    def search_icon(self) -> QIcon:
        """검색 아이콘을 그립니다."""
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(self.calendar_colors["muted"]), 1.6)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(3.2, 3.2, 7.2, 7.2))
        painter.drawLine(9.2, 9.2, 13.0, 13.0)
        painter.end()
        return QIcon(pixmap)

    def render_calendar(self) -> None:
        """현재 보이는 월의 날짜, 일정, 공휴일을 날짜칸에 반영합니다."""
        style = self.layout_preset["key"]
        arrangement = str(self.layout_preset["arrangement_key"])
        uses_desktop_cell_text = self.cell_style.get("chip_mode") == "text"
        first_weekday = int(self.layout_preset["first_weekday"])
        if style == "weekboard":
            self.visible_month = self.calendar_anchor_day.replace(day=1)
            self.update_period_heading()
            self.weekboard.refresh(self.calendar_anchor_day, self.selected_day, first_weekday)
            return
        if arrangement in ("center_week", "top_week"):
            days = calendar_dates_for_arrangement(arrangement, self.calendar_anchor_day, first_weekday)
            center_month = self.calendar_anchor_day.replace(day=1)
            self.visible_month = center_month
        else:
            days = calendar_dates_for_arrangement("month", self.visible_month, first_weekday)
        week_range = f"{days[0]:%m/%d}–{days[-1]:%m/%d}" if arrangement in ("center_week", "top_week") else ""
        self.update_period_heading(week_range)
        week_numbers = calendar_week_numbers(days)
        for index, label in enumerate(self.week_number_labels):
            if index < len(week_numbers):
                label.setText(str(week_numbers[index]))
                label.show()
            else:
                label.clear()
                label.hide()
        plans_by_day, plan_bars_by_day = self.plan_service.calendar_plan_data(days)
        for index, cell in enumerate(self.day_cells):
            if index >= len(days):
                cell.hide()
                continue
            cell.show()
            day = days[index]
            lines: list[str] = []
            line_overflow = 0
            holiday = self.get_holiday(day)
            plan_bars = [
                {**bar, "show_title": not bar.get("from_prev") or day.weekday() == first_weekday}
                for bar in plan_bars_by_day.get(day, [])
            ]
            schedule = self.get_schedule(day).strip()
            # 월 경계의 lead/trail 표현은 월간 정렬에만 존재한다. 주 기반 정렬은
            # 화면에 넣은 35일 자체가 본문이므로 앵커 월이 달라도 정상 날짜로 그린다.
            is_out_of_month = (
                arrangement == "month" and day.month != self.visible_month.month
            )
            if uses_desktop_cell_text:
                day_plans = plans_by_day[day]
                lines, line_overflow = calendar_text_summary(
                    day_plans,
                    schedule,
                    len(day_plans) + len(schedule.splitlines()),
                )
                plan_bars = [bar for bar in plan_bars if bar.get("kind") == "long"]
            elif schedule:
                lines.extend(line.strip() for line in schedule.splitlines() if line.strip())
            state = "normal"
            if is_out_of_month:
                state = "other"
            if day == date.today():
                state = "today"
            elif day == self.selected_day and self.calendar_selection_visible:
                state = "selected"
            elif holiday and not is_out_of_month:
                # 이전·다음 달 날짜는 공휴일이어도 흐린 표시를 유지한다. 이름은 셀이 흐린 색으로 그린다.
                state = "holiday"
            cell.set_data(
                day, lines, state, holiday, plan_bars, line_overflow,
                date_label=calendar_date_label(arrangement, day),
            )
        # 강조는 셀 위젯이 아니라 날짜 범위에 묶여 있으므로 날짜가 바뀐 셀에 다시 맞춘다.
        self.mark_calendar_range(getattr(self, "calendar_range_span", None))
        self.refresh_calendar_auxiliary()

    def on_day_cell_clicked(self, day: date) -> None:
        """날짜를 선택만 하고 별도 일정 창은 열지 않는다."""
        self._calendar_drag_span = None
        self.selected_day = day
        self.calendar_selection_visible = True
        if normalized_calendar_style(self.store) == "weekboard":
            self.calendar_anchor_day = day
        self.render_calendar()

    def on_calendar_key_navigation(self, day: date) -> None:
        if any(cell.day == day and not cell.isHidden() for cell in self.day_cells):
            self.on_day_cell_clicked(day)
        else:
            self.select_date(day)
        for cell in self.day_cells:
            if cell.day == day and not cell.isHidden():
                cell.setFocus(Qt.TabFocusReason)
                break

    def on_day_cell_double_clicked(self, day: date) -> None:
        """더블클릭 날짜의 빠른 입력 팝오버를 연다."""
        self.selected_day = day
        self.calendar_selection_visible = True
        self.render_calendar()
        self.open_calendar_quick_popover(day)

    def on_day_cell_add_requested(self, day: date) -> None:
        """셀의 + 버튼: 더블클릭 없이 그 날짜의 메모 입력을 바로 연다."""
        self.on_day_cell_double_clicked(day)

    def _visible_cell_at(self, global_pos: QPoint) -> DayCell | None:
        for cell in self.day_cells:
            if cell.isVisible() and cell.rect().contains(cell.mapFromGlobal(global_pos)):
                return cell
        return None

    def _calendar_drag_range(self, anchor_day: date, global_pos: QPoint) -> tuple[date, date] | None:
        target = self._visible_cell_at(global_pos)
        if target is None:
            return None
        return min(anchor_day, target.day), max(anchor_day, target.day)

    def mark_calendar_range(self, span: tuple[date, date] | None) -> None:
        self.calendar_range_span = span
        for cell in getattr(self, "day_cells", []):
            marked = span is not None and span[0] <= cell.day <= span[1]
            if cell.range_marked != marked:
                cell.range_marked = marked
                cell.update()

    def cancel_calendar_range_drag(self) -> None:
        """놓기 없이 끊긴 드래그를 정리한다. 열려 있는 기간 입력의 강조는 유지한다."""
        for cell in getattr(self, "day_cells", []):
            cell.cancel_range_drag()
        self._calendar_drag_span = None
        popover = self.calendar_quick_popover
        if popover is None or not popover.isVisible() or not popover.is_range_mode:
            self.mark_calendar_range(None)

    def on_calendar_range_drag_moved(self, anchor_day: date, global_pos: QPoint) -> None:
        span = self._calendar_drag_range(anchor_day, global_pos)
        # 셀 사이 격자 위에서는 직전 범위를 유지해 강조가 깜빡이지 않게 한다.
        if span is not None:
            self._calendar_drag_span = span
            self.mark_calendar_range(span)

    def on_calendar_range_drag_finished(self, anchor_day: date, global_pos: QPoint) -> None:
        """여러 날을 끌어 놓으면 그 기간의 막대형 일정 입력을 연다. 한 칸 안이면 무시한다."""
        span = self._calendar_drag_range(anchor_day, global_pos) or self._calendar_drag_span
        self._calendar_drag_span = None
        if span is None or span[0] == span[1] or not self.open_calendar_range_popover(*span):
            self.mark_calendar_range(None)

    def _ensure_calendar_quick_popover(self):
        from chronofox.windows.calendar_quick_popover import CalendarQuickPopover

        if self.calendar_quick_popover is None:
            self.calendar_quick_popover = CalendarQuickPopover(self, self)
            self.calendar_quick_popover.closed.connect(lambda: self.mark_calendar_range(None))
        self.calendar_quick_popover.apply_theme()
        return self.calendar_quick_popover

    def _calendar_cell_for(self, day: date) -> DayCell | None:
        # 월간 정렬의 숨은 칸은 이전 날짜를 들고 있으므로 보이는 칸을 먼저 고른다.
        cells = [cell for cell in self.day_cells if cell.day == day]
        return next((cell for cell in cells if not cell.isHidden()), cells[0] if cells else None)

    def open_calendar_quick_popover(self, day: date, text: str | None = "") -> None:
        """날짜 셀에 붙는 비모달 빠른 입력 팝오버를 열거나 재배치한다."""
        anchor = self._calendar_cell_for(day)
        if anchor is None:
            return
        self.mark_calendar_range(None)
        self._ensure_calendar_quick_popover().open_for(day, anchor, text)

    def open_calendar_range_popover(self, start: date, end: date) -> bool:
        """기간 일정 입력 팝오버를 기간의 마지막 셀 아래에 연다. 붙일 칸이 없으면 False."""
        anchor = self._calendar_cell_for(end)
        if anchor is None or anchor.isHidden():
            anchor = self._calendar_cell_for(start) or anchor
        if anchor is None:
            return False
        self.mark_calendar_range((start, end))
        self._ensure_calendar_quick_popover().open_for_range(start, end, anchor)
        return True

    def calendar_quick_popover_snapshot(self) -> dict | None:
        """설정 변경으로 화면을 다시 만들 때 열린 입력 초안(모드·기간·색 포함)을 보존한다."""
        popover = self.calendar_quick_popover
        if popover is None or not popover.isVisible():
            return None
        return {
            "day": popover.day,
            "text": popover.input.text(),
            "range_end": popover.range_end,
            "color": popover.selected_color,
        }

    def restore_calendar_quick_popover(self, snapshot: dict | None) -> None:
        if not snapshot:
            return
        if snapshot["range_end"] is None:
            self.open_calendar_quick_popover(snapshot["day"], snapshot["text"])
            return
        if self.open_calendar_range_popover(snapshot["day"], snapshot["range_end"]):
            popover = self.calendar_quick_popover
            popover.input.setText(snapshot["text"])
            popover.select_color(snapshot["color"])

    def refresh_calendar_auxiliary(self) -> None:
        """현재 선택 날짜로 주간 스트립 또는 아젠다 패널 내용을 다시 만든다."""
        if self.week_strip is not None:
            weekday_keys = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
            days = calendar_week_dates(self.selected_day)
            plans_by_day, _ = self.plan_service.calendar_plan_data(days, include_bars=False)
            for index, day in enumerate(days):
                weekday = self.tr(f"calendar.weekday.{weekday_keys[index]}", weekday_keys[index])
                self.week_day_labels[index].setText(f"{weekday} {day.day}")
                entries = calendar_agenda_entries(plans_by_day[day], self.get_schedule(day))
                self.week_event_labels[index].setText("\n".join(
                    f"{time_text} {title}".strip()
                    for time_text, title in entries[:2]
                ))
                self.week_day_labels[index].parentWidget().setProperty("selected", day == self.selected_day)
                self.week_day_labels[index].parentWidget().style().unpolish(self.week_day_labels[index].parentWidget())
                self.week_day_labels[index].parentWidget().style().polish(self.week_day_labels[index].parentWidget())

        if self.agenda_panel is not None and self.agenda_items_layout is not None:
            day = self.selected_day
            title = self.tr("calendar.agenda.date", "{month}월 {day}일").format(month=day.month, day=day.day)
            entries = calendar_agenda_entries(self.plans_for_day(day), self.get_schedule(day))
            self.agenda_title.setText(title)
            self.agenda_count.setText(
                self.tr("calendar.agenda.count", "일정 {count}개").format(count=len(entries))
            )
            clear_layout(self.agenda_items_layout)
            if not entries:
                empty = QLabel(self.tr("calendar.agenda.empty", "등록된 일정이 없습니다."))
                empty.setObjectName("calendarAgendaEmpty")
                self.agenda_items_layout.addWidget(empty)
            else:
                for time_text, item_title in entries:
                    line = QLabel(f"{time_text}\n{item_title}" if time_text else item_title)
                    line.setObjectName("calendarAgendaItem")
                    line.setWordWrap(True)
                    self.agenda_items_layout.addWidget(line)
            self.agenda_items_layout.addStretch()

    def update_period_heading(self, week_range: str = "") -> None:
        month = self.visible_month
        month_name = self.tr(f"calendar.month.{month.month}", str(month.month))
        editorial = self.layout_preset["header_mode"] == "editorial"
        year = self.tr("pending.year", "{year}년", year=month.year)
        self.month_label.set_period(
            year="" if editorial else year,
            month=month_name,
            suffix=f"  ·  {week_range}" if week_range and not editorial else "",
            month_first=self._tr_language() == "en",
        )
        if editorial:
            self.month_meta_label.set_period(
                year=str(month.year), suffix=f"  /  {week_range}" if week_range else "",
            )
        panel = getattr(self, "pending_items_window", None)
        if panel is not None:
            panel.sync_period()

    def toggle_pending_items(self, scope: str) -> None:
        panel = getattr(self, "pending_items_window", None)
        if panel is None:
            panel = self.pending_items_window = PendingItemsWindow(self)
        panel.toggle(scope)

    def month_title_text(self, month: date) -> str:
        """현재 언어에 맞는 '연 월' 제목 문자열을 반환합니다."""
        month_name = self.tr(f"calendar.month.{month.month}", str(month.month))
        return self.tr("calendar.month_title", "{year}년 {month}월").format(
            year=month.year,
            month=month_name,
        )

    def get_holiday(self, day: date) -> str:
        """특정 날짜의 공휴일 이름을 반환합니다(없으면 빈 문자열)."""
        if not self.store.get("holiday_enabled", True):
            return ""
        return self.holidays_for_year(day.year).get(day, "")

    def _current_holidays_lib_version(self) -> str | None:
        """설치된 `holidays` 패키지 버전을 가볍게 조회한다(C-D2/C-D3).

        `importlib.metadata`만 쓰고 `holidays` 패키지 자체는 import하지 않는다(C-D5) —
        `holidays/version.py`가 내부적으로 하는 조회(`importlib.metadata.version("holidays")`)를
        우리가 직접 해서, 무거운 `holidays/__init__.py`(국가 250개를 등록하는
        `EntityLoader.load(...)`)를 건너뛴다. 패키지가 설치돼 있지 않으면 None을 반환하고
        디스크 캐시는 쓰지 않는다 — 어차피 실제 조회용 `import holidays`도 실패할 것이므로
        공휴일 없이 동작한다(HL-D7과 같은 결)."""
        import importlib.metadata

        try:
            return importlib.metadata.version("holidays")
        except importlib.metadata.PackageNotFoundError:
            return None

    def _holiday_disk_entries(self) -> dict[str, dict[str, str]]:
        """디스크 캐시 파일을 프로세스당 한 번만 읽어 세션 내내 재사용한다.

        연도를 여러 번 조회해도(예: 달력을 앞뒤로 넘기며 다른 연도를 열람) 파일 읽기·
        `lib_version` 조회를 반복하지 않는다 — `self.holiday_cache`(연도별 계산 결과)와는
        별개 계층이다."""
        if self._holiday_disk_cache is None:
            lib_version = self._current_holidays_lib_version()
            self._holiday_lib_version = lib_version
            if lib_version is None:
                self._holiday_disk_cache = {}
            else:
                self._holiday_disk_cache = read_holiday_cache_file(app_constants.HOLIDAY_CACHE_PATH, lib_version)
        return self._holiday_disk_cache

    def holidays_for_year(self, year: int) -> dict[date, str]:
        """holidays 라이브러리로 설정된 국가의 공휴일을 계산하고 연도별로 캐시합니다.

        P-2(HL-D3/D6/D7/D8): 국가는 `holiday_country` 설정(설정값 > 오프라인 감지 >
        "KR" 폴백) 우선순위로 정하고, 표시 언어는 앱 언어를 그 나라 `supported_languages`에
        맞춰 해석한다(맞는 게 없으면 language를 넘기지 않아 그 나라 기본 언어로 자연
        폴백한다). 없는 국가 코드(`NotImplementedError`)를 포함한 모든 조회 실패는 삼키고
        로그만 남긴다 — 이 기능으로 앱이 죽지 않는다. `observed=True`(대체공휴일)는 유지.

        P-2b(C-D1~D11): 계산 결과는 메모리 캐시(`self.holiday_cache`, 이번 프로세스에서
        재계산 방지) 아래에 디스크 캐시(`holiday_cache.json`, 다음 실행부터 재계산 자체를
        건너뜀)를 둔다. 캐시 키는 `국가|연도|앱 언어`다 — `resolve_language`가 만드는
        holidays 라이브러리 전용 언어 코드(`ko`/`en_US` 등)가 아니라 **앱 언어 설정값**을
        쓴다(`holiday_cache` 모듈 docstring 참고): 라이브러리 코드로 언어를 해석하려면
        `country_holidays(country, years=[])` 프로브가 필요한데, 이 호출 자체가 이미
        `holidays` import + 첫 생성 비용(약 740ms, `years=[]`라도 동일)을 내므로 캐시 적중
        판정에 넣으면 C-D5가 무의미해진다. 캐시 적중 시에는 `holidays`를 import하지 않는다."""
        app_language = str(self.store.get("language", "ko"))
        if getattr(self, "_holiday_cache_language", app_language) != app_language:
            # 메모리 캐시는 연도만 키로 쓰므로 언어가 바뀌면 이전 언어 이름을 버린다.
            self.holiday_cache = {}
        self._holiday_cache_language = app_language
        if year in self.holiday_cache:
            return self.holiday_cache[year]

        country = resolve_country(self.store.get("holiday_country", "auto"), detect_country_windows())
        key = holiday_cache_key(country, year, app_language)

        disk_entries = self._holiday_disk_entries()
        holidays_by_date: dict[date, str] = {}

        if key in disk_entries:
            holidays_by_date = holiday_entry_to_holidays(disk_entries[key])
        else:
            try:
                import holidays as holiday_lib
            except ImportError:
                holiday_lib = None

            if holiday_lib is not None:
                try:
                    # supported_languages 조회용 저비용 프로브(years=[]는 실제 공휴일 계산을
                    # 건너뛴다) — 실제 조회 전에 이 나라가 지원하는 언어 목록을 알아야
                    # resolve_language로 앱 언어를 맞춰 넘길 수 있다. 이 경로는 캐시 미스일
                    # 때만 실행된다.
                    probe = holiday_lib.country_holidays(country, years=[])
                    language = resolve_language(app_language, getattr(probe, "supported_languages", None))
                    kwargs: dict = {"years": [year], "observed": True}
                    if language:
                        kwargs["language"] = language
                    country_holidays = holiday_lib.country_holidays(country, **kwargs)
                    holidays_by_date = {
                        holiday_day: prettify_holiday_name(str(name))
                        for holiday_day, name in country_holidays.items()
                        if isinstance(holiday_day, date)
                    }
                    if self._holiday_lib_version is not None:
                        disk_entries[key] = holiday_entry_from_holidays(holidays_by_date)
                        pruned = prune_holiday_cache(
                            disk_entries,
                            country=country,
                            language=app_language,
                            today_year=date.today().year,
                        )
                        self._holiday_disk_cache = pruned
                        write_holiday_cache_file(app_constants.HOLIDAY_CACHE_PATH, pruned, self._holiday_lib_version)
                except Exception:
                    # 지원하지 않는 국가 코드 등 공휴일 공급자 오류는 빈 결과로 처리한다.
                    logging.getLogger(__name__).exception(
                        "holiday lookup failed (year=%s, country=%s)", year, country
                    )
                    holidays_by_date = {}

        self.holiday_cache[year] = holidays_by_date
        return holidays_by_date

    def set_holiday_country(self, code: str) -> None:
        """공휴일 국가 설정을 바꾸고 캐시를 비운 뒤 달력을 다시 그립니다(P-2).

        `code`는 `"auto"` 또는 alpha-2 국가 코드다. 값이 그대로면 아무 것도 하지 않는다
        (S4/M6 refresh-storm 가드와 같은 결 — `store.set`이 이미 이 판정을 하지만,
        캐시 비우기·재렌더까지 건너뛰려면 이 메서드에서도 먼저 확인해야 한다)."""
        normalized = str(code or "auto")
        if self.store.get("holiday_country", "auto") == normalized:
            return
        self.store.set("holiday_country", normalized)
        self.holiday_cache = {}
        self.save()
        self.render_calendar()

    # 일정 도메인 로직은 PlanService에 위임한다.
    def get_schedule(self, day: date) -> str:
        """특정 날짜의 일정 리스트를 반환합니다."""
        return self.plan_service.get_schedule(day)

    def plans_for_day(self, day: date) -> list[dict]:
        """특정 날짜에 걸쳐 있는 계획 목록을 반환합니다."""
        return self.plan_service.plans_for_day(day)

    def sorted_plans(self) -> list[dict]:
        """계획 목록을 시작일 기준으로 정렬해 반환합니다."""
        return self.plan_service.sorted_plans()

    def plan_start_date(self, plan: dict) -> date:
        """계획의 시작 날짜를 반환합니다."""
        return self.plan_service.plan_start_date(plan)

    def plan_end_date(self, plan: dict) -> date:
        """계획의 종료 날짜를 반환합니다."""
        return self.plan_service.plan_end_date(plan)

    def plan_bars_for_day(self, day: date) -> list[dict]:
        """특정 날짜에 그릴 계획 막대(bar) 정보를 계산합니다."""
        return self.plan_service.plan_bars_for_day(day)

    def plan_bars_for_days(self, days: list[date]) -> dict[date, list[dict]]:
        """여러 날짜에 걸쳐 그릴 계획 막대(bar) 정보를 계산합니다."""
        return self.plan_service.plan_bars_for_days(days)

    def add_plan(self, plan: dict) -> None:
        """새 계획을 추가하고 저장합니다."""
        self.plan_service.add_plan(plan)

    def update_plan(self, updated_plan: dict) -> None:
        """기존 계획 내용을 수정하고 저장합니다."""
        self.plan_service.update_plan(updated_plan)

    def delete_plan(self, plan_id: str) -> None:
        """계획을 삭제하고 저장합니다."""
        self.plan_service.delete_plan(plan_id)

    def on_scheduler_day_changed(self) -> None:
        # 탐색 중인 선택 날짜는 유지하고 날짜 의존 표시만 갱신한다.
        self.store.notify("day")

    def on_scheduler_tick(self) -> None:
        """scheduler_timer(1s)의 QTimer 어댑터. 알람 due 스캔은 scheduler.tick()이,
        카운트다운 타이머(monotonic 의미론, D10)는 그대로 여기서 검사한다."""
        self.scheduler.tick()
        self.check_background_timer()
        self.refresh_clock_header_status()

    def refresh_clock_header_status(self) -> None:
        if not hasattr(self, "clock_status_label"):
            return
        paused = not self.timer_running and self.timer_remaining_before_pause_ms > 0
        active = self.timer_running or paused
        text = self.format_timer_tray(self.current_timer_remaining_ms()) if active else ""
        if paused:
            text = self.tr("clock.tools.paused_time", "일시정지 · {time}", time=text)
        if self.clock_status_label.text() != text:
            self.clock_status_label.setText(text)
        self.clock_status_label.setVisible(active and self.width() >= 900)
        self.clock_tools_button.setToolTip(text or self.tr("clock.tools.title", "시계 도구"))

    def open_clock_from_header(self) -> None:
        if self.timer_running or self.timer_remaining_before_pause_ms > 0:
            self.open_clock_tab(2)
        else:
            self.open_clock()

    def _timer_state(self) -> clock_domain.TimerState:
        """앱 전역 타이머 속성들을 TimerState로 모읍니다(clock/timer.py ClockTimerMixin과 동일 패턴)."""
        return clock_domain.TimerState(
            running=self.timer_running,
            start_time=self.timer_start_time,
            total_duration_ms=self.timer_total_duration,
            remaining_before_pause_ms=self.timer_remaining_before_pause_ms,
            remaining_ms=self.timer_remaining_ms,
        )

    def _apply_timer_state(self, state: clock_domain.TimerState) -> None:
        """TimerState를 앱 전역 타이머 속성에 반영합니다."""
        self.timer_running = state.running
        self.timer_start_time = state.start_time
        self.timer_total_duration = state.total_duration_ms
        self.timer_remaining_before_pause_ms = state.remaining_before_pause_ms
        self.timer_remaining_ms = state.remaining_ms

    def check_background_timer(self) -> None:
        """백그라운드 상태에서도 알람/리마인더를 확인하도록 주기적으로 호출됩니다."""
        if not (self.timer_running and self.timer_start_time is not None):
            return
        self.timer_remaining_ms = clock_domain.current_timer_remaining_ms(self._timer_state(), time.monotonic())
        if self.timer_remaining_ms == 0:
            self.timer_running = False
            self.timer_start_time = None
            self.timer_remaining_before_pause_ms = 0
            # 알람 팝업과 같은 큐로 보내 모달이 겹치지 않게 하고, 큐가 슬롯을 끝낸 뒤 띄운다
            # (scheduler_timer 슬롯 안에서 모달을 열면 팝업 동안 알람 검사가 멈춘다).
            self.enqueue_plain_alert(self.tr("timer.finished", "타이머가 끝났습니다."))

    def start_timer_ms(self, duration_ms: int) -> None:
        """지정한 밀리초 길이로 타이머를 시작합니다(위젯 없는 경로 — Quick Input 전용).

        `ClockTimerMixin.start_timer()`는 스핀박스 위젯에서 길이를 읽지만, 이 얇은 위임
        메서드는 이미 계산된 `duration_ms`를 그대로 받는다. `clock_domain.start_timer()`가
        이미 실행 중이면 상태를 그대로 돌려주므로 중복 시작은 안전하게 무시된다.
        도구 창은 앱 상태를 읽으므로 창을 생성하지 않아도 타이머가 동작한다."""
        if not self.timer_running and not self.timer_remaining_before_pause_ms:
            self.timer_requested_ms = duration_ms
        self._apply_timer_state(clock_domain.start_timer(self._timer_state(), duration_ms, time.monotonic()))
        self.refresh_clock_header_status()

    def add_alarm(self, payload: dict) -> dict | None:
        """알람을 추가합니다(위젯 없는 경로 — Quick Input 전용).

        알람 편집기 UI 경로(`ClockAlarmMixin.save_alarm_payload`, `alarm_id` 갱신·목록 위젯
        갱신 포함)와 달리 신규 추가만 지원한다. 허브가 알람 섹션을 보이는 채로 열려 있으면
        알람 목록도 새로고침한다."""
        alarm = clock_domain.save_alarm_payload(self.store.alarms(), payload, now=self.current_clock_datetime())
        self.save()
        self.store.notify("alarms")
        hub = self.detail_window
        if hub is not None and hasattr(hub, "alarm_list"):
            hub.refresh_alarms()
        return alarm

    def current_stopwatch_elapsed(self) -> float:
        """현재 스톱워치 경과 시간을 반환합니다."""
        state = clock_domain.StopwatchState(
            running=self.stopwatch_running,
            start_time=self.stopwatch_start_time,
            elapsed_before_pause=self.stopwatch_elapsed_before_pause,
        )
        return clock_domain.current_stopwatch_elapsed(state, time.monotonic())

    def current_timer_remaining_ms(self) -> int:
        """현재 타이머 남은 시간(ms)을 반환합니다."""
        return clock_domain.current_timer_remaining_ms(self._timer_state(), time.monotonic())

    def format_stopwatch_tray(self, elapsed: float) -> str:
        """트레이 툴팁에 표시할 스톱워치 문자열을 만듭니다."""
        total_sec = max(0, int(elapsed))
        hours = total_sec // 3600
        minutes = (total_sec % 3600) // 60
        seconds = total_sec % 60
        if hours:
            return f"{hours:02}:{minutes:02}:{seconds:02}"
        return f"{minutes:02}:{seconds:02}"

    def format_timer_tray(self, total_ms: int) -> str:
        """트레이 툴팁에 표시할 타이머 문자열을 만듭니다."""
        total_ms = max(0, int(total_ms))
        hours = total_ms // 3_600_000
        minutes = (total_ms % 3_600_000) // 60_000
        seconds = (total_ms % 60_000) // 1000
        if hours:
            return f"{hours:02}:{minutes:02}:{seconds:02}"
        return f"{minutes:02}:{seconds:02}"

    def open_clock_tab(self, index: int) -> None:
        """허브를 시계/스톱워치/타이머/알람 탭이 선택된 상태로 엽니다(R4-3b: 예전
        `ClockWindow.NAV_ITEMS`의 0~3 인덱스를 허브 알람 섹션 target으로 매핑, H-D8)."""
        self.window_manager.open_clock_tab(index)

    REMINDER_GRACE = timedelta(minutes=5)

    def check_plan_reminders(self) -> None:
        """알림이 설정된 시간 일정을 검사해 발화 시각 창(remind_at ~ +5분) 안이면 알린다."""
        now = datetime.now()
        changed = False
        for plan in self.store.plans():
            try:
                minutes = int(plan.get("reminder_minutes", -1))
            except (TypeError, ValueError):
                continue
            if minutes < 0 or plan.get("kind") == "long":
                continue
            start_text = str(plan.get("start", ""))
            if plan.get("reminder_fired") == start_text:
                continue
            try:
                start_dt = naive_local_datetime(datetime.fromisoformat(start_text))
            except ValueError:
                continue
            remind_at = start_dt - timedelta(minutes=minutes)
            # 앱을 껐다 켰을 때 한참 지난 알림이 몰아서 울리지 않도록 5분 창으로 제한한다.
            if remind_at <= now < remind_at + self.REMINDER_GRACE:
                plan["reminder_fired"] = start_text
                changed = True
                self.notify_plan_reminder(plan, start_dt, minutes)
        if changed:
            self.save()

    def notify_plan_reminder(self, plan: dict, start_dt: datetime, minutes: int) -> None:
        """계획 리마인더를 사용자에게 알립니다."""
        title = str(plan.get("title", "")).strip() or self.tr("detail.untitled", "(제목 없음)")
        if minutes <= 0:
            message = self.tr("reminder.message.now", "지금 시작: {title}").format(title=title)
        else:
            message = self.tr("reminder.message.before", "{minutes}분 후 시작: {title} ({time})").format(
                minutes=minutes, title=title, time=f"{start_dt:%H:%M}"
            )
        tray = getattr(self, "tray", None)
        if tray is not None and tray.isVisible():
            tray.showMessage(self.app_display_name(), message, QSystemTrayIcon.Information, 10000)
        QApplication.beep()

    def check_task_reminders(self) -> None:
        """todo-v3 task `remind_at`을 검사해 발화 대상이면 트레이로 알린다(T4, §6 —
        일정 리마인더의 5분 grace와 별개로, task는 알람과 같은 10분 catch-up이다).
        판정·중복 발화 방지 마킹·저장은 TaskService.due_task_reminders가 전담한다."""
        due = self.task_service.due_task_reminders(datetime.now())
        for task in due:
            self.notify_task_reminder(task)

    def notify_task_reminder(self, task: dict) -> None:
        """task 리마인더를 사용자에게 알립니다(기존 일정 리마인더와 같은 트레이 풍선 방식)."""
        title = str(task.get("text", "")).strip() or self.tr("detail.untitled", "(제목 없음)")
        message = self.tr("reminder.task.message", "할 일: {title}").format(title=title)
        tray = getattr(self, "tray", None)
        if tray is not None and tray.isVisible():
            tray.showMessage(self.app_display_name(), message, QSystemTrayIcon.Information, 10000)
        QApplication.beep()

    def find_plan(self, plan_id: str) -> dict | None:
        """id로 계획을 찾아 반환합니다."""
        return self.plan_service.find_plan(plan_id)

    def plan_display_text(self, plan: dict) -> str:
        """계획을 화면에 보여줄 문자열로 변환합니다."""
        return self.plan_service.plan_display_text(plan)

    def period_label(self, period: str) -> str:
        """반복 주기(daily/weekly/monthly/yearly)를 화면용 라벨로 변환합니다."""
        return self.plan_service.period_label(period)

    def recurring_current_key(self, period: str) -> str:
        """현재 반복 주기에 해당하는 날짜 키를 반환합니다."""
        return self.plan_service.recurring_current_key(period)

    def recurring_tasks_for_today(self) -> list[tuple[str, dict]]:
        """오늘 기준으로 표시할 반복 작업 목록을 반환합니다."""
        return self.plan_service.recurring_tasks_for_today()

    def find_recurring_task(self, period: str, task_id: str) -> dict | None:
        """id로 반복 작업을 찾아 반환합니다."""
        return self.plan_service.find_recurring_task(period, task_id)

    def set_recurring_done(self, period: str, task: dict, checked: bool) -> None:
        """반복 작업의 완료 여부를 갱신합니다."""
        self.plan_service.set_recurring_done(period, task, checked)

    def set_schedule(self, day: date, text: str) -> None:
        """특정 날짜의 일정 리스트를 저장합니다."""
        self.plan_service.set_schedule(day, text)

    def previous_month(self) -> None:
        """달력을 이전 달로 이동합니다."""
        arrangement = normalized_calendar_arrangement(self.store)
        if normalized_calendar_style(self.store) == "weekboard":
            self.select_date(self.calendar_anchor_day - timedelta(days=7))
            return
        if arrangement != "month":
            self.calendar_anchor_day = shift_calendar_anchor(arrangement, self.calendar_anchor_day, -1)
            self.visible_month = self.calendar_anchor_day.replace(day=1)
            self.render_calendar()
            return
        self.visible_month = shift_calendar_anchor("month", self.visible_month, -1).replace(day=1)
        self.render_calendar()

    def next_month(self) -> None:
        """달력을 다음 달로 이동합니다."""
        arrangement = normalized_calendar_arrangement(self.store)
        if normalized_calendar_style(self.store) == "weekboard":
            self.select_date(self.calendar_anchor_day + timedelta(days=7))
            return
        if arrangement != "month":
            self.calendar_anchor_day = shift_calendar_anchor(arrangement, self.calendar_anchor_day, 1)
            self.visible_month = self.calendar_anchor_day.replace(day=1)
            self.render_calendar()
            return
        self.visible_month = shift_calendar_anchor("month", self.visible_month, 1).replace(day=1)
        self.render_calendar()

    def go_to_today(self) -> None:
        """달력을 오늘 날짜로 이동합니다."""
        self.go_to_date(date.today())

    def go_to_date(self, day: date) -> None:
        """달력을 지정한 날짜로 이동합니다."""
        self.select_date(day)
        self.show_calendar()

    def select_date(self, day: date) -> None:
        """달력에서 특정 날짜를 선택합니다."""
        self.selected_day = day
        self.calendar_selection_visible = True
        self.calendar_anchor_day = day
        self.visible_month = day.replace(day=1)
        self.render_calendar()

    # 창 열기와 영속화는 위임하고 기존 창 슬롯 접근 계약은 app에 유지한다.
    def open_schedule_near(self, day: date) -> None:
        """가장 가까운 일정 창을 찾아 엽니다."""
        self.window_manager.open_schedule_near(day)

    def open_schedule(self, day: date, geometry: str | None = None) -> None:
        """특정 날짜의 일정 창을 엽니다."""
        self.window_manager.open_schedule(day, geometry)

    def open_settings(self, page: str | None = None) -> None:
        """허브를 설정 섹션으로 엽니다(R4-4b: SettingsWindow 제거 후 진입점은 허브
        딥링크로 위임, H-D5·H-D10)."""
        self.window_manager.open_settings(page)

    def open_search(self, query: str = "") -> None:
        """허브 상단 상시 검색바로 리다이렉트합니다(R4-4b: SearchWindow 제거 후 진입점은
        허브 딥링크로 위임, H-D5·H-D10)."""
        self.window_manager.open_search(query)

    def open_search_from_header(self) -> None:
        """헤더의 검색 버튼으로 검색 창을 엽니다."""
        query = self.search_input.text().strip() if hasattr(self, "search_input") else ""
        self.open_search(query)

    def open_detail_schedule(self) -> None:
        """세부 일정(월간/작업/보관함) 창을 엽니다."""
        self.window_manager.open_detail_schedule()

    def open_clock(self) -> None:
        """허브를 알람 섹션(시계/스톱워치/타이머 보조 영역 포함)으로 엽니다(R4-3b:
        ClockWindow 제거 후 진입점은 허브 딥링크로 위임, H-D4·H-D10)."""
        self.window_manager.open_clock()

    def open_repeat(self) -> None:
        """기존 할 일 진입점을 허브의 tasks 섹션으로 연결합니다."""
        self.window_manager.open_repeat()

    def open_quick_input(self) -> None:
        """Quick Input 입력바를 엽니다."""
        self.window_manager.open_quick_input()

    def reopen_settings(self) -> None:
        """설정 화면(허브 설정 섹션)을 다시 그려 최신 상태로 갱신합니다."""
        self.window_manager.reopen_settings()

    def create_memo(self) -> None:
        """새 메모 창을 만들고 엽니다."""
        self.window_manager.create_memo()

    def open_rust_test_memo(self) -> None:
        executable = app_constants.RUST_TEST_MEMO_EXE
        note = app_constants.APP_DIR / "RustMemoTest" / "memo.txt"
        colors = resolve_note_theme(self.store)
        # 순서는 Rust 쪽 인자 해석과 짝이다(PROJECT §28). 앞 네 값은 이전 실행 파일과의 호환을 위해 고정한다.
        keys = ("memo_bg", "memo_bar", "memo_text", "memo_hover", "memo_scroll_track", "memo_scroll_handle", "memo_scroll_handle_hover", "accent")
        palette = [colors[key] for key in keys]
        language = normalize_language(self._tr_language())
        try:
            Popen([str(executable), str(note), self.tr("menu.test_memo", "테스트 메모"), *palette, language])
        except OSError:
            logging.getLogger(__name__).exception("Rust test memo launch failed")
            QMessageBox.warning(self, APP_NAME, self.tr("menu.test_memo_launch_failed", "테스트 메모를 열 수 없습니다."))

    def open_memo(self, memo_id: str, geometry: str | None = None) -> None:
        """기존 메모 창을 엽니다."""
        self.window_manager.open_memo(memo_id, geometry)

    def delete_memo(self, memo_id: str) -> None:
        """메모 파일과 제목·복원 상태를 함께 삭제합니다."""
        self.window_manager.delete_memo(memo_id)

    def restore_open_memos(self) -> None:
        """이전 세션에 열려 있던 메모 창들을 복원합니다."""
        self.window_manager.restore_open_memos()

    def memo_has_content(self, memo_id: str) -> bool:
        """메모 파일에 실제 내용이 있는지 확인합니다."""
        return self.memo_store.has_content(memo_id) or bool(self.store.get("memo_titles", {}).get(memo_id, "").strip())

    def remember_open_memo(self, memo_id: str, geometry: str, *, flush: bool = False) -> None:
        """열린 메모 창을 다음 실행 때 복원할 목록에 기록합니다."""
        self.window_manager.remember_open_memo(memo_id, geometry, flush=flush)

    def forget_open_memo(self, memo_id: str, *, flush: bool = False) -> None:
        """닫힌 메모 창을 복원 목록에서 제거합니다."""
        self.window_manager.forget_open_memo(memo_id, flush=flush)

    def persist_open_memos(self) -> None:
        """현재 열린 메모 창 목록을 저장합니다."""
        self.window_manager.persist_open_memos()

    def persist_open_windows(self, *, include_hub_drafts: bool = True) -> None:
        """열린 창들의 상태(위치/내용)를 저장합니다."""
        self.window_manager.persist_open_windows(include_hub_drafts=include_hub_drafts)

    def recall_hidden_memos(self) -> None:
        """숨겨졌던 메모 창들을 다시 불러옵니다."""
        self.window_manager.recall_hidden_memos()

    def set_calendar_opacity(self, value: int) -> None:
        """메인 캘린더 창의 투명도를 설정합니다."""
        value = max(20, min(100, int(value)))
        self.store.set("calendar_opacity", value)
        self.setWindowOpacity(value / 100)
        self.save()

    def set_corner_style(self, style: str) -> None:
        """앱 전체 모서리 모양을 저장하고 열린 창의 스타일을 다시 만든다.

        반경은 스타일시트 생성 시점에 읽히므로 메인 달력은 언어 변경과 같은 방식으로 다시
        조립하고, 나머지 창은 테마 재적용 경로를 그대로 탄다. 숨겨진 보조 창은 다시 열 때 반영된다.
        """
        requested = normalized_corner_style({"corner_style": style})
        if normalized_corner_style(self.store) == requested and self.store.get("corner_style") == requested:
            return
        self.store.set("corner_style", requested)
        sync_corner_style(self.store)
        self.save()
        if self.calendar_quick_popover is not None:
            self.calendar_quick_popover.hide()
        search_text = self.search_input.text() if hasattr(self, "search_input") else ""
        self.build_ui()
        if hasattr(self, "search_input"):
            self.search_input.setText(search_text)
        self.apply_theme()

    def set_calendar_style(self, style: str) -> None:
        """현재 프리셋 기하를 저장하고 다른 전체 달력 디자인을 즉시 적용한다."""
        current_style = normalized_calendar_style(self.store)
        requested = normalized_calendar_style({"calendar_style": style})
        if current_style == requested:
            return

        search_text = self.search_input.text() if hasattr(self, "search_input") else ""
        popover = self.calendar_quick_popover
        popover_snapshot = self.calendar_quick_popover_snapshot()
        if popover is not None:
            popover.hide()
        current_geometry = geometry_string(self)
        geometries = self.store.get("calendar_geometries", {})
        geometries = dict(geometries) if isinstance(geometries, dict) else {}
        geometries[current_style] = current_geometry
        target_geometry = calendar_geometry_for_style(
            self.store,
            requested,
            self.store.get("calendar_geometry", DEFAULT_CALENDAR_GEOMETRY),
        )

        self.store.set("calendar_geometries", geometries, notify_topic=None)
        if self.store.get("calendar_arrangement", None) is None:
            self.store.set(
                "calendar_arrangement",
                normalized_calendar_arrangement(self.store),
                notify_topic=None,
            )
        self.store.set("calendar_style", requested)
        self.build_ui()
        self.search_input.setText(search_text)
        width, height, x, y = parse_geometry(
            target_geometry,
            (self.width(), self.height(), self.x(), self.y()),
        )
        x, y = self._on_screen_position(width, height, x, y)
        self.setGeometry(x, y, width, height)
        applied_geometry = geometry_string(self)
        self.store.set("calendar_geometry", applied_geometry, notify_topic=None)
        self.store.save()
        self.render_calendar()
        if requested == "immersive" and hasattr(self, "immersive_ink"):
            # 다음 이벤트 루프에서 계산해 전환 렌더링을 막지 않으며, 이미 계산했으면 no-op이다.
            QTimer.singleShot(0, self._ensure_immersive_ink_computed)
        if popover_snapshot:
            QTimer.singleShot(0, lambda: self.restore_calendar_quick_popover(popover_snapshot))

    def set_calendar_first_weekday(self, first_weekday: int) -> None:
        """시작 요일만 바꾸고 검색·선택·팝오버 초안·창 기하를 보존한다."""
        if type(first_weekday) is not int or first_weekday not in (0, 6):
            return
        if self.store.get("calendar_first_weekday") == first_weekday:
            return
        search_text = self.search_input.text()
        popover = self.calendar_quick_popover
        popover_snapshot = self.calendar_quick_popover_snapshot()
        reopen = popover_snapshot is not None
        day = popover_snapshot["day"] if reopen else self.selected_day
        if popover is not None:
            popover.hide()
        arrangement = normalized_calendar_arrangement(self.store)
        anchor = self.visible_month if arrangement == "month" else self.calendar_anchor_day
        next_days = calendar_dates_for_arrangement(arrangement, anchor, first_weekday)
        focus_day = day if reopen else self.selected_day
        was_visible = any(cell.day == focus_day and not cell.isHidden() for cell in self.day_cells)
        # 요일 이동으로 경계의 선택/초안 날짜가 빠지는 경우에만 화면 기준을 옮긴다.
        if (reopen or was_visible) and focus_day not in next_days:
            self.calendar_anchor_day = focus_day
            self.visible_month = focus_day.replace(day=1)
        geometry = self.geometry()
        self.store.set("calendar_first_weekday", first_weekday)
        self.build_ui()
        self.setGeometry(geometry)
        self.search_input.setText(search_text)
        self.render_calendar()
        self.store.save()
        if reopen:
            QTimer.singleShot(0, lambda: self.restore_calendar_quick_popover(popover_snapshot))

    def set_calendar_arrangement(self, arrangement: str) -> None:
        """디자인은 유지한 채 날짜 배치만 바꾸고 현재 입력 상태를 보존한다."""
        requested = normalized_calendar_arrangement(
            {
                "calendar_style": normalized_calendar_style(self.store),
                "calendar_arrangement": arrangement,
            }
        )
        current = normalized_calendar_arrangement(self.store)
        if current == requested and self.store.get("calendar_arrangement", None) is not None:
            return

        search_text = self.search_input.text() if hasattr(self, "search_input") else ""
        popover = self.calendar_quick_popover
        popover_snapshot = self.calendar_quick_popover_snapshot()
        if popover is not None:
            popover.hide()

        # 정렬 규칙이 바뀌면 같은 선택 날짜를 새 격자의 기준으로 삼는다. 그렇지 않으면
        # center_week↔top_week 또는 week→month 전환에서 이전 화면 앵커가 남아 선택 날짜와
        # 그 날짜의 빠른 입력 팝오버가 새 격자 밖으로 밀릴 수 있다.
        self.calendar_anchor_day = self.selected_day
        self.visible_month = self.selected_day.replace(day=1)
        self.store.set("calendar_arrangement", requested)
        self.build_ui()
        self.search_input.setText(search_text)
        self.store.save()
        self.render_calendar()
        if popover_snapshot:
            QTimer.singleShot(0, lambda: self.restore_calendar_quick_popover(popover_snapshot))

    def set_startup(self, enabled: bool, show_message: bool = True) -> None:
        """Windows 시작 프로그램 등록 여부를 설정합니다."""
        if app_constants.PORTABLE_MODE:
            return
        command = None
        if enabled:
            executable = Path(sys.executable)
            command = build_startup_command(
                executable=executable,
                entrypoint=REPO_ROOT / "desktop_note_calendar.py",
                frozen=bool(getattr(sys, "frozen", False)),
                pythonw_exists=executable.with_name("pythonw.exe").exists(),
            )
        set_startup_registration(
            enabled,
            command,
            legacy_paths=(STARTUP_PATH, LEGACY_STARTUP_PATH),
        )
        if show_message:
            QMessageBox.information(self, APP_NAME, self.tr("message.startup.changed", "자동 실행 설정을 변경했습니다."))

    def startup_enabled(self) -> bool:
        """Windows 시작 프로그램에 등록되어 있는지 반환합니다."""
        if app_constants.PORTABLE_MODE:
            return False
        return startup_registration_enabled(legacy_paths=(STARTUP_PATH, LEGACY_STARTUP_PATH))

    def create_backup(self, destination: Path, *, run=None) -> Path:
        """현재 설정/데이터/메모를 zip 백업으로 만듭니다.

        ``run``을 주면 압축을 그 실행기(작업 스레드)에 맡깁니다. 열린 창 저장은 UI 스레드에서 먼저 끝냅니다.
        """
        self.persist_open_windows()
        snapshot = backup_snapshot()

        def task() -> Path:
            return create_backup_archive(self.store, destination, snapshot=snapshot)

        return run(task) if run is not None else task()

    def export_calendar_file(self, destination: Path) -> Path:
        """일정을 ICS 캘린더 파일로 내보냅니다."""
        self.window_manager.persist_open_schedules()
        return export_ics(self.data, destination)

    def apply_theme(self) -> FoxCalendarApp:
        """현재 테마 색상을 위젯 스타일에 다시 적용합니다."""
        new_colors = resolve_theme(self.store)
        self.colors.update(new_colors)
        self.calendar_colors.update(resolve_calendar_theme(self.store, self.colors))
        desired_style = normalized_calendar_style(self.store)
        if hasattr(self, "calendar_root") and getattr(self, "layout_preset", {}).get("key") != desired_style:
            self.build_ui()
        self.refresh_theme_styles()
        self.render_calendar()
        for window in (self.detail_window, self.clock_tools_window):
            if window and window.isVisible() and hasattr(window, "apply_theme"):
                window.apply_theme()
        for window in list(self.schedule_windows.values()):
            if window and window.isVisible():
                window.apply_theme()
        self.apply_note_theme()
        self.update()
        return self

    def apply_note_theme(self) -> None:
        """메모 창들에 현재 테마를 다시 적용합니다."""
        for window in list(self.memo_windows.values()):
            if window.isVisible():
                window.apply_note_theme()

    def apply_font_family(self, family: str) -> None:
        """선택한 폰트 패밀리를 앱 전역에 적용합니다."""
        set_active_font_family(family or DEFAULT_FONT_FAMILY)
        qt_app = QApplication.instance()
        if qt_app is not None:
            qt_app.setFont(app_font())
        self.refresh_font_styles()
        self.render_calendar()
        self.apply_note_theme()
        for window in (self.detail_window, self.clock_tools_window):
            if window and window.isVisible() and hasattr(window, "apply_theme"):
                window.apply_theme()

    def apply_language(self, source=None) -> None:
        """현재 언어 설정에 맞춰 화면 텍스트를 다시 그립니다."""
        search_text = self.search_input.text() if hasattr(self, "search_input") else ""
        self.setWindowTitle(self.app_display_name())
        self.build_ui()
        if hasattr(self, "search_input"):
            self.search_input.setText(search_text)
        self.render_calendar()
        self.refresh_tray_texts()
        for window in (self.detail_window, self.clock_tools_window):
            if window and window is not source and window.isVisible() and hasattr(window, "apply_language"):
                window.apply_language()
        for window in list(self.schedule_windows.values()):
            if window and window is not source and window.isVisible() and hasattr(window, "apply_language"):
                window.apply_language()

    def refresh_font_styles(self) -> None:
        """폰트가 바뀐 뒤 스타일시트를 다시 적용합니다."""
        if hasattr(self, "month_label"):
            self.month_label.setFont(app_font(self.layout_preset["month_font_size"], QFont.Weight(self.layout_preset["month_font_weight"])))
        if hasattr(self, "month_meta_label"):
            self.month_meta_label.setFont(app_font(self.layout_preset["metadata_font_size"]))
        if hasattr(self, "search_input"):
            self.search_input.setFont(app_font(9))
        for label in getattr(self, "weekday_labels", []):
            label.setFont(app_font(self.layout_preset["weekday_font_size"], QFont.Bold))
        for cell in self.day_cells:
            cell.update()

    def refresh_theme_styles(self) -> None:
        """테마가 바뀐 뒤 스타일시트를 다시 적용합니다."""
        self.calendar_colors.update(resolve_calendar_theme(self.store, self.colors))
        c = self.calendar_colors
        if hasattr(self, "layout_preset"):
            self.layout_preset.update(calendar_layout_preset(self.store, c))
        self.setStyleSheet(f"QLabel {{ color: {self.colors['text']}; }}")
        if hasattr(self, "calendar_root"):
            root_name = self.calendar_root.objectName()
            root_bg = self.layout_preset.get("window_background", c["bg"])
            self.calendar_root.setStyleSheet(
                f"QFrame#{root_name} {{ background: {root_bg}; border: none; }}"
                + self.calendar_auxiliary_style()
            )
        if hasattr(self, "month_label"):
            month_color = c["text"]
            if self.layout_preset.get("key") == "immersive":
                month_color = getattr(self, "cell_style", {}).get("ink", month_color)
            self.month_label.setStyleSheet(f"color: {month_color};")
            if hasattr(self, "month_meta_label"):
                self.month_meta_label.setStyleSheet(f"color: {c['muted']};")
            if hasattr(self, "clock_status_label"):
                self.clock_status_label.setStyleSheet(f"color: {month_color};")
        if hasattr(self, "header_frame"):
            self.header_frame.setStyleSheet(self.calendar_header_style())
        if hasattr(self, "grid_frame"):
            self.grid_frame.setStyleSheet(self.calendar_grid_style())
        if hasattr(self, "footer_frame"):
            self.footer_frame.setStyleSheet(self.calendar_footer_style())
        if hasattr(self, "search_input"):
            self.search_input.setStyleSheet(self.calendar_search_style())
        if hasattr(self, "search_action"):
            self.search_action.setIcon(self.search_icon())
        if self.calendar_quick_popover is not None:
            self.calendar_quick_popover.apply_theme()
        panel = getattr(self, 'pending_items_window', None)
        if panel is not None:
            panel.apply_theme()
        if hasattr(self, "header_separator"):
            self.header_separator.setStyleSheet(f"background: {c['border']};")
        for button in getattr(self, "header_buttons", []):
            button.setStyleSheet(self.header_button_style())
        for button in getattr(self, "icon_buttons", []):
            button.refresh_style()
            button.update()
        for label in getattr(self, "weekday_labels", []):
            weekday_index = int(label.property("weekday_index") or 0)
            label.setStyleSheet(self.weekday_label_style(weekday_index))
        # 공유 스타일 dict를 in-place 갱신해 기존 DayCell 참조를 유지한다.
        if hasattr(self, "cell_style"):
            self.cell_style.clear()
            self.cell_style.update(calendar_cell_style(self.store, c))
            self.cell_style["date_alignment"] = self.layout_preset.get("date_alignment", "left")
            self.cell_style["first_weekday"] = self.layout_preset["first_weekday"]
        for cell in self.day_cells:
            cell.update()

    def flush_for_exit(self, *, include_hub_drafts: bool = True) -> None:
        """창을 숨기거나 종료하기 전에 저장합니다. 실패해도 종료 흐름은 끊지 않습니다."""
        if self.skip_exit_flush:
            return
        try:
            self.persist_open_windows(include_hub_drafts=include_hub_drafts)
            self.save()
        except OSError:
            # 열린 편집창은 내용을 유지하고, 사용자가 닫을 때 저장 실패를 묻는다.
            logging.getLogger(__name__).exception("save while closing calendar failed")

    def closeEvent(self, event) -> None:
        self.flush_for_exit(include_hub_drafts=self.force_quit)
        if self.force_quit:
            self.store.unsubscribe("plans", self.render_calendar)
            self.store.unsubscribe("schedules", self.render_calendar)
            self.store.unsubscribe("day", self.render_calendar)
            self.store.unsubscribe("tasks", self.render_calendar)
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()


class ChronoFoxApplication(QApplication):
    def event(self, event) -> bool:
        if event.type() == QEvent.Quit:
            # Windows 설치/세션 종료도 Qt가 메모를 닫기 전에 종료 의도를 기록한다.
            # aboutToQuit는 closeEvent 뒤라 늦고, 종료 질의 단계는 취소될 수 있다.
            window = getattr(self, "main_window", None)
            if window is not None:
                window.force_quit = True
        return super().event(event)


def main() -> None:
    """데이터 접근 전에 단일 실행을 보장하고 종료 저장까지 잠금을 유지한다."""
    app = ChronoFoxApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    restart_requested = RESTART_WAIT_ARGUMENT in sys.argv[1:]
    try:
        instance_lock = acquire_instance_lock(
            app_constants.APP_DIR, wait_ms=RESTART_WAIT_MS if restart_requested else 0,
        )
    except OSError:
        # 설정을 읽기 전의 오류이므로 저장된 언어 대신 OS 언어로 안내한다.
        language = QLocale.system().name().split("_")[0]
        QMessageBox.critical(app.activeWindow(), APP_NAME, translate(language, "startup.lock_failed"))
        raise SystemExit(1) from None
    if instance_lock is None:
        if restart_requested:
            language = QLocale.system().name().split("_")[0]
            QMessageBox.warning(app.activeWindow(), APP_NAME, translate(language, "startup.restart_busy"))
            raise SystemExit(1)
        return
    try:
        _run_application(app)
    except (Exception, KeyboardInterrupt):
        # 미처리 예외를 main 밖으로 넘기면 finally 뒤에 crash hook의 저장이
        # 실행된다. 마지막 복구 저장까지 잠금 안에서 처리한 뒤 종료한다.
        sys.excepthook(*sys.exc_info())
        raise SystemExit(1) from None
    finally:
        instance_lock.unlock()


def _run_application(app: QApplication) -> None:
    """앱을 초기화하고 이벤트 루프를 시작하는 진입 함수입니다."""
    setup_logging()
    logging.getLogger(__name__).info("ChronoFox starting")
    # 창은 아래에서 뒤늦게 만들어지므로, crash handler에게는 mutable holder를 가리키는
    # lambda를 넘긴다 — 창 생성 전에 크래시가 나도 app_getter()가 안전하게 None을 반환한다.
    window_holder: dict[str, FoxCalendarApp | None] = {"window": None}
    install_crash_handler(lambda: window_holder["window"])
    load_app_font(app, load_config())
    app.setQuitOnLastWindowClosed(False)
    window = FoxCalendarApp()
    window_holder["window"] = window
    app.main_window = window  # type: ignore[attr-defined]
    app.aboutToQuit.connect(window.flush_for_exit)
    # aboutToQuit에서 전역 단축키를 해제해 트레이 종료와 일반 종료를 모두 포괄한다.
    app.aboutToQuit.connect(window.global_hotkey.detach)
    app.aboutToQuit.connect(window.update_controller.shutdown)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
