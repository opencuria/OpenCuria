"""Pure one-time and recurring schedule calculations with explicit DST policy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_CRON_EXPRESSIONS = 32
MAX_CRON_LENGTH = 1000
# Covers Feb 29 schedules across a skipped leap year (e.g. 2100).
_CRON_SEARCH_DAYS = 366 * 9

_MONTH_NAMES = {
    name: index
    for index, name in enumerate(
        [
            "JAN",
            "FEB",
            "MAR",
            "APR",
            "MAY",
            "JUN",
            "JUL",
            "AUG",
            "SEP",
            "OCT",
            "NOV",
            "DEC",
        ],
        start=1,
    )
}
_DAY_NAMES = {
    name: index
    for index, name in enumerate(["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"])
}
_MACROS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


def valid_timezone(value: str) -> ZoneInfo:
    """Resolve an IANA zone or raise a user-facing validation error."""
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, TypeError) as exc:
        raise ValueError(f"Unknown IANA timezone: {value}") from exc


@dataclass(frozen=True)
class CronSpec:
    """One parsed five-field cron expression (Vixie semantics)."""

    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday … 6 = Saturday
    day_restricted: bool
    weekday_restricted: bool

    def matches_date(self, day: date) -> bool:
        """Whether the expression may fire on *day* (month and day fields)."""
        if day.month not in self.months:
            return False
        dom = day.day in self.days
        dow = (day.weekday() + 1) % 7 in self.weekdays
        # Classic cron: when both day fields are restricted either may match.
        if self.day_restricted and self.weekday_restricted:
            return dom or dow
        return dom and dow


def _parse_value(raw: str, names: dict[str, int], label: str) -> int:
    upper = raw.upper()
    if upper in names:
        return names[upper]
    if not raw.isdigit():
        raise ValueError(f"Invalid {label} value '{raw}' in cron expression")
    return int(raw)


def _parse_field(
    raw: str, low: int, high: int, label: str, names: dict[str, int] | None = None
) -> set[int]:
    names = names or {}
    values: set[int] = set()
    for part in raw.split(","):
        if not part:
            raise ValueError(f"Empty list item in cron {label} field")
        base, _, step_raw = part.partition("/")
        step = 1
        if step_raw:
            if not step_raw.isdigit() or int(step_raw) < 1:
                raise ValueError(f"Invalid step '/{step_raw}' in cron {label} field")
            step = int(step_raw)
        if base in {"*", "?"}:
            start, end = low, high
        elif "-" in base:
            start_raw, end_raw = base.split("-", 1)
            start = _parse_value(start_raw, names, label)
            end = _parse_value(end_raw, names, label)
        else:
            start = _parse_value(base, names, label)
            end = high if step_raw else start
        if not (low <= start <= high and low <= end <= high):
            raise ValueError(f"Cron {label} values must be between {low} and {high}")
        if start > end:
            raise ValueError(f"Invalid range '{base}' in cron {label} field")
        values.update(range(start, end + 1, step))
    return values


def parse_cron(expression: str) -> CronSpec:
    """Parse ``minute hour day-of-month month day-of-week`` or a macro."""
    text = " ".join(expression.split())
    text = _MACROS.get(text.lower(), text)
    fields = text.split(" ")
    if len(fields) != 5:
        raise ValueError(
            "Cron expressions need 5 fields: minute hour day-of-month month day-of-week"
        )
    minute, hour, dom, month, dow = fields
    weekdays = _parse_field(dow, 0, 7, "day-of-week", _DAY_NAMES)
    if 7 in weekdays:
        weekdays = (weekdays - {7}) | {0}
    return CronSpec(
        minutes=tuple(sorted(_parse_field(minute, 0, 59, "minute"))),
        hours=tuple(sorted(_parse_field(hour, 0, 23, "hour"))),
        days=frozenset(_parse_field(dom, 1, 31, "day-of-month")),
        months=frozenset(_parse_field(month, 1, 12, "month", _MONTH_NAMES)),
        weekdays=frozenset(weekdays),
        day_restricted=not dom.startswith(("*", "?")),
        weekday_restricted=not dow.startswith(("*", "?")),
    )


def split_cron_expressions(value: str) -> list[str]:
    """Split ``;``/newline separated expressions into normalized parts."""
    return [
        " ".join(part.split()) for part in re.split(r"[;\n]", value) if part.strip()
    ]


def normalize_cron_expression(value: object) -> str:
    """Validate one or more cron expressions and return the canonical text."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("cron_expression is required for cron recurrence")
    if len(value) > MAX_CRON_LENGTH:
        raise ValueError(
            f"cron_expression must be at most {MAX_CRON_LENGTH} characters"
        )
    parts = split_cron_expressions(value)
    if len(parts) > MAX_CRON_EXPRESSIONS:
        raise ValueError(
            f"Use at most {MAX_CRON_EXPRESSIONS} cron expressions per task"
        )
    specs = [parse_cron(part) for part in parts]
    today = datetime.now(UTC).date()
    for part, spec in zip(parts, specs, strict=True):
        if not any(
            spec.matches_date(today + timedelta(days=offset))
            for offset in range(_CRON_SEARCH_DAYS)
        ):
            raise ValueError(f"Cron expression '{part}' never matches a date")
    return "; ".join(parts)


