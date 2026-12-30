"""What Atlas learns from behaviour: pure functions over the person's own history, so each one is testable."""
from __future__ import annotations

from datetime import date, datetime, timedelta

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _hm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _mins(hm: str) -> int:
    return int(hm[:2]) * 60 + int(hm[3:5])


def learned_time(stamps: list[str], base: str, before: int = 60, after: int = 90, min_days: int = 5) -> str | None:
    """When they are actually around near a moment: the median of each day's first message in the window around
    `base`, minus 10 minutes so the check-in comes just before. None until there are enough days."""
    lo, hi = _mins(base) - before, _mins(base) + after
    first: dict[str, int] = {}
    for s in stamps:
        if len(s) < 16:
            continue
        m = _mins(s[11:16])
        if lo <= m <= hi and (s[:10] not in first or m < first[s[:10]]):
            first[s[:10]] = m
    if len(first) < min_days:
        return None
    vals = sorted(first.values())
    med = vals[len(vals) // 2] - 10
    med = min(max(med, _mins(base) - 45), _mins(base) + 60)
    return _hm(med - med % 5)


def best_hours(done_ats: list[str], min_samples: int = 8) -> str:
    """The two-hour window in which they finish most tasks, e.g. '10 am–12 pm'."""
    hours = [int(s[11:13]) for s in done_ats if len(s) >= 13]
    if len(hours) < min_samples:
        return ""
    start = max(range(6, 23), key=lambda h: sum(1 for x in hours if h <= x < h + 2))

    def h12(h: int) -> str:
        return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"
    return f"{h12(start)}–{h12(start + 2)}"


def adherence(plan_days: str, log_days: set[str], today: date, weeks: int = 4) -> tuple[int, int]:
    """(planned sessions, sessions done on any day) over the last `weeks` weeks, for an if-then plan."""
    days = [d for d in (plan_days or "").split(",") if d in DAYS]
    if not days:
        return 0, 0
    planned = done = 0
    for i in range(1, weeks * 7 + 1):
        d = today - timedelta(days=i)
        if DAYS[d.weekday()] in days:
            planned += 1
    done = sum(1 for s in log_days if (today - timedelta(days=weeks * 7)).isoformat() <= s < today.isoformat())
    return planned, min(done, planned)


def pace(title: str, current: float, target: float, created: str, deadline: str, today: date) -> str:
    """'Save 1 lakh: at this pace, done about 12 Apr (deadline 31 Mar)'; empty when it can't be said honestly."""
    if not target or current <= 0 or current >= target or not created or not deadline:
        return ""
    start = datetime.strptime(created[:10], "%Y-%m-%d").date()
    elapsed = (today - start).days
    if elapsed < 7:
        return ""
    rate = current / elapsed
    finish = today + timedelta(days=round((target - current) / rate))
    due = datetime.strptime(deadline[:10], "%Y-%m-%d").date()
    when = finish.strftime("%d %b").lstrip("0")
    verdict = "on time" if finish <= due else f"{(finish - due).days} days late"
    return f"{title}: at this pace, done about {when} ({verdict}; deadline {due.strftime('%d %b').lstrip('0')})"
