"""The search for any instance must agree with the calculation of all instances."""

import datetime as dt
import random

import pytest

from backend.ical import calendar as ical
from tests.dav import event

RULES = (
  'FREQ=DAILY',
  'FREQ=DAILY;INTERVAL=9;COUNT=4',
  'FREQ=WEEKLY;BYDAY=TU,SA;UNTIL=20260801T000000Z',
  'FREQ=MONTHLY;BYDAY=-1FR',
  'FREQ=MONTHLY;BYMONTHDAY=31',
  'FREQ=YEARLY;INTERVAL=2',
  'FREQ=HOURLY;INTERVAL=7;BYDAY=MO',
  'FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29',
)


@pytest.mark.parametrize('rule', RULES)
def test_any_instance_agrees_with_all_instances(rule: str) -> None:
  choice = random.Random(rule)  # noqa: S311  # test data
  base = dt.datetime(2026, 3, 2, 9, tzinfo=dt.UTC)
  moved = event('a', start='20260510T100000Z', end='20260510T120000Z', recurrence_id='20260303T090000Z')
  text = event('a', rrule=rule, exdate='20260304T090000Z')
  override = moved[moved.index('BEGIN:VEVENT') : moved.index('END:VCALENDAR')]
  tree = ical.parse_tree(text.replace('END:VCALENDAR', f'{override}END:VCALENDAR'))
  for _ in range(40):
    start = base + dt.timedelta(hours=choice.randint(-3000, 20000))
    end = start + dt.timedelta(hours=choice.choice([1, 30, 500, 9000]))
    found = ical.instances(tree, start, end, limit=100_000)
    for source in ical.main_components(tree):
      assert ical.any_instance(tree, source, start, end, lambda _: True) == any(item.source is source for item in found), (start, end)


def _dense(days_ago: int) -> str:
  # every five minutes, the densest series the server stores
  start = (dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago)).replace(hour=0, minute=0, second=0, microsecond=0)
  return event(
    'dense',
    start=start.strftime('%Y%m%dT%H%M%SZ'),
    end=(start + dt.timedelta(minutes=1)).strftime('%Y%m%dT%H%M%SZ'),
    rrule='FREQ=MINUTELY;INTERVAL=5',
  )


def test_a_window_reaching_too_far_into_a_series_leaves_it_out(caplog: pytest.LogCaptureFixture) -> None:
  # the walk to a window costs as many steps as there are instances from the start of the series: a window
  # years out is refused before it runs, and the object is left out instead of failing the whole request
  now = dt.datetime.now(dt.UTC)
  tree = ical.parse_tree(_dense(347))  # the longest past the server stores for this density
  ical.new_budget()
  assert ical.instances(tree, now + dt.timedelta(days=4 * 365), now + dt.timedelta(days=4 * 365 + 7)) == []
  assert not ical.any_instance(tree, ical.main_components(tree)[0], now + dt.timedelta(days=4 * 365), now + dt.timedelta(days=4 * 366), lambda _: True)
  assert ical.budget().spent < 1  # refused, not walked
  assert 'dense' in caplog.text


def test_a_stored_series_can_be_calculated_for_years() -> None:
  # what is accepted when storing must not become uncalculable weeks later: the walk may go five times as far
  day = dt.datetime.now(dt.UTC).replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=365)
  tree = ical.parse_tree(_dense(347))
  ical.new_budget()
  assert len(ical.instances(tree, day, day + dt.timedelta(days=1), limit=1000)) == 288  # a whole day: no instance at its edges


def test_a_series_within_what_can_be_walked_still_calculates() -> None:
  # the refusal is about the walk from the start to the window, not about the window alone
  tree = ical.parse_tree(event('daily', rrule='FREQ=DAILY'))  # starts 2026-03-02
  ical.new_budget()
  found = ical.instances(tree, dt.datetime(2027, 1, 1, tzinfo=dt.UTC), dt.datetime(2027, 2, 1, tzinfo=dt.UTC))
  assert len(found) == 31
