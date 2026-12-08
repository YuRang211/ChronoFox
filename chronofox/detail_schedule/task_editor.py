"""허브 할 일 섹션의 비모달 추가·수정 창.

독립 목록 창의 수명주기를 재사용하지 않고 ``TaskService``에 직접 저장한다. 따라서
허브를 열었다는 이유만으로 숨은 QWidget이나 날짜 변경 콜백이 생기지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, QDateTime, Qt, QTime
from PySide6.QtGui import QCursor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDateTimeEdit,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from chronofox.core.app_constants import APP_NAME
from chronofox.core.task_logic import recurrence_available_on
from chronofox.core.todo_logic import TASK_PERIOD_CHOICES
from chronofox.ui.app_corners import corner
from chronofox.ui.app_i18n import TrMixin
from chronofox.ui.app_theme import DANGER_COLOR
from chronofox.ui.app_ui import app_font, clear_layout
from chronofox.ui.app_widgets import ArrowComboBox, IconButton, RoundedWindow, Switch

if TYPE_CHECKING:
    from .window import DetailScheduleWindow


def confirm_recurrence_change(owner, count: int) -> bool:
    return QMessageBox.question(
        owner,
        owner.tr("todo.recurrence.change.title", "반복 규칙 변경"),
        owner.tr("todo.recurrence.change.message", "새 규칙에 맞지 않는 회차 {n}개를 개별 할 일로 보존합니다. 변경할까요?", n=count),
        QMessageBox.Yes | QMessageBox.No,
        QMessageBox.No,
    ) == QMessageBox.Yes


class TaskNotesEdit(QTextEdit):
    """포커스를 잃을 때만 메모를 커밋해 입력 중 목록 재구성을 막는다."""

    def __init__(self, initial: str, on_commit) -> None:
        super().__init__(initial)
        self._on_commit = on_commit
        self._committed = initial

    def focusOutEvent(self, event) -> None:
        text = self.toPlainText()
        if text != self._committed:
            previous, self._committed = self._committed, text
            if self._on_commit(text) is False:
                self._committed = previous
        super().focusOutEvent(event)


@dataclass(frozen=True, slots=True)
class TaskFormDraft:
    """테마·언어 갱신 중 보존할 미저장 편집값."""

    text: str
    period: str
    list_name: str
    important: bool
    my_day: bool
    due_enabled: bool
    due_date: QDate
    reminder_enabled: bool
    reminder_datetime: QDateTime
    notes: str
    repeat_enabled: bool
    start_date: QDate
    start_enabled: bool = True


class TaskEditorWindow(TrMixin, RoundedWindow):
    """할 일을 추가하거나 수정하는 허브 소유 비모달 창."""

    def __init__(self, owner: DetailScheduleWindow, edit_task: dict | None = None) -> None:
        super().__init__(owner.app.dialog_colors())
        self.owner = owner
        self.app = owner.app
        self.edit_task = edit_task
        selected = getattr(owner, "selected_task", None)
        self._return_task_id = selected["id"] if selected and edit_task and selected.get("series_id") == edit_task["id"] else None
        self.setWindowTitle(self.window_title_text())
        self.setWindowIcon(self.app.icon)
        anchor = owner.geometry()
        self.setGeometry(anchor.x() + 36, anchor.y() + 72, 360, 350)
        self.build_ui()
        self._initial_form = self.form_draft() if edit_task else None

    def window_title_text(self) -> str:
        key = "todo.editor.title.edit" if self.edit_task else "todo.editor.title.add"
        fallback = f"{{app}} 해야 할 일 {'수정' if self.edit_task else '추가'}"
        return self.tr(key, fallback, app=self.tr("app.name", APP_NAME))

    def build_ui(self) -> None:
        c = self.colors
        existing = self.layout()
        if existing is None:
            layout = QVBoxLayout(self)
        else:
            clear_layout(existing)
            layout = existing
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title_key = "todo.editor.heading.edit" if self.edit_task else "todo.editor.heading.add"
        title_fallback = "해야 할 일 수정" if self.edit_task else "해야 할 일 추가"
        self.header_title = QLabel(self.tr(title_key, title_fallback))
        self.header_title.setFont(app_font(13, QFont.Bold))
        close = IconButton("close", self.colors)
        close.setFixedSize(26, 24)
        close.clicked.connect(self.close)
        header.addWidget(self.header_title)
        header.addStretch()
        header.addWidget(close)

        self.text_input = QLineEdit()
        self.text_input.setPlaceholderText(self.tr("todo.editor.text.placeholder", "할 일 입력"))
        if self.edit_task:
            self.text_input.setText(str(self.edit_task.get("text", "")))
        self.text_input.returnPressed.connect(self.add_task)

        self.period_combo = ArrowComboBox(c)
        for key, label_key, fallback in TASK_PERIOD_CHOICES:
            self.period_combo.addItem(self.tr(label_key, fallback), key)
        initial_recurrence = (self.edit_task or {}).get("recurrence")
        initial_period = initial_recurrence.get("period") if initial_recurrence else "daily"
        self.period_combo.setCurrentIndex(max(0, self.period_combo.findData(initial_period)))
        self.period_combo.setStyleSheet(self.combo_style())

        self.list_input = QLineEdit()
        self.list_input.setPlaceholderText(self.tr("todo.list.label", "목록"))
        stored_list_id = (self.edit_task or {}).get("list_id")
        if stored_list_id:
            self.list_input.setText(self.display_list_name_for(str(stored_list_id)))

        self.important_check = QCheckBox(self.tr("todo.filter.important", "중요"))
        self.important_check.setChecked(bool(self.edit_task and self.edit_task.get("important")))
        self.my_day_check = QCheckBox(self.tr("todo.editor.myday", "나의 하루에 추가"))
        self.my_day_check.setChecked(bool(self.edit_task and self.edit_task.get("my_day_date") == date.today().isoformat()))

        repeat_row = QHBoxLayout()
        self.repeat_label = QLabel(self.tr("todo.editor.repeat", "반복"))
        self.repeat_switch = Switch(bool(initial_recurrence), c)
        self.repeat_switch.setAccessibleName(self.repeat_label.text())
        self.repeat_switch.toggled.connect(self._update_repeat_controls)
        repeat_row.addWidget(self.repeat_label)
        repeat_row.addStretch()
        repeat_row.addWidget(self.repeat_switch)

        self.start_row = QWidget()
        start_layout = QHBoxLayout(self.start_row)
        start_layout.setContentsMargins(0, 0, 0, 0)
        self.start_label = QCheckBox(self.tr("todo.editor.start_date", "시작일"))
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        self.start_date.setStyleSheet(self.date_style())
        start_value = recurrence_available_on(self.edit_task or {})
        initial_start_date = (
            QDate(start_value.year, start_value.month, start_value.day) if start_value else QDate.currentDate()
        )
        self.start_date.setDate(initial_start_date)
        self.start_label.setChecked(bool(start_value) or not initial_recurrence)
        self.start_date.setEnabled(self.start_label.isChecked())
        self.start_label.toggled.connect(self.start_date.setEnabled)
        start_layout.addWidget(self.start_label)
        start_layout.addWidget(self.start_date, 1)

        self.due_row = QWidget()
        due_row = QHBoxLayout(self.due_row)
        due_row.setContentsMargins(0, 0, 0, 0)
        self.due_check = QCheckBox(self.tr("todo.editor.due", "마감일"))
        self.due_date = QDateEdit()
        self.due_date.setCalendarPopup(True)
        self.due_date.setDisplayFormat("yyyy-MM-dd")
        self.due_date.setStyleSheet(self.date_style())
        due_value = self.edit_task.get("due") if self.edit_task else None
        if due_value:
            parsed = QDate.fromString(str(due_value), "yyyy-MM-dd")
            self.due_date.setDate(parsed if parsed.isValid() else QDate.currentDate())
            self.due_check.setChecked(True)
        else:
            self.due_date.setDate(QDate.currentDate())
        self.due_date.setEnabled(self.due_check.isChecked())
        self.due_check.toggled.connect(self.due_date.setEnabled)
        due_row.addWidget(self.due_check)
        due_row.addWidget(self.due_date, 1)

        self.reminder_row = QWidget()
        reminder_layout = QHBoxLayout(self.reminder_row)
        reminder_layout.setContentsMargins(0, 0, 0, 0)
        self.reminder_check = QCheckBox(self.tr("todo.editor.reminder", "알림"))
        self.reminder_check.setStyleSheet(self.checkbox_style())
        saved_reminder = QDateTime.fromString(str((self.edit_task or {}).get("remind_at") or ""), Qt.ISODate)
        self.reminder_datetime = QDateTimeEdit()
        self.reminder_datetime.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.reminder_datetime.setCalendarPopup(True)
        self.reminder_datetime.setStyleSheet(self.date_style())
        self.reminder_datetime.setAccessibleName(self.tr("todo.editor.reminder_datetime", "알림 날짜 및 시각"))
        default_reminder = QDateTime(self.due_date.date(), QTime(9, 0))
        self.reminder_datetime.setDateTime(saved_reminder if saved_reminder.isValid() else default_reminder)
        self.reminder_check.setChecked(saved_reminder.isValid())
        self.reminder_datetime.setEnabled(self.reminder_check.isChecked())
        self.reminder_check.toggled.connect(self.reminder_datetime.setEnabled)
        self.due_date.dateChanged.connect(self._suggest_reminder_date)
        reminder_layout.addWidget(self.reminder_check)
        reminder_layout.addWidget(self.reminder_datetime, 1)

        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText(self.tr("todo.editor.memo.placeholder", "메모"))
        if self.edit_task:
            self.notes_input.setText(str(self.edit_task.get("notes", "")))

        for line_edit in (self.text_input, self.list_input, self.notes_input):
            line_edit.setStyleSheet(self.input_style())
        for checkbox in (self.important_check, self.my_day_check, self.due_check):
            checkbox.setStyleSheet(self.checkbox_style())

        apply = QPushButton(self.tr("common.save", "저장") if self.edit_task else self.tr("common.add", "추가"))
        apply.setFixedHeight(34)
        apply.clicked.connect(self.add_task)
        apply.setStyleSheet(self.button_style())

        layout.addLayout(header)
        layout.addWidget(self.text_input)
        layout.addWidget(self.list_input)
        layout.addWidget(self.important_check)
        layout.addWidget(self.my_day_check)
        layout.addLayout(repeat_row)
        layout.addWidget(self.period_combo)
        layout.addWidget(self.start_row)
        layout.addWidget(self.due_row)
        layout.addWidget(self.reminder_row)
        layout.addWidget(self.notes_input)
        if self.edit_task:
            buttons = QHBoxLayout()
            delete = QPushButton(self.tr("common.delete", "삭제"))
            delete.setFixedHeight(34)
            delete.clicked.connect(self.delete_task)
            delete.setStyleSheet(self.delete_button_style())
            buttons.addWidget(delete)
            buttons.addWidget(apply)
            layout.addLayout(buttons)
        else:
            layout.addWidget(apply)
        self.setStyleSheet(f"QLabel {{ color: {c['text']}; }}")
        self._update_repeat_controls()
        self.text_input.setFocus()

    def _update_repeat_controls(self, _checked: bool | None = None) -> None:
        repeated = self.repeat_switch.checked
        self.period_combo.setVisible(repeated)
        self.start_row.setVisible(repeated)
        self.due_row.setVisible(not repeated)
        self.reminder_row.setVisible(not repeated)

    def _suggest_reminder_date(self, date: QDate) -> None:
        if not self.reminder_check.isChecked():
            self.reminder_datetime.setDate(date)

    def display_list_name_for(self, list_id: str) -> str:
        task_list = self.app.task_service.find_task_list(list_id)
        if task_list is not None:
            return str(task_list.get("name", ""))
        return self.tr("todo.list.unfiled", "미분류")

    def resolve_list_id(self, raw_name: str) -> str | None:
        name = raw_name.strip()
        if not name:
            return None
        for task_list in self.app.task_service.task_lists():
            if task_list.get("name") == name:
                list_id = task_list.get("id")
                return str(list_id) if list_id else None
        # 목록이 지워진 항목에 표시한 "미분류" 라벨은 새 목록 이름이 아니다.
        if name == self.tr("todo.list.unfiled", "미분류"):
            return None
        created = self.app.task_service.add_task_list(name)
        return str(created.get("id")) if created else None

    def _live_edit_task(self) -> dict:
        """편집기가 열린 동안 완료 토글로 교체됐을 수 있으므로 저장소의 현재 항목을 돌려줍니다."""
        task = self.edit_task or {}
        return self.app.task_service.find_task(str(task.get("id", ""))) or task

    def _resolve_recurrence(self, period: str | None) -> dict | None:
        if not period:
            return None
        if self.edit_task:
            existing = self._live_edit_task().get("recurrence")
            if existing and existing.get("period") == period:
                recurrence = dict(existing)
                if (self.start_date.date() != self._initial_form.start_date
                        or self.start_label.isChecked() != self._initial_form.start_enabled):
                    recurrence["start_date"] = (
                        self.start_date.date().toString("yyyy-MM-dd") if self.start_label.isChecked() else None
                    )
                    recurrence["anchor_day"] = self.start_date.date().day()
                return recurrence
        return {
            "period": period,
            "start_date": self.start_date.date().toString("yyyy-MM-dd") if self.start_label.isChecked() else None,
            "anchor_day": self.start_date.date().day(),
        }

    def add_task(self) -> None:
        try:
            self._save_form()
        except OSError:
            QToolTip.showText(QCursor.pos(), self.tr("todo.detail.save_failed", "할 일 변경을 저장할 수 없습니다."))

    def _save_form(self) -> None:
        text = self.text_input.text().strip()
        if not text:
            return
        draft = self.form_draft()
        initial = self._initial_form
        fields = {
            key: value
            for key, value, previous in (
                ("text", text, initial.text.strip() if initial else None),
                ("notes", draft.notes.strip(), initial.notes.strip() if initial else None),
                ("important", draft.important, initial.important if initial else None),
            )
            if initial is None or value != previous
        }
        if initial is None or draft.my_day != initial.my_day:
            fields["my_day_date"] = date.today().isoformat() if draft.my_day else None
        # Repeat controls leave the hidden legacy deadline untouched.
        if not draft.repeat_enabled:
            due = draft.due_date.toString("yyyy-MM-dd") if draft.due_enabled else None
            previous_due = initial.due_date.toString("yyyy-MM-dd") if initial and initial.due_enabled else None
            if initial is None or due != previous_due:
                fields["due"] = due
            if draft.reminder_enabled:
                if initial is None or not initial.reminder_enabled or draft.reminder_datetime != initial.reminder_datetime:
                    fields["remind_at"] = draft.reminder_datetime.toString(Qt.ISODate)
            elif initial is not None and initial.reminder_enabled:
                fields["remind_at"] = None
        period = draft.period if draft.repeat_enabled else None
        previous_period = initial.period if initial and initial.repeat_enabled else None
        if period != previous_period or (period and initial and (
            draft.start_date != initial.start_date or draft.start_enabled != initial.start_enabled
        )):
            fields["recurrence"] = self._resolve_recurrence(period)
        if self.edit_task and "recurrence" in fields:
            count = self.app.task_service.displaced_occurrence_count(str(self.edit_task.get("id", "")), fields["recurrence"])
            if count and not confirm_recurrence_change(self, count):
                return
        if initial is None or draft.list_name.strip() != initial.list_name.strip():
            fields["list_id"] = self.resolve_list_id(draft.list_name)
        if self.edit_task:
            task_id = str(self.edit_task.get("id", ""))
            updated = (
                self.app.task_service.update_task(task_id, **fields)
                if fields
                else self.app.task_service.find_task(task_id)
            )
            if updated is None:
                return
            if self._return_task_id:
                self.owner.selected_task = self.app.task_service.find_task(self._return_task_id)
            elif not updated.get("completed_at") and updated.get("recurrence") and recurrence_available_on(updated):
                self.owner.selected_task = self.app.task_service.find_task(
                    f"occurrence:{recurrence_available_on(updated)}:{updated['id']}"
                )
            else:
                self.owner.selected_task = updated
            self.owner.refresh_side_panel()
        else:
            created = self.app.task_service.add_task(**fields)
            if created is None:
                return
        self.close()

    def delete_task(self) -> None:
        if not self.edit_task:
            return
        task_id = str(self.edit_task.get("id", ""))
        self.owner.selected_task = None
        if self.app.task_service.delete_task(task_id):
            self.close()

    def form_draft(self) -> TaskFormDraft:
        return TaskFormDraft(
            text=self.text_input.text(),
            period=str(self.period_combo.currentData() or ""),
            list_name=self.list_input.text(),
            important=self.important_check.isChecked(),
            my_day=self.my_day_check.isChecked(),
            due_enabled=self.due_check.isChecked(),
            due_date=self.due_date.date(),
            reminder_enabled=self.reminder_check.isChecked(),
            reminder_datetime=self.reminder_datetime.dateTime(),
            notes=self.notes_input.text(),
            repeat_enabled=self.repeat_switch.checked,
            start_date=self.start_date.date(),
            start_enabled=self.start_label.isChecked(),
        )

    def restore_form_draft(self, draft: TaskFormDraft) -> None:
        self.text_input.setText(draft.text)
        self.period_combo.setCurrentIndex(max(0, self.period_combo.findData(draft.period)))
        self.list_input.setText(draft.list_name)
        self.important_check.setChecked(draft.important)
        self.my_day_check.setChecked(draft.my_day)
        self.due_check.setChecked(draft.due_enabled)
        self.due_date.setDate(draft.due_date)
        self.due_date.setEnabled(draft.due_enabled)
        self.reminder_check.setChecked(draft.reminder_enabled)
        self.reminder_datetime.setDateTime(draft.reminder_datetime)
        self.notes_input.setText(draft.notes)
        self.repeat_switch.checked = draft.repeat_enabled
        self.repeat_switch.update()
        self.start_date.setDate(draft.start_date)
        self.start_label.setChecked(draft.start_enabled)
        self._update_repeat_controls()

    def apply_theme(self) -> None:
        draft = self.form_draft() if hasattr(self, "text_input") else None
        self.colors.update(self.app.dialog_colors())
        self.build_ui()
        if draft is not None:
            self.restore_form_draft(draft)
        self.update()

    def apply_language(self) -> None:
        draft = self.form_draft() if hasattr(self, "text_input") else None
        self.setWindowTitle(self.window_title_text())
        self.build_ui()
        if draft is not None:
            self.restore_form_draft(draft)
        self.update()

    def input_style(self) -> str:
        c = self.colors
        return (
            f"QLineEdit {{ background: {c['panel2']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(8)}px; padding: 8px; }}"
        )

    def checkbox_style(self) -> str:
        return f"QCheckBox {{ color: {self.colors['text']}; spacing: 8px; padding: 7px; }}"

    def combo_style(self) -> str:
        c = self.colors
        return (
            f"QComboBox {{ background: {c['panel2']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(8)}px; padding: 7px 10px; }}"
            "QComboBox::drop-down { border: none; width: 22px; }"
            f"QAbstractItemView {{ background: {c['panel']}; color: {c['text']}; selection-background-color: {c['accent']}; }}"
        )

    def date_style(self) -> str:
        c = self.colors
        return (
            f"QDateTimeEdit {{ background: {c['panel2']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(8)}px; padding: 7px 10px; }}"
            "QDateTimeEdit::drop-down { border: none; width: 20px; }"
        )

    def plus_button_style(self) -> str:
        c = self.colors
        return (
            f"QPushButton {{ background: {c['panel2']}; color: {c['text']}; border: 1px solid {c['border']}; "
            f"border-radius: {corner(10)}px; font-size: 20px; font-weight: 700; padding-bottom: 2px; }}"
            f"QPushButton:hover {{ background: {c['border']}; }}"
        )

    def button_style(self) -> str:
        c = self.colors
        return (
            f"QPushButton {{ background: {c['panel2']}; color: {c['text']}; border: none; "
            f"border-radius: {corner(7)}px; padding: 7px 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {c['border']}; }}"
        )

    def delete_button_style(self) -> str:
        c = self.colors
        return (
            f"QPushButton {{ background: {c['panel2']}; color: {DANGER_COLOR}; border: none; "
            f"border-radius: {corner(7)}px; padding: 7px 12px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {DANGER_COLOR}; color: white; }}"
        )

    def closeEvent(self, event) -> None:
        if getattr(self.owner, "task_editor_window", None) is self:
            self.owner.task_editor_window = None
        super().closeEvent(event)
