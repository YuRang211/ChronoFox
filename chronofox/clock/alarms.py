"""ClockWindow의 알람 CRUD·발화·스누즈·알림음 재생을 담당하는 ClockAlarmMixin."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QDialog, QListWidgetItem, QMessageBox

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except ImportError:
    QAudioOutput = None
    QMediaPlayer = None

from chronofox.core import clock_domain
from chronofox.core.app_constants import APP_NAME

from .alarm_dialog import AlarmEditorDialog
from .alarm_row import AlarmRow


class ClockAlarmMixin:
    """Alarm persistence, triggering, and notification behavior."""

    def current_clock_datetime(self) -> datetime:
        """테스트에서 주입 가능한 현재 시각을 반환합니다."""
        return datetime.now()

    AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
    WEEKDAY_LABEL_KEYS = [
        ("calendar.weekday.mon", "월"),
        ("calendar.weekday.tue", "화"),
        ("calendar.weekday.wed", "수"),
        ("calendar.weekday.thu", "목"),
        ("calendar.weekday.fri", "금"),
        ("calendar.weekday.sat", "토"),
        ("calendar.weekday.sun", "일"),
    ]

    def alarms(self) -> list[dict]:
        """저장된 알람 목록(live 참조)을 반환합니다."""
        return self.app.store.alarms()

    def alarms_for_scheduler(self) -> list[dict]:
        """스케줄러 tick마다 정규화된 알람 목록을 돌려준다 (기존 check_alarms가 매 스캔마다
        하던 방어적 normalize_alarm 호출을 유지한다)."""
        for alarm in self.alarms():
            self.normalize_alarm(alarm)
        return self.alarms()

    def next_alarm_occurrence(self) -> datetime | None:
        """켜져 있는 알람들 중 앞으로 7일 안에 가장 먼저 울릴 시각을 돌려줍니다."""
        return clock_domain.next_alarm_occurrence(self.alarms(), datetime.now())

    def refresh_next_alarm_label(self) -> None:
        """다음 알람 표시 라벨을 갱신합니다."""
        if not hasattr(self, "next_alarm_label"):
            return
        best = self.next_alarm_occurrence()
        if best is None:
            self.next_alarm_label.setText("")
            return
        today = date.today()
        if best.date() == today:
            day_text = self.tr("detail.when.today", "오늘")
        elif best.date() == today + timedelta(days=1):
            day_text = self.tr("detail.when.tomorrow", "내일")
        else:
            key, fallback = self.WEEKDAY_LABEL_KEYS[best.weekday()]
            day_text = self.tr(key, fallback)
        self.next_alarm_label.setText(
            self.tr("clock.next_alarm", "다음 알람 · {day} {time}").format(day=day_text, time=f"{best:%H:%M}")
        )

    def normalize_alarm(self, alarm: dict) -> dict:
        """알람 dict에 누락된 기본 필드를 채웁니다."""
        return clock_domain.normalize_alarm(
            alarm,
            default_sound_mode=str(self.app.store.get("alert_sound_mode", "default")),
            default_sound_path=str(self.app.store.get("alert_sound_path", "")),
            default_sound_url=str(self.app.store.get("alert_sound_url", "")),
            now=datetime.now(),
        )

    def alarm_label_text(self, alarm: dict) -> str:
        """알람 목록에 표시할 라벨 문자열을 만듭니다."""
        return clock_domain.alarm_label_text(alarm, self.tr("alarm.default_label", "알람"))

    def add_alarm(self) -> None:
        """새 알람 편집기를 빈 상태로 엽니다."""
        self.show_alarm_editor()

    def save_alarm_payload(self, payload: dict, alarm_id: str = "") -> None:
        """알람 편집기 입력값을 저장합니다."""
        clock_domain.save_alarm_payload(self.alarms(), payload, alarm_id, now=datetime.now())
        self.app.save()
        self.app.store.notify("alarms")
        self.refresh_alarms()

    def find_alarm(self, alarm_id: str) -> dict | None:
        """id로 알람을 찾아 반환합니다."""
        return clock_domain.find_alarm(self.alarms(), alarm_id)

    def edit_alarm(self, alarm_id: str) -> None:
        """기존 알람을 편집기에서 엽니다."""
        alarm = self.find_alarm(alarm_id)
        if alarm is None:
            return
        self.normalize_alarm(alarm)
        dialog = AlarmEditorDialog(self, alarm)
        if dialog.exec() == QDialog.Accepted:
            self.save_alarm_payload(dialog.payload(), alarm_id)

    def reset_alarm_editor(self, save: bool = True) -> None:
        """알람 편집기 입력값을 초기화합니다."""
        self.editing_alarm_id = ""
        if save:
            self.app.save()

    def show_alarm_editor(self) -> None:
        """알람 편집기 패널을 보여줍니다."""
        dialog = AlarmEditorDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.save_alarm_payload(dialog.payload())

    def hide_alarm_editor(self, save: bool = True) -> None:
        """알람 편집기 패널을 숨깁니다."""
        if save:
            self.app.save()

    def refresh_alarm_kind_controls(self) -> None:
        """알람 반복 종류에 따라 편집기 입력 위젯을 갱신합니다."""
        return

    def refresh_alarms(self) -> None:
        """알람 목록 UI를 현재 데이터로 다시 그립니다.

        R4-3b(H-D9): `self`가 위젯 없는 헤드리스 호스트(`FoxCalendarApp`, 알람 발화 경로)일
        때는 `alarm_list`가 없다 — 허브가 알람 섹션을 보이는 채로 열려 있으면 그쪽에
        위임하고, 허브가 없거나 다른 섹션을 보이는 중이면 조용히 넘어간다(안전한 no-op)."""
        if not hasattr(self, "alarm_list"):
            hub = getattr(self, "detail_window", None)
            if hub is not None and hasattr(hub, "alarm_list"):
                hub.refresh_alarms()
            return
        self.alarm_list.clear()
        changed = False
        for alarm in sorted(self.alarms(), key=lambda item: (item.get("date", ""), item.get("time", "00:00"))):
            before = dict(alarm)
            self.normalize_alarm(alarm)
            changed = changed or alarm != before
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 104))
            self.alarm_list.addItem(item)
            row = AlarmRow(self, alarm)
            self.alarm_list.setItemWidget(item, row)
        if changed:
            self.app.save()
        self.refresh_next_alarm_label()

    def set_alarm_enabled(self, alarm_id: str, enabled: bool) -> None:
        """알람 켜짐/꺼짐 상태를 바꿉니다."""
        clock_domain.set_alarm_enabled(self.alarms(), alarm_id, enabled)
        self.app.save()
        self.app.store.notify("alarms")
        self.refresh_alarms()

    def delete_alarm(self, alarm_id: str) -> None:
        """알람을 삭제합니다."""
        clock_domain.delete_alarm(self.app.store.alarms(), alarm_id)
        if self.editing_alarm_id == alarm_id:
            self.reset_alarm_editor(save=False)
        self.app.save()
        self.app.store.notify("alarms")
        self.refresh_alarms()

    def on_scheduler_alarm_due(self, alarm: dict) -> None:
        """NotificationScheduler.on_alarm_due 콜백. 마킹은 스케줄러가 이미 끝냈으므로
        여기서는 표시 큐에 넣기만 한다 (D6 — tick()은 블로킹하지 않는다)."""
        self.normalize_alarm(alarm)
        now = self.current_clock_datetime()
        stamp = now.strftime("%H:%M")
        message = f"{stamp} {self.alarm_label_text(alarm)}"
        if not hasattr(self, "_alert_queue"):
            self._alert_queue = []
        self._alert_queue.append((alarm, message))
        if len(self._alert_queue) == 1 and not getattr(self, "_alert_active", False):
            # 팝업의 중첩 이벤트 루프에 들어가기 전에 스케줄러 tick을 반환한다.
            QTimer.singleShot(0, self, self._drain_alert_queue)

    def enqueue_plain_alert(self, message: str) -> None:
        """타이머 종료처럼 알람이 아닌 알림도 같은 큐로 보내 모달이 겹치지 않게 한다."""
        if not hasattr(self, "_alert_queue"):
            self._alert_queue = []
        self._alert_queue.append((None, message))
        if len(self._alert_queue) == 1 and not getattr(self, "_alert_active", False):
            QTimer.singleShot(0, self, self._drain_alert_queue)

    def _drain_alert_queue(self) -> None:
        """`_alert_active` 가드로 한 번에 모달 하나만 표시한다 (D6, S5)."""
        if getattr(self, "_alert_active", False):
            return
        queue = getattr(self, "_alert_queue", None)
        if not queue:
            return
        alarm, message = queue.pop(0)
        self._alert_active = True
        try:
            if alarm is None:
                self.show_alert(message)
            else:
                self.trigger_alarm(alarm, message)
        except Exception:
            logging.getLogger(__name__).exception("alarm presentation failed")
            if alarm is not None:
                self.on_scheduler_alarms_missed([alarm])
        finally:
            self._alert_active = False
            if queue:
                QTimer.singleShot(0, self, self._drain_alert_queue)

    def on_scheduler_alarms_missed(self, alarms: list[dict]) -> None:
        """NotificationScheduler.on_alarms_missed 콜백. 모달 대신 트레이 요약 1건 (D3).
        스케줄러가 찍은 last_triggered 마킹을 영속화해 재시작 후 재요약을 막는다 (D4)."""
        self.app.save()
        self.app.store.notify("alarms")
        tray = getattr(self.app, "tray", None)
        message = self.format_missed_alarms_message(alarms)
        if tray is not None and tray.isVisible():
            tray.showMessage(self.app_display_name(), message, msecs=10000)
        else:
            QApplication.beep()

    def format_missed_alarms_message(self, alarms: list[dict]) -> str:
        """절전 복귀 후 놓친 알람들을 안내하는 메시지를 만듭니다."""
        count = len(alarms)
        labels = [f"{alarm.get('time', '')} {self.alarm_label_text(alarm)}" for alarm in alarms]
        items = ", ".join(labels[:3])
        if count > 3:
            more = self.tr("alarm.missed.more", "외 {count}건").format(count=count - 3)
            items = f"{items} {more}"
        return self.tr(
            "alarm.missed.summary",
            "절전/종료 중 놓친 알람 {count}건: {items}",
        ).format(count=count, items=items)

    def snooze_due(self, alarm: dict, now: datetime) -> bool:
        """다시 울림(스누즈)이 도래한 알람을 확인합니다."""
        return clock_domain.snooze_due(alarm, now)

    def trigger_alarm(self, alarm: dict, message: str) -> None:
        """알람을 발화시켜 알림을 띄웁니다."""
        # 큐 대기나 자정 catch-up에서도 스케줄러가 기록한 회차 날짜를 보존한다.
        self.app.save()
        self.active_alert_alarm = alarm
        action = "stop"
        try:
            action = self.show_alert(message, allow_snooze=True, notify_mode=alarm.get("notify_mode", "popup"))
        finally:
            self.active_alert_alarm = None
        clock_domain.resolve_alarm_alert(alarm, action, self.current_clock_datetime())
        self.app.save()
        self.app.store.notify("alarms")
        self.refresh_alarms()

    def show_alert(self, message: str, allow_snooze: bool = False, notify_mode: str = "popup") -> str:
        """알람/리마인더 알림 팝업을 보여줍니다."""
        self.play_alert_sound(getattr(self, "active_alert_alarm", None))
        if notify_mode == "sound":
            self._schedule_alert_sound_stop()
            return "stop"
        if notify_mode == "windows":
            self.show_windows_notification(message)
            self._schedule_alert_sound_stop()
            return "stop"
        self.raise_()
        self.activateWindow()
        if allow_snooze:
            box = QMessageBox(self if self.isVisible() else None)
            box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
            box.setWindowTitle(APP_NAME)
            box.setText(message)
            stop_button = box.addButton(self.tr("alarm.action.stop", "정지"), QMessageBox.AcceptRole)
            snooze_button = box.addButton(self.tr("alarm.action.snooze", "다시 울림"), QMessageBox.ActionRole)
            box.setDefaultButton(stop_button)
            box.exec()
            clicked = box.clickedButton()
            result = "snooze" if clicked == snooze_button else "stop"
        else:
            box = QMessageBox(self if self.isVisible() else None)
            box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
            box.setWindowTitle(APP_NAME)
            box.setText(message)
            box.setIcon(QMessageBox.Information)
            box.exec()
            result = "stop"
        self.stop_alert_sound()
        return result

    def show_windows_notification(self, message: str) -> None:
        """Windows 알림(토스트)을 보여줍니다."""
        tray = getattr(self.app, "tray", None)
        if tray is not None and tray.isVisible():
            tray.showMessage(APP_NAME, message, msecs=7000)
        else:
            box = QMessageBox(self if self.isVisible() else None)
            box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
            box.setWindowTitle(APP_NAME)
            box.setText(message)
            box.setIcon(QMessageBox.Information)
            box.exec()

    def play_alert_sound(self, alarm: dict | None = None) -> None:
        """설정된 알림음을 재생합니다."""
        # 이전 알림의 15초 정지 타이머가 이 소리를 끄지 않도록 재생마다 세대를 올린다.
        self._alert_sound_generation = getattr(self, "_alert_sound_generation", 0) + 1
        mode = self.alert_sound_mode(alarm)
        if mode == "local":
            path_text = self.alert_sound_path(alarm)
            path = Path(path_text)
            if path.is_file() and path.suffix.lower() in self.AUDIO_SUFFIXES and QMediaPlayer is not None and QAudioOutput is not None:
                if self.alert_player is None:
                    self.alert_player = QMediaPlayer(self)
                    self.alert_audio = QAudioOutput(self)
                    self.alert_audio.setVolume(0.85)
                    self.alert_player.setAudioOutput(self.alert_audio)
                self.alert_player.setSource(QUrl.fromLocalFile(str(path)))
                self.alert_player.play()
                return
        elif mode == "url":
            url = self.alert_sound_url(alarm)
            if self.is_supported_alert_url(url):
                QDesktopServices.openUrl(QUrl(url))
                return
        QApplication.beep()

    def alert_sound_mode(self, alarm: dict | None = None) -> str:
        """알람에 적용할 알림음 모드를 반환합니다."""
        if alarm is None:
            return self.normalized_alert_sound_mode(str(self.app.store.get("alert_sound_mode", "default")))
        mode = str(alarm.get("sound_mode", "")).strip()
        if not mode:
            mode = str(self.app.store.get("alert_sound_mode", "default"))
        return self.normalized_alert_sound_mode(mode)

    def alert_sound_path(self, alarm: dict | None = None) -> str:
        """알람에 적용할 로컬 알림음 파일 경로를 반환합니다."""
        if alarm is None:
            return str(self.app.store.get("alert_sound_path", "")).strip()
        path = str(alarm.get("sound_path", "")).strip()
        return path or str(self.app.store.get("alert_sound_path", "")).strip()

    def alert_sound_url(self, alarm: dict | None = None) -> str:
        """알람에 적용할 알림음 URL을 반환합니다."""
        if alarm is None:
            return str(self.app.store.get("alert_sound_url", "")).strip()
        url = str(alarm.get("sound_url", "")).strip()
        return url or str(self.app.store.get("alert_sound_url", "")).strip()

    def normalized_alert_sound_mode(self, mode: str) -> str:
        """알림음 모드 값을 지원하는 값으로 정규화합니다."""
        return clock_domain.normalized_alert_sound_mode(mode)

    def is_supported_alert_url(self, url: str) -> bool:
        """알림음 URL이 지원되는 스킴인지 확인합니다."""
        parsed = urlparse(url.strip())
        return parsed.scheme == "https" and bool(parsed.hostname)

    def _schedule_alert_sound_stop(self) -> None:
        """15초 뒤 알림음을 끄되, 그 사이 새 알림이 울리기 시작했으면 새 소리는 끄지 않습니다."""
        generation = getattr(self, "_alert_sound_generation", 0)

        def stop_if_current() -> None:
            if getattr(self, "_alert_sound_generation", 0) == generation:
                self.stop_alert_sound()

        QTimer.singleShot(15000, stop_if_current)

    def stop_alert_sound(self) -> None:
        """재생 중인 알림음을 멈춥니다."""
        if self.alert_player is not None:
            self.alert_player.stop()
