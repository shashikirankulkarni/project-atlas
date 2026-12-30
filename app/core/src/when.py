"""Turns the words a person used for a time into an exact time. Plain code, no AI.

The model copies what the user said ("tomorrow", "evening", "in 45 minutes"); this
module does the calendar arithmetic, so it can be tested and is the same every time.
Portable: no Cloudflare or Telegram code.
"""

import json
import re
import sys
from datetime import datetime, timedelta

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Design rule, owned by code rather than the prompt.
WORD_TIMES = {"morning": "09:00", "noon": "12:00", "afternoon": "14:00", "evening": "18:00", "tonight": "20:00", "night": "21:00"}
_CLOCK = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$")


# Hindi/Hinglish day words. "kal" means tomorrow in a request about the future.
DAY_WORDS = {"kal": "tomorrow", "aaj": "today", "parso": "day after tomorrow", "parson": "day after tomorrow"}
# Words that say which half of the day a bare hour is in.
PM_HINTS = ("tonight", "evening", "night", "afternoon", "shaam", "raat", "pm")
AM_HINTS = ("morning", "subah", "am")


def _day(now: datetime, day: str) -> datetime:
    d = day.strip().lower()
    d = re.sub(r"^(this|next|on|coming)\s+", "", d)
    d = DAY_WORDS.get(d, d)
    if d in ("", "today", "tonight"):
        return now
    if d == "tomorrow":
        return now + timedelta(days=1)
    if d in ("day after tomorrow", "the day after tomorrow"):
        return now + timedelta(days=2)
    if d in WEEKDAYS:
        ahead = (WEEKDAYS.index(d) - now.weekday()) % 7
        return now + timedelta(days=ahead or 7)  # the same weekday means next week
    try:
        return datetime.strptime(d, "%Y-%m-%d").replace(hour=now.hour, minute=now.minute)
    except ValueError:
        pass
    dm = _day_month(now, d)  # "15 March", "Mar 3rd", "12 feb": the next time that date comes
    if dm:
        return dm
    raise ValueError(f"unknown day: {day!r}")


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _day_month(now: datetime, d: str) -> datetime | None:
    m = re.fullmatch(r"(?:on\s+)?(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]+)\.?|(?:on\s+)?([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?", d)
    if not m:
        return None
    num, word = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
    if word[:3] not in _MONTHS or (len(word) > 3 and not "january february march april may june july august september october november december".count(word)):
        return None
    month, day_n = _MONTHS.index(word[:3]) + 1, int(num)
    for year in (now.year, now.year + 1):
        try:
            cand = datetime(year, month, day_n, now.hour, now.minute)
        except ValueError:
            if month == 2 and day_n == 29:  # a 29 Feb birthday: the 28th in other years
                cand = datetime(year, 2, 28, now.hour, now.minute)
            else:
                return None
        if cand.date() >= now.date():
            return cand
    return None


def _clock(time: str) -> tuple[int, int]:
    t = time.strip().lower()
    t = WORD_TIMES.get(t, t)
    m = _CLOCK.match(t)
    if not m:  # "9 tonight", "6:30 in the morning", "7 baje subah"
        hint = "pm" if any(h in t for h in PM_HINTS) else "am" if any(h in t for h in AM_HINTS) else None
        num = re.search(r"(\d{1,2})(?::(\d{2}))?", t)
        if num:
            m = _CLOCK.match(f"{num.group(0)} {hint}" if hint and "am" not in t.split() and "pm" not in t.split() else num.group(0) + (f" {hint}" if hint else ""))
    if not m:
        raise ValueError(f"unknown time: {time!r}")
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        raise ValueError(f"impossible time: {time!r}")
    return hour, minute


def resolve(now: datetime, day: str | None = None, time: str | None = None, in_minutes: float | None = None) -> str | None:
    """Returns 'YYYY-MM-DDTHH:MM', 'YYYY-MM-DD' when only a day is known, or None."""
    if in_minutes is not None:
        return (now + timedelta(minutes=float(in_minutes))).strftime("%Y-%m-%dT%H:%M")
    if not day and not time:
        return None
    base = _day(now, day or "today")
    if not time:
        if (day or "").strip().lower() == "tonight":
            time = "tonight"
        else:
            return base.strftime("%Y-%m-%d")
    hour, minute = _clock(time)
    at = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    bare = not re.search(r"am|pm|:\d\d\s*(am|pm)|morning|evening|night|afternoon|subah|shaam|raat", time.lower()) and hour < 12 and not time.strip().startswith("0")  # "09:00" is clearly 24-hour
    today_words = not day or DAY_WORDS.get(day.strip().lower(), day.strip().lower()) in ("today", "tonight")
    if bare and today_words and at < now and at + timedelta(hours=12) > now:
        at += timedelta(hours=12)  # "at 5" at 2 pm means 5 pm
    if not day and at < now:  # "at 7" when it is already 8 means the next 7
        at += timedelta(days=1)
    return at.strftime("%Y-%m-%dT%H:%M")


def main() -> None:
    """One JSON object per input line: {"now": "...", "day": ..., "time": ..., "in_minutes": ...}."""
    for line in sys.stdin:
        if not line.strip():
            continue
        q = json.loads(line)
        try:
            at = resolve(datetime.fromisoformat(q["now"]), q.get("day"), q.get("time"), q.get("in_minutes"))
            print(json.dumps({"at": at}))
        except (ValueError, TypeError) as e:
            print(json.dumps({"error": str(e)}))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
