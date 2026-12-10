from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from sigbot.recurrence import anchored, describe, next_occurrence, parse_rule

SEOUL = ZoneInfo("Asia/Seoul")
BERLIN = ZoneInfo("Europe/Berlin")


def seoul(*args):
    return datetime(*args, tzinfo=SEOUL)


def berlin(*args):
    return datetime(*args, tzinfo=BERLIN)


# --- parse_rule ---

def test_parse_rule_defaults_and_normalises():
    assert parse_rule({"freq": "daily"}) == {"freq": "daily", "interval": 1}
    assert parse_rule({"freq": "weekly", "interval": 2, "weekdays": ["thu", "Mon", "thu"]}) == {
        "freq": "weekly", "interval": 2, "weekdays": ["mon", "thu"]}
    assert parse_rule({"freq": "weekly", "weekdays": ["Monday", "friday"]})["weekdays"] == ["mon", "fri"]


@pytest.mark.parametrize("weekdays", ["weekdays", ["weekdays"]])
def test_weekdays_shorthand_is_monday_to_friday(weekdays):
    assert parse_rule({"freq": "weekly", "weekdays": weekdays})["weekdays"] == ["mon", "tue", "wed", "thu", "fri"]


@pytest.mark.parametrize("rule, message", [
    ({"freq": "hourly"}, "daily, weekly, monthly or yearly"),
    ({"freq": "minutely", "interval": 5}, "daily, weekly, monthly or yearly"),
    ({}, "daily, weekly, monthly or yearly"),
    ({"freq": "daily", "interval": 0}, "1 to 52"),
    ({"freq": "daily", "interval": 53}, "1 to 52"),
    ({"freq": "daily", "interval": "2"}, "1 to 52"),
    ({"freq": "daily", "interval": True}, "1 to 52"),
    ({"freq": "daily", "weekdays": ["mon"]}, "only for freq weekly"),
    ({"freq": "weekly", "weekdays": ["mon", "xyz"]}, "xyz"),
    ({"freq": "weekly", "weekdays": []}, "weekday"),
    ({"freq": "daily", "hours": 3}, "hours"),
    ({"freq": "daily", "day": 3}, "day"),  # internal anchor keys can't be passed in
    ("daily", "object"),
])
def test_parse_rule_rejects(rule, message):
    with pytest.raises(ValueError, match=message):
        parse_rule(rule)


def test_anchored_keeps_the_first_day_for_monthly_and_yearly():
    first = seoul(2027, 1, 31, 9, 0)
    assert anchored(parse_rule({"freq": "monthly"}), first) == {"freq": "monthly", "interval": 1, "day": 31}
    assert anchored(parse_rule({"freq": "yearly"}), first) == {"freq": "yearly", "interval": 1, "month": 1, "day": 31}
    assert anchored(parse_rule({"freq": "daily"}), first) == {"freq": "daily", "interval": 1}


# --- next_occurrence ---

def test_daily_and_every_n_days():
    due = seoul(2026, 10, 30, 8, 30)
    assert next_occurrence(due, {"freq": "daily", "interval": 1}, after=due) == seoul(2026, 10, 31, 8, 30)
    assert next_occurrence(due, {"freq": "daily", "interval": 3}, after=due) == seoul(2026, 11, 2, 8, 30)
    # across a month end and strictly after `after`
    assert next_occurrence(due, {"freq": "daily", "interval": 3}, after=seoul(2026, 11, 2, 8, 30)) == seoul(2026, 11, 5, 8, 30)


def test_next_is_the_first_occurrence_after_a_long_gap():
    due = seoul(2026, 10, 1, 9, 0)
    after = seoul(2026, 10, 20, 12, 0)  # bot was down for weeks
    assert next_occurrence(due, {"freq": "daily", "interval": 1}, after=after) == seoul(2026, 10, 21, 9, 0)
    assert next_occurrence(due, {"freq": "daily", "interval": 2}, after=after) == seoul(2026, 10, 21, 9, 0)
    assert next_occurrence(due, {"freq": "weekly", "interval": 1}, after=after) == seoul(2026, 10, 22, 9, 0)


def test_weekly_defaults_to_the_first_occurrences_weekday():
    sun = seoul(2026, 11, 1, 20, 0)
    assert next_occurrence(sun, {"freq": "weekly", "interval": 1}, after=sun) == seoul(2026, 11, 8, 20, 0)
    assert next_occurrence(sun, {"freq": "weekly", "interval": 3}, after=sun) == seoul(2026, 11, 22, 20, 0)


def test_weekly_with_weekdays_wraps_to_next_week():
    rule = {"freq": "weekly", "interval": 1, "weekdays": ["mon", "thu"]}
    mon = seoul(2026, 11, 2, 8, 30)
    thu = next_occurrence(mon, rule, after=mon)
    assert thu == seoul(2026, 11, 5, 8, 30)
    assert next_occurrence(thu, rule, after=thu) == seoul(2026, 11, 9, 8, 30)


def test_every_two_weeks_on_two_days():
    rule = {"freq": "weekly", "interval": 2, "weekdays": ["mon", "thu"]}
    mon = seoul(2026, 11, 2, 8, 30)
    thu = next_occurrence(mon, rule, after=mon)
    assert thu == seoul(2026, 11, 5, 8, 30)
    assert next_occurrence(thu, rule, after=thu) == seoul(2026, 11, 16, 8, 30)  # skips the week of the 9th


