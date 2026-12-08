"""앱 소유 시간 상태를 표시하고 조작하는 단일 시계 도구 창."""

from __future__ import annotations

from PySide6.QtCore import QLocale, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from chronofox.clock.timer import AppTimerStateMixin, ClockTimerMixin
from chronofox.ui.app_corners import corner
from chronofox.ui.app_i18n import TrMixin
from chronofox.ui.app_theme import contrast_text_color, resolve_theme
from chronofox.ui.app_ui import app_font, clamp_window_position, geometry_string, parse_geometry
from chronofox.ui.app_widgets import RoundedWindow


class ClockReadout(QLabel):
    """Keep the entire time visible when the preferred font or hour count is wide."""

    def __init__(self, point_size: int) -> None:
        super().__init__()
        self._preferred_font = app_font(point_size, QFont.Bold)
        self._shape = ""
        self.setFont(self._preferred_font)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text: str) -> None:
        if self.text() == text:
            return
        super().setText(text)
        shape = "".join("0" if character.isdecimal() else character for character in text)
        if self._shape != shape:
            self._shape = shape
            self._fit_font()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_font()

    def _fit_font(self) -> None:
        if not self._shape or self.contentsRect().width() <= 0:
            return
        width = self.contentsRect().width()
        font = QFont(self._preferred_font)
        digit_count = self._shape.count("0")
        punctuation = self._shape.replace("0", "")
        for size in range(font.pointSize(), 0, -1):
            font.setPointSize(size)
            metrics = QFontMetrics(font)
            # Reserve space for the widest digit so ticking does not change the font size.
            widest_digit = max(metrics.horizontalAdvance(digit) for digit in "0123456789")
            if digit_count * widest_digit + metrics.horizontalAdvance(punctuation) <= width:
                break
        if font != self.font():
            self.setFont(font)


