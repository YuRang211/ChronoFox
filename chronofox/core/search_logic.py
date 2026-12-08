"""Search projections shared by the Rust index and the Python fallback."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

from chronofox.core.native_core import NativeError, NativeSearch, backend

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchResult:
    """A match and its target in the management window."""

    kind: str
    label: str
    preview: str
    target: str


Document = tuple[tuple[str, ...], SearchResult]


def preview_text(content: str) -> str:
    return next((line.strip() for line in content.splitlines() if line.strip()), "")


def _record_fields(rows: Iterable[dict] | None, *keys: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(str(row.get(key, "")) for key in keys) for row in (rows if rows is not None else ()))


def _snapshot(schedules, plans, tasks, memos) -> tuple:
    return (
        tuple(schedules.items()) if schedules is not None else (),
        _record_fields(plans, "title", "start", "kind"),
        _record_fields(tasks, "id", "text", "notes"),
        _record_fields(memos, "id", "title", "content"),
    )


def _documents(snapshot: tuple) -> Iterator[Document]:
    schedules, plans, tasks, memos = snapshot
    for day_text, content in sorted(schedules):
        try:
            day = date.fromisoformat(day_text)
        except ValueError:
            continue
        formatted = day.strftime("%Y.%m.%d")
        yield (content.lower(), day_text, formatted), SearchResult("note", formatted, preview_text(content), day.isoformat())

    for title, start, kind in plans:
        day_text = start[:10]
        try:
            day = date.fromisoformat(day_text)
        except ValueError:
            continue
        title = title.strip()
        formatted = day.strftime("%Y.%m.%d")
        hhmm = "" if kind == "long" else start[11:16]
        preview = f"{formatted} {hhmm}" if hhmm else formatted
        yield (f"{title} {day_text} {formatted}".lower(),), SearchResult("plan", title, preview, day.isoformat())

    for rows, kind in ((tasks, "task"), (memos, "memo")):
        for target, title, content in rows:
            title = title.strip()
            yield (f"{title}\n{content}".lower(),), SearchResult(kind, title, preview_text(content), target)


def _linear_search(query: str, documents: Iterable[Document]) -> list[SearchResult]:
    return [result for fields, result in documents if any(query in field for field in fields)]


class SearchIndex:
    """Keeps the last content snapshot and native index for a search view."""

    def __init__(self) -> None:
        self._snapshot: tuple | None = None
        self._documents: list[Document] = []
        self._native: NativeSearch | None = None

    @property
    def using_rust(self) -> bool:
        return self._native is not None

    def search(
        self,
        query: str,
        *,
        schedules: dict[str, str] | None = None,
        plans: Iterable[dict] | None = None,
        tasks: Iterable[dict] | None = None,
        memos: Iterable[dict] | None = None,
    ) -> list[SearchResult]:
        text = query.strip().lower()
        if not text:
            return []
        snapshot = _snapshot(schedules, plans, tasks, memos)
        if snapshot != self._snapshot:
            self._documents = list(_documents(snapshot))
            self._snapshot = snapshot
            self._native = None
            if (native := backend()) is not None:
                try:
                    self._native = NativeSearch(native, [fields for fields, _ in self._documents])
                except (NativeError, UnicodeError) as error:
                    _log.warning("Rust search index unavailable: %s", error)

        if self._native is not None:
            try:
                return [self._documents[index][1] for index in self._native.find(text)]
            except (NativeError, UnicodeError) as error:
                _log.warning("Rust search failed: %s", error)
        return _linear_search(text, self._documents)


def search_all(
    query: str,
    *,
    schedules: dict[str, str] | None = None,
    memos: Iterable[dict] | None = None,
    tasks: Iterable[dict] | None = None,
    plans: Iterable[dict] | None = None,
) -> list[SearchResult]:
    """Search one snapshot, preserving note → plan → task → memo order."""
    text = query.strip().lower()
    return _linear_search(text, _documents(_snapshot(schedules, plans, tasks, memos))) if text else []


def search_notes(query: str, schedules: dict[str, str]) -> list[SearchResult]:
    return search_all(query, schedules=schedules)


def search_memos(query: str, memos: Iterable[dict]) -> list[SearchResult]:
    return search_all(query, memos=memos)


def search_tasks(query: str, tasks: Iterable[dict]) -> list[SearchResult]:
    return search_all(query, tasks=tasks)


def search_plans(query: str, plans: Iterable[dict]) -> list[SearchResult]:
    return search_all(query, plans=plans)
