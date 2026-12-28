"""Клиент OpenRouter на стандартной библиотеке. Ключ берётся из окружения или .env."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
HINTS = {401: "проверьте ключ OPENROUTER_API_KEY", 402: "выберите бесплатную модель",
         403: "модель недоступна с этим ключом", 404: "модель не найдена, задайте другую в OPENROUTER_MODEL",
         429: "лимит бесплатных запросов, подождите и повторите"}


class LLMError(RuntimeError):
    pass


def load_env(path: Path) -> None:
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and not name.strip().startswith("#"):
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def parse_json(text: str) -> dict:
    """Достаёт объект JSON из ответа, даже если модель обернула его в ```json."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("в ответе нет объекта JSON")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("ожидался объект JSON")
    return value


class OpenRouter:
    def __init__(self):
        self.model = os.getenv("OPENROUTER_MODEL") or DEFAULT_MODEL
        self.key = os.getenv("OPENROUTER_API_KEY", "")

    def _post(self, messages: list[dict]) -> str:
        if not self.key:
            raise LLMError("Не задан ключ OPENROUTER_API_KEY. Как его настроить, написано в README.")
        body = json.dumps({"model": self.model, "messages": messages, "temperature": 0,
                           "max_tokens": 6000}).encode()
        request = Request(URL, data=body, headers={"Authorization": "Bearer " + self.key,
                                                   "Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=120) as response:
                    payload = json.load(response)
                if payload.get("choices"):
                    return payload["choices"][0]["message"].get("content") or ""
                problem = "сервис вернул ответ без текста"
            except HTTPError as error:
                problem = f"HTTP {error.code}: " + HINTS.get(error.code, "сервис отклонил запрос")
                if error.code != 429 and error.code < 500:
                    raise LLMError(problem) from None
            except (URLError, OSError, ValueError):
                problem = "нет связи с OpenRouter"
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
        raise LLMError(problem)

    def ask_json(self, messages: list[dict]) -> dict:
        """Запрос с одной повторной попыткой, если ответ не разобрался как JSON."""
        for _ in range(2):
            text = self._post(messages)
            try:
                return parse_json(text)
            except ValueError as error:
                messages = messages + [{"role": "assistant", "content": text or "(пусто)"},
                                       {"role": "user", "content": f"Ошибка: {error}. Верни только объект JSON."}]
        raise LLMError("Модель дважды вернула ответ не в формате JSON. Повторите запрос.")
