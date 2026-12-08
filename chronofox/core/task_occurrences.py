"""Project recurring tasks without materializing unedited occurrences in the profile."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable, Iterator
from datetime import date, timedelta

from chronofox.core.task_logic import is_active, recurrence_available_on
from chronofox.core.todo_logic import period_key

PREVIEW_DAYS = 30
_PREFIX = "occurrence:"
_MONTH_INTERVALS = {"monthly": 1, "quarterly": 3, "yearly": 12}
_DAY_INTERVALS = {"daily": 1, "weekly": 7}
_PERIODS = _MONTH_INTERVALS.keys() | _DAY_INTERVALS.keys()


def parse_day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        result = date.fromisoformat(value)
    except ValueError:
        return None
    return result if result.isoformat() == value else None


def occurrence_identity(task_id: str) -> tuple[str, date] | None:
    if not task_id.startswith(_PREFIX):
        return None
    day_text, sep, series_id = task_id.removeprefix(_PREFIX).partition(":")
    original = parse_day(day_text)
    return (series_id, original) if sep and series_id and original is not None else None


def occurrence_entries(series: dict) -> dict:
    entries = series.get("occurrences")
    return entries if isinstance(entries, dict) else {}


def _changes(entry: dict) -> dict:
    changes = entry.get("changes")
    return changes if isinstance(changes, dict) else {}


def _rule(series: dict) -> tuple[dict, date] | None:
    recurrence = series.get("recurrence")
    if (not is_active(series) or not isinstance(recurrence, dict)
            or recurrence.get("period") not in _PERIODS
            or not series.get("id")):
        return None
    basis = recurrence_available_on(series)
    return (recurrence, basis) if basis is not None else None


def first_occurrence(series: dict) -> dict | None:
    rule = _rule(series)
    return project_occurrence(series, rule[1]) if rule is not None else None


def _scheduled_days(recurrence: dict, basis: date, start: date, end: date) -> Iterator[date]:
    if basis > end:
        return
    if start <= basis:
        yield basis
    period = recurrence["period"]
    if period in _DAY_INTERVALS:
        interval = _DAY_INTERVALS[period]
        first = max(1, ((start - basis).days + interval - 1) // interval)
        last = (end - basis).days // interval
        for index in range(first, last + 1):
            yield basis + timedelta(days=index * interval)
        return

    interval = _MONTH_INTERVALS[period]
    month_index = (basis.year - 1) * 12 + basis.month - 1
    if period == "quarterly":
        month_index -= month_index % 3
    first_month = (start.year - 1) * 12 + start.month - 1
    last_month = (end.year - 1) * 12 + end.month - 1
    first = max(1, (first_month - month_index + interval - 1) // interval)
    anchor = recurrence.get("anchor_day")
    if type(anchor) is not int or not 1 <= anchor <= 31:
        anchor = basis.day
    if period == "quarterly":
        anchor = 1
    for index in range(month_index + first * interval, last_month + 1, interval):
        year, month = divmod(index, 12)
        day = date(year + 1, month + 1, min(anchor, monthrange(year + 1, month + 1)[1]))
        if start <= day <= end:
            yield day


def _row(series: dict, recurrence: dict, basis: date, original: date, changes: dict) -> dict:
    key = original.isoformat()
    fields = {field: value for field, value in series.items() if field not in {"occurrences", "next_instance_id"}}
    if original != basis:
        fields.update(remind_at=None, remind_fired=None, my_day_date=None, due=None)
        fields["steps"] = [{**step, "done": False} for step in series.get("steps") or []]
    else:
        fields["steps"] = [dict(step) for step in series.get("steps") or []]
    fields.update({field: value for field, value in changes.items() if field != "occurrence_date"})
    return {
        **fields,
        "id": f"{_PREFIX}{key}:{series['id']}",
        "series_id": series["id"],
        "recurrence": {**recurrence, "start_date": (parse_day(changes.get("occurrence_date")) or original).isoformat()},
    }


def includes_occurrence(series: dict, day: date) -> bool:
    rule = _rule(series)
    return rule is not None and next(_scheduled_days(*rule, day, day), None) is not None


def displaced_occurrences(series: dict, updated: dict) -> Iterator[tuple[str, dict]]:
    """Find explicit pending rows whose original date disappears under the new rule."""
    for key, entry in occurrence_entries(series).items():
        day = parse_day(key)
        if day is None or not isinstance(entry, dict) or entry.get("completed"):
            continue
        if includes_occurrence(updated, day):
            continue
        if (row := project_occurrence(series, day)) is not None:
            yield key, row


def _recurrence_with_history(recurrence: dict, entries: dict) -> dict:
    streak_keys = set(recurrence.get("streak_keys") or ())
    streak_keys.update(
        period_key(recurrence["period"], day)
        for key, entry in entries.items()
        if isinstance(entry, dict) and entry.get("completed") and (day := parse_day(key)) is not None
    )
    return {**recurrence, "streak_keys": sorted(streak_keys)}


def project_occurrence(series: dict, original: date) -> dict | None:
    entries = occurrence_entries(series)
    saved = entries.get(original.isoformat())
    if isinstance(saved, dict) and isinstance(saved.get("completed"), dict):
        return {**saved["completed"], "id": f"{_PREFIX}{original.isoformat()}:{series['id']}", "series_id": series["id"]}
    rule = _rule(series)
    if rule is None:
        if isinstance(saved, dict) and isinstance(series.get("recurrence"), dict):
            # Old builds saved explicit edits against the creation date even without a start.
            basis = parse_day(str(series.get("created") or "")[:10]) or original
            return _row(series, series["recurrence"], basis, original, _changes(saved))
        return None
    recurrence, basis = rule
    if not isinstance(saved, dict) and next(_scheduled_days(recurrence, basis, original, original), None) is None:
        return None
    return _row(series, _recurrence_with_history(recurrence, entries), basis, original,
                _changes(saved) if isinstance(saved, dict) else {})


def _carry_overdue(recurrence: dict, basis: date, today: date, entries: dict) -> date | None:
    first = entries.get(basis.isoformat())
    if basis >= today or not isinstance(first, dict):
        return None
    if not first.get("completed") and not parse_day(_changes(first).get("occurrence_date")):
        return None
    # A missed occurrence should survive midnight. As in the legacy list, keep one
    # automatically scheduled overdue row after the last completion, plus saved edits.
    since = basis
    for entry in entries.values():
        snapshot = entry.get("completed") if isinstance(entry, dict) else None
        if isinstance(snapshot, dict):
            completed = parse_day(str(snapshot.get("completed_at") or "")[:10])
            if completed is not None:
                since = max(since, completed)
    return next(
        (day for day in _scheduled_days(recurrence, basis, since, today - timedelta(days=1))
         if day.isoformat() not in entries),
        None,
    )


def project_pending(series: dict, start: date, end: date, *, include_overdue: bool = True) -> Iterator[dict]:
    rule = _rule(series)
    if rule is None:
        yield series
        for key, entry in occurrence_entries(series).items():
            if not isinstance(entry, dict) or entry.get("completed") or (day := parse_day(key)) is None:
                continue
            row = project_occurrence(series, day)
            actual = recurrence_available_on(row) if row else None
            if actual and actual <= end and (include_overdue or actual >= start):
                yield row
        return
    recurrence, basis = rule
    entries = occurrence_entries(series)
    recurrence = _recurrence_with_history(recurrence, entries)
    originals = set(_scheduled_days(recurrence, basis, start, end))
    # Keep the saved current item visible even when overdue or beyond the preview.
    originals.add(basis)
    originals.update(day for key in entries if (day := parse_day(key)) is not None)
    if include_overdue and (overdue := _carry_overdue(recurrence, basis, start, entries)) is not None:
        originals.add(overdue)
    for original in sorted(originals):
        entry = entries.get(original.isoformat())
        entry = entry if isinstance(entry, dict) else {}
        if entry.get("completed"):
            continue
        changes = _changes(entry)
        moved_to = parse_day(changes.get("occurrence_date"))
        actual = moved_to or original
        outside_window = include_overdue and (actual < start or (original == basis and not moved_to))
        if start <= actual <= end or outside_window:
            yield _row(series, recurrence, basis, original, changes)


def occurrence_history(series: dict) -> Iterable[dict]:
    for key, entry in occurrence_entries(series).items():
        if isinstance(entry, dict) and entry.get("completed") and (day := parse_day(key)) is not None:
            snapshot = project_occurrence(series, day)
            if snapshot is not None:
                yield snapshot