def test_weekdays_shorthand_skips_the_weekend():
    rule = parse_rule({"freq": "weekly", "weekdays": "weekdays"})
    fri = seoul(2026, 10, 30, 7, 0)
    assert next_occurrence(fri, rule, after=fri) == seoul(2026, 11, 2, 7, 0)


def test_monthly_on_the_31st_clamps_and_comes_back():
    rule = anchored(parse_rule({"freq": "monthly"}), seoul(2027, 1, 31, 9, 0))
    dates, due = [], seoul(2027, 1, 31, 9, 0)
    for _ in range(4):
        due = next_occurrence(due, rule, after=due)
        dates.append(due)
    assert dates == [seoul(2027, 2, 28, 9, 0), seoul(2027, 3, 31, 9, 0), seoul(2027, 4, 30, 9, 0), seoul(2027, 5, 31, 9, 0)]


def test_monthly_every_three_months_across_a_year_end():
    rule = anchored(parse_rule({"freq": "monthly", "interval": 3}), seoul(2026, 11, 1, 9, 0))
    assert next_occurrence(seoul(2026, 11, 1, 9, 0), rule, after=seoul(2026, 11, 1, 9, 0)) == seoul(2027, 2, 1, 9, 0)


def test_yearly_feb_29_falls_on_feb_28_in_other_years():
    first = seoul(2028, 2, 29, 9, 0)
    rule = anchored(parse_rule({"freq": "yearly"}), first)
    dates, due = [], first
    for _ in range(4):
        due = next_occurrence(due, rule, after=due)
        dates.append(due)
    assert dates == [seoul(2029, 2, 28, 9, 0), seoul(2030, 2, 28, 9, 0), seoul(2031, 2, 28, 9, 0), seoul(2032, 2, 29, 9, 0)]


def test_yearly_birthday():
    first = seoul(2027, 3, 3, 9, 0)
    rule = anchored(parse_rule({"freq": "yearly"}), first)
    assert next_occurrence(first, rule, after=first + timedelta(minutes=5)) == seoul(2028, 3, 3, 9, 0)


def test_dst_spring_forward_keeps_wall_clock_time():
    # Berlin switches to summer time on Sunday 2027-03-28 (last Sunday of March)
    sat = berlin(2027, 3, 27, 9, 0)
    sun = next_occurrence(sat, {"freq": "daily", "interval": 1}, after=sat)
    assert (sun.hour, sun.minute, sun.day) == (9, 0, 28)
    assert sun.timestamp() - sat.timestamp() == 23 * 3600  # same-zone subtraction ignores DST
    weekly = next_occurrence(berlin(2027, 3, 22, 9, 0), {"freq": "weekly", "interval": 1}, after=berlin(2027, 3, 22, 9, 0))
    assert (weekly.day, weekly.hour) == (29, 9)
    assert weekly.utcoffset() == timedelta(hours=2)


def test_dst_fall_back_keeps_wall_clock_time():
    # Berlin goes back to winter time on Sunday 2026-10-25 (last Sunday of October)
    sat = berlin(2026, 10, 24, 20, 0)
    sun = next_occurrence(sat, {"freq": "daily", "interval": 1}, after=sat)
    assert (sun.hour, sun.day) == (20, 25)
    assert sun.timestamp() - sat.timestamp() == 25 * 3600
    assert sun.utcoffset() == timedelta(hours=1)


def test_dst_works_from_utc_timestamps_too():
    # the scheduler rebuilds `due` from a stored unix time in the configured zone
    sat = datetime.fromtimestamp(berlin(2027, 3, 27, 9, 0).timestamp(), BERLIN)
    nxt = next_occurrence(sat, {"freq": "daily", "interval": 1}, after=sat)
    assert int(nxt.timestamp()) == int(berlin(2027, 3, 28, 9, 0).timestamp())


# --- describe ---

@pytest.mark.parametrize("rule, first, text", [
    ({"freq": "daily"}, seoul(2026, 10, 31, 8, 30), "every day 08:30"),
    ({"freq": "daily", "interval": 3}, seoul(2026, 10, 31, 8, 30), "every 3 days 08:30"),
    ({"freq": "weekly"}, seoul(2026, 11, 1, 20, 0), "every Sun 20:00"),
    ({"freq": "weekly", "interval": 2, "weekdays": ["mon", "thu"]}, seoul(2026, 11, 2, 8, 30),
     "every 2 weeks Mon/Thu 08:30"),
    ({"freq": "weekly", "weekdays": "weekdays"}, seoul(2026, 11, 2, 7, 0), "every weekday 07:00"),
    ({"freq": "monthly"}, seoul(2026, 11, 1, 9, 0), "every month on the 1st 09:00"),
    ({"freq": "monthly", "interval": 2}, seoul(2026, 11, 22, 9, 0), "every 2 months on the 22nd 09:00"),
    ({"freq": "monthly"}, seoul(2027, 1, 31, 9, 0), "every month on the 31st 09:00"),
    ({"freq": "yearly"}, seoul(2027, 3, 3, 9, 0), "every year on Mar 3 09:00"),
    ({"freq": "yearly", "interval": 2}, seoul(2028, 2, 29, 9, 0), "every 2 years on Feb 29 09:00"),
])
def test_describe(rule, first, text):
    assert describe(anchored(parse_rule(rule), first), first) == text


def test_describe_uses_the_anchor_not_a_clamped_date():
    rule = anchored(parse_rule({"freq": "monthly"}), seoul(2027, 1, 31, 9, 0))
    assert describe(rule, seoul(2027, 2, 28, 9, 0)) == "every month on the 31st 09:00"
