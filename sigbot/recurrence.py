"""Repeating reminders: rule validation, next-occurrence math and wording.

A rule is a small dict stored as JSON with the reminder:
    {"freq": "daily"|"weekly"|"monthly"|"yearly", "interval": 1..52,
     "weekdays": ["mon", …]}   (weekly only; default = the first occurrence's weekday)
plus, added by `anchored` when the reminder is created, the first occurrence's
"day" (monthly) or "month" and "day" (yearly), so a series on the 31st or on Feb 29
comes back to it after a shorter month or a non-leap year.

Times are stepped in local wall-clock time (the timezone of the datetime passed in),
so "every day 09:00" stays at 09:00 across DST changes. Nothing is more frequent
than daily by construction.
"""
from __future__ import annotations

import calendar
from collections.abc import Iterator
from datetime import date, datetime, timedelta

FREQS = ("daily", "weekly", "monthly", "yearly")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WORKDAYS = WEEKDAYS[:5]
FULL_NAMES = {f"{d}day": d for d in ("mon", "fri", "sun")} | {
    "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "saturday": "sat"}  # "monday" -> "mon"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")  # not locale-dependent
MAX_INTERVAL = 52
USER_KEYS = {"freq", "interval", "weekdays"}
UNITS = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}


def parse_rule(obj) -> dict:
    """A validated, normalised rule from the model's `repeat` argument; ValueError explains what's wrong."""
    if not isinstance(obj, dict):
        raise ValueError('repeat must be an object like {"freq": "weekly"}')
    if unknown := sorted(set(obj) - USER_KEYS):
        raise ValueError(f"unknown repeat field(s): {', '.join(unknown)}; use freq, interval and weekdays")
    freq = obj.get("freq")
    if freq not in FREQS:
        raise ValueError("repeat freq must be daily, weekly, monthly or yearly (nothing more often than daily)")
    interval = obj.get("interval", 1)
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= MAX_INTERVAL:
        raise ValueError(f"repeat interval must be a whole number from 1 to {MAX_INTERVAL}")
    rule = {"freq": freq, "interval": interval}
    if (weekdays := obj.get("weekdays")) is not None:
        if freq != "weekly":
            raise ValueError("weekdays are only for freq weekly")
        rule["weekdays"] = _weekdays(weekdays)
    return rule


def _weekdays(value) -> list[str]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        raise ValueError('weekdays must be a list like ["mon", "thu"] or "weekdays" for Mon–Fri')
    days: set[str] = set()
    for item in items:
        name = str(item).strip().lower()
        if name == "weekdays":
            days.update(WORKDAYS)
            continue
        name = FULL_NAMES.get(name, name)
        if name not in WEEKDAYS:
            raise ValueError(f"unknown weekday {item!r}: use mon, tue, wed, thu, fri, sat, sun or \"weekdays\"")
        days.add(name)
    return [d for d in WEEKDAYS if d in days]


def anchored(rule: dict, first: datetime) -> dict:
    """The rule with the first occurrence's day (monthly) or month and day (yearly) kept in it."""
    if rule["freq"] == "monthly":
        return {**rule, "day": first.day}
    if rule["freq"] == "yearly":
        return {**rule, "month": first.month, "day": first.day}
    return dict(rule)


def first_occurrence(now: datetime, at, rule: dict) -> datetime:
    """The earliest rule-consistent datetime strictly after `now`, computed by code scanning forward
    (trivial arithmetic, microseconds even for a yearly rule). `rule` must be fully anchored:
    weekly carries its weekdays, monthly its day, yearly its month and day. The model's `when`
    supplies only the time of day and those anchors — never the date: a date it invents can
    silently skip occurrences the user asked for ("every weekday" created Saturday must first
    run Monday, not whatever day the model happened to write down). Interval plays no part in
    the scan: the first occurrence is the anchor the interval then counts from."""
    for ahead in range(800):  # even a yearly rule matches within a little over a year
        day = (now + timedelta(days=ahead)).date()
        freq = rule["freq"]
        if freq == "weekly":
            match = WEEKDAYS[day.weekday()] in rule["weekdays"]
        elif freq == "monthly":
            match = day.day == min(rule["day"], calendar.monthrange(day.year, day.month)[1])
        elif freq == "yearly":
            match = (day.month, day.day) == (
                rule["month"], min(rule["day"], calendar.monthrange(day.year, rule["month"])[1]))
        else:  # daily
            match = True
        if match:
            candidate = datetime.combine(day, at, tzinfo=now.tzinfo)
            if candidate > now:
                return candidate
    raise AssertionError("unreachable: every freq matches within the scan window")


