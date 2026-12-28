"""Локальная веб-страница: python3 app.py, затем http://127.0.0.1:8000"""
from __future__ import annotations

import argparse
import json
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import calendar_tools
from agents import handle
from llm import LLMError, OpenRouter, load_env
from memory import Session

ROOT = Path(__file__).parent
MAX_BODY = 50_000
LOCK = threading.Lock()


class App:
    def __init__(self, view: Path | None):
        self.read_only = view is not None
        self.llm = OpenRouter()
        self.session = Session(view) if view else self.new_session(date.today())

    @staticmethod
    def new_session(today: date) -> Session:
        return Session(ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f"), today)

    def state(self) -> dict:
        memory = self.session.memory
        conflicts = {e["id"]: [c["title"] for c in calendar_tools.find_conflicts(e, memory["schedule"])]
                     for e in memory["schedule"]}
        return {"memory": memory, "journal": self.session.journal, "conflicts": conflicts,
                "read_only": self.read_only, "model": self.llm.model}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status: int, body: bytes, kind: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def json(self, status: int, value: dict) -> None:
            self.reply(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            if self.path == "/":
                self.reply(200, (ROOT / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self.json(200, app.state())
            elif self.path == "/schedule.ics":
                self.reply(200, calendar_tools.to_ics(app.session.memory["schedule"]).encode(),
                           "text/calendar; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="schedule.ics"'})
            else:
                self.json(404, {"error": "Нет такой страницы."})

        def do_POST(self) -> None:
            # Только JSON: чужая страница не сможет отправить его без разрешения браузера.
            size = int(self.headers.get("Content-Length") or 0)
            if self.headers.get_content_type() != "application/json" or size > MAX_BODY:
                return self.json(400, {"error": "Ожидается JSON не длиннее 50 КБ."})
            if app.read_only:
                return self.json(403, {"error": "Открыт сохранённый сеанс, он доступен только для чтения."})
            try:
                data = json.loads(self.rfile.read(size))
                with LOCK:
                    if self.path == "/api/new":
                        app.session = app.new_session(date.fromisoformat(data["today"]))
                    elif self.path == "/api/message":
                        text = str(data["text"]).strip()
                        if not text:
                            return self.json(400, {"error": "Введите сообщение."})
                        handle(app.session, app.llm, text)
                    else:
                        return self.json(404, {"error": "Нет такой команды."})
                self.json(200, app.state())
            except (KeyError, ValueError, TypeError):
                self.json(400, {"error": "Неверный запрос."})
            except LLMError as error:
                app.session.log("Извлекатель", "Пользователь", "message", f"Ошибка: {error}")
                self.json(502, {"error": str(error)})

        def log_message(self, *args) -> None:
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Секретарь группы")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--view", type=Path, help="открыть сохранённый сеанс для чтения, без ключа и сети")
    args = parser.parse_args()
    if args.view and not (args.view / "memory.json").exists():
        parser.error(f"в папке {args.view} нет файла memory.json")
    load_env(ROOT / ".env")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(App(args.view)))
    print(f"Откройте http://127.0.0.1:{args.port} (остановить: Ctrl+C)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
