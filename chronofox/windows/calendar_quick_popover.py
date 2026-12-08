"""달력 날짜 셀 옆에서 일정과 메모를 바로 저장하는 비모달 팝오버."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from chronofox.core import app_config
from chronofox.core.quick_input_parser import Draft, Kind, parse
from chronofox.ui.app_corners import corner
from chronofox.ui.app_theme import PLAN_COLOR_CHOICES
from chronofox.ui.app_ui import app_font

if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp


class _PopoverLineEdit(QLineEdit):
    escape_pressed = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.escape_pressed.emit()
            return
        super().keyPressEvent(event)


class CalendarQuickPopover(QFrame):
    """선택 날짜 문맥을 유지하는 260px 인라인 Quick Input.

    메모 모드는 한 날짜의 메모(시각이 있으면 그날 일정)를, 기간 모드는 드래그로 고른
    여러 날짜의 기간 일정(`kind="long"`, 색상 막대)을 저장한다.
    """

    WIDTH = 260
    HEIGHT = 126
    RANGE_HEIGHT = 170

    closed = Signal()

    def __init__(self, app: FoxCalendarApp, parent: QWidget) -> None:
        super().__init__(parent)
        self.app = app
        self.day = date.today()
        self.anchor: QWidget | None = None
        self._draft: Draft | None = None
        self.range_end: date | None = None
        self.selected_color = PLAN_COLOR_CHOICES[0]
        self.color_buttons: list[QPushButton] = []
        self.setObjectName("calendarQuickPopover")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.hide()
        self._build_ui()
        self.apply_theme()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 9)
        layout.setSpacing(6)

        self.range_label = QLabel()
        self.range_label.setObjectName("calendarQuickRange")
        self.range_label.setFont(app_font(8, QFont.Bold))
        self.range_label.hide()
        layout.addWidget(self.range_label)

        self.input = _PopoverLineEdit()
        self.input.setObjectName("calendarQuickInput")
        self.input.setPlaceholderText(
            self.app.tr("calendar.quick.placeholder", "예: 오후 3시 회의 또는 메모")
        )
        self.input.setFont(app_font(10))
        self.input.textChanged.connect(self._refresh_preview)
        self.input.returnPressed.connect(self.save)
        self.input.escape_pressed.connect(self.hide)
        self.input.editingFinished.connect(self._schedule_focus_check)
        layout.addWidget(self.input)

        self.color_row = QWidget()
        color_layout = QHBoxLayout(self.color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(6)
        for index, color in enumerate(PLAN_COLOR_CHOICES, start=1):
            button = QPushButton()
            button.setObjectName("calendarQuickColor")
            button.setFixedSize(20, 20)
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setFocusPolicy(Qt.TabFocus)
            button.setAccessibleName(self.app.tr("calendar.quick.color", "색상 {index}", index=index))
            button.setProperty("plan_color", color)
            button.clicked.connect(lambda _checked=False, value=color: self.select_color(value))
            self.color_buttons.append(button)
            color_layout.addWidget(button)
        color_layout.addStretch()
        self.color_row.hide()
        layout.addWidget(self.color_row)

        self.preview = QLabel()
        self.preview.setObjectName("calendarQuickPreview")
        self.preview.setFont(app_font(8))
        layout.addWidget(self.preview)

        self.error = QLabel()
        self.error.setObjectName("calendarQuickError")
        self.error.setFont(app_font(8, QFont.Bold))
        self.error.hide()
        layout.addWidget(self.error)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch()
        self.detail_button = QPushButton(
            self.app.tr("calendar.quick.details", "상세 일정에서 열기")
        )
        self.detail_button.setObjectName("calendarQuickDetails")
        self.detail_button.clicked.connect(self.open_details)
        row.addWidget(self.detail_button)
        layout.addLayout(row)

    def apply_theme(self) -> None:
        c = self.app.dialog_colors()
        self.setStyleSheet(
            f"QFrame#calendarQuickPopover {{ background: {c['panel']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(9)}px; }}"
            f"QLineEdit#calendarQuickInput {{ background: {c['input_bg']}; color: {c['text']}; "
            f"border: 1px solid {c['input_border']}; border-radius: {corner(6)}px; padding: 6px 8px; }}"
            f"QLineEdit#calendarQuickInput:focus {{ border-color: {c['accent']}; }}"
            f"QLabel#calendarQuickPreview {{ color: {c['muted']}; border: none; }}"
            f"QLabel#calendarQuickError {{ color: {c['holiday']}; border: none; }}"
            f"QPushButton#calendarQuickDetails {{ color: {c['accent']}; background: transparent; "
            "border: none; padding: 3px 0; font-weight: 600; }"
            f"QLabel#calendarQuickRange {{ color: {c['text']}; border: none; }}"
        )
        self._refresh_color_buttons()

    def _refresh_color_buttons(self) -> None:
        c = self.app.dialog_colors()
        for button in self.color_buttons:
            color = button.property("plan_color")
            selected = color == self.selected_color
            button.setChecked(selected)
            border = f"2px solid {c['text']}" if selected else "0px solid transparent"
            # 키보드 포커스가 보이도록 :focus 테두리를 따로 둔다(QSS가 기본 포커스 표시를 덮는다).
            button.setStyleSheet(
                f"QPushButton {{ background: {color}; border: {border}; border-radius: 10px; }}"
                f"QPushButton:focus {{ border: 2px dashed {c['accent']}; }}"
            )

    def select_color(self, color: str) -> None:
        self.selected_color = color
        keyboard = any(button.hasFocus() for button in self.color_buttons)
        self._refresh_color_buttons()
        if not keyboard:
            # 마우스로 고른 뒤에는 바로 제목을 이어 쓸 수 있게 입력란으로 돌아간다.
            self.input.setFocus()

    def keyPressEvent(self, event) -> None:
        # 입력란이 아닌 색상·상세 버튼에 포커스가 있어도 Esc로 닫혀야 한다.
        if event.key() == Qt.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    @property
    def is_range_mode(self) -> bool:
        return self.range_end is not None

    def open_for(self, day: date, anchor: QWidget, text: str | None = "") -> None:
        self._set_mode(None)
        self._open(day, anchor, text)

    def open_for_range(self, start: date, end: date, anchor: QWidget) -> None:
        """드래그로 고른 start~end(포함) 기간 일정 입력을 연다."""
        if end < start:
            start, end = end, start
        self._set_mode(end)
        self.selected_color = PLAN_COLOR_CHOICES[0]
        self._refresh_color_buttons()
        days = (end - start).days + 1
        self.range_label.setText(
            self.app.tr(
                "calendar.quick.range",
                "{start} – {end} · {days}일",
                start=f"{start:%m.%d}",
                end=f"{end:%m.%d}",
                days=days,
            )
        )
        self._open(start, anchor, "")

    def _set_mode(self, range_end: date | None) -> None:
        self.range_end = range_end
        ranged = range_end is not None
        self.range_label.setVisible(ranged)
        self.color_row.setVisible(ranged)
        self.input.setPlaceholderText(
            self.app.tr("calendar.quick.range_placeholder", "기간 일정 제목")
            if ranged
            else self.app.tr("calendar.quick.placeholder", "예: 오후 3시 회의 또는 메모")
        )
        self.setFixedSize(self.WIDTH, self.RANGE_HEIGHT if ranged else self.HEIGHT)

    def _open(self, day: date, anchor: QWidget, text: str | None) -> None:
        self.day = day
        self.anchor = anchor
        self.error.hide()
        if text is not None:
            self.input.setText(text)
        self._refresh_preview()
        self.reposition()
        self.show()
        self.raise_()
        self.input.setFocus(Qt.PopupFocusReason)
        self.input.selectAll()

    def reposition(self) -> None:
        anchor = self.anchor
        parent = self.parentWidget()
        if anchor is None or parent is None:
            return
        below = anchor.mapTo(parent, QPoint(0, anchor.height() + 4))
        above_y = anchor.mapTo(parent, QPoint(0, 0)).y() - self.height() - 4
        x = below.x()
        y = below.y()
        if x + self.width() > parent.width() - 8:
            x = parent.width() - self.width() - 8
        if y + self.height() > parent.height() - 8:
            y = above_y
        self.move(max(8, x), max(8, y))

    def _parse_now(self) -> datetime:
        # 날짜 셀 문맥에서는 입력 시각이 이미 지났더라도 다음 날로 넘기지 않는다.
        return datetime.combine(self.day, time.min)

    def _safe_parse(self, raw: str) -> Draft | None:
        try:
            return parse(raw, self._parse_now())
        except Exception:
            # Qt 슬롯에서 예외가 새면 앱 크래시 대화상자가 뜨므로 초안 없음으로 처리한다.
            logging.getLogger(__name__).exception("달력 Quick 입력 파싱 실패")
            return None

    def _refresh_preview(self) -> None:
        raw = self.input.text().strip()
        if self.is_range_mode:
            # 기간 일정 제목은 그대로 저장하므로 시각 해석 미리보기를 보이지 않는다.
            self._draft = None
            self.preview.setText(
                self.app.tr("calendar.quick.hint", "Enter로 저장 · Esc로 취소")
            )
            return
        if not raw:
            self._draft = None
            self.preview.setText(
                self.app.tr("calendar.quick.hint", "Enter로 저장 · Esc로 취소")
            )
            return
        self._draft = self._safe_parse(raw)
        if self._draft is None:
            self.preview.setText(
                self.app.tr("calendar.quick.hint", "Enter로 저장 · Esc로 취소")
            )
            return
        if self._draft.kind in (Kind.PLAN, Kind.ALARM) and self._draft.start is not None:
            self.preview.setText(
                self.app.tr(
                    "calendar.quick.preview.plan",
                    "{date} {time} 일정",
                    date=f"{self._draft.start:%m.%d}",
                    time=f"{self._draft.start:%H:%M}",
                )
            )
        else:
            self.preview.setText(
                self.app.tr(
                    "calendar.quick.preview.note",
                    "{date} 메모",
                    date=f"{self.day:%m.%d}",
                )
            )

    def save(self) -> None:
        raw = self.input.text().strip()
        if not raw:
            self._show_error(
                self.app.tr("calendar.quick.error.empty", "내용을 입력해 주세요.")
            )
            return
        if app_config.runtime_saves_blocked():
            # 보호 모드에서는 저장이 조용히 생략되므로 입력창을 닫으면 저장된 것처럼 보인다.
            self._show_error(
                self.app.tr("calendar.quick.error.save", "저장하지 못했습니다. 다시 시도해 주세요.")
            )
            return
        try:
            if self.is_range_mode:
                self._save_range_plan(raw)
                self.hide()
                return
            # 디바운스 없이 항상 현재 입력으로 다시 파싱해 저장 내용이 입력과 어긋나지 않게 한다.
            # 기간 제목은 그대로 저장하므로 메모 모드에서만 해석한다.
            draft = self._safe_parse(raw)
            self._draft = draft
            title = (draft.title.strip() if draft is not None else "") or raw
            # 날짜 셀 문맥에서 "시각 + 제목"은 그날의 일정이다. 파서의 ALARM은 alarm_or_plan
            # 모호성 표시가 붙은 해석이므로 Quick Input 창과 달리 일정으로 저장한다.
            if draft is not None and draft.kind in (Kind.PLAN, Kind.ALARM) and draft.start is not None:
                self._save_plan(draft, title)
            else:
                existing = self.app.get_schedule(self.day)
                merged = f"{existing}\n{title}" if existing.strip() else title
                self.app.set_schedule(self.day, merged)
        except Exception:
            logging.getLogger(__name__).exception("달력 Quick 입력 저장 실패")
            self._show_error(
                self.app.tr("calendar.quick.error.save", "저장하지 못했습니다. 다시 시도해 주세요.")
            )
            return
        self.hide()

    def _save_plan(self, draft: Draft, title: str) -> None:
        start = draft.start
        assert start is not None
        end = draft.end or start + timedelta(hours=1)
        self.app.add_plan(
            {
                "id": datetime.now().strftime("%Y%m%d%H%M%S%f"),
                "kind": "day",
                "title": title,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "description": "",
                "color": PLAN_COLOR_CHOICES[0],
                "reminder_minutes": -1,
                "reminder_fired": "",
            }
        )

    def _save_range_plan(self, title: str) -> None:
        end_day = self.range_end
        assert end_day is not None
        self.app.add_plan(
            {
                "id": datetime.now().strftime("%Y%m%d%H%M%S%f"),
                "kind": "long",
                "title": title,
                "start": datetime.combine(self.day, time(0, 0)).isoformat(),
                "end": datetime.combine(end_day, time(23, 59)).isoformat(),
                "description": "",
                "color": self.selected_color,
                "reminder_minutes": -1,
                "reminder_fired": "",
            }
        )

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.closed.emit()

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.show()
        self.input.setFocus()

    def open_details(self) -> None:
        self.hide()
        self.app.open_schedule(self.day)

    def _schedule_focus_check(self) -> None:
        QTimer.singleShot(0, self._close_if_focus_left)

    def _close_if_focus_left(self) -> None:
        try:
            if not self.isVisible():
                return
            focused = QApplication.focusWidget()
            if focused is None or (focused is not self and not self.isAncestorOf(focused)):
                self.hide()
        except RuntimeError:
            return