def _local_instant(day: date, at: time, zone: ZoneInfo) -> datetime | None:
    """UTC instant of a local wall time, or ``None`` inside a DST gap."""
    naive = datetime.combine(day, at.replace(tzinfo=None))
    instant = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if instant.astimezone(zone).replace(tzinfo=None) != naive:
        return None  # Nonexistent wall time (spring-forward gap).
    return instant


def _first_instant(
    day: date, at: time, zone: ZoneInfo, after_utc: datetime
) -> datetime | None:
    instant = _local_instant(day, at, zone)
    return instant if instant is not None and instant > after_utc else None


def _once_occurrence(
    after: datetime, run_date: date | None, at: time, zone: ZoneInfo
) -> datetime:
    if run_date is None:
        raise ValueError("run_date is required for once recurrence")
    instant = _local_instant(run_date, at, zone)
    if instant is None:
        raise ValueError("local_time does not exist on run_date in this timezone")
    if instant <= after.astimezone(UTC):
        raise ValueError("run_date and local_time must be in the future")
    return instant


def _first_cron_instant(
    day: date, specs: list[CronSpec], zone: ZoneInfo, after_utc: datetime
) -> datetime | None:
    """Return the earliest instant on *day* after *after_utc* any spec matches."""
    best: datetime | None = None
    for spec in specs:
        if not spec.matches_date(day):
            continue
        for hour in spec.hours:
            found = next(
                (
                    instant
                    for minute in spec.minutes
                    if (
                        instant := _first_instant(
                            day, time(hour, minute), zone, after_utc
                        )
                    )
                    is not None
                ),
                None,
            )
            if found is not None:
                if best is None or found < best:
                    best = found
                break
    return best


def _next_cron_occurrence(after: datetime, expression: str, zone: ZoneInfo) -> datetime:
    specs = [parse_cron(part) for part in split_cron_expressions(expression)]
    if not specs:
        raise ValueError("cron_expression is required for cron recurrence")
    after_utc = after.astimezone(UTC)
    current = after.astimezone(zone).date()
    for offset in range(_CRON_SEARCH_DAYS):
        best = _first_cron_instant(
            current + timedelta(days=offset), specs, zone, after_utc
        )
        if best is not None:
            return best
    raise ValueError("Could not calculate next occurrence")


@dataclass(frozen=True)
class Schedule:
    """When a task runs: its cadence, local time and IANA time zone.

    ``weekdays`` (0 = Monday ... 6 = Sunday) serve weekly schedules,
    ``cron_expression`` cron schedules and ``run_date`` one-time schedules.
    """

    recurrence: str
    local_time: time
    timezone_name: str
    weekdays: tuple[int, ...] = ()
    cron_expression: str = ""
    run_date: date | None = None

    def fields(self) -> dict[str, object]:
        """Return the schedule as the task's model fields."""
        return {
            "recurrence": self.recurrence,
            "weekdays": list(self.weekdays),
            "cron_expression": self.cron_expression,
            "run_date": self.run_date,
            "local_time": self.local_time,
            "timezone_name": self.timezone_name,
        }


def _next_daily_or_weekly(
    after: datetime, schedule: Schedule, zone: ZoneInfo
) -> datetime:
    days = sorted(set(schedule.weekdays))
    weekly = schedule.recurrence == "weekly"
    if weekly and (not days or any(day not in range(7) for day in days)):
        raise ValueError("weekly recurrence requires weekdays from 0 (Mon) to 6 (Sun)")
    if not weekly and days:
        raise ValueError("daily recurrence does not accept weekdays")
    after_utc = after.astimezone(UTC)
    current = after.astimezone(zone).date()
    # Seven days finds at least one weekly weekday; extra space handles DST gaps.
    for offset in range(15):
        day = current + timedelta(days=offset)
        if weekly and day.weekday() not in days:
            continue
        instant = _first_instant(day, schedule.local_time, zone, after_utc)
        if instant is not None:
            return instant
    raise ValueError("Could not calculate next occurrence")


def next_occurrence(schedule: Schedule, *, after: datetime) -> datetime:
    """Find the next valid local occurrence strictly after an instant.

    Nonexistent wall times are skipped. Ambiguous times select fold=0, so the
    occurrence is run once at the first instant matching that wall time. A
    ``once`` schedule has exactly one occurrence on ``run_date``; a past or
    nonexistent wall time raises instead of moving to another date.
    """
    if after.tzinfo is None:
        raise ValueError("after must be timezone-aware")
    zone = valid_timezone(schedule.timezone_name)
    if schedule.recurrence == "once":
        return _once_occurrence(after, schedule.run_date, schedule.local_time, zone)
    if schedule.recurrence == "cron":
        return _next_cron_occurrence(after, schedule.cron_expression, zone)
    if schedule.recurrence not in {"daily", "weekly"}:
        raise ValueError("recurrence must be once, daily, weekly or cron")
    return _next_daily_or_weekly(after, schedule, zone)
