"""Detail-schedule 창의 코어: 초기화, 날짜/레인 계산, 네비게이션, 플랜 편집, 테마/언어.

위젯 조립(사이드바/탑바/시간뷰/사이드패널)은 layout.py의 DetailLayoutMixin이,
섹션별 화면(할 일/보관/월간)은 각각 tasks_section.py/archive_section.py/month_view.py의
믹스인이 담당하며, 이 파일의 DetailScheduleWindow가 그 믹스인들을 모두 합성한다.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer

from chronofox.core.app_constants import APP_NAME, SEARCH_DEBOUNCE_MS
from chronofox.ui import app_ui
from chronofox.ui.app_i18n import TrMixin
from chronofox.ui.app_styles import thin_scrollbar_style
from chronofox.ui.app_ui import parse_geometry
from chronofox.ui.app_widgets import RoundedWindow
from chronofox.windows.schedule_window import PlanWindow

from .alarms_section import AlarmsSectionMixin
from .archive_section import ArchiveSectionMixin
from .layout import DetailLayoutMixin
from .month_view import MonthViewMixin
from .palette import design_palette
from .settings_section import SettingsSectionMixin
from .tasks_section import TasksSectionMixin
from .today_section import TodaySectionMixin
from .widgets import SCROLLBAR_WIDTH, WEEKDAY_KEYS_SUNDAY_FIRST, MiniCalendar, _parse_dt

if TYPE_CHECKING:
    from chronofox.windows.desktop_note_calendar import FoxCalendarApp


class _PlanIndex:
    """일정의 날짜를 한 번만 해석해 날짜별 조회에 재사용합니다.

    시작·종료의 시간대 혼합 비교는 실제로 표시되는 날짜에서만 일어나야 하므로 보정은 조회 때 합니다.
    """

    __slots__ = ("long_rows", "rows", "timed_by_day")

    def __init__(self, plans: list[dict]) -> None:
        self.rows: list[tuple[dict, datetime, datetime | None]] = []
        self.long_rows: list[tuple[dict, datetime, datetime | None]] = []
        self.timed_by_day: dict[date, list[tuple[dict, datetime, datetime | None]]] = {}
        for plan in plans:
            start_dt = _parse_dt(plan.get("start", ""))
            if start_dt is None:
                continue
            row = (plan, start_dt, _parse_dt(plan.get("end", "")))
            self.rows.append(row)
            if plan.get("kind") == "long":
                self.long_rows.append(row)
            else:
                self.timed_by_day.setdefault(start_dt.date(), []).append(row)


class DetailScheduleWindow(
    TrMixin,
    DetailLayoutMixin,
    MonthViewMixin,
    TasksSectionMixin,
    ArchiveSectionMixin,
    AlarmsSectionMixin,
    SettingsSectionMixin,
    TodaySectionMixin,
    RoundedWindow,
):
    """Today·할 일·주간·알람·보관함·설정 섹션을 담는 관리 창입니다."""

    # 사이드바와 show_section()은 같은 섹션 어휘를 사용한다.
    NAV_ITEMS = [
        ("today", "detail.nav.today", "Today", "today"),
        ("tasks", "detail.nav.tasks", "해야 할 일", "tasks"),
        ("week", "detail.nav.week", "주간", "calendar"),
        ("alarms", "detail.nav.alarms", "알람", "bell"),
        ("archive", "detail.nav.archive", "메모", "memo"),
        ("settings", "detail.nav.settings", "설정", "settings"),
    ]
    # show_section()이 받는 유효 kind 전체 집합 — 잘못된 kind는 "week"로 안전 대체한다.
    SECTION_KINDS = {"today", "tasks", "week", "alarms", "archive", "settings"}

    def __init__(self, app: FoxCalendarApp) -> None:
        super().__init__(design_palette(app.store), radius=16)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.app = app
        self.draw_window_border = True
        self.view_mode = app.store.get("detail_view_mode", "week")
        if self.view_mode not in {"day", "week"}:
            self.view_mode = "week"
            app.store.set("detail_view_mode", "week")
            app.save()
        self.section = "week"
        self._archive_selected = None
        self._archive_query = ""
        self._archive_error = ""
        self._archive_entries = {}
        self._archive_drafts = {}
        # 섹션별 빌드가 완료될 때까지 딥링크 대상을 보존한다.
        self.pending_target = None
        # 재사용한 알람 CRUD 믹스인의 host 계약을 충족한다.
        self.editing_alarm_id = ""
        self.task_filter = "all"
        # 완료 섹션 접힘과 선택 작업은 세션 상태로만 유지한다.
        self.tasks_done_collapsed = True
        self.selected_task: dict | None = None
        self.task_editor_window = None
        self.focused_day = date.today()
        self.days: list[date] = []
        self.day_index: dict[date, int] = {}
        self.lanes: dict[str, tuple[int, int]] = {}
        self.plan_window: PlanWindow | None = None
        self.mini_calendar: MiniCalendar | None = None
        # 검색 위젯은 재빌드되므로 문자열 상태와 단발 타이머는 창 수명 동안 유지한다.
        self._search_query = ""
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self.search_timer.timeout.connect(self.refresh_search_results)
        self.setWindowTitle(self.window_title_text())
        self.setWindowIcon(app.icon)
        hub_geometry = app.store.get("detail_geometry")
        width, height, x, y = parse_geometry(
            hub_geometry if isinstance(hub_geometry, str) else "", (1040, 720, 120, 50)
        )
        self.setGeometry(x, y, width, height)
        # 설정을 포함한 모든 섹션이 한 크기를 공유해 탭 전환 때 창이 튀지 않게 한다.
        # 이전 버전의 detail_settings_geometry는 사용자 파일에 남아도 읽지 않는다.
        self.setMinimumSize(960, 620)
        self.build_ui()
        # 데이터 구독은 closeEvent에서 대칭 해제해 죽은 위젯 콜백을 막는다.
        app.store.subscribe("plans", self.refresh_events)
        app.store.subscribe("schedules", self.refresh_events)
        app.store.subscribe("tasks", self.refresh_events)
        app.store.subscribe("alarms", self.refresh_side_panel)
        app.store.subscribe("config", self.refresh_side_panel)
        app.store.subscribe("day", self.on_day_changed)
        app.store.subscribe("memo_windows", self.refresh_archive_activity)
        app.store.subscribe("memo_content", self.refresh_archive_view)

    # i18n -----------------------------------------------------------------
    def window_title_text(self) -> str:
        """현재 언어에 맞는 창 제목 문자열을 반환합니다."""
        return self.tr("detail.window.title", "{app} 세부 일정", app=self.tr("app.name", APP_NAME))

    def timezone_label(self) -> str:
        """표시할 시간대 라벨 문자열을 반환합니다."""
        offset = datetime.now().astimezone().utcoffset() or timedelta()
        hours = int(offset.total_seconds() // 3600)
        return f"GMT{hours:+d}"

    def month_title(self, month: date) -> str:
        """월간 뷰 제목 문자열을 반환합니다."""
        month_name = self.tr(f"calendar.month.{month.month}", str(month.month))
        return self.tr("calendar.month_title", "{year}년 {month}").format(year=month.year, month=month_name)

    def weekday_initials(self) -> list[str]:
        """현재 언어에 맞는 요일 약자 목록을 반환합니다."""
        return [self.tr(key, fb)[0] for key, fb in WEEKDAY_KEYS_SUNDAY_FIRST]

    # range math -----------------------------------------------------------
    def compute_days(self) -> None:
        """현재 뷰에 표시할 날짜 목록을 계산합니다."""
        if self.view_mode == "day":
            self.days = [self.focused_day]
        else:
            monday = self.focused_day - timedelta(days=self.focused_day.weekday())
            self.days = [monday + timedelta(days=offset) for offset in range(7)]
        self.day_index = {day: index for index, day in enumerate(self.days)}

    def range_label(self) -> str:
        """현재 표시 중인 기간을 설명하는 라벨을 만듭니다."""
        if not self.days:
            return ""
        if self.view_mode == "day":
            day = self.days[0]
            return self.tr("detail.range.day", "{year}.{month:02}.{day:02}", year=day.year, month=day.month, day=day.day)
        start, end = self.days[0], self.days[-1]
        if start.month == end.month:
            return self.tr(
                "detail.range.week_same_month",
                "{year}.{month:02}.{start_day:02} - {end_day:02}",
                year=start.year, month=start.month, start_day=start.day, end_day=end.day,
            )
        return self.tr(
            "detail.range.week",
            "{start_month:02}.{start_day:02} - {end_month:02}.{end_day:02}",
            start_month=start.month, start_day=start.day, end_month=end.month, end_day=end.day,
        )

    # plan helpers ---------------------------------------------------------
    _plan_index: _PlanIndex | None = None

    @contextlib.contextmanager
    def plan_index_scope(self) -> Iterator[None]:
        """이 범위의 일정 조회가 같은 해석 결과를 쓰게 합니다. 중첩되면 바깥 결과를 재사용합니다."""
        if self._plan_index is not None:
            yield
            return
        self._plan_index = _PlanIndex(self.app.store.plans())
        try:
            yield
        finally:
            self._plan_index = None

    def _current_plan_index(self) -> _PlanIndex:
        return self._plan_index if self._plan_index is not None else _PlanIndex(self.app.store.plans())

    def timed_plans_for_day(self, day: date) -> list[tuple[dict, datetime, datetime]]:
        """특정 날짜의 시간 지정 계획 목록을 반환합니다."""
        rows: list[tuple[dict, datetime, datetime]] = []
        for plan, start_dt, parsed_end in self._current_plan_index().timed_by_day.get(day, ()):
            end_dt = parsed_end or (start_dt + timedelta(hours=1))
            if end_dt <= start_dt:
                end_dt = start_dt + timedelta(minutes=30)
            rows.append((plan, start_dt, end_dt))
        rows.sort(key=lambda row: row[1])
        return rows

    def all_day_plans_for_day(self, day: date) -> list[dict]:
        """특정 날짜의 종일 계획 목록을 반환합니다."""
        rows: list[dict] = []
        for plan, start_dt, parsed_end in self._current_plan_index().long_rows:
            if start_dt.date() <= day <= (parsed_end or start_dt).date():
                rows.append(plan)
        return rows

    def plans_intersecting_day(self, day: date) -> list[dict]:
        """특정 날짜와 겹치는 계획 목록을 반환합니다."""
        rows: list[tuple[dict, datetime]] = []
        for plan, start_dt, parsed_end in self._current_plan_index().rows:
            if start_dt.date() <= day <= (parsed_end or start_dt).date():
                rows.append((plan, start_dt))
        rows.sort(key=lambda row: row[1])
        return [plan for plan, _ in rows]

    def compute_lanes(self) -> None:
        """겹치는 계획들을 표시할 레인(lane)을 계산합니다."""
        self.lanes = {}
        for day in self.days:
            events = self.timed_plans_for_day(day)
            cluster: list[tuple[dict, datetime, datetime]] = []
            cluster_end: datetime | None = None
            for plan, start_dt, end_dt in events:
                if cluster_end is not None and start_dt >= cluster_end:
                    self._assign_cluster_lanes(cluster)
                    cluster = []
                    cluster_end = None
                cluster.append((plan, start_dt, end_dt))
                cluster_end = end_dt if cluster_end is None else max(cluster_end, end_dt)
            self._assign_cluster_lanes(cluster)

    def _assign_cluster_lanes(self, cluster: list[tuple[dict, datetime, datetime]]) -> None:
        if not cluster:
            return
        lane_ends: list[datetime] = []
        assignments: dict[str, int] = {}
        for plan, start_dt, end_dt in cluster:
            placed = None
            for index, lane_end in enumerate(lane_ends):
                if start_dt >= lane_end:
                    lane_ends[index] = end_dt
                    placed = index
                    break
            if placed is None:
                placed = len(lane_ends)
                lane_ends.append(end_dt)
            assignments[str(plan.get("id", id(plan)))] = placed
        lane_count = len(lane_ends)
        for plan, _start_dt, _end_dt in cluster:
            key = str(plan.get("id", id(plan)))
            self.lanes[key] = (assignments[key], lane_count)

    def lane_for(self, plan_id) -> tuple[int, int]:
        """특정 계획이 배치될 레인 번호를 반환합니다."""
        return self.lanes.get(str(plan_id), (0, 1))

    def upcoming_plans(self, limit: int = 5) -> list[tuple[dict, datetime]]:
        """다가오는 계획 목록을 반환합니다."""
        now = datetime.now()
        rows: list[tuple[dict, datetime]] = []
        for plan, start_dt, _parsed_end in self._current_plan_index().rows:
            if start_dt < now:
                continue
            rows.append((plan, start_dt))
        rows.sort(key=lambda row: row[1])
        return rows[:limit]

    def view_event_count(self) -> int:
        """현재 뷰에 표시되는 일정 개수를 반환합니다."""
        visible_ids = set()
        for day in self.days:
            plans = self.all_day_plans_for_day(day)
            plans += [plan for plan, _, _ in self.timed_plans_for_day(day)]
            visible_ids.update(str(plan.get("id", id(plan))) for plan in plans)
        return len(visible_ids)

    # navigation -------------------------------------------------------
    def set_view_mode(self, mode: str) -> None:
        """달력/작업/보관함 등 뷰 모드를 전환합니다."""
        if mode not in {"day", "week"} or mode == self.view_mode:
            return
        self.view_mode = mode
        self.app.store.set("detail_view_mode", mode)
        self.app.save()
        self.build_ui()

    def show_section(self, kind: str, target=None) -> None:
        """모든 진입점의 섹션 전환을 처리합니다.

        잘못된 섹션은 주간으로 대체하며 날짜·작업 대상은 해당 화면에 전달합니다.
        """
        if kind not in self.SECTION_KINDS:
            kind = "week"
        self.pending_target = target
        if kind == "tasks" and target:
            task = self.app.task_service.find_task(str(target))
            if task is not None:
                self.selected_task = task
        if kind == "week":
            # 기존 show_calendar_view()의 관용구를 그대로 유지한다: 이미 "week" 섹션에
            # 있을 때 다시 누르면 뷰 모드만 "week"로 되돌리고(일/월 보기 초기화), 다른
            # 섹션에서 넘어올 때만 전체를 다시 그린다. target이 유효한 날짜면(검색 결과의
            # 노트/일정 클릭) 이미 "week"에 있어도 그 날짜로 포커스를 옮긴다.
            was_other = self.section != "week"
            self.section = "week"
            moved_focus = self._consume_week_date_target(target)
            if was_other or moved_focus:
                if self.view_mode not in {"day", "week"}:
                    self.view_mode = "week"
                self.build_ui()
            else:
                self.set_view_mode("week")
            return
        if self.section == kind:
            # 같은 섹션 안에서 target만 바뀐 경우(예: tasks 섹션에 이미 있는데 다른 검색
            # 결과를 또 클릭)에도 방금 반영한 selected_task가 화면에 보이도록 갱신한다.
            if kind == "tasks":
                self.refresh_side_panel()
            elif kind == "alarms":
                self.consume_alarms_target()
            elif kind == "settings":
                self.consume_settings_target()
            elif kind == "archive":
                self.consume_archive_target()
            return
        self.section = kind
        self.build_ui()

    def _consume_week_date_target(self, target) -> bool:
        """target을 ISO 날짜로 해석해 focused_day를 옮긴다. 옮겼으면 True."""
        if not target:
            return False
        try:
            day = date.fromisoformat(str(target))
        except ValueError:
            return False
        if day == self.focused_day:
            return False
        self.focused_day = day
        return True

    def show_calendar_view(self) -> None:
        """호환 위임: 기존 호출부가 그대로 동작하도록 show_section("week")을 부른다."""
        self.show_section("week")

    def go_previous(self) -> None:
        """이전 기간으로 이동합니다."""
        self.focused_day = self.shifted_focus(-1)
        self.refresh_after_focus_change()

    def go_next(self) -> None:
        """다음 기간(일/주/월)으로 이동합니다."""
        self.focused_day = self.shifted_focus(1)
        self.refresh_after_focus_change()

    def shifted_focus(self, direction: int) -> date:
        """포커스 날짜를 주어진 만큼 이동한 날짜를 반환합니다."""
        if self.view_mode == "day":
            return self.focused_day + timedelta(days=direction)
        return self.focused_day + timedelta(days=7 * direction)

    def go_today(self) -> None:
        """포커스 날짜를 오늘로 이동합니다."""
        self.focused_day = date.today()
        self.refresh_after_focus_change()

    def on_day_changed(self) -> None:
        self.refresh_events()

    def refresh_after_focus_change(self) -> None:
        """포커스 날짜가 바뀐 뒤 화면을 다시 그립니다."""
        self.refresh_events()

    def open_day(self, day: date) -> None:
        """특정 날짜의 세부 일정을 엽니다."""
        self.focused_day = day
        self.view_mode = "day"
        self.app.store.set("detail_view_mode", "day")
        self.app.save()
        self.build_ui()

    # plan editing -----------------------------------------------------
    def add_plan(self) -> None:
        """새 계획을 추가하고 저장합니다."""
        target = date.today() if date.today() in self.day_index else (self.days[0] if self.days else date.today())
        self.open_plan_editor(target, None)

    def edit_plan(self, plan: dict, day: date) -> None:
        """기존 계획을 편집기에서 엽니다."""
        self.open_plan_editor(day, plan)

    def open_plan_editor(self, day: date, plan: dict | None) -> None:
        """계획 편집 다이얼로그를 엽니다."""
        if self.plan_window and self.plan_window.isVisible():
            self.plan_window.close()
        self.plan_window = PlanWindow(self.app, day, plan)
        self.plan_window.show()
        self.plan_window.raise_()
        self.plan_window.activateWindow()

    # theme / language ---------------------------------------------------
    def apply_theme(self) -> None:
        """현재 테마 색상을 위젯 스타일에 다시 적용합니다."""
        self.colors = design_palette(self.app.store)
        self.build_ui()
        if self.task_editor_window is not None and self.task_editor_window.isVisible():
            self.task_editor_window.apply_theme()
        self.update()

    def apply_language(self) -> None:
        """현재 언어 설정에 맞춰 화면 텍스트를 다시 그립니다."""
        self.setWindowTitle(self.window_title_text())
        self.build_ui()
        if self.task_editor_window is not None and self.task_editor_window.isVisible():
            self.task_editor_window.apply_language()
        self.update()

    # styles -------------------------------------------------------------
    def view_button_style(self, active: bool) -> str:
        """보기 전환 버튼 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        if active:
            return (
                f"QPushButton {{ background: transparent; color: {c['text']}; border: none; "
                f"border-bottom: 2px solid {c['accent']}; padding: 0 0 4px; font-size: 13px; font-weight: 700; }}"
            )
        return (
            f"QPushButton {{ background: transparent; color: {c['muted2']}; border: none; "
            "padding: 0 0 4px; font-size: 13px; font-weight: 500; }}"
            f"QPushButton:hover {{ color: {c['text']}; }}"
        )

    def scroll_style(self) -> str:
        """scroll QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QScrollArea {{ background: {c['bg']}; border: none; }}"
            f"QScrollArea > QWidget > QWidget {{ background: {c['bg']}; }}"
            + thin_scrollbar_style(
                c["border"], c["muted2"], track=c["bg"], width=SCROLLBAR_WIDTH, bar_margin="0", handle_margin="1px 2px"
            )
        )

    def closeEvent(self, event) -> None:
        if not getattr(self.app, "skip_exit_flush", False):
            try:
                self.persist_archive_drafts()
            except OSError:
                logging.getLogger(__name__).exception("memo tab save failed while closing")
                if not getattr(self.app, "force_quit", False) and not app_ui.confirm_discard_unsaved(
                    self.tr, "editor.save_failed.discard", "저장하지 않고 닫기"
                ):
                    event.ignore()
                    return
        # 창이 닫힌 뒤 표시 타이머와 외부 신호가 삭제된 위젯을 건드리지 않게 정리한다.
        popup = getattr(self, "task_history_popup", None)
        if popup is not None:
            popup.close()
        self.disconnect_update_controller()
        if self.task_editor_window is not None:
            self.task_editor_window.close()
        if not getattr(self.app, "skip_exit_flush", False):
            hub_geometry = f"{self.width()}x{self.height()}+{self.x()}+{self.y()}"
            self.app.store.set("detail_geometry", hub_geometry, notify_topic=None)
            self.app.store.set("detail_view_mode", self.view_mode)
            try:
                self.app.save()
            except OSError:
                logging.getLogger(__name__).exception("hub geometry save failed while closing")
        self.app.store.unsubscribe("plans", self.refresh_events)
        self.app.store.unsubscribe("schedules", self.refresh_events)
        self.app.store.unsubscribe("tasks", self.refresh_events)
        self.app.store.unsubscribe("alarms", self.refresh_side_panel)
        self.app.store.unsubscribe("config", self.refresh_side_panel)
        self.app.store.unsubscribe("day", self.on_day_changed)
        self.app.store.unsubscribe("memo_windows", self.refresh_archive_activity)
        self.app.store.unsubscribe("memo_content", self.refresh_archive_view)
        self.app.detail_window = None
        super().closeEvent(event)
