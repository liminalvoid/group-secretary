"""Инструменты проверяющего: обычные функции без обращения к модели."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEKDAY_STEMS = [
    ("понедельник", 0), ("вторник", 1), ("сред", 2), ("четверг", 3),
    ("пятниц", 4), ("суббот", 5), ("воскресень", 6),
]
MONTH_STEMS = ["январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август",
               "сентябр", "октябр", "ноябр", "декабр"]
PAIR_MINUTES = 90  # длительность пары: ближе этого два занятия считаются пересечением


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()


def _with_year(day: int, month: int, today: date) -> date | None:
    """Дата без года: ближайшая, но недавнее прошлое не переносим на год вперёд."""
    try:
        found = date(today.year, month, day)
        if (today - found).days > 60:
            found = date(today.year + 1, month, day)
        return found
    except ValueError:
        return None


def resolve_date(phrase: str, today: date) -> date | None:
    """Переводит «в четверг», «в след вторник», «15 октября» в дату.

    «Следующий <день>» — этот день на следующей календарной неделе.
    Возвращает None, если выражение не распознано.
    """
    text = _normalize(phrase)
    if "послезавтра" in text:
        return today + timedelta(days=2)
    if "завтра" in text:
        return today + timedelta(days=1)
    if "сегодня" in text:
        return today
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if iso:
        try:
            return date(*map(int, iso.groups()))
        except ValueError:
            return None
    dotted = re.search(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?!\d)", text)
    if dotted:
        day, month, year = dotted.groups()
        try:
            return date(int(year), int(month), int(day)) if year else _with_year(int(day), int(month), today)
        except ValueError:
            return None
    named = re.search(r"\b(\d{1,2})(?:-?го)? ([а-я]+)", text)
    if named:
        for number, stem in enumerate(MONTH_STEMS, 1):
            word = named.group(2)
            if word.startswith(stem) if stem != "ма" else word in ("мая", "май"):
                return _with_year(int(named.group(1)), number, today)
    after = re.search(r"через (?:(\d+) )?(день|дня|дней|неделю|недели|недель)\b", text)
    if after:
        count = int(after.group(1) or 1)
        return today + timedelta(days=count * (7 if after.group(2).startswith("недел") else 1))
    for stem, number in WEEKDAY_STEMS:
        if re.search(rf"\b{stem}", text):
            if re.search(r"\bслед", text):
                monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
                return monday + timedelta(days=number)
            return today + timedelta(days=(number - today.weekday() - 1) % 7 + 1)
    return None


def resolve_time(phrase: str) -> str | None:
    """Переводит «в 10», «14:30», «в 5 вечера» в HH:MM. None, если не распознано."""
    text = _normalize(phrase)
    if re.search(r"позже|раньше|через|\bпол", text):
        return None  # относительное время: нужен ответ человека
    if "полдень" in text:
        return "12:00"
    found = re.search(r"(?<!\d)(\d{1,2})(?:[:.](\d{2}))?(?!\d)", text)
    if not found:
        return None
    hour, minute = int(found.group(1)), int(found.group(2) or 0)
    if re.search(r"вечера|\bдня\b", text) and hour < 12:
        hour += 12
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def find_conflicts(event: dict, schedule: list[dict]) -> list[dict]:
    """Занятия того же дня, которые начинаются ближе чем через одну пару."""
    if event.get("kind") == "deadline" or not event.get("time"):
        return []
    start = datetime.fromisoformat(f"{event['date']}T{event['time']}")
    result = []
    for other in schedule:
        if other["id"] == event.get("id") or other.get("kind") == "deadline" or not other.get("time"):
            continue
        other_start = datetime.fromisoformat(f"{other['date']}T{other['time']}")
        if abs((start - other_start).total_seconds()) < PAIR_MINUTES * 60:
            result.append(other)
    return result


def human_date(value: str) -> str:
    day = date.fromisoformat(value)
    return f"{day:%d.%m.%Y}, {WEEKDAYS[day.weekday()]}"


def to_ics(schedule: list[dict]) -> str:
    """Расписание в формате iCalendar для импорта в календарь."""
    def esc(value: str) -> str:
        return re.sub(r"([\\;,])", r"\\\1", value).replace("\n", " ")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//group-secretary//RU"]
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    for event in schedule:
        day = date.fromisoformat(event["date"])
        lines += ["BEGIN:VEVENT", f"UID:{event['id']}-{event['date']}@group-secretary", f"DTSTAMP:{stamp}"]
        if event.get("time"):
            start = datetime.fromisoformat(f"{event['date']}T{event['time']}")
            minutes = 0 if event.get("kind") == "deadline" else PAIR_MINUTES
            lines += [f"DTSTART:{start:%Y%m%dT%H%M%S}",
                      f"DTEND:{start + timedelta(minutes=minutes):%Y%m%dT%H%M%S}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
                      f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
        lines.append("SUMMARY:" + esc(("Срок: " if event.get("kind") == "deadline" else "") + event["title"]))
        if event.get("place"):
            lines.append("LOCATION:" + esc(event["place"]))
        lines.append("END:VEVENT")
    return "\r\n".join(lines + ["END:VCALENDAR", ""])
