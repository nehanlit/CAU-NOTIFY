"""Seen-post state, stored as JSON in the repo so GitHub Actions can commit it."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def _id_key(x: str):
    return (0, int(x)) if x.isdigit() else (1, x)


class State:
    def __init__(self, path: str):
        self.path = path
        self.data: dict = {"sources": {}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        self.data.setdefault("sources", {})
        self._sets: dict[str, set] = {}

    def src(self, source_id: str) -> dict:
        s = self.data["sources"].setdefault(source_id, {})
        s.setdefault("initialized", False)
        s.setdefault("failures", 0)
        s.setdefault("warned", False)
        s.setdefault("seen", [])
        return s

    def _seen(self, source_id: str) -> set:
        if source_id not in self._sets:
            self._sets[source_id] = set(self.src(source_id)["seen"])
        return self._sets[source_id]

    def is_seen(self, source_id: str, item_id: str) -> bool:
        return item_id in self._seen(source_id)

    def mark_seen(self, source_id: str, item_id: str) -> None:
        seen = self._seen(source_id)
        if item_id not in seen:
            seen.add(item_id)
            self.src(source_id)["seen"].append(item_id)

    def save(self) -> None:
        for s in self.data["sources"].values():
            s["seen"] = sorted(set(s["seen"]), key=_id_key)
        self.data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, self.path)
