"""Общая память сеанса и журнал сообщений. Хранятся в папке сеанса."""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path


class Session:
    def __init__(self, folder: Path, today: date | None = None):
        self.folder = Path(folder)
        self.memory_path = self.folder / "memory.json"
        self.journal_path = self.folder / "journal.jsonl"
        if self.memory_path.exists():
            self.memory = json.loads(self.memory_path.read_text(encoding="utf-8"))
        else:
            self.memory = {"today": (today or date.today()).isoformat(), "turn": 0, "next_id": 1,
                           "facts": [], "schedule": [], "last_question": None, "dialog": []}
        self.journal = []
        if self.journal_path.exists():
            self.journal = [json.loads(line) for line in
                            self.journal_path.read_text(encoding="utf-8").splitlines() if line]

    def log(self, sender: str, receiver: str, kind: str, text: str, data=None) -> None:
        """kind: message — реплика, tool — вызов инструмента, memory — запись в память."""
        entry = {"n": len(self.journal) + 1, "turn": self.memory["turn"],
                 "at": datetime.now().isoformat(timespec="seconds"),
                 "from": sender, "to": receiver, "kind": kind, "text": text, "data": data}
        self.journal.append(entry)
        self.folder.mkdir(parents=True, exist_ok=True)
        with self.journal_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.memory_path.write_text(json.dumps(self.memory, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")

    def event(self, event_id: str | None) -> dict | None:
        return next((e for e in self.memory["schedule"] if e["id"] == event_id), None)

    def for_prompt(self) -> str:
        """То, что извлекатель читает из памяти при каждом обращении."""
        return json.dumps({"факты о пользователе": self.memory["facts"],
                           "расписание": self.memory["schedule"],
                           "последний вопрос пользователю": self.memory["last_question"]},
                          ensure_ascii=False, indent=1)
