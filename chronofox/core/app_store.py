"""config/data 접근을 단일 지점으로 모으고 변경을 구독자에게 알리는 AppStore(Qt 비의존)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from chronofox.core.app_config import TASK_OCCURRENCE_SCHEMA_VERSION

_MISSING = object()


class AppStore:
    """config/data 접근 단일 지점 + 변경 구독. Qt 비의존.

    F3 스펙(`planning/specs/architecture-v1.md` §3) 스켈레톤을 그대로 구현한다.
    dict는 복사·검증 없이 그대로 참조를 반환한다 — 호출부가 기존처럼
    `store.plans().append(...)` 같은 live-mutation 패턴을 쓸 수 있게 하기 위함이다.
    """

    TOPICS = ("plans", "schedules", "tasks", "alarms", "config", "day", "memo_windows", "memo_content")

    def __init__(self, config: dict, data: dict, save_config_fn: Callable[[dict], None], save_data_fn: Callable[[dict], None]) -> None:
        self._config = config
        self._data = data
        self._save_config = save_config_fn
        self._save_data = save_data_fn
        self._subs: dict[str, list[Callable[[], None]]] = {topic: [] for topic in self.TOPICS}

    # config -----------------------------------------------------------
    def get(self, key: str, default=None):
        """config에서 key 값을 반환합니다(없으면 default)."""
        return self._config.get(key, default)

    def set(self, key: str, value, notify_topic: str | None = "config") -> None:
        """config[key] = value. 값이 바뀌지 않으면 알림을 생략한다(S4/M6 refresh-storm 가드
        — 예: 창을 옮길 때마다 geometry set이 구독자를 깨우면 안 된다).
        ``notify_topic=None``이면 값이 바뀌어도 알리지 않는 silent set이다
        (geometry 영속 같은, 다른 창이 절대 반응하면 안 되는 쓰기용)."""
        if self._config.get(key, _MISSING) == value:
            return
        self._config[key] = value
        if notify_topic is not None:
            self.notify(notify_topic)

    # data collections (live references, setdefault 패턴 유지) ----------
    def plans(self) -> list:
        """저장된 계획 목록(live 참조)을 반환합니다."""
        return self._data.setdefault("plans", [])

    def schedules(self) -> dict:
        """저장된 날짜별 일정 dict(live 참조)를 반환합니다."""
        return self._data.setdefault("schedules", {})

    def recurring_tasks(self) -> dict:
        """저장된 반복 작업 dict(live 참조)를 반환합니다."""
        return self._data.setdefault("recurring_tasks", {})

    def tasks(self) -> list:
        """todo-v3 평면 작업 목록(live 참조)을 반환합니다(T3 — `recurring_tasks`와 별개 모델)."""
        return self._data.setdefault("tasks", [])

    def task_lists(self) -> list:
        """todo-v3 작업 목록(list_id/name) 메타데이터(live 참조)를 반환합니다(T3)."""
        return self._data.setdefault("task_lists", [])

    def save_task_occurrences(self, tasks: list[dict]) -> None:
        """Publish an occurrence mutation only after the atomic data write."""
        payload = {**self._data, "schema_version": TASK_OCCURRENCE_SCHEMA_VERSION, "tasks": tasks}
        self._save_data(payload)
        self._data["schema_version"] = TASK_OCCURRENCE_SCHEMA_VERSION
        self.tasks()[:] = tasks
        self.notify("tasks")

    def alarms(self) -> list:
        """저장된 알람 목록(live 참조)을 반환합니다."""
        return self._data.setdefault("alarms", [])

    def pending_items(self, period: str) -> tuple[str, ...]:
        pending = self._data.get("pending_items", {})
        items = pending.get(period, []) if isinstance(pending, dict) else []
        return tuple(items) if isinstance(items, list) and all(isinstance(item, str) for item in items) else ()

    def add_pending_item(self, period: str, title: str) -> None:
        self._save_pending({period: [*self.pending_items(period), title]})

    def register_pending_item(self, period: str, index: int, original: str, day: date, title: str) -> bool:
        items = list(self.pending_items(period))
        if not 0 <= index < len(items) or items[index] != original:
            return False
        items.pop(index)
        schedules = self.schedules().copy()
        key = day.isoformat()
        existing = schedules.get(key, "").rstrip()
        schedules[key] = f"{existing}\n{title}" if existing else title
        self._save_pending({period: items}, schedules)
        self.notify("schedules")
        return True

    def _save_pending(self, changes: dict, schedules: dict | None = None) -> None:
        current = self._data.get("pending_items", {})
        if not isinstance(current, dict) or any(
            not isinstance(items, list) or not all(isinstance(item, str) for item in items)
            for items in current.values()
        ):
            raise ValueError("Invalid pending items")
        pending = {**current, **changes}
        payload = {**self._data, "pending_items": {key: items for key, items in pending.items() if items}}
        if schedules is not None:
            payload["schedules"] = schedules
        # A failed write must leave both the original item and the existing schedule intact.
        self._save_data(payload)
        self._data["pending_items"] = payload["pending_items"]
        if schedules is not None:
            self.schedules().update(schedules)

    # persistence --------------------------------------------------------
    def save_config(self) -> None:
        """일정 데이터 쓰기 없이 설정만 디스크에 저장합니다."""
        self._save_config(self._config)

    def save(self) -> None:
        """현재 config/data를 디스크에 저장합니다."""
        self.save_config()
        self._save_data(self._data)

    # pub/sub --------------------------------------------------------------
    def subscribe(self, topic: str, callback: Callable[[], None]) -> None:
        """특정 topic이 바뀔 때 호출될 콜백을 등록합니다."""
        self._subs[topic].append(callback)

    def unsubscribe(self, topic: str, callback: Callable[[], None]) -> None:
        """등록했던 콜백을 구독 목록에서 제거합니다."""
        subs = self._subs[topic]
        if callback in subs:
            subs.remove(callback)

    def notify(self, topic: str) -> None:
        """topic을 구독한 콜백들을 모두 호출합니다."""
        for callback in list(self._subs[topic]):
            callback()
