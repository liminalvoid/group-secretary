"""Два агента и обмен сообщениями между ними."""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import calendar_tools as tools
from memory import Session

PROMPTS = Path(__file__).parent / "prompts"
USER, EXTRACTOR, CHECKER, TOOL, MEMORY = "Пользователь", "Извлекатель", "Проверяющий", "Календарь", "Память"
MAX_FIXES = 2  # сколько раз проверяющий может вернуть предложение


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class Extractor:
    """LLM-агент. Решает, какие события создать или изменить и о чём спросить."""

    def __init__(self, llm):
        self.llm = llm
        self.messages: list[dict] = []

    def propose(self, session: Session, text: str) -> dict:
        today = session.memory["today"]
        self.messages = [
            {"role": "system", "content": (PROMPTS / "extractor.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"Сегодня: {today} ({tools.human_date(today)})\n\n"
                                        f"Память:\n{session.for_prompt()}\n\nНовое сообщение:\n{text}"}]
        return self._ask()

    def revise(self, remark: str) -> dict:
        self.messages.append({"role": "user", "content": f"Сообщение от Проверяющего:\n{remark}\n\n"
                              "Исправь предложение и верни полный объект JSON со всеми операциями."})
        return self._ask()

    def decide(self, text: str, report: str) -> dict:
        answer = self.llm.ask_json([
            {"role": "system", "content": (PROMPTS / "clarify.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"Сообщение пользователя:\n{text}\n\nСообщение от Проверяющего:\n{report}"}])
        question = answer.get("question")
        if answer.get("action") == "ask" and isinstance(question, str) and question.strip():
            return {"action": "ask", "question": question.strip(), "reason": str(answer.get("reason") or "")}
        return {"action": "keep", "question": None, "reason": str(answer.get("reason") or "")}

    def _ask(self) -> dict:
        answer = self.llm.ask_json(self.messages)
        self.messages.append({"role": "assistant", "content": _dump(answer)})

        def items(name, kind):
            value = answer.get(name)
            return [x for x in value if isinstance(x, kind)] if isinstance(value, list) else []
        return {"operations": items("operations", dict), "remember": items("remember", str),
                "show": items("show", str)}


class Checker:
    """Агент на правилах. Сам вызывает инструменты и решает: принять, вернуть или запросить уточнение."""

    def __init__(self, session: Session):
        self.session = session
        self.today = date.fromisoformat(session.memory["today"])

    def _tool(self, name: str, arguments: dict, result):
        self.session.log(CHECKER, TOOL, "tool", f"{name}({', '.join(map(_dump, arguments.values()))}) → {_dump(result)}",
                         {"tool": name, "arguments": arguments, "result": result})
        return result

    def review(self, proposal: dict, text: str) -> dict:
        """Возвращает ошибки для исправления, пробелы для уточнения и принятые операции."""
        errors, gaps, accepted = [], [], []
        source = tools._normalize(text)
        planned = [dict(e) for e in self.session.memory["schedule"]]
        touched = []
        for number, op in enumerate(proposal["operations"], 1):
            problems, warnings = self._check_fields(op, source)
            if problems:
                errors += [f"Операция {number} («{op.get('title') or op.get('event_id')}»): {p}" for p in problems]
                continue
            accepted.append(op)
            event = self._apply(op, planned, number)
            if event:
                touched.append((event, op, warnings))
        for event, op, warnings in touched:
            name = f"«{event['title']}» ({tools.human_date(event['date'])})"
            gaps += [f"{name}: {w}" for w in warnings]
            if not event["time"] and event["kind"] == "event":
                gaps.append(f"{name}: не указано время начала.")
            conflicts = tools.find_conflicts(event, planned)
            if event["time"]:
                self._tool("find_conflicts", {"date": event["date"], "time": event["time"]},
                           [f"{c['title']} {c['time']}" for c in conflicts])
            for other in conflicts:
                gap = f"{name} в {event['time']} пересекается с «{other['title']}» в {other['time']}."
                if not any(event["title"] in g and other["title"] in g for g in gaps):
                    gaps.append(gap)
        return {"errors": errors, "gaps": gaps, "accepted": accepted}

    def _check_fields(self, op: dict, source: str) -> tuple[list[str], list[str]]:
        problems, warnings = [], []
        kind = op.get("op")
        if kind not in ("add", "update", "cancel"):
            return [f"неизвестное действие {op.get('op')!r}."], []
        known = self.session.event(op.get("event_id"))
        if kind == "update" and not known:
            return [f"события {op.get('event_id')} нет в расписании. Используй add или верный event_id."], []
        if kind == "cancel":
            if op.get("event_id") and not known:
                return [f"события {op['event_id']} нет в расписании."], []
            return [], []
        if kind == "add" and not op.get("title"):
            problems.append("нет названия.")
        if kind == "add" and not op.get("date"):
            problems.append("нет даты. Определи её по сообщению или убери операцию.")
        for field, resolve in (("date", self._date), ("time", self._time)):
            value, quote = op.get(field), op.get(field + "_text")
            if not value:
                continue
            label = "дата" if field == "date" else "время"
            if known and value == known.get(field):
                continue  # поле не изменилось, оно уже проверено раньше
            if not isinstance(value, str) or not self._valid(field, value):
                problems.append(f"{label} {value!r} записана в неверном формате.")
            elif not isinstance(quote, str) or not quote or tools._normalize(quote) not in source:
                problems.append(f"{label} {value} не подтверждена: цитаты {quote!r} нет в сообщении. "
                                "Приведи дословную цитату или поставь null.")
            else:
                expected = resolve(quote)
                if expected is None:
                    warnings.append(f"{label} {value} не проверена, выражение «{quote}» календарь не понял.")
                elif expected != value:
                    if field == "date":
                        problems.append(f"«{quote}» — это {expected} ({tools.human_date(expected)}), "
                                        f"а предложено {value} ({tools.human_date(value)}).")
                    else:
                        problems.append(f"«{quote}» — это {expected}, а предложено {value}.")
        place = op.get("place")
        if place and (not known or place != known.get("place")):
            missing = [n for n in re.findall(r"\d+", str(place)) if n not in re.findall(r"\d+", source)]
            if missing:
                problems.append(f"места «{place}» нет в сообщении.")
        return problems, warnings

    def _date(self, quote: str) -> str | None:
        found = tools.resolve_date(quote, self.today)
        return self._tool("resolve_date", {"phrase": quote, "today": self.today.isoformat()},
                          found.isoformat() if found else None)

    def _time(self, quote: str) -> str | None:
        return self._tool("resolve_time", {"phrase": quote}, tools.resolve_time(quote))

    @staticmethod
    def _valid(field: str, value: str) -> bool:
        if field == "time":
            return bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value))
        try:
            return date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False

    @staticmethod
    def _apply(op: dict, schedule: list[dict], number: int) -> dict | None:
        """Применяет операцию к списку событий. Возвращает затронутое событие."""
        if op["op"] == "cancel":
            schedule[:] = [e for e in schedule if e["id"] != op.get("event_id")]
            return None
        if op["op"] == "add":
            event = {"id": f"new{number}", "title": str(op["title"]),
                     "kind": "deadline" if op.get("kind") == "deadline" else "event",
                     "date": op["date"], "time": op.get("time") or None, "place": op.get("place") or None}
            schedule.append(event)
            return event
        event = next(e for e in schedule if e["id"] == op["event_id"])
        for field in ("date", "time", "place"):
            if op.get(field):
                event[field] = op[field]
        return event


def _describe(event: dict) -> str:
    return (f"{event['title']} — {'до ' if event['kind'] == 'deadline' and event['time'] else ''}"
            f"{tools.human_date(event['date'])}, {event['time'] or 'время не указано'}, "
            f"{event['place'] or 'место не указано'}")


def _commit(session: Session, proposal: dict, accepted: list[dict]) -> list[str]:
    """Сохраняет принятые операции в памяти и возвращает строки ответа."""
    memory, lines = session.memory, []
    for number, op in enumerate(accepted, 1):
        old = session.event(op.get("event_id"))
        before = dict(old) if old else None
        event = Checker._apply(op, memory["schedule"], number)
        if op["op"] == "cancel":
            lines.append(f"Отменено: {_describe(before)}" if before
                         else f"Отмена учтена: {op.get('title') or 'занятие'}. В расписании его не было.")
        elif op["op"] == "add":
            event["id"] = f"E{memory['next_id']}"
            memory["next_id"] += 1
            lines.append("Добавлено: " + _describe(event))
        else:
            lines.append("Изменено: " + _describe(event))
    memory["schedule"].sort(key=lambda e: (e["date"], e["time"] or "99"))
    for fact in proposal["remember"]:
        if fact.strip() and fact not in memory["facts"]:
            memory["facts"].append(fact.strip())
            lines.append("Запомнил: " + fact.strip())
    return lines


def handle(session: Session, llm, text: str) -> str:
    """Одно обращение пользователя: от сообщения до ответа. При ошибке LLM память не меняется."""
    memory = session.memory
    memory["turn"] += 1
    extractor, checker = Extractor(llm), Checker(session)
    session.log(USER, EXTRACTOR, "message", text)
    session.log(MEMORY, EXTRACTOR, "memory", "Извлекатель прочитал память",
                {"facts": list(memory["facts"]), "schedule": [dict(e) for e in memory["schedule"]],
                 "last_question": memory["last_question"]})
    proposal = extractor.propose(session, text)
    for attempt in range(MAX_FIXES + 1):
        session.log(EXTRACTOR, CHECKER, "message", "Предлагаю операций: "
                    f"{len(proposal['operations'])}. Проверь.", proposal)
        review = checker.review(proposal, text)
        if not review["errors"] or attempt == MAX_FIXES:
            break
        remark = "Верни исправленное предложение. " + " ".join(review["errors"])
        session.log(CHECKER, EXTRACTOR, "message", remark, {"decision": "return"})
        proposal = extractor.revise(remark)

    decision = {"action": "keep", "question": None}
    if review["gaps"]:
        report = "Даты и время сверены, но нужно решение. " + " ".join(review["gaps"])
        session.log(CHECKER, EXTRACTOR, "message", report, {"decision": "clarify"})
        decision = extractor.decide(text, report)
        target = USER if decision["action"] == "ask" else CHECKER
        session.log(EXTRACTOR, target, "message", decision["question"] or "Оставляю как есть.",
                    {"action": decision["action"], "reason": decision["reason"]})
    elif not review["errors"]:
        session.log(CHECKER, EXTRACTOR, "message", "Принято без замечаний.", {"decision": "accept"})

    lines = _commit(session, proposal, review["accepted"])
    shown = [e for e in memory["schedule"] if e["id"] in proposal["show"]]
    lines += ["По расписанию: " + _describe(e) for e in shown]
    lines += ["Не сохранено, проверьте сами. " + e for e in review["errors"]]
    if decision["question"]:
        lines.append(decision["question"])
    if not lines:
        lines.append("В сообщении нет изменений для вашего расписания.")
    memory["last_question"] = decision["question"]
    answer = "\n".join(lines)
    memory["dialog"] += [{"from": "user", "text": text}, {"from": "app", "text": answer}]
    session.save()
    session.log(EXTRACTOR, MEMORY, "memory", "Память обновлена",
                {"facts": list(memory["facts"]), "schedule": [dict(e) for e in memory["schedule"]],
                 "last_question": memory["last_question"]})
    session.log(EXTRACTOR, USER, "message", answer)
    return answer
