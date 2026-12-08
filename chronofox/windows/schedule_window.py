"""하루 일정/반복 작업/계획 목록을 보여주는 ScheduleWindow와 계획 편집용 PlanWindow를 구현하는 모듈."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, QDateTime, Qt, QTime, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QTimeEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from chronofox.core import app_config
from chronofox.core.app_constants import APP_NAME, DEFAULT_SCHEDULE_GEOMETRY, SAVE_DEBOUNCE_MS
from chronofox.ui import app_ui
from chronofox.ui.app_corners import corner
from chronofox.ui.app_i18n import TrMixin
from chronofox.ui.app_theme import PLAN_COLOR_CHOICES
from chronofox.ui.app_ui import add_soft_shadow, app_font, clear_layout, parse_geometry
from chronofox.ui.app_widgets import ArrowComboBox, IconButton, RoundedWindow, Switch


def merge_external_lines(base: str, stored: str, edited: str) -> str:
    """편집을 시작한 뒤 다른 경로(달력 빠른 입력 등)가 추가한 줄을 편집본 뒤에 붙인다.

    base는 편집기가 마지막으로 불러온 원문이다. 양쪽에서 원문보다 늘어난 줄의 횟수만
    상쇄하고 남은 외부 추가분을 원래 순서로 붙인다. 다른 경로의 삭제는 반영하지 않는다.
    """
    base_counts = Counter(base.splitlines())
    remaining = base_counts.copy()
    added = []
    for line in stored.splitlines():
        if remaining[line]:
            remaining[line] -= 1
        else:
            added.append(line)
    edited_additions = Counter(edited.splitlines()) - base_counts
    extra = []
    for line in added:
        if edited_additions[line]:
            edited_additions[line] -= 1
        else:
            extra.append(line)
    if not extra:
        return edited
    return "\n".join([edited, *extra]) if edited else "\n".join(extra)


if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp

class ScheduleWindow(TrMixin, RoundedWindow):
    """선택한 날짜의 일정 텍스트를 편집하는 창입니다."""

    def __init__(self, app: FoxCalendarApp, schedule_day: date, geometry: str | None = None) -> None:
        super().__init__(app.dialog_colors())
        self.app = app
        self.schedule_day = schedule_day
        self.plan_window: PlanWindow | None = None
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self.save_timer.timeout.connect(self._autosave)
        self.setWindowTitle(self.window_title_text())
        self.setWindowIcon(app.icon)
        width, height, x, y = parse_geometry(geometry or DEFAULT_SCHEDULE_GEOMETRY, (620, 430, 260, 160))
        width = max(width, 560)
        self.setGeometry(x, y, width, height)
        self.build_ui()
        self.app.store.subscribe("plans", self.fill_plans)
        self.app.store.subscribe("schedules", self.reload_from_store)

    def window_title_text(self) -> str:
        """현재 언어에 맞는 창 제목 문자열을 반환합니다."""
        return f"{self.tr('app.name', APP_NAME)} {self.schedule_day:%Y.%m.%d}"

    def build_ui(self) -> None:
        """창/페이지의 위젯 레이아웃을 구성합니다."""
        colors = self.colors
        self.styled_buttons: list[QPushButton] = []
        self.pages: list[QWidget] = []
        existing = self.layout()
        if existing is None:
            layout = QHBoxLayout(self)
        else:
            clear_layout(existing)
            layout = existing
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setFixedWidth(134)
        self.sidebar.setStyleSheet(
            f"QFrame {{ background: {colors['panel2']}; border: none; border-top-left-radius: {corner(self.radius)}px; "
            f"border-bottom-left-radius: {corner(self.radius)}px; }}"
        )
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(14, 18, 10, 18)
        sidebar_layout.setSpacing(8)
        self.side_date = QLabel(
            f"{self.schedule_day:%y.%m.%d}\n"
            + self.tr("schedule.week", "{week}주차", week=str(self.schedule_day.isocalendar().week))
        )
        self.side_date.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.side_date.setFixedWidth(98)
        self.side_date.setWordWrap(False)
        self.side_date.setFont(app_font(12, QFont.Bold))
        self.side_date.setStyleSheet(f"color: {colors['text']};")
        self.sidebar_list = QListWidget()
        self.sidebar_list.setFrameShape(QFrame.NoFrame)
        self.sidebar_list.setStyleSheet(self.sidebar_style())
        self.sidebar_list.addItem(self.tr("schedule.tab.schedule", "일정"))
        self.sidebar_list.addItem(self.tr("schedule.tab.todo", "해야 할 일"))
        self.sidebar_list.addItem(self.tr("schedule.tab.plans", "계획"))
        self.sidebar_list.setCurrentRow(0)
        self.sidebar_list.currentRowChanged.connect(self.switch_page)
        top_info = QHBoxLayout()
        top_info.setContentsMargins(0, 0, 0, 0)
        top_info.setSpacing(6)
        top_info.addWidget(self.side_date)
        top_info.addStretch()
        sidebar_layout.addLayout(top_info)
        sidebar_layout.addSpacing(6)
        sidebar_layout.addWidget(self.sidebar_list, 1)

        self.content = QFrame()
        self.content.setStyleSheet(
            f"QFrame {{ background: {colors['bg']}; border: none; border-top-right-radius: {corner(self.radius)}px; "
            f"border-bottom-right-radius: {corner(self.radius)}px; }}"
        )
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(18, 14, 18, 16)
        content_layout.setSpacing(10)

        header = QHBoxLayout()
        close = IconButton("close", self.colors)
        close.setFixedSize(26, 24)
        close.clicked.connect(self.close)
        self.header_close = close
        header.addStretch()
        header.addWidget(close)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.schedule_page(colors))
        self.stack.addWidget(self.recurring_page(colors))
        self.stack.addWidget(self.plans_page(colors))

        content_layout.addLayout(header)
        content_layout.addWidget(self.stack, 1)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.content, 1)
        self.setStyleSheet(f"QLabel {{ color: {colors['text']}; }}")
        self.text.setFocus()

    def schedule_page(self, colors: dict[str, str]) -> QWidget:
        """일정 탭 페이지를 구성합니다."""
        page = QWidget()
        self.pages.append(page)
        page.setStyleSheet(f"background: {colors['bg']};")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)

        self.text = QTextEdit()
        self._loaded_text = self.app.get_schedule(self.schedule_day)
        self.text.setPlainText(self._loaded_text)
        self.text.setPlaceholderText(self.tr("schedule.note.placeholder", "여기에 적으면 자동 저장됩니다"))
        self.text.textChanged.connect(self.queue_save)
        self.text.setStyleSheet(
            f"QTextEdit {{ background: {colors['panel']}; color: {colors['text']}; "
            f"border: 1px solid {colors['border']}; border-radius: {corner(10)}px; padding: 10px; }}"
        )
        add_soft_shadow(self.text, colors, blur=14, alpha=24)

        footer = QHBoxLayout()
        plan_button = QPushButton(self.tr("schedule.action.add_plan", "계획 추가"))
        plan_button.clicked.connect(self.open_plan)
        close_button = QPushButton(self.tr("common.close", "닫기"))
        close_button.clicked.connect(self.close)
        for button in (plan_button, close_button):
            button.setStyleSheet(self.button_style())
            self.styled_buttons.append(button)
        footer.addStretch()
        footer.addWidget(plan_button)
        footer.addWidget(close_button)

        page_layout.addWidget(self.text, 1)
        page_layout.addLayout(footer)
        return page

    def recurring_page(self, colors: dict[str, str]) -> QWidget:
        """반복 작업 탭 페이지를 구성합니다."""
        page = QWidget()
        self.pages.append(page)
        page.setStyleSheet(f"background: {colors['bg']};")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        self.todo_list = QListWidget()
        self.todo_list.setStyleSheet(
            f"QListWidget {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; "
            f"border-radius: {corner(10)}px; padding: 6px; outline: none; }}}}"
            f"QListWidget::item {{ padding: 4px; }}"
        )
        add_soft_shadow(self.todo_list, colors, blur=14, alpha=24)
        self.fill_recurring_tasks()
        self.todo_list.itemChanged.connect(self.toggle_recurring_item)
        page_layout.addWidget(self.todo_list, 1)
        return page

    def plans_page(self, colors: dict[str, str]) -> QWidget:
        """계획 탭 페이지를 구성합니다."""
        page = QWidget()
        self.pages.append(page)
        page.setStyleSheet(f"background: {colors['bg']};")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        self.plan_list = QListWidget()
        self.plan_list.setStyleSheet(
            f"QListWidget {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; "
            f"border-radius: {corner(10)}px; padding: 6px; outline: none; }}}}"
            f"QListWidget::item {{ padding: 7px; }}"
        )
        add_soft_shadow(self.plan_list, colors, blur=14, alpha=24)
        self.plan_list.itemDoubleClicked.connect(self.edit_selected_plan)
        self.fill_plans()
        footer = QHBoxLayout()
        hint = QLabel(self.tr("schedule.plans.hint", "더블클릭으로 수정"))
        hint.setStyleSheet(f"color: {colors['muted']}; font-size: 11px;")
        delete_button = QPushButton(self.tr("common.delete", "삭제"))
        delete_button.clicked.connect(self.delete_selected_plan)
        plan_button = QPushButton(self.tr("schedule.action.add_plan", "일정 추가"))
        plan_button.clicked.connect(self.open_plan)
        for button in (delete_button, plan_button):
            button.setStyleSheet(self.button_style())
            self.styled_buttons.append(button)
        footer.addWidget(hint)
        footer.addStretch()
        footer.addWidget(delete_button)
        footer.addWidget(plan_button)
        page_layout.addWidget(self.plan_list, 1)
        page_layout.addLayout(footer)
        return page

    def switch_page(self, row: int) -> None:
        """일정/반복/계획 탭 페이지를 전환합니다."""
        if row >= 0:
            self.stack.setCurrentIndex(row)

    def sidebar_style(self) -> str:
        """사이드바 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QListWidget {{ background: transparent; color: {c['muted']}; border: none; outline: none; }}"
            f"QListWidget::item {{ border: 1px solid transparent; border-radius: {corner(7)}px; padding: 9px 10px; margin: 2px 0; }}"
            f"QListWidget::item:selected {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; }}"
            f"QListWidget::item:hover {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; }}"
        )

    def section_label(self, text: str) -> QLabel:
        """설정 섹션 제목 라벨을 만듭니다."""
        label = QLabel(text)
        label.setFont(app_font(10, QFont.Bold))
        return label

    def fill_recurring_tasks(self) -> None:
        """반복 작업 목록 위젯을 데이터로 채웁니다."""
        self.todo_list.blockSignals(True)
        self.todo_list.clear()
        for period, task in self.app.recurring_tasks_for_today():
            item = QListWidgetItem(f"{task.get('text', '')}  ·  {self.app.period_label(period)}")
            item.setCheckState(Qt.Checked if task.get("done") == self.app.recurring_current_key(period) else Qt.Unchecked)
            item.setData(Qt.UserRole, (period, task.get("id", "")))
            self.todo_list.addItem(item)
        self.todo_list.blockSignals(False)

    def fill_plans(self) -> None:
        """계획 목록 위젯을 데이터로 채웁니다."""
        self.plan_list.clear()
        for plan in self.app.plans_for_day(self.schedule_day):
            label = self.app.plan_display_text(plan)
            item = QListWidgetItem(label)
            item.setIcon(self.plan_color_icon(str(plan.get("color", "")) or self.colors["accent"]))
            item.setData(Qt.UserRole, plan.get("id", ""))
            self.plan_list.addItem(item)

    def plan_color_icon(self, color_text: str) -> QIcon:
        """계획 색상을 나타내는 작은 아이콘을 그립니다."""
        pixmap = QPixmap(14, 14)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color_text))
        painter.drawEllipse(1, 1, 12, 12)
        painter.end()
        return QIcon(pixmap)

    def selected_plan(self) -> dict | None:
        """현재 선택된 계획을 반환합니다."""
        item = self.plan_list.currentItem()
        if item is None:
            return None
        return self.app.find_plan(str(item.data(Qt.UserRole)))

    def edit_selected_plan(self) -> None:
        """현재 선택된 계획을 편집합니다."""
        plan = self.selected_plan()
        if plan is not None:
            self.open_plan(plan)

    def delete_selected_plan(self) -> None:
        """현재 선택된 계획을 삭제합니다."""
        plan = self.selected_plan()
        if plan is not None:
            try:
                self.app.delete_plan(str(plan.get("id", "")))
            except OSError:
                QToolTip.showText(QCursor.pos(), self.tr("plan.save_failed", "일정 변경을 저장하지 못했습니다."))

    def toggle_recurring_item(self, item: QListWidgetItem) -> None:
        """반복 작업 항목의 완료 여부를 토글합니다."""
        period, task_id = item.data(Qt.UserRole)
        task = self.app.find_recurring_task(period, task_id)
        if task is not None:
            self.app.set_recurring_done(period, task, item.checkState() == Qt.Checked)

    def open_plan(self, plan: dict | None = None) -> None:
        """계획 편집/보기 창을 엽니다."""
        if self.plan_window and self.plan_window.isVisible():
            self.plan_window.close()
        self.plan_window = PlanWindow(self.app, self.schedule_day, plan)
        self.plan_window.show()

    def button_style(self) -> str:
        """버튼 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QPushButton {{ background: {c['panel2']}; color: {c['text']}; border: none; "
            f"border-radius: {corner(6)}px; padding: 6px 14px; font-weight: 600; }}}}"
            f"QPushButton:hover {{ background: {c['border']}; }}"
        )

    def save_now(self) -> bool:
        """디바운스를 건너뛰고 즉시 저장합니다.

        보호 모드라 저장할 수 없으면 편집을 유지한 채 False를 반환하고, 쓰기 실패는
        ``OSError``로 전달해 백업·복원 전 flush가 실패를 알 수 있게 합니다.
        """
        if self.save_timer.isActive():
            self.save_timer.stop()
        if getattr(self.app, "skip_exit_flush", False):
            return True
        clean = self.text.toPlainText().rstrip()
        if clean == self._loaded_text:
            # 사용자가 고치지 않은 창이 닫히거나 테마가 바뀔 때 다른 경로에서
            # 바뀐 메모를 예전 내용으로 덮어쓰지 않도록 저장을 건너뛴다.
            return True
        if app_config.runtime_saves_blocked():
            return False
        stored = self.app.get_schedule(self.schedule_day)
        if stored != self._loaded_text:
            # 편집 중 다른 경로가 같은 날짜를 바꿨다. 덮어쓰지 않고 새 줄을 합친다.
            merged = merge_external_lines(self._loaded_text, stored, clean)
            if merged != clean:
                self._show_merged_text(merged)
                clean = merged
        self.app.set_schedule(self.schedule_day, clean)
        self._loaded_text = clean
        return True

    def has_unsaved_changes(self) -> bool:
        """화면의 본문이 마지막으로 저장된 본문과 다른지 반환합니다."""
        return self.text.toPlainText().rstrip() != self._loaded_text

    def _autosave(self) -> None:
        # 자동 저장 실패는 편집을 유지하고, 닫을 때 사용자에게 선택을 묻는다.
        try:
            self.save_now()
        except OSError:
            logging.getLogger(__name__).exception("schedule autosave failed")

    def _show_merged_text(self, text: str) -> None:
        # 합친 줄은 끝에 붙으므로 커서 위치를 그대로 둘 수 있다.
        position = self.text.textCursor().position()
        self.text.blockSignals(True)
        try:
            self.text.setPlainText(text)
            cursor = self.text.textCursor()
            cursor.setPosition(min(position, len(text)))
            self.text.setTextCursor(cursor)
        finally:
            self.text.blockSignals(False)

    def reload_from_store(self) -> None:
        """다른 경로에서 메모가 바뀌면 편집 중이 아닐 때만 화면 내용을 갱신합니다."""
        stored = self.app.get_schedule(self.schedule_day)
        current = self.text.toPlainText().rstrip()
        if current == stored:
            self._loaded_text = stored
            return
        if current != self._loaded_text:
            # 아직 저장되지 않은 사용자 편집이 있으면 그 편집을 우선한다.
            return
        self.text.blockSignals(True)
        try:
            self.text.setPlainText(stored)
        finally:
            self.text.blockSignals(False)
        self._loaded_text = stored

    def queue_save(self) -> None:
        """짧은 디바운스 후 저장되도록 예약합니다."""
        self.save_timer.start()

    def apply_theme(self) -> None:
        """현재 테마 색상을 위젯 스타일에 다시 적용합니다."""
        self.colors.update(self.app.dialog_colors())
        c = self.colors
        self.setStyleSheet(f"QLabel {{ color: {c['text']}; }}")
        if hasattr(self, "sidebar"):
            self.sidebar.setStyleSheet(
                f"QFrame {{ background: {c['panel2']}; border: none; border-top-left-radius: {corner(self.radius)}px; "
                f"border-bottom-left-radius: {corner(self.radius)}px; }}"
            )
        if hasattr(self, "content"):
            self.content.setStyleSheet(
                f"QFrame {{ background: {c['bg']}; border: none; border-top-right-radius: {corner(self.radius)}px; "
                f"border-bottom-right-radius: {corner(self.radius)}px; }}"
            )
        if hasattr(self, "side_date"):
            self.side_date.setStyleSheet(f"color: {c['text']};")
        if hasattr(self, "header_close"):
            self.header_close.refresh_style()
            self.header_close.update()
        if hasattr(self, "sidebar_list"):
            self.sidebar_list.setStyleSheet(self.sidebar_style())
        for page in getattr(self, "pages", []):
            page.setStyleSheet(f"background: {c['bg']};")
        if hasattr(self, "text"):
            self.text.setStyleSheet(
                f"QTextEdit {{ background: {c['panel']}; color: {c['text']}; "
                f"border: 1px solid {c['border']}; border-radius: {corner(10)}px; padding: 10px; }}"
            )
        if hasattr(self, "todo_list"):
            self.todo_list.setStyleSheet(
                f"QListWidget {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
                f"border-radius: {corner(10)}px; padding: 6px; outline: none; }}}}"
                f"QListWidget::item {{ padding: 4px; }}"
            )
            self.fill_recurring_tasks()
        if hasattr(self, "plan_list"):
            self.plan_list.setStyleSheet(
                f"QListWidget {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
                f"border-radius: {corner(10)}px; padding: 6px; outline: none; }}}}"
                f"QListWidget::item {{ padding: 7px; }}"
            )
            self.fill_plans()
        for button in getattr(self, "styled_buttons", []):
            button.setStyleSheet(self.button_style())
        if self.plan_window and self.plan_window.isVisible():
            self.plan_window.apply_theme()
        self.update()

    def apply_language(self) -> None:
        """현재 언어 설정에 맞춰 화면 텍스트를 다시 그립니다."""
        self._autosave()
        draft = self.text.toPlainText()
        current_row = self.sidebar_list.currentRow() if hasattr(self, "sidebar_list") else 0
        self.setWindowTitle(self.window_title_text())
        self.build_ui()
        if draft.rstrip() != self._loaded_text:
            # 재구성은 저장본을 읽으므로 저장하지 못한 편집을 되돌려 놓는다.
            self.text.blockSignals(True)
            self.text.setPlainText(draft)
            self.text.blockSignals(False)
        if hasattr(self, "sidebar_list") and current_row >= 0:
            self.sidebar_list.setCurrentRow(current_row)
        if self.plan_window and self.plan_window.isVisible():
            self.plan_window.apply_language()
        self.update()

    def _can_close(self) -> bool:
        try:
            saved = self.save_now()
        except OSError:
            logging.getLogger(__name__).exception("schedule save failed while closing")
            saved = False
        # 앱 종료 경로는 트레이 종료에서 이미 물었고, 세션 종료는 기다려 주지 않는다.
        if saved or getattr(self.app, "force_quit", False):
            return True
        return app_ui.confirm_discard_unsaved(self.tr, "editor.save_failed.discard", "저장하지 않고 닫기")

    def closeEvent(self, event) -> None:
        if not self._can_close():
            event.ignore()
            return
        self.app.store.unsubscribe("plans", self.fill_plans)
        self.app.store.unsubscribe("schedules", self.reload_from_store)
        self.app.schedule_windows.pop(self.schedule_day.isoformat(), None)
        super().closeEvent(event)

class PlanWindow(TrMixin, RoundedWindow):
    """날짜와 시간이 있는 별도 계획을 추가하는 창입니다."""

    COLORS = PLAN_COLOR_CHOICES

    def __init__(self, app: FoxCalendarApp, plan_day: date, plan: dict | None = None) -> None:
        super().__init__(app.dialog_colors())
        self.app = app
        self.plan_day = plan_day
        self.plan = plan
        self.selected_color = (plan or {}).get("color", self.COLORS[0])
        self.setWindowTitle(self.window_title_text())
        self.setWindowIcon(app.icon)
        self.setGeometry(300, 190, 420, 360)
        self.build_ui()

    def window_title_text(self) -> str:
        """현재 언어에 맞는 창 제목 문자열을 반환합니다."""
        app_name = self.tr("app.name", APP_NAME)
        if self.plan:
            return self.tr("plan.window.title.edit", "{app} 일정 수정", app=app_name)
        return self.tr("plan.window.title.add", "{app} 일정 추가", app=app_name)

    def heading_day(self) -> date:
        """제목에 보여줄 기준 날짜: 수정 중이면 일정 시작일, 아니면 클릭한 날짜."""
        if self.plan:
            try:
                return date.fromisoformat(str(self.plan.get("start", ""))[:10])
            except ValueError:
                pass
        return self.plan_day

    def build_ui(self) -> None:
        """창/페이지의 위젯 레이아웃을 구성합니다."""
        c = self.colors
        self.styled_buttons: list[QPushButton] = []
        self.inputs: list[QWidget] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        heading = self.tr("plan.heading.edit", "일정 수정") if self.plan else self.tr("plan.heading.add", "일정 추가")
        title = QLabel(f"{heading} · {self.heading_day():%Y.%m.%d}")
        title.setFont(app_font(15, QFont.Bold))
        all_day_label = QLabel(self.tr("plan.all_day", "종일"))
        all_day_label.setFont(app_font(10, QFont.Bold))
        self.all_day_switch = Switch((self.plan or {}).get("kind") == "long", c)
        self.all_day_switch.toggled.connect(lambda _checked: self.toggle_kind_fields())
        close = IconButton("close", self.colors)
        close.setFixedSize(26, 24)
        close.clicked.connect(self.close)
        self.header_close = close
        header.addWidget(title)
        header.addStretch()
        header.addWidget(all_day_label)
        header.addWidget(self.all_day_switch)
        header.addWidget(close)

        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText(self.tr("plan.title.placeholder", "제목"))
        if self.plan:
            self.title_input.setText(self.plan.get("title", ""))
        self.inputs.append(self.title_input)

        self.day_row = QWidget()
        day_layout = QHBoxLayout(self.day_row)
        day_layout.setContentsMargins(0, 0, 0, 0)
        day_layout.setSpacing(8)
        self.start_time = QTimeEdit()
        self.start_time.setDisplayFormat("HH:mm")
        self.start_time.setTime(QTime.currentTime())
        self.inputs.append(self.start_time)
        self.end_time = QTimeEdit()
        self.end_time.setDisplayFormat("HH:mm")
        self.end_time.setTime(QTime.currentTime().addSecs(3600))
        self.inputs.append(self.end_time)
        day_layout.addWidget(self.start_time)
        day_layout.addWidget(self.end_time)

        self.date_row = QWidget()
        date_layout = QHBoxLayout(self.date_row)
        date_layout.setContentsMargins(0, 0, 0, 0)
        date_layout.setSpacing(8)
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy.MM.dd")
        self.start_date.setDate(QDate(self.plan_day.year, self.plan_day.month, self.plan_day.day))
        self.inputs.append(self.start_date)

        self.end_date = QDateEdit()
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy.MM.dd")
        self.end_date.setDate(self.start_date.date())
        self.inputs.append(self.end_date)
        date_layout.addWidget(self.start_date)
        date_layout.addWidget(self.end_date)
        if self.plan:
            start_dt = QDateTime.fromString(str(self.plan.get("start", "")), Qt.ISODate)
            end_dt = QDateTime.fromString(str(self.plan.get("end", "")), Qt.ISODate)
            if start_dt.isValid():
                self.start_date.setDate(start_dt.date())
                self.start_time.setTime(start_dt.time())
            if end_dt.isValid():
                self.end_date.setDate(end_dt.date())
                self.end_time.setTime(end_dt.time())

        self.color_row = QWidget()
        color_layout = QHBoxLayout(self.color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(6)
        self.color_label = QLabel(self.tr("plan.color.label", "색상"))
        self.color_label.setStyleSheet(f"color: {c['muted']};")
        color_layout.addWidget(self.color_label)
        self.color_buttons = []
        for color in self.COLORS:
            button = QPushButton("")
            button.setFixedSize(24, 24)
            button.clicked.connect(partial(self.set_plan_color, color))
            self.color_buttons.append(button)
            color_layout.addWidget(button)
        color_layout.addStretch()
        self.refresh_color_buttons()

        self.reminder_row = QWidget()
        reminder_layout = QHBoxLayout(self.reminder_row)
        reminder_layout.setContentsMargins(0, 0, 0, 0)
        reminder_layout.setSpacing(6)
        self.reminder_label = QLabel(self.tr("plan.reminder.label", "알림"))
        self.reminder_label.setStyleSheet(f"color: {c['muted']};")
        self.reminder_combo = ArrowComboBox(self.colors)
        self.reminder_combo.addItem(self.tr("plan.reminder.none", "없음"), -1)
        self.reminder_combo.addItem(self.tr("plan.reminder.at_time", "정시"), 0)
        for minutes in (10, 30, 60):
            self.reminder_combo.addItem(self.tr("plan.reminder.minutes", "{minutes}분 전", minutes=minutes), minutes)
        try:
            current_reminder = int((self.plan or {}).get("reminder_minutes", -1))
        except (TypeError, ValueError):
            current_reminder = -1
        self.reminder_combo.setCurrentIndex(max(0, self.reminder_combo.findData(current_reminder)))
        self.inputs.append(self.reminder_combo)
        reminder_layout.addWidget(self.reminder_label)
        reminder_layout.addWidget(self.reminder_combo, 1)

        for widget in (self.title_input, self.start_time, self.end_time, self.start_date, self.end_date, self.reminder_combo):
            widget.setStyleSheet(self.input_style())

        self.description = QTextEdit()
        self.description.setPlaceholderText(self.tr("plan.description.placeholder", "설명"))
        if self.plan:
            self.description.setPlainText(self.plan.get("description", ""))
        self.description.setStyleSheet(
            f"QTextEdit {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(10)}px; padding: 10px; }}}}"
        )
        self.inputs.append(self.description)

        save = QPushButton(self.tr("common.save", "저장") if self.plan else self.tr("common.add", "추가"))
        save.clicked.connect(self.save_plan)
        save.setStyleSheet(self.button_style())
        self.styled_buttons.append(save)

        layout.addLayout(header)
        layout.addWidget(self.title_input)
        layout.addWidget(self.day_row)
        layout.addWidget(self.date_row)
        layout.addWidget(self.color_row)
        layout.addWidget(self.reminder_row)
        layout.addWidget(self.description, 1)
        layout.addWidget(save, 0, Qt.AlignRight)
        self.setStyleSheet(f"QLabel {{ color: {c['text']}; }}")
        self.toggle_kind_fields()

    def toggle_kind_fields(self) -> None:
        """계획 종류(기간/하루 등)에 따라 입력 필드를 전환합니다."""
        all_day = self.all_day_switch.checked
        # 시간 모드에서도 날짜(시작일)는 항상 고르고 바꿀 수 있게 한다. 종료일은 종일 모드에서만.
        self.day_row.setVisible(not all_day)
        self.date_row.setVisible(True)
        self.end_date.setVisible(all_day)
        # 알림은 시작 시각이 있는 시간 일정에만 제공한다.
        self.reminder_row.setVisible(not all_day)

    def set_plan_color(self, color: str, _checked: bool = False) -> None:
        """계획 색상를 설정합니다."""
        self.selected_color = color
        self.refresh_color_buttons()

    def refresh_color_buttons(self) -> None:
        """계획 색상 선택 버튼들의 선택 상태를 갱신합니다."""
        for index, button in enumerate(getattr(self, "color_buttons", [])):
            color = self.COLORS[index]
            border = "#ffffff" if color == self.selected_color else "transparent"
            button.setStyleSheet(f"QPushButton {{ background: {color}; border: 2px solid {border}; border-radius: 12px; }}")

    def input_style(self) -> str:
        """입력창 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QLineEdit, QDateEdit, QDateTimeEdit, QTimeEdit, QComboBox {{ background: {c['panel2']}; color: {c['text']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(8)}px; padding: 8px 30px 8px 10px; }}"
            "QComboBox::drop-down { border: none; width: 28px; }"
            "QComboBox::down-arrow { image: none; width: 0; height: 0; }"
        )

    def button_style(self) -> str:
        """버튼 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QPushButton {{ background: {c['panel2']}; color: {c['text']}; border: none; "
            f"border-radius: {corner(6)}px; padding: 7px 16px; font-weight: 600; }}}}"
            f"QPushButton:hover {{ background: {c['border']}; }}"
        )

    def apply_theme(self) -> None:
        """현재 테마 색상을 위젯 스타일에 다시 적용합니다."""
        self.colors.update(self.app.dialog_colors())
        c = self.colors
        self.setStyleSheet(f"QLabel {{ color: {c['text']}; }}")
        if hasattr(self, "color_label"):
            self.color_label.setStyleSheet(f"color: {c['muted']};")
        if hasattr(self, "all_day_switch"):
            self.all_day_switch.colors = c
            self.all_day_switch.update()
        for widget in getattr(self, "inputs", []):
            if isinstance(widget, QTextEdit):
                widget.setStyleSheet(
                    f"QTextEdit {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
                    f"border-radius: {corner(10)}px; padding: 10px; }}}}"
                )
            else:
                widget.setStyleSheet(self.input_style())
        for button in getattr(self, "styled_buttons", []):
            button.setStyleSheet(self.button_style())
        if hasattr(self, "header_close"):
            self.header_close.refresh_style()
            self.header_close.update()
        self.refresh_color_buttons()
        self.update()

    def apply_language(self) -> None:
        """현재 언어 설정에 맞춰 화면 텍스트를 다시 그립니다."""
        title = self.title_input.text() if hasattr(self, "title_input") else ""
        description = self.description.toPlainText() if hasattr(self, "description") else ""
        all_day = self.all_day_switch.checked if hasattr(self, "all_day_switch") else False
        start_time = self.start_time.time()
        end_time = self.end_time.time()
        start_date = self.start_date.date()
        end_date = self.end_date.date()
        reminder = self.reminder_combo.currentData() if hasattr(self, "reminder_combo") else -1
        self.setWindowTitle(self.window_title_text())
        self.build_ui()
        self.title_input.setText(title)
        self.description.setPlainText(description)
        self.all_day_switch.checked = all_day
        self.all_day_switch.update()
        self.start_time.setTime(start_time)
        self.end_time.setTime(end_time)
        self.start_date.setDate(start_date)
        self.end_date.setDate(end_date)
        self.reminder_combo.setCurrentIndex(max(0, self.reminder_combo.findData(reminder)))
        self.toggle_kind_fields()
        self.update()

    def save_plan(self) -> None:
        """계획 편집기 입력값을 저장합니다."""
        title = self.title_input.text().strip()
        if not title:
            self.title_input.setFocus()
            return
        if self.all_day_switch.checked:
            start = QDateTime(self.start_date.date(), QTime(0, 0))
            end = QDateTime(self.end_date.date(), QTime(23, 59))
            if end < start:
                end = QDateTime(self.start_date.date(), QTime(23, 59))
        else:
            plan_date = self.start_date.date()
            start = QDateTime(plan_date, self.start_time.time())
            end = QDateTime(plan_date, self.end_time.time())
            if end < start:
                # 시간 일정 편집기에는 종료일이 없다. 종료 시각이 시작보다 이르면 빠른 입력과
                # 같은 뜻(다음 날 새벽에 끝남)으로 저장해 23:00→01:00 일정이 거꾸로 되지 않게 한다.
                end = end.addDays(1)
        try:
            reminder_minutes = int(self.reminder_combo.currentData())
        except (TypeError, ValueError):
            reminder_minutes = -1
        if self.all_day_switch.checked:
            reminder_minutes = -1
        plan_data = {
            "id": self.plan.get("id") if self.plan else datetime.now().strftime("%Y%m%d%H%M%S%f"),
            "kind": "long" if self.all_day_switch.checked else "day",
            "title": title,
            "start": start.toString(Qt.ISODate),
            "end": end.toString(Qt.ISODate),
            "description": self.description.toPlainText().strip(),
            "color": self.selected_color,
            "reminder_minutes": reminder_minutes,
            # 시작 시각이 그대로면 이미 발화한 알림을 다시 울리지 않도록 발화 기록을 보존한다.
            "reminder_fired": (self.plan or {}).get("reminder_fired", ""),
        }
        try:
            if self.plan:
                self.app.update_plan(plan_data)
            else:
                self.app.add_plan(plan_data)
        except OSError:
            QToolTip.showText(QCursor.pos(), self.tr("plan.save_failed", "일정 변경을 저장하지 못했습니다."))
            return
        self.close()