def next_occurrence(prev_due: datetime, rule: dict, after: datetime) -> datetime:
    """The first occurrence strictly after `after` (and after `prev_due`), stepping from
    `prev_due` in its own timezone so the local time of day is kept. Both are tz-aware."""
    tz = prev_due.tzinfo
    for local in _candidates(prev_due.replace(tzinfo=None), rule):
        due = local.replace(tzinfo=tz)
        if due > after:
            return due
    raise AssertionError("unreachable: candidates never end")


def _candidates(local: datetime, rule: dict) -> Iterator[datetime]:
    """Occurrences after `local` (naive local time), in order, without end."""
    freq, interval, at = rule["freq"], int(rule.get("interval", 1)), local.time()
    k = 0
    while True:
        k += 1
        if freq == "daily":
            yield local + timedelta(days=k * interval)
        elif freq == "weekly":
            if k == 1:  # the rest of this week first
                yield from (d for d in _week(local, rule, 0) if d > local)
            yield from _week(local, rule, k * interval)
        elif freq == "monthly":
            months = local.month - 1 + k * interval
            year, month = local.year + months // 12, months % 12 + 1
            yield datetime.combine(_clamped(year, month, rule.get("day", local.day)), at)
        elif freq == "yearly":
            yield datetime.combine(
                _clamped(local.year + k * interval, rule.get("month", local.month), rule.get("day", local.day)), at
            )
        else:
            raise ValueError(f"unknown repeat freq {freq!r}")


def _week(local: datetime, rule: dict, weeks_on: int) -> list[datetime]:
    monday = local.date() - timedelta(days=local.weekday()) + timedelta(weeks=weeks_on)
    days = [WEEKDAYS.index(d) for d in rule.get("weekdays") or [WEEKDAYS[local.weekday()]]]
    return [datetime.combine(monday + timedelta(days=d), local.time()) for d in sorted(days)]


def _clamped(year: int, month: int, day: int) -> date:
    """That day of the month, or the month's last day if it is shorter (31st -> 30th, Feb 29 -> 28)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def describe(rule: dict, due: datetime) -> str:
    """How list_reminders shows a rule, e.g. "every 2 weeks Mon/Thu 08:30"; `due` is an occurrence in local time."""
    return f"{cadence(rule, due)} {due:%H:%M}"


def cadence(rule: dict, due: datetime) -> str:
    """A rule without its time of day, e.g. "every 2 weeks Mon/Thu"."""
    freq, interval = rule["freq"], int(rule.get("interval", 1))
    # a broken rule still has to render — the ⏰ ended line exists precisely for series whose
    # rule can't be evaluated anymore, and a renderer that dies there would lose the receipt too
    unit = UNITS.get(freq, freq)
    every = f"every {interval} {unit}s" if interval > 1 else f"every {unit}"
    if freq == "daily":
        return every
    if freq == "weekly":
        days = rule.get("weekdays") or [WEEKDAYS[due.weekday()]]
        if interval == 1:
            return "every weekday" if days == list(WORKDAYS) else f"every {_days(days)}"
        return f"{every} {_days(days)}"
    if freq == "monthly":
        return f"{every} on the {_ordinal(rule.get('day', due.day))}"
    month = MONTHS[rule.get("month", due.month) - 1]
    return f"{every} on {month} {rule.get('day', due.day)}"


def _days(days: list[str]) -> str:
    return "/".join(d.capitalize() for d in days)


def _ordinal(n: int) -> str:
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
