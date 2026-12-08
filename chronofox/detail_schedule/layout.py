"""Detail-schedule 창의 공통 레이아웃과 섹션별 위젯 조립을 담당합니다.

상태·탐색은 ``DetailScheduleWindow``가 제공하고 각 섹션 믹스인이 본문과 상단 바를
제공합니다. 섹션 전환은 ``show_section()`` 한 경로를 사용합니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import wraps

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chronofox.core.app_constants import APP_ICON_PATH, APP_NAME_EN
from chronofox.core.search_logic import SearchIndex, SearchResult
from chronofox.ui.app_corners import corner
from chronofox.ui.app_ui import app_font, clear_layout

from .widgets import HOUR_HEIGHT, DayHeader, ElidedLabel, MiniCalendar, SearchResultWidget, TimeGrid, _hex_to_rgb, _parse_dt, stroke_icon

SEARCH_ROW_HEIGHT = 48
SEARCH_RESULTS_MAX_HEIGHT = 268  # 달력·시간표가 가려지지 않도록 결과는 5행 높이까지만 차지한다.
SEARCH_RESULT_BATCH = 30
SEARCH_LOAD_MORE_MARGIN = SEARCH_ROW_HEIGHT * 2


def _uses_plan_index(method):
    """한 번의 갱신 안에서 일정 날짜를 한 번만 해석하도록 묶습니다."""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.plan_index_scope():
            return method(self, *args, **kwargs)

    return wrapper


# search_logic.SearchResult.kind와 같은 어휘를 사용한다.
SEARCH_KIND_LABELS: dict[str, tuple[str, str]] = {
    "note": ("search.kind.schedule", "노트"),
    "plan": ("search.kind.plan", "일정"),
    "task": ("search.kind.task", "할 일"),
    "memo": ("search.kind.memo", "메모"),
}


class DetailLayoutMixin:
    """사이드바/탑바/시간뷰/사이드패널 위젯 구성과 그 새로고침을 담당합니다."""

    def build_ui(self) -> None:
        """창/페이지의 위젯 레이아웃을 구성합니다."""
        # 위젯 삭제 전에 표시 타이머와 외부 신호를 끊어 죽은 위젯 접근을 막는다.
        # 업데이트 controller는 앱 수명 동안 살아 있으므로 설정 섹션의 자식 위젯을
        # 지우기 전에 상태 신호를 끊는다. 설정을 다시 열면 새 위젯에 재연결된다.
        self.disconnect_update_controller()
        history = getattr(self, "task_history_popup", None)
        if history is not None:
            history.close()
        existing = self.layout()
        if existing is None:
            root = QHBoxLayout(self)
        else:
            clear_layout(existing)
            root = existing
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # 이전 빌드의 참조를 비워 삭제된 위젯을 다시 건드리지 않도록 한다.
        for attr in (
            "grid",
            "day_header",
            "all_day_row",
            "all_day_layout",
            "scroll_area",
            "tasks_box",
            "archive_box",
            "archive_search",
            "archive_editor",
            "today_box",
            "alarm_list",
            "next_alarm_label",
            "alarms_aux_stack",
            "alarms_aux_buttons",
            "alarms_clock_time",
            "alarms_clock_date",
            "stopwatch_label",
            "stopwatch_start_button",
            "timer_label",
            "timer_hours",
            "timer_minutes",
            "timer_seconds",
            "settings_tab_stack",
            "settings_tab_buttons",
            "search_input",
            "search_results_box",
            "main_frame",
            "side_panel",
            "side_panel_layout",
            "upcoming_box",
            "upcoming_badge",
            "trend_value",
            "trend_caption",
        ):
            self.__dict__.pop(attr, None)
        self.mini_calendar = None
        self.compute_days()
        self.compute_lanes()

        root.addWidget(self.build_sidebar())
        root.addWidget(self.build_main(), 1)
        # 우측 패널은 주간 한눈에 보기와 선택한 할 일 상세에만 쓴다.
        if self.section in {"week", "tasks"}:
            root.addWidget(self.build_side_panel())
        self.setStyleSheet(f"QLabel {{ color: {self.colors['text']}; }}")
        self.refresh_events()
        if hasattr(self, "scroll_area"):
            self.scroll_area.verticalScrollBar().setValue(int(7.5 * HOUR_HEIGHT))
        # 재빌드한 위젯이 손잡이 위에 쌓이므로 크기 변화가 없어도 다시 맨 위로 올린다.
        self.position_resize_handle()

    def build_sidebar(self) -> QFrame:
        """세부 일정 창 좌측 사이드바를 구성합니다."""
        c = self.colors
        frame = QFrame()
        frame.setObjectName("detailSidebar")
        frame.setFixedWidth(168)
        frame.setStyleSheet(
            f"QFrame#detailSidebar {{ background: {c['sidebar']}; border: none; border-right: 1px solid {c['border_soft']}; "
            f"border-top-left-radius: {corner(self.radius)}px; border-bottom-left-radius: {corner(self.radius)}px; }}"
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 20, 14, 18)
        layout.setSpacing(3)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = QLabel()
        logo.setFixedSize(32, 32)
        logo.setAlignment(Qt.AlignCenter)
        logo.setPixmap(QIcon(str(APP_ICON_PATH)).pixmap(QSize(32, 32), logo.devicePixelRatioF()))
        brand_text = QVBoxLayout()
        brand_text.setSpacing(2)
        name = QLabel(APP_NAME_EN)
        name.setFont(app_font(12, QFont.Bold))
        name.setStyleSheet(f"color: {c['text']};")
        suite = QLabel(self.tr("detail.suite", "일정과 메모"))
        suite.setFont(app_font(8))
        suite.setStyleSheet(f"color: {c['muted2']};")
        brand_text.addWidget(name)
        brand_text.addWidget(suite)
        brand.addWidget(logo)
        brand.addLayout(brand_text)
        brand.addStretch()
        layout.addLayout(brand)
        layout.addSpacing(18)

        # 사이드바·트레이·딥링크·검색 결과가 같은 전환 경로를 공유한다.
        active_kind = self.section
        for kind, label_key, fallback, icon in self.NAV_ITEMS:
            active = kind == active_kind
            button = self.make_nav_button(self.tr(label_key, fallback), icon, active)
            button.clicked.connect(lambda _checked=False, k=kind: self.show_section(k))
            layout.addWidget(button)

        layout.addStretch()
        return frame

    def make_nav_button(self, label: str, icon: str, active: bool) -> QPushButton:
        """사이드바 내비게이션 버튼을 만듭니다."""
        c = self.colors
        button = QPushButton(f"  {label}")
        button.setCursor(Qt.PointingHandCursor)
        button.setFixedHeight(36)
        color = c["text"] if active else c["muted"]
        button.setIcon(QIcon(stroke_icon(icon, color, 16)))
        button.setIconSize(QSize(16, 16))
        bg = c["panel2"] if active else "transparent"
        weight = "600" if active else "500"
        button.setStyleSheet(
            f"QPushButton {{ background: {bg}; color: {color}; border: none; border-radius: {corner(9)}px; "
            f"text-align: left; padding: 0 11px; font-size: 12px; font-weight: {weight}; }}"
            f"QPushButton:hover {{ background: {c['hover']}; color: {c['text']}; }}"
        )
        return button

    def build_main(self) -> QFrame:
        """세부 일정 창의 메인 영역을 구성합니다."""
        frame = QFrame()
        frame.setObjectName("detailMain")
        self.main_frame = frame
        self._main_rounded_right = None
        self.apply_main_frame_corners(self.section != "week")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(14)
        if self.section not in {"settings", "tasks"}:
            layout.addWidget(self.build_search_bar())
        layout.addLayout(self.build_top_bar())
        if self.section == "tasks":
            layout.addWidget(self.build_tasks_view(), 1)
        elif self.section == "archive":
            layout.addWidget(self.build_archive_view(), 1)
        elif self.section == "alarms":
            layout.addWidget(self.build_alarms_view(), 1)
        elif self.section == "settings":
            settings = self.build_settings_view()
            settings.setMaximumWidth(760)
            content = QWidget()
            content_layout = QHBoxLayout(content)
            content_layout.setContentsMargins(0, 0, 0, 0)
            content_layout.addWidget(settings, 1)
            content_layout.addStretch()
            layout.addWidget(content, 1)
        elif self.section == "today":
            layout.addWidget(self.build_today_view(), 1)
        else:
            layout.addWidget(self.build_time_view(), 1)
        return frame

    def apply_main_frame_corners(self, rounded_right: bool) -> None:
        """우측 패널이 없을 때만 본문이 창의 오른쪽 둥근 모서리를 맡게 한다.

        모서리 없는 사각 배경은 투명 창 모서리에 불투명 픽셀을 남긴다. 같은 상태로 다시
        스타일을 지정하면 본문 전체가 재폴리시되므로 상태가 바뀔 때만 적용한다."""
        frame = getattr(self, "main_frame", None)
        if frame is None or self._main_rounded_right == rounded_right:
            return
        self._main_rounded_right = rounded_right
        corners = (
            f"border-top-right-radius: {corner(self.radius)}px; border-bottom-right-radius: {corner(self.radius)}px;"
            if rounded_right else ""
        )
        frame.setStyleSheet(f"QFrame#detailMain {{ background: {self.colors['bg']}; border: none; {corners} }}")

    def build_time_view(self) -> QWidget:
        """시간대별(주간) 캘린더 뷰를 구성합니다."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self.all_day_row = QWidget()
        self.all_day_layout = QHBoxLayout(self.all_day_row)
        self.all_day_layout.setContentsMargins(0, 0, 0, 0)
        self.all_day_layout.setSpacing(6)
        layout.addWidget(self.all_day_row)

        self.day_header = DayHeader(self)
        layout.addWidget(self.day_header)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(self.scroll_style())
        self.grid = TimeGrid(self)
        self.scroll_area.setWidget(self.grid)
        layout.addWidget(self.scroll_area, 1)
        return container

    def build_top_bar(self) -> QHBoxLayout:
        """메인 영역 상단 바를 구성합니다."""
        if self.section == "tasks":
            return self.build_tasks_top_bar()
        if self.section == "archive":
            return self.build_archive_top_bar()
        if self.section == "alarms":
            return self.build_alarms_top_bar()
        if self.section == "settings":
            return self.build_settings_top_bar()
        if self.section == "today":
            return self.build_today_top_bar()
        c = self.colors
        bar = QHBoxLayout()
        bar.setSpacing(12)

        self.view_buttons: dict[str, QPushButton] = {}
        view_row = QHBoxLayout()
        view_row.setSpacing(14)
        for mode, label_key, fallback in (
            ("day", "detail.view.day", "일"),
            ("week", "detail.view.week", "주"),
        ):
            button = QPushButton(self.tr(label_key, fallback))
            button.setCursor(Qt.PointingHandCursor)
            button.setFlat(True)
            button.clicked.connect(lambda _checked=False, selected=mode: self.set_view_mode(selected))
            button.setStyleSheet(self.view_button_style(mode == self.view_mode))
            self.view_buttons[mode] = button
            view_row.addWidget(button)

        add_button = QPushButton(self.tr("detail.add_event", "일정 추가"))
        add_button.setCursor(Qt.PointingHandCursor)
        add_button.setFixedHeight(32)
        add_button.clicked.connect(self.add_plan)
        add_button.setStyleSheet(
            f"QPushButton {{ background: {c['pill']}; color: {c['pill_text']}; border: none; "
            f"border-radius: {corner(9)}px; padding: 0 16px; font-weight: 700; }}}}"
            f"QPushButton:hover {{ background: {c['accent']}; color: #ffffff; }}"
        )

        prev_button = self.icon_only_button("chevron_left", self.go_previous)
        next_button = self.icon_only_button("chevron_right", self.go_next)
        today_button = QPushButton(self.tr("detail.today", "오늘"))
        today_button.setCursor(Qt.PointingHandCursor)
        today_button.setFixedHeight(28)
        today_button.clicked.connect(self.go_today)
        today_button.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {c['muted']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(8)}px; padding: 0 10px; font-weight: 600; }}}}"
            f"QPushButton:hover {{ color: {c['text']}; }}"
        )

        close_button = self.icon_only_button("close", self.close)

        bar.addStretch(1)
        bar.addLayout(view_row)
        bar.addWidget(prev_button)
        bar.addWidget(today_button)
        bar.addWidget(next_button)
        bar.addWidget(add_button)
        bar.addWidget(close_button)
        return bar

    # 검색
    def build_search_bar(self) -> QWidget:
        """모든 섹션에서 유지되는 검색바를 구성합니다.

        위젯 재빌드 사이에도 ``_search_query``에 입력 문자열을 보존합니다.
        """
        c = self.colors
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(self.tr("detail.search", "일정 검색..."))
        self.search_input.setFixedHeight(32)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.addAction(QIcon(stroke_icon("search", c["muted"], 14)), QLineEdit.LeadingPosition)
        self.search_input.setStyleSheet(self.search_input_style())
        self.search_input.setText(self._search_query)
        self.search_input.textChanged.connect(self.queue_search_refresh)
        self.search_input.returnPressed.connect(self.refresh_search_results)
        layout.addWidget(self.search_input)

        self._search_pending: list[SearchResult] = []
        results_host = QWidget()
        self.search_results_box = QVBoxLayout(results_host)
        self.search_results_box.setContentsMargins(2, 0, 2, 0)
        self.search_results_box.setSpacing(4)
        self.search_results_scroll = QScrollArea()
        self.search_results_scroll.setWidgetResizable(True)
        self.search_results_scroll.setFrameShape(QFrame.NoFrame)
        self.search_results_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.search_results_scroll.setStyleSheet(self.scroll_style())
        self.search_results_scroll.setWidget(results_host)
        self.search_results_scroll.setVisible(False)
        self.search_results_scroll.verticalScrollBar().valueChanged.connect(self._load_more_search_results)
        layout.addWidget(self.search_results_scroll)

        self.refresh_search_results()
        return container

    def search_input_style(self) -> str:
        """검색바 입력창 QSS 스타일 문자열을 만듭니다."""
        c = self.colors
        return (
            f"QLineEdit {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(9)}px; padding: 6px 10px; font-size: 12px; }}"
            f"QLineEdit:focus {{ border-color: {c['accent']}; }}"
        )

    def queue_search_refresh(self, text: str) -> None:
        """검색어가 바뀌면 짧은 디바운스 후 결과를 갱신하도록 예약합니다
        (SEARCH_DEBOUNCE_MS 재사용, SearchWindow와 동일한 관용구)."""
        self._search_query = text
        self.search_timer.start()

    def refresh_search_results(self) -> None:
        """현재 검색어로 검색 결과를 다시 계산해 그립니다. 빈 질의면 결과 영역을 비워
        둔다(입력창 하나만 상시 보이고, 결과 패널은 입력이 있을 때만 나타난다)."""
        if self.search_timer.isActive():
            self.search_timer.stop()
        if not hasattr(self, "search_results_box"):
            return
        self._search_pending = []
        self.search_results_scroll.verticalScrollBar().setValue(0)
        clear_layout(self.search_results_box)
        query = self.search_input.text() if hasattr(self, "search_input") else self._search_query
        self._search_query = query
        if not query.strip():
            self.search_results_scroll.setVisible(False)
            return
        if not hasattr(self, "_memo_search_index"):
            self._memo_search_index = SearchIndex()
        results = self._memo_search_index.search(
            query,
            schedules=self.app.store.schedules(),
            plans=self.app.store.plans(),
            tasks=self.app.task_service.searchable_tasks(),
            memos=self.hub_search_memo_rows(),
        )
        if not results:
            empty = QLabel(self.tr("search.empty.none", "검색 결과가 없습니다."))
            empty.setStyleSheet(f"color: {self.colors['muted2']}; font-size: 11px; padding: 6px 4px;")
            self.search_results_box.addWidget(empty)
            self._fit_search_results()
            return
        self._search_pending = list(results)
        self._append_search_rows()

    def _append_search_rows(self) -> None:
        # 결과 위젯 생성이 검색 비용의 대부분이라 보이는 만큼만 만든다.
        batch = self._search_pending[:SEARCH_RESULT_BATCH]
        del self._search_pending[:SEARCH_RESULT_BATCH]
        for result in batch:
            self.search_results_box.addWidget(self.make_search_result_row(result))
        self._fit_search_results()

    def _fit_search_results(self) -> None:
        # 방금 추가한 위젯은 아직 표시 전이라 레이아웃의 크기 힌트에서 0으로 계산된다.
        box = self.search_results_box
        widgets = [box.itemAt(index).widget() for index in range(box.count())]
        content = sum(max(widget.minimumHeight(), widget.sizeHint().height()) for widget in widgets)
        content += box.spacing() * max(0, len(widgets) - 1)
        self.search_results_scroll.setFixedHeight(min(content, SEARCH_RESULTS_MAX_HEIGHT))
        self.search_results_scroll.setVisible(True)

    def _load_more_search_results(self, value: int) -> None:
        bar = self.search_results_scroll.verticalScrollBar()
        if self._search_pending and value >= bar.maximum() - SEARCH_LOAD_MORE_MARGIN:
            self._append_search_rows()

    def hub_search_memo_rows(self) -> list[dict]:
        """Return searchable metadata and cached file contents."""
        return self.app.memo_store.search_rows(self.app.store.get("memo_titles", {}))

    def make_search_result_row(self, result: SearchResult) -> QWidget:
        """검색 결과 한 줄을 만듭니다. 그리기는 SearchWindow의 `SearchResultWidget`을
        그대로 재사용한다(같은 배지+제목+미리보기 레이아웃을 두 번 그리지 않는다)."""
        label_key, label_fallback = SEARCH_KIND_LABELS.get(result.kind, ("search.kind.schedule", "노트"))
        label = result.label
        if result.kind == "memo" and not label:
            label = self.tr("search.memo.untitled", "제목 없는 메모")
        preview = result.preview or label
        row = SearchResultWidget(self.tr(label_key, label_fallback), label, preview, self.colors)
        row.setFixedHeight(SEARCH_ROW_HEIGHT)
        row.setCursor(Qt.PointingHandCursor)
        row.mousePressEvent = lambda _event, r=result: self.open_search_result(r)  # type: ignore[assignment]
        return row

    def open_search_result(self, result: SearchResult) -> None:
        """검색 결과 클릭 → `show_section(kind, target)`으로 이동합니다(H-D8).

        매핑: 노트/일정(``note``/``plan``) → week 섹션 + 날짜, 할 일(``task``) → tasks
        섹션 + task id, 메모(``memo``) → archive 섹션 + memo id. `result.target`은
        `search_logic`이 이미 그 섹션이 받는 모양으로 만들어 두므로 그대로 전달한다.
        """
        section_kind = {"note": "week", "plan": "week", "task": "tasks", "memo": "archive"}.get(result.kind, "week")
        self.show_section(section_kind, result.target)

    def icon_only_button(self, icon: str, handler) -> QPushButton:
        """아이콘만 있는 버튼을 만듭니다."""
        c = self.colors
        button = QPushButton()
        labels = {
            "chevron_left": ("common.previous", "이전"),
            "chevron_right": ("common.next", "다음"),
            "close": ("common.close", "닫기"),
        }
        key, fallback = labels[icon]
        label = self.tr(key, fallback)
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setCursor(Qt.PointingHandCursor)
        button.setIcon(QIcon(stroke_icon(icon, c["muted"], 16, 2.0)))
        button.setIconSize(QSize(16, 16))
        button.setFixedSize(28, 28)
        button.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-radius: {corner(7)}px; }}"
            f"QPushButton:hover {{ background: {c['panel2']}; }}"
            f"QPushButton:focus {{ border: 1px solid {c['accent']}; }}"
        )
        button.clicked.connect(handler)
        return button

    def build_side_panel(self) -> QFrame:
        """주간 한눈에 보기 또는 선택한 할 일 상세를 담는 우측 패널 컨테이너를 만든다.

        내용과 표시 여부는 build_ui()가 이어서 호출하는 refresh_events() ->
        refresh_side_panel()이 정한다. 할 일은 항목을 선택한 동안만 패널을 보인다."""
        c = self.colors
        panel = QFrame()
        self.side_panel = panel
        panel.setObjectName("detailSide")
        panel.setFixedWidth(216)
        panel.setStyleSheet(
            f"QFrame#detailSide {{ background: {c['bg']}; border: none; border-left: 1px solid {c['border_soft']}; "
            f"border-top-right-radius: {corner(self.radius)}px; border-bottom-right-radius: {corner(self.radius)}px; }}"
        )
        self.side_panel_layout = QVBoxLayout(panel)
        self.side_panel_layout.setContentsMargins(14, 18, 14, 14)
        self.side_panel_layout.setSpacing(14)
        return panel

    @_uses_plan_index
    def refresh_side_panel(self) -> None:
        """우측 패널을 주간 한눈에 보기 또는 선택한 할 일 상세로 다시 그리고 표시 여부를 맞춘다."""
        if not hasattr(self, "side_panel_layout"):
            return
        # 지우는 위젯의 포커스 해제가 편집 커밋→tasks 알림→재구성으로 중첩 호출될 수 있다.
        # 중첩 호출은 한 번으로 모아 바깥 재구성 뒤에 다시 그려 위젯이 이중으로 쌓이지 않게 한다.
        if getattr(self, "_side_panel_refreshing", False):
            self._side_panel_refresh_pending = True
            return
        self._side_panel_refreshing = True
        try:
            while True:
                self._side_panel_refresh_pending = False
                clear_layout(self.side_panel_layout)
                self.mini_calendar = None
                if self.section == "week":
                    self.build_glance_panel(self.side_panel_layout)
                elif self.section == "tasks" and self.selected_task is not None:
                    self.build_task_detail_panel(self.side_panel_layout)
                if not self._side_panel_refresh_pending:
                    break
        finally:
            self._side_panel_refreshing = False
        # 상세 빌드가 삭제된 할 일을 발견하면 선택을 비우므로 빌드 뒤에 판정한다.
        shown = self.section == "week" or self.selected_task is not None
        self.side_panel.setVisible(shown)
        self.apply_main_frame_corners(not shown)

    def build_glance_panel(self, layout: QVBoxLayout) -> None:
        """"한눈에 보기" 패널 내용(미니 달력/다가오는 일정/요약 카드)을 채웁니다."""
        c = self.colors
        glance = QLabel(self.tr("detail.quick_glance", "한눈에 보기"))
        glance.setObjectName("glanceTitle")
        glance.setFont(app_font(14, QFont.Bold))
        layout.addWidget(glance)

        self.mini_calendar = MiniCalendar(self)
        layout.addWidget(self.mini_calendar)

        upcoming_head = QHBoxLayout()
        upcoming_label = QLabel(self.tr("detail.upcoming", "다가오는 일정"))
        upcoming_label.setFont(app_font(9, QFont.Bold))
        upcoming_label.setStyleSheet(f"color: {c['muted2']};")
        self.upcoming_badge = QLabel("")
        self.upcoming_badge.setFont(app_font(7, QFont.Bold))
        self.upcoming_badge.setStyleSheet(
            f"QLabel {{ background: {c['panel2']}; color: {c['muted']}; border-radius: {corner(5)}px; padding: 2px 7px; }}"
        )
        upcoming_head.addWidget(upcoming_label)
        upcoming_head.addStretch()
        upcoming_head.addWidget(self.upcoming_badge)
        layout.addLayout(upcoming_head)

        self.upcoming_box = QVBoxLayout()
        self.upcoming_box.setSpacing(12)
        self.upcoming_box.setAlignment(Qt.AlignTop)
        layout.addLayout(self.upcoming_box)
        self.refresh_upcoming()

        layout.addStretch()
        layout.addWidget(self.build_trend_card())
        count = self.view_event_count()
        self.trend_value.setText(self.tr("detail.trend.count", "{count}건", count=count))

    def build_trend_card(self) -> QFrame:
        """요약 통계 카드를 구성합니다."""
        c = self.colors
        card = QFrame()
        card.setObjectName("glanceSummary")
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        card.setStyleSheet(
            f"QFrame#glanceSummary {{ background: transparent; border: none; border-top: 1px solid {c['border_soft']}; }}"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(7)
        title = QLabel(self.tr("detail.trend.label", "표시 중 일정"))
        title.setFont(app_font(9))
        title.setStyleSheet(f"color: {c['muted2']};")
        head.addWidget(title)
        head.addStretch()
        self.trend_value = QLabel("")
        self.trend_value.setFont(app_font(11, QFont.Bold))
        self.trend_value.setStyleSheet(f"color: {c['text']};")
        self.trend_caption = QLabel(self.tr("detail.trend.caption", "현재 보기 기준 시간 일정 수입니다."))
        self.trend_caption.setWordWrap(True)
        self.trend_caption.setFont(app_font(8))
        self.trend_caption.setStyleSheet(f"color: {c['muted2']};")
        head.addWidget(self.trend_value)
        layout.addLayout(head)
        layout.addWidget(self.trend_caption)
        return card

    # 새로고침
    @_uses_plan_index
    def refresh_events(self) -> None:
        """현재 뷰의 일정 표시를 다시 그립니다."""
        self.compute_days()
        self.compute_lanes()
        if self.section == "today":
            self.refresh_today_view()
        if self.section == "tasks":
            self.refresh_tasks_view()
        if hasattr(self, "day_header"):
            self.day_header.update()
        if hasattr(self, "all_day_layout"):
            self.refresh_all_day_row()
        if hasattr(self, "grid"):
            self.refresh_grid_blocks()
        # 우측 패널은 한눈에 보기와 작업 상세 상태를 이 경로에서만 다시 그린다.
        self.refresh_side_panel()

    def refresh_grid_blocks(self) -> None:
        """시간대 그리드의 일정 블록들을 다시 그립니다."""
        self.grid.clear_blocks()
        for day in self.days:
            for plan, start_dt, end_dt in self.timed_plans_for_day(day):
                self.grid.add_block(plan, start_dt, end_dt)
        self.grid.position_blocks()

    def refresh_all_day_row(self) -> None:
        """종일 일정 표시 행을 다시 그립니다."""
        clear_layout(self.all_day_layout)
        seen: set[str] = set()
        chips: list[dict] = []
        for day in self.days:
            for plan in self.all_day_plans_for_day(day):
                key = str(plan.get("id", ""))
                if key in seen:
                    continue
                seen.add(key)
                chips.append(plan)
        if not chips:
            self.all_day_row.setVisible(False)
            return
        self.all_day_row.setVisible(True)
        label = QLabel(self.tr("plan.all_day", "종일"))
        label.setFont(app_font(7, QFont.Bold))
        label.setStyleSheet(f"color: {self.colors['muted2']};")
        self.all_day_layout.addWidget(label)
        for plan in chips[:6]:
            self.all_day_layout.addWidget(self.make_all_day_chip(plan))
        self.all_day_layout.addStretch()

    def make_all_day_chip(self, plan: dict) -> QPushButton:
        """종일 일정 칩(chip) 위젯을 만듭니다."""
        c = self.colors
        red, green, blue = _hex_to_rgb(plan.get("color", c["accent"]))
        chip = QPushButton(plan.get("title", "") or self.tr("detail.untitled", "(제목 없음)"))
        chip.setCursor(Qt.PointingHandCursor)
        chip.setFixedHeight(24)
        chip.setStyleSheet(
            f"QPushButton {{ background: rgba({red},{green},{blue},0.18); color: {c['text']}; "
            f"border: none; border-left: 3px solid rgb({red},{green},{blue}); border-radius: {corner(6)}px; "
            "padding: 2px 10px; font-weight: 600; }}"
        )
        start_day = (_parse_dt(plan.get("start", "")) or datetime.now()).date()
        chip.clicked.connect(lambda _checked=False, p=plan, d=start_day: self.edit_plan(p, d))
        return chip

    def refresh_upcoming(self) -> None:
        """다가오는 일정 목록을 다시 그립니다."""
        if not hasattr(self, "upcoming_box"):
            return
        clear_layout(self.upcoming_box)
        rows = self.upcoming_plans()
        if hasattr(self, "upcoming_badge"):
            self.upcoming_badge.setText(self.tr("detail.upcoming.count", "{count}건", count=len(rows)))
        if not rows:
            empty = QLabel(self.tr("detail.upcoming.empty", "예정된 일정이 없습니다."))
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {self.colors['muted2']};")
            self.upcoming_box.addWidget(empty)
            return
        for plan, start_dt in rows:
            self.upcoming_box.addWidget(self.make_upcoming_row(plan, start_dt))

    def make_upcoming_row(self, plan: dict, start_dt: datetime) -> QWidget:
        """다가오는 일정 목록의 한 줄 위젯을 만듭니다."""
        c = self.colors
        red, green, blue = _hex_to_rgb(plan.get("color", c["accent"]))
        row = QWidget()
        row.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        row.setCursor(Qt.PointingHandCursor)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        dot = QLabel()
        dot.setFixedSize(7, 7)
        dot.setStyleSheet(f"background: rgb({red},{green},{blue}); border-radius: 3px;")
        wrapper = QVBoxLayout()
        wrapper.setContentsMargins(0, 4, 0, 0)
        wrapper.addWidget(dot)
        wrapper.addStretch()
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(1)
        title_text = plan.get("title", "") or self.tr("detail.untitled", "(제목 없음)")
        title = ElidedLabel(title_text)
        title.setFont(app_font(10, QFont.Bold))
        title.setStyleSheet(f"color: {c['text_soft']}; background: transparent;")
        when = QLabel(self.upcoming_when_text(start_dt, plan.get("kind") == "long"))
        when.setFont(app_font(8))
        when.setStyleSheet(f"color: {c['muted2']}; background: transparent;")
        texts.addWidget(title)
        texts.addWidget(when)
        texts.setAlignment(Qt.AlignTop)
        layout.addLayout(wrapper)
        layout.addLayout(texts, 1)
        row.setToolTip(f"{title_text}\n{when.text()}")
        start_day = start_dt.date()
        row.mousePressEvent = lambda _event, p=plan, d=start_day: self.edit_plan(p, d)  # type: ignore[assignment]
        return row

    def upcoming_when_text(self, start_dt: datetime, all_day: bool) -> str:
        """다가오는 일정의 상대적 시점 문자열을 만듭니다."""
        day = start_dt.date()
        today = date.today()
        if day == today:
            day_text = self.tr("detail.when.today", "오늘")
        elif day == today + timedelta(days=1):
            day_text = self.tr("detail.when.tomorrow", "내일")
        else:
            day_text = self.tr("detail.when.date", "{month:02}.{day:02}", month=day.month, day=day.day)
        if all_day:
            return day_text
        return self.tr("detail.when.format", "{day} · {time}", day=day_text, time=f"{start_dt:%H:%M}")