class ClockToolsWindow(TrMixin, ClockTimerMixin, AppTimerStateMixin, RoundedWindow):
    TAB_KEYS = ("timer", "stopwatch", "clock")

    def __init__(self, app):
        self.app = app
        super().__init__(resolve_theme(app.store))
        self.setWindowIcon(app.icon)
        self.setMinimumSize(340, 280)
        self.resize(380, 320)
        self._input_duration = None
        self.display_timer = QTimer(self)
        self.display_timer.setInterval(200)
        self.display_timer.timeout.connect(self.refresh_display)
        self.build_ui()
        self.select_tab(app.store.get("clock_tools_tab", "timer"))
        geometry = app.store.get("clock_tools_geometry", "380x320+160+160")
        w, h, x, y = parse_geometry(geometry, (380, 320, 160, 160))
        self.resize(max(w, 340), max(h, 280))
        screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        available = screen.availableGeometry()
        self.resize(min(self.width(), available.width() - 16), min(self.height(), available.height() - 16))
        self.move(*clamp_window_position(self.width(), self.height(), x, y, available))

    def build_ui(self):
        self._input_duration = None
        self._appearance = (self.app.store.get("language", "ko"), resolve_theme(self.app.store))
        self._date_locale = QLocale(self._tr_language())
        self.setWindowTitle(self.tr("clock.tools.title", "시계 도구"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 12)
        layout.setSpacing(7)
        top = QHBoxLayout()
        top.setSpacing(9)
        title = QLabel(self.tr("clock.tools.title", "시계 도구"))
        title.setFont(app_font(12, QFont.Bold))
        top.addWidget(title)
        top.addStretch()
        self.topmost = QCheckBox(self.tr("clock.tools.topmost", "항상 위"))
        self.topmost.toggled.connect(self.set_topmost)
        top.addWidget(self.topmost)
        close = QPushButton("×")
        close.setObjectName("clockClose")
        close.setAccessibleName(self.tr("common.close", "닫기"))
        close.setFixedSize(28, 28)
        close.clicked.connect(self.close)
        top.addWidget(close)
        layout.addLayout(top)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.addTab(self.build_timer(), self.tr("clock.tab.timer", "타이머"))
        self.tabs.addTab(self.build_stopwatch(), self.tr("clock.tab.stopwatch", "스톱워치"))
        self.tabs.addTab(self.build_clock(), self.tr("clock.tab.time", "시간"))
        self.tabs.currentChanged.connect(self.remember_tab)
        layout.addWidget(self.tabs)
        self.setStyleSheet(self.tools_style())
        self.refresh_display()

    def build_timer(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        split = QHBoxLayout()
        split.setSpacing(8)
        layout.addLayout(split, 1)

        readout = QFrame()
        readout.setObjectName("clockTimerReadout")
        readout_layout = QVBoxLayout(readout)
        readout_layout.setContentsMargins(10, 10, 10, 12)
        readout_layout.setSpacing(6)
        time_left = QLabel(self.tr("clock.tools.time_left", "남은 시간"))
        time_left.setObjectName("clockFaceCaption")
        time_left.setAlignment(Qt.AlignCenter)
        self.timer_label = ClockReadout(19)
        self.timer_progress = QProgressBar()
        self.timer_progress.setObjectName("clockTimerProgress")
        self.timer_progress.setAccessibleName(self.tr("clock.tools.timer_progress", "타이머 진행률"))
        self.timer_progress.setTextVisible(False)
        self.timer_progress.setFixedHeight(4)
        readout_layout.addStretch()
        readout_layout.addWidget(time_left)
        readout_layout.addWidget(self.timer_label)
        readout_layout.addSpacing(5)
        readout_layout.addWidget(self.timer_progress)
        readout_layout.addStretch()
        split.addWidget(readout, 5)

        settings = QFrame()
        settings.setObjectName("clockTimerSettings")
        settings_layout = QVBoxLayout(settings)
        settings_layout.setContentsMargins(8, 9, 8, 9)
        settings_layout.setSpacing(6)
        title = QLabel(self.tr("clock.tools.duration", "시간 설정"))
        title.setFont(app_font(9, QFont.DemiBold))
        settings_layout.addStretch()
        settings_layout.addWidget(title)
        inputs = QHBoxLayout()
        inputs.setSpacing(4)
        self.timer_hours, self.timer_minutes, self.timer_seconds = QSpinBox(), QSpinBox(), QSpinBox()
        for spin, maximum, key, unit in zip(self.timer_inputs, (99, 59, 59),
                                          ("hours", "minutes", "seconds"), ("시간", "분", "초"), strict=True):
            spin.setRange(0, maximum)
            spin.setButtonSymbols(QSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            spin.setFixedHeight(28)
            spin.setFont(app_font(11, QFont.DemiBold))
            unit_label = QLabel(self.tr(f"clock.unit.{key}", unit))
            unit_label.setObjectName("clockInputUnit")
            unit_label.setAlignment(Qt.AlignCenter)
            spin.setAccessibleName(unit_label.text())
            spin.valueChanged.connect(self.on_input_changed)
            field = QVBoxLayout()
            field.setSpacing(2)
            field.addWidget(spin)
            field.addWidget(unit_label)
            inputs.addLayout(field, 1)
        settings_layout.addLayout(inputs)
        presets = QHBoxLayout()
        presets.setSpacing(4)
        self.preset_buttons = []
        for minutes in (5, 10, 25):
            button = QPushButton(self.tr("clock.tools.preset", "{minutes}분", minutes=minutes))
            button.setObjectName("clockPreset")
            button.setFixedHeight(25)
            button.clicked.connect(lambda _checked=False, value=minutes: self.set_timer_preset(value))
            presets.addWidget(button)
            self.preset_buttons.append(button)
        settings_layout.addLayout(presets)
        settings_layout.addStretch()
        split.addWidget(settings, 6)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.timer_cancel_button = QPushButton(self.tr("clock.action.cancel", "취소"))
        self.timer_cancel_button.clicked.connect(self.reset_timer)
        self.timer_start_button = QPushButton()
        self.timer_start_button.setObjectName("clockPrimary")
        self.timer_start_button.clicked.connect(self.toggle_timer)
        for button, stretch in ((self.timer_cancel_button, 5), (self.timer_start_button, 6)):
            button.setFixedHeight(34)
            controls.addWidget(button, stretch)
        layout.addLayout(controls)
        return page

    @property
    def timer_inputs(self):
        return self.timer_hours, self.timer_minutes, self.timer_seconds

    def build_stopwatch(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)
        face = QFrame()
        face.setObjectName("clockStopwatchFace")
        face_layout = QVBoxLayout(face)
        face_layout.setContentsMargins(8, 10, 8, 10)
        face_layout.setSpacing(5)
        self.stopwatch_status = QLabel()
        self.stopwatch_status.setObjectName("clockFaceCaption")
        self.stopwatch_status.setAlignment(Qt.AlignCenter)
        self.stopwatch_label = ClockReadout(30)
        face_layout.addStretch()
        face_layout.addWidget(self.stopwatch_status)
        face_layout.addWidget(self.stopwatch_label)
        face_layout.addStretch()
        layout.addWidget(face, 1)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        reset = QPushButton(self.tr("clock.action.reset", "초기화"))
        reset.clicked.connect(self.reset_stopwatch)
        self.stopwatch_start_button = QPushButton()
        self.stopwatch_start_button.setObjectName("clockPrimary")
        self.stopwatch_start_button.clicked.connect(self.toggle_stopwatch)
        controls.addStretch()
        for button in (self.stopwatch_start_button, reset):
            button.setFixedSize(108, 34)
            controls.addWidget(button)
        controls.addStretch()
        layout.addLayout(controls)
        return page

    def build_clock(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 8)
        layout.setSpacing(7)
        self.clock_label = ClockReadout(38)
        rule = QFrame()
        rule.setObjectName("clockTimeRule")
        rule.setFixedSize(32, 3)
        self.date_label = QLabel()
        self.date_label.setObjectName("clockDate")
        self.date_label.setFont(app_font(11, QFont.DemiBold))
        layout.addStretch()
        layout.addWidget(self.clock_label)
        layout.addWidget(rule, 0, Qt.AlignHCenter)
        layout.addWidget(self.date_label, 0, Qt.AlignHCenter)
        layout.addStretch()
        return page

    def tools_style(self):
        c = self.colors
        on_accent = contrast_text_color(QColor(c["accent"]).getRgb()[:3])
        return (
            f"QLabel, QCheckBox {{ color: {c['text']}; background: transparent; }}"
            "QCheckBox { spacing: 5px; }"
            f"QCheckBox::indicator {{ width: 11px; height: 11px; border: 1px solid {c['muted']}; "
            f"border-radius: {corner(3)}px; background: {c['panel']}; }}"
            f"QCheckBox::indicator:checked {{ border-color: {c['accent']}; background: {c['accent']}; }}"
            f"QCheckBox:focus::indicator {{ border-color: {c['accent']}; }}"
            f"QLabel#clockFaceCaption, QLabel#clockInputUnit {{ color: {c['muted']}; }}"
            f"QLabel#clockDate {{ background: {c['panel2']}; border-radius: {corner(10)}px; padding: 4px 12px; }}"
            "QTabWidget::pane { border: none; background: transparent; }"
            f"QTabBar::tab {{ color: {c['muted']}; border: 1px solid transparent; border-radius: {corner(7)}px; "
            "padding: 5px 12px; margin-right: 3px; font-weight: 600; }"
            f"QTabBar::tab:selected {{ background: {c['selected_bg']}; color: {c['selected_text']}; "
            f"border-color: {c['selected_border']}; }}"
            f"QFrame#clockTimerReadout, QFrame#clockStopwatchFace {{ background: {c['selected_bg']}; "
            f"border: 1px solid {c['border']}; border-radius: {corner(10)}px; }}"
            f"QFrame#clockTimerSettings {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: {corner(10)}px; }}"
            f"QFrame#clockTimeRule, QProgressBar::chunk {{ background: {c['accent']}; border-radius: {corner(2)}px; }}"
            f"QProgressBar {{ background: {c['border']}; border: none; border-radius: {corner(2)}px; }}"
            f"QSpinBox {{ background: {c['input_bg']}; color: {c['text']}; border: 1px solid {c['input_border']}; "
            f"border-radius: {corner(6)}px; padding: 0 2px; }}"
            "QSpinBox::up-button, QSpinBox::down-button { width: 0; height: 0; }"
            f"QPushButton {{ background: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(7)}px; padding: 0 8px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {c['button_hover']}; }}"
            f"QPushButton#clockPreset {{ padding: 0 3px; background: {c['panel2']}; }}"
            f"QPushButton#clockClose {{ background: transparent; color: {c['muted']}; font-size: 19px; padding: 0; }}"
            f"QPushButton#clockClose:hover, QPushButton#clockPreset:hover {{ background: {c['button_hover']}; }}"
            f"QPushButton#clockPrimary {{ background: {c['accent']}; color: {on_accent}; border-color: {c['accent']}; }}"
            f"QPushButton#clockPrimary:hover {{ border-color: {on_accent}; }}"
            f"QPushButton:disabled, QPushButton#clockPrimary:disabled, QSpinBox:disabled {{ "
            f"background: {c['panel2']}; color: {c['muted']}; border-color: {c['border']}; }}"
            f"QPushButton:focus, QSpinBox:focus, QTabBar::tab:focus {{ border-color: {c['accent']}; }}"
            f"QPushButton#clockPrimary:focus {{ border-color: {on_accent}; }}"
        )

    @property
    def current_tab(self):
        return self.TAB_KEYS[self.tabs.currentIndex()]

    def select_tab(self, key):
        self.tabs.setCurrentIndex(self.TAB_KEYS.index(key) if key in self.TAB_KEYS else 0)
        self.remember_tab()

    def remember_tab(self, *_args):
        self.app.store.set("clock_tools_tab", self.current_tab, notify_topic=None)

    def set_topmost(self, checked):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, checked)
        self.show()

    def on_input_changed(self, *_args):
        if hasattr(self, "timer_start_button") and not self.timer_running and not self.timer_remaining_before_pause_ms:
            self.app.timer_requested_ms = self.timer_input_milliseconds()
            self.refresh_timer_from_inputs()
            self.refresh_display()

    def set_timer_preset(self, minutes):
        if self.timer_running or self.timer_remaining_before_pause_ms:
            return
        self.set_input_duration(minutes * 60_000)
        self.on_input_changed()

    def set_input_duration(self, duration):
        seconds = max(0, int(duration)) // 1000
        for spin, value in zip(self.timer_inputs, (seconds // 3600, seconds // 60 % 60, seconds % 60), strict=True):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._input_duration = duration

    def toggle_timer(self):
        self.pause_timer() if self.timer_running else self.start_timer()

    def start_timer(self):
        if not self.timer_running and not self.timer_remaining_before_pause_ms:
            self.app.timer_requested_ms = self.timer_input_milliseconds()
        super().start_timer()
        self.refresh_display()

    def pause_timer(self):
        # 완료 직후 UI가 앱의 다음 tick보다 먼저 상태를 멈춰 발화를 삼키지 않는다.
        if self.timer_running and self.current_timer_remaining_ms() == 0:
            self.app.check_background_timer()
        super().pause_timer()
        self.refresh_display()

    def reset_timer(self):
        super().reset_timer()
        self.refresh_display()

    def toggle_stopwatch(self):
        super().toggle_stopwatch()
        self.refresh_display()

    def reset_stopwatch(self):
        super().reset_stopwatch()
        self.refresh_display()

    def refresh_display(self):
        duration = getattr(self.app, "timer_requested_ms", self.app.timer_total_duration)
        if duration != self._input_duration:
            self.set_input_duration(duration)
        running = self.timer_running
        paused = not running and self.timer_remaining_before_pause_ms > 0
        remaining = self.current_timer_remaining_ms()
        self.timer_label.setText(self.format_milliseconds(remaining))
        # The domain replaces total_duration_ms with the remaining interval on resume.
        progress = round(100 * (1 - remaining / duration)) if duration else 0
        self.timer_progress.setValue(max(0, min(100, progress)))
        key, fallback = ("pause", "일시정지") if running else (("resume", "계속") if paused else
                         (("restart", "다시 시작") if duration > 0 and remaining == 0 else ("start", "시작")))
        self.timer_start_button.setText(self.tr(f"clock.action.{key}", fallback))
        self.timer_start_button.setEnabled(running or paused or self.timer_input_milliseconds() > 0)
        for widget in (*self.timer_inputs, *self.preset_buttons):
            widget.setEnabled(not running and not paused)
        elapsed = self.current_stopwatch_elapsed()
        self.stopwatch_label.setText(self.format_stopwatch(elapsed))
        running = self.stopwatch_running
        if running:
            status = self.tr("clock.tools.stopwatch_running", "계측 중")
            action = self.tr("clock.action.pause", "일시정지")
        elif elapsed > 0:
            status = self.tr("clock.tools.stopwatch_paused", "일시정지")
            action = self.tr("clock.action.resume", "계속")
        else:
            status = self.tr("clock.tools.stopwatch_ready", "대기 중")
            action = self.tr("clock.action.start", "시작")
        self.stopwatch_status.setText(status)
        self.stopwatch_start_button.setText(action)
        now = self.app.current_clock_datetime()
        self.clock_label.setText(now.strftime("%H:%M:%S"))
        weekday = self._date_locale.standaloneDayName(now.isoweekday(), QLocale.LongFormat)
        self.date_label.setText(f"{weekday} · {now:%Y.%m.%d}")

    def showEvent(self, event):
        super().showEvent(event)
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        available = screen.availableGeometry()
        self.resize(min(self.width(), available.width() - 16), min(self.height(), available.height() - 16))
        self.move(*clamp_window_position(self.width(), self.height(), self.x(), self.y(), available))
        if self._appearance != (self.app.store.get("language", "ko"), resolve_theme(self.app.store)):
            self.apply_theme()
        self.refresh_display()
        self.display_timer.start()

    def apply_theme(self):
        selected = self.current_tab
        topmost = self.topmost.isChecked()
        self.colors.update(resolve_theme(self.app.store))
        old = QWidget()
        old.setLayout(self.layout())
        old.deleteLater()
        self.build_ui()
        self.select_tab(selected)
        self.topmost.blockSignals(True)
        self.topmost.setChecked(topmost)
        self.topmost.blockSignals(False)
        self.update()

    def apply_language(self):
        self.apply_theme()

    def hideEvent(self, event):
        self.display_timer.stop()
        self.app.store.set("clock_tools_geometry", geometry_string(self), notify_topic=None)
        super().hideEvent(event)

    def closeEvent(self, event):
        if self.app.force_quit:
            super().closeEvent(event)
        else:
            self.hide()
            event.ignore()
