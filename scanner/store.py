"""Luu va chong trung cac ruong da phat hien."""

from __future__ import annotations

import json
import os
import time
from typing import Any


class ChestStore:
    def __init__(self, path: str = "chests.jsonl") -> None:
        self.path = path
        self.seen: set[str] = set()
        self.items: list[dict[str, Any]] = []
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)

    def is_new(self, key: str) -> bool:
        if key in self.seen:
            return False
        self.seen.add(key)
        return True

    def add(self, chest: Any) -> bool:
        if not self.is_new(chest.key):
            return False
        data = chest.to_dict()
        self.items.append(data)
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(data, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return True

    def save_report(self, path: str) -> None:
        payload = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total": len(self.items),
            "chests": self.items,
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
