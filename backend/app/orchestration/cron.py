"""Minimal 5-field cron (minute hour day-of-month month day-of-week) for scheduled_jobs.

Supported per field: `*`, numbers, ranges `a-b`, lists `a,b`, steps `*/n` and `a-b/n`. No names or `?`/`L`/`#`
(the database check constraint already restricts the characters). Day-of-week 0-7 with 0 and 7 = Sunday.
As in Vixie cron, when both day-of-month and day-of-week are restricted, a day matches if EITHER matches.
Times are evaluated in the job's IANA timezone.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


class CronError(ValueError):
    pass


def _field(spec: str, lo: int, hi: int) -> frozenset[int]:
    out: set[int] = set()
    for part in spec.split(","):
        if not part:
            raise CronError("empty list item")
        rng, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step_s and (not step_s.isdigit() or step < 1):
            raise CronError(f"bad step {step_s!r}")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a_s, b_s = rng.split("-", 1)
            if not (a_s.isdigit() and b_s.isdigit()):
                raise CronError(f"bad range {rng!r}")
            a, b = int(a_s), int(b_s)
        elif rng.isdigit():
            a = int(rng)
            b = hi if step_s else a
        else:
            raise CronError(f"bad value {rng!r}")
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise CronError(f"{part!r} outside {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]      # 0 = Sunday
    dom_any: bool
    dow_any: bool

    @classmethod
    def parse(cls, expr: str) -> Cron:
        parts = expr.split()
        if len(parts) != 5:
            raise CronError("expected 5 fields: minute hour day-of-month month day-of-week")
        m, h, d, mo, w = (_field(p, lo, hi) for p, (lo, hi) in zip(parts, _RANGES, strict=True))
        return cls(m, h, d, mo, frozenset(x % 7 for x in w), parts[2] == "*", parts[4] == "*")

    def _day_ok(self, dt: datetime) -> bool:
        dom = dt.day in self.days
        dow = (dt.isoweekday() % 7) in self.weekdays
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow
        if self.dow_any:
            return dom
        return dom or dow

    def next_after(self, after: datetime, tz: str) -> datetime:
        """First matching minute strictly after `after` (aware), returned in UTC."""
        zone = ZoneInfo(tz)
        t = after.astimezone(zone).replace(second=0, microsecond=0, tzinfo=None) + timedelta(minutes=1)
        end = t + timedelta(days=366 * 5)
        while t < end:
            if t.month not in self.months:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_ok(t):
                t = t.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if t.hour not in self.hours:
                t = t.replace(minute=0) + timedelta(hours=1)
                continue
            if t.minute not in self.minutes:
                t += timedelta(minutes=1)
                continue
            local = t.replace(tzinfo=zone)
            # A wall time skipped by a DST jump does not exist; fold to the next real minute.
            if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != t:
                t += timedelta(minutes=1)
                continue
            return local.astimezone(UTC)
        raise CronError("no matching time within 5 years")
