"""Five-field cron expressions: minute hour day-of-month month day-of-week."""
from __future__ import annotations

from datetime import datetime, timedelta
from itertools import groupby

RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))
DOW_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


class CronError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


_BARE = {
    "daily": "0 9 * * *",
    "weekdays": "0 9 * * 1-5",
    "weekly": "0 9 * * 1",
}


def expand_schedule(expr: str) -> str:
    """Turn daily / weekly[@day][@HH:MM] into five-field cron; leave five-field cron unchanged."""
    text = (expr or "").strip()
    if not text:
        raise CronError("empty triggerSchedule")
    if text in _BARE:
        return _BARE[text]
    if " " in text:
        return text  # five-field (or invalid) cron — Cron validates
    # alias forms: daily@HH:MM | weekly@day | weekly@day@HH:MM
    head, _, rest = text.partition("@")
    if not rest:
        raise CronError(f"{expr!r} is not a cron expression or known alias (daily, weekdays, weekly)")
    if head == "daily":
        minute, hour = _parse_hhmm(rest)
        return f"{minute} {hour} * * *"
    if head == "weekly":
        day_part, _, time_part = rest.partition("@")
        if not time_part and rest != day_part:
            raise CronError(f"{expr!r} is not a cron expression or known alias (daily, weekdays, weekly)")
        dow = _parse_dow(day_part)
        if time_part:
            minute, hour = _parse_hhmm(time_part)
        else:
            minute, hour = 0, 9
        return f"{minute} {hour} * * {dow}"
    raise CronError(f"{expr!r} is not a cron expression or known alias (daily, weekdays, weekly)")


def _parse_hhmm(token: str) -> tuple[int, int]:
    if len(token) != 5 or token[2] != ":" or not token[:2].isdigit() or not token[3:].isdigit():
        raise CronError(f"{token!r} is not HH:MM")
    hour, minute = int(token[:2]), int(token[3:])
    if hour > 23 or minute > 59:
        raise CronError(f"{token!r} is out of range")
    return minute, hour


def _parse_dow(token: str) -> int:
    key = token.lower()
    if key in DOW_NAMES:
        return DOW_NAMES[key]
    if token.isdigit():
        value = int(token)
        if value == 7:
            return 0
        if 0 <= value <= 6:
            return value
    raise CronError(f"{token!r} is not a weekday (sun…sat or 0–6)")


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
        if step_text and (not step_text.isdigit() or int(step_text) < 1):
            raise CronError(f"bad step in {part!r}")
        step = int(step_text) if step_text else 1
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


WEEKDAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
MONTHS = ("January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")


def _describe_values(values: set[int], label=str) -> str:
    parts = []
    for _, group in groupby(enumerate(sorted(values)), key=lambda pair: pair[1] - pair[0]):
        run = [label(value) for _, value in group]
        parts.extend(run if len(run) < 3 else [f"{run[0]}–{run[-1]}"])
    return ", ".join(parts)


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

    def description(self) -> str:
        fixed_time = len(self.minute) == len(self.hour) == 1
        if fixed_time:
            time = f"At {min(self.hour):02d}:{min(self.minute):02d}"
        elif len(self.minute) == 60:
            time = "Every minute"
        else:
            minutes = _describe_values(self.minute, lambda minute: f":{minute:02d}")
            time = f"At {minutes} past the hour"
        if len(self.hour) != 24 and not fixed_time:
            hours = _describe_values(self.hour, lambda hour: f"{hour:02d}:00")
            time += f" during the hours starting at {hours}"

        if fixed_time and self._dom_any and len(self.month) == 12:
            if self._dow_any:
                return f"Daily {time.lower()}"
            if self.dow == {1, 2, 3, 4, 5}:
                return f"Weekdays {time.lower()}"
            if len(self.dow) == 1:
                return f"{WEEKDAYS[min(self.dow)]}s {time.lower()}"

        days = []
        # Cron joins restricted day-of-month and day-of-week fields with OR.
        if not self._dom_any:
            unit = "day" if len(self.dom) == 1 else "days"
            days.append(f"{unit} {_describe_values(self.dom)} of the month")
        if not self._dow_any:
            days.append(_describe_values(self.dow, WEEKDAYS.__getitem__))
        if days:
            time += " on " + " or ".join(days)
        if len(self.month) != 12:
            time += " in " + _describe_values(self.month, lambda month: MONTHS[month - 1])
        return time

    def next_after(self, now: datetime) -> datetime | None:
        """Next matching wall-clock minute, including leap day across a skipped century."""
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        times = [(hour, minute) for hour in sorted(self.hour) for minute in sorted(self.minute)]
        if not times:
            return None
        for _ in range(8 * 366 + 1):
            if day.month in self.month:
                first = day.replace(hour=times[0][0], minute=times[0][1])
                if self.matches(first):
                    for hour, minute in times:
                        candidate = day.replace(hour=hour, minute=minute)
                        if candidate > now:
                            return candidate
            day += timedelta(days=1)
        return None

    def last_at_or_before(self, now: datetime, floor: datetime) -> datetime | None:
        """Most recent matching minute in (floor, now], or None."""
        when = now.replace(second=0, microsecond=0)
        while when > floor:
            if self.matches(when):
                return when
            when -= timedelta(minutes=1)
        return None
