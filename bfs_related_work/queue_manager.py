from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Deque, Dict, Iterable, List, Optional


class QueueManager:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: Deque[Dict] = deque()

    def initialize(self, seeds: Iterable[Dict], resume: bool = True) -> None:
        if resume and self.path.exists():
            self.load()
            return
        self.items.clear()
        for seed in seeds:
            self.push({"arxiv_id": seed["arxiv_id"], "depth": 0, "source": "seed", "title": seed.get("title", ""), "alias": seed.get("alias", "")})
        self.save()

    def load(self) -> None:
        self.items.clear()
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                self.items.append(json.loads(line))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as f:
            for item in self.items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    def push(self, item: Dict) -> None:
        if not item.get("arxiv_id"):
            return
        for existing in self.items:
            if existing.get("arxiv_id") != item["arxiv_id"]:
                continue
            try:
                if int(item.get("depth", 999999)) < int(existing.get("depth", 999999)):
                    existing.update(item)
            except Exception:
                pass
            return
        self.items.append(item)

    def push_front(self, item: Dict) -> None:
        if item.get("arxiv_id"):
            self.items = deque([existing for existing in self.items if existing.get("arxiv_id") != item["arxiv_id"]])
            self.items.appendleft(item)

    def pop(self) -> Optional[Dict]:
        if not self.items:
            return None
        item = self.items.popleft()
        self.save()
        return item

    def __len__(self) -> int:
        return len(self.items)
