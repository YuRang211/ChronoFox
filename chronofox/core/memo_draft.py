"""Memo tab drafts and persistence using the existing memo files and title settings."""

from dataclasses import dataclass

from .app_models import MemoStore
from .app_store import AppStore


class MemoChangedError(OSError):
    """The saved memo changed after the draft was opened."""


def load_memo(store: AppStore, memos: MemoStore, memo_id: str) -> tuple[str, str]:
    title = str(store.get("memo_titles", {}).get(memo_id, "")).strip()
    return title, memos.load(memo_id).rstrip()


@dataclass
class MemoDraft:
    saved_title: str
    saved_body: str
    title: str
    body: str
    viewing: bool = False

    @property
    def dirty(self) -> bool:
        return (self.title.strip(), self.body.rstrip()) != (self.saved_title, self.saved_body)

    def save(self, store: AppStore, memos: MemoStore, memo_id: str) -> None:
        title, body = self.title.strip(), self.body.rstrip()
        if (title, body) == (self.saved_title, self.saved_body):
            return
        if load_memo(store, memos, memo_id) != (self.saved_title, self.saved_body):
            raise MemoChangedError()

        if title or body:
            if body != self.saved_body or not memos.exists(memo_id):
                memos.save(memo_id, body)
        else:
            memos.delete(memo_id)
        self.saved_body = body

        if title != self.saved_title:
            previous = store.get("memo_titles", {})
            titles = dict(previous)
            if title:
                titles[memo_id] = title
            else:
                titles.pop(memo_id, None)
            store.set("memo_titles", titles, notify_topic=None)
            try:
                store.save_config()
            except OSError:
                # The body may already be on disk. Keep its baseline and retry just the title.
                store.set("memo_titles", previous, notify_topic=None)
                raise
            self.saved_title = title
