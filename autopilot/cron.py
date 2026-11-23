"""Five-field cron expressions: minute hour day-of-month month day-of-week."""
from __future__ import annotations

from datetime import datetime, timedelta

RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))
DOW_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


class CronError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _number(token: str, field: int) -> int:
    if field == 4 and token.lower() in DOW_NAMES:
        return DOW_NAMES[token.lower()]
    if not token.isdigit():
        raise CronError(f"{token!r} is not a number")
    value = int(token)
    if field == 4 and value == 7:
        return 0
    return value


def _field(text: str, field: int) -> set[int]:
    low, high = RANGES[field]
    values: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if step_text and not step_text.isdigit() or step < 1:
            raise CronError(f"bad step in {part!r}")
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, b = base.split("-", 1)
            start, end = _number(a, field), _number(b, field)
        else:
            start = _number(base, field)
            end = high if step_text else start
        if start < low or end > high or start > end:
            raise CronError(f"{part!r} is out of range {low}-{high}")
        values.update(range(start, end + 1, step))
    return values


class Cron:
    def __init__(self, expr: str):
        parts = expr.split()
        if len(parts) != 5:
            raise CronError(f"{expr!r} does not have five fields")
        self.expr = expr
        self.minute, self.hour, self.dom, self.month, self.dow = (
            _field(text, i) for i, text in enumerate(parts)
        )
        self._dom_any = parts[2] == "*"
        self._dow_any = parts[4] == "*"

    def matches(self, when: datetime) -> bool:
        if when.minute not in self.minute or when.hour not in self.hour or when.month not in self.month:
            return False
        dom_ok = when.day in self.dom
        dow_ok = (when.isoweekday() % 7) in self.dow
        if self._dom_any or self._dow_any:
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def last_at_or_before(self, now: datetime, floor: datetime) -> datetime | None:
        """Most recent matching minute in (floor, now], or None."""
        when = now.replace(second=0, microsecond=0)
        while when > floor:
            if self.matches(when):
                return when
            when -= timedelta(minutes=1)
        return None
