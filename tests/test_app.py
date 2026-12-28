import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import calendar_tools as tools
from agents import handle
from llm import parse_json
from memory import Session

MONDAY = date(2026, 10, 12)


class FakeLLM:
    """Возвращает заранее заданные ответы и запоминает запросы."""
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def ask_json(self, messages):
        self.requests.append([dict(m) for m in messages])
        return self.answers.pop(0)


def op(kind="add", **fields):
    base = dict(op=kind, event_id=None, title="Консультация", kind="event", date=None, date_text=None,
                time=None, time_text=None, place=None)
    return {**base, **fields}


def plan(*operations, remember=(), show=()):
    return {"operations": list(operations), "remember": list(remember), "show": list(show)}


class Tools(unittest.TestCase):
    def test_dates(self):
        for phrase, expected in {
            "в четверг": "2026-10-15", "в след вторник": "2026-10-20", "в следующую среду": "2026-10-21",
            "в понедельник": "2026-10-19", "завтра": "2026-10-13", "послезавтра": "2026-10-14",
            "15 октября": "2026-10-15", "3 мая": "2027-05-03", "20.10": "2026-10-20", "через неделю": "2026-10-19",
        }.items():
            self.assertEqual(tools.resolve_date(phrase, MONDAY).isoformat(), expected, phrase)
        self.assertEqual(tools.resolve_date("в след вторник", date(2026, 10, 15)).isoformat(), "2026-10-20")
        for phrase in ("когда-нибудь", "31.02", "2026-13-01"):
            self.assertIsNone(tools.resolve_date(phrase, MONDAY), phrase)

    def test_times(self):
        for phrase, expected in {"в 10": "10:00", "до 18:00": "18:00", "в 5 вечера": "17:00",
                                 "9.30": "09:30", "на час позже": None, "в 25": None, "в полпятого": None}.items():
            self.assertEqual(tools.resolve_time(phrase), expected, phrase)

    def test_json_in_fence(self):
        self.assertEqual(parse_json('Вот:\n```json\n{"a": 1}\n```'), {"a": 1})

    def test_ics(self):
        text = tools.to_ics([{"id": "E1", "title": "БД, лаба", "kind": "event", "date": "2026-10-20",
                              "time": "14:30", "place": None}])
        self.assertIn("DTSTART:20261020T143000", text)
        self.assertIn("SUMMARY:БД\\, лаба", text)


class Dialog(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session = Session(Path(self.temp.name) / "s", MONDAY)

    def test_wrong_date_is_returned_and_fixed(self):
        wrong = op(date="2026-10-19", date_text="в след вторник", time="14:30", time_text="в 14:30")
        llm = FakeLLM(plan(wrong), plan({**wrong, "date": "2026-10-20"}))
        handle(self.session, llm, "в след вторник в 14:30 консультация")
        self.assertEqual(self.session.memory["schedule"][0]["date"], "2026-10-20")
        self.assertIn("вторник", llm.requests[1][-1]["content"])

    def test_unfixed_event_is_not_saved(self):
        wrong = op(date="2026-10-15", date_text="в четверг", time="10:30", time_text="в 10")
        answer = handle(self.session, FakeLLM(*[plan(wrong)] * 3), "в четверг в 10 консультация")
        self.assertEqual(self.session.memory["schedule"], [])
        self.assertIn("Не сохранено", answer)

    def test_question_then_answer_uses_memory(self):
        llm = FakeLLM(plan(op(date="2026-10-20", date_text="в след вторник"), remember=["2 подгруппа"]),
                      {"action": "ask", "question": "Во сколько консультация?", "reason": ""},
                      plan(op("update", event_id="E1", time="14:30", time_text="в 14:30")))
        self.assertIn("Во сколько", handle(self.session, llm, "в след вторник консультация"))
        self.session = Session(self.session.folder)  # память читается с диска
        handle(self.session, llm, "в 14:30")
        self.assertEqual(len(self.session.memory["schedule"]), 1)
        self.assertEqual(self.session.memory["schedule"][0]["time"], "14:30")
        self.assertIn("2 подгруппа", llm.requests[2][1]["content"])
        self.assertIn("Во сколько консультация?", llm.requests[2][1]["content"])

    def test_conflict_reaches_extractor(self):
        first = op(date="2026-10-20", date_text="20.10", time="14:30", time_text="14:30")
        second = op(title="Лаба", date="2026-10-20", date_text="20.10", time="14:00", time_text="14:00")
        llm = FakeLLM(plan(first), plan(second), {"action": "ask", "question": "Куда пойдёте?", "reason": ""})
        handle(self.session, llm, "20.10 14:30 консультация")
        handle(self.session, llm, "20.10 14:00 лаба")
        self.assertIn("пересекается", llm.requests[2][1]["content"])

    def test_cancel_unknown_and_invented_place(self):
        answer = handle(self.session, FakeLLM(plan(op("cancel", title="Философия"))), "философии не будет")
        self.assertIn("В расписании его не было", answer)
        bad = op(date="2026-10-13", date_text="завтра", time="10:00", time_text="в 10", place="ауд. 999")
        handle(self.session, FakeLLM(*[plan(bad)] * 3), "завтра в 10 консультация")
        self.assertEqual(self.session.memory["schedule"], [])


if __name__ == "__main__":
    unittest.main()
