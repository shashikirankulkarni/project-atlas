"""Goal details for the Goals Mini App: description, area, icon, deadline, how it is measured, milestones,
a progress log, links and photos/videos. Portable Python, like atlas.py.

A GoalBook works on any store. Each person's own store holds the details of their personal goals (ref "p:<id>");
the Household store holds the details of shared goals (ref "s:<id>"), so both partners see the same ones.
Photos and videos are not stored here: Telegram keeps them, and this records only their file ids.

Every value from the Mini App is untrusted input, so each field is validated and capped here.
"""

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import parse_qsl, urlparse

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS goal_meta (ref TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '', icon TEXT NOT NULL DEFAULT 'flag', deadline TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'number', cover INTEGER NOT NULL DEFAULT 0, checkin TEXT NOT NULL DEFAULT 'weekly',
        done_at TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS goal_milestones (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, title TEXT NOT NULL,
        due TEXT NOT NULL DEFAULT '', done_at TEXT NOT NULL DEFAULT '', done_by TEXT NOT NULL DEFAULT '', pos INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS goal_media (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, file_id TEXT NOT NULL,
        kind TEXT NOT NULL, thumb_id TEXT NOT NULL DEFAULT '', by TEXT NOT NULL DEFAULT '', at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS goal_links (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, url TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '', at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS goal_log (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '', what TEXT NOT NULL DEFAULT 'progress', by TEXT NOT NULL DEFAULT '', at TEXT NOT NULL)""",
]

KINDS = ("number", "milestones", "yesno")
CHECKINS = ("auto", "daily", "few_days", "weekly", "when_behind")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Columns added after the first release: added in place on older stores.
MIGRATIONS = ["ALTER TABLE goal_meta ADD COLUMN plan_days TEXT NOT NULL DEFAULT ''",
              "ALTER TABLE goal_meta ADD COLUMN plan_time TEXT NOT NULL DEFAULT ''"]
AREAS = {"career": "work", "learning": "school", "health": "favorite", "money": "savings", "life": "flight_takeoff",
         "reading": "menu_book", "entertainment": "movie"}
MAX_MILESTONES = 30
MAX_MEDIA = 24
MAX_LINKS = 12
_REF = re.compile(r"^[ps]:\d{1,9}$")
_ICON = re.compile(r"^[a-z_]{1,40}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BadInput(ValueError):
    """A value from the Mini App that fails validation; its message is safe to show."""


def check_ref(ref: str) -> str:
    if not isinstance(ref, str) or not _REF.match(ref):
        raise BadInput("Unknown goal.")
    return ref


def clean_text(value, limit: int, field: str = "text", required: bool = False) -> str:
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value or "")).strip()
    if required and not s:
        raise BadInput(f"Please add a {field}.")
    return s[:limit]


def clean_date(value) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if not _DATE.match(s):
        raise BadInput("That date doesn't look right.")
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise BadInput("That date doesn't look right.")
    return s


_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(:\d{1,5})?$")


def clean_url(value) -> str:
    """Only http(s) links to a real host name: no javascript:, data: or other schemes, no markup."""
    s = str(value or "").strip()
    if re.match(r"^[a-z][a-z0-9+.-]*:(?!//)", s, re.I) and not re.match(r"^[^/:]+:\d", s):
        raise BadInput("That link doesn't look right.")
    if s and "://" not in s:
        s = "https://" + s
    u = urlparse(s)
    if (u.scheme not in ("http", "https") or not _HOST.match(u.netloc.lower()) or u.username or u.password
            or len(s) > 400 or any(c in s for c in "<>\"'` \\")):
        raise BadInput("That link doesn't look right.")
    return s


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _month_end(y: int, m: int) -> datetime:
    return datetime(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


_SCALE = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "l": 1e5, "crore": 1e7, "cr": 1e7,
          "million": 1e6, "hundred": 100}


def parse_amount(value) -> float:
    """Amounts as people say them: 5, "5k", "1.5 lakh", "₹20,000", "half", "2 and a half". Raises BadInput if unclear."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
    else:
        s = str(value or "").lower().replace(",", "").replace("₹", "").replace("rs.", "").replace("rs", "").strip()
        s = re.sub(r"\s+", " ", s)
        words = {"half": 0.5, "a half": 0.5, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "a": 1, "an": 1}
        m = re.match(r"^(\d+(?:\.\d+)?|[a-z]+(?: [a-z]+)?)\s*(?:and a half)?\s*([a-z]+)?$", s)
        if not m:
            raise BadInput("That amount isn't clear.")
        base, scale = m.group(1), m.group(2) or ""
        if re.match(r"^\d", base):
            v = float(base)
        elif base in words:
            v = float(words[base])
        else:
            raise BadInput("That amount isn't clear.")
        if "and a half" in s:
            v += 0.5
        if scale:
            if scale not in _SCALE:
                v = v  # a unit word ("km", "books"), not a multiplier
            else:
                v *= _SCALE[scale]
    if v != v or abs(v) > 1e12:
        raise BadInput("That amount isn't clear.")
    return round(v, 4)


def parse_deadline(now: datetime, text: str) -> str:
    """A goal deadline from the words people use: 2027-12-31, 31 Dec, Dec 31 2027, December, end of year,
    end of March, March 2027, in 6 months, in 10 weeks. Dates already past roll to next year. '' if unclear."""
    s = re.sub(r"\s+", " ", str(text or "").lower().replace(",", " ")).strip()
    s = re.sub(r"^(by|before|until|till|on|in the|the)\s+", "", s).strip()
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)
    if not s:
        return ""
    if _DATE.match(s):
        return clean_date(s)
    if s in ("end of year", "end of the year", "year end", "this year", "year-end", "dec end"):
        return f"{now.year}-12-31"
    if s in ("next year", "end of next year"):
        return f"{now.year + 1}-12-31"
    m = re.match(r"^in (\d{1,3}) (day|week|month|year)s?$", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit == "day":
            d = now + timedelta(days=n)
        elif unit == "week":
            d = now + timedelta(weeks=n)
        else:
            months = n * (12 if unit == "year" else 1)
            y, mo = now.year + (now.month - 1 + months) // 12, (now.month - 1 + months) % 12 + 1
            d = min(_month_end(y, mo), datetime(y, mo, min(now.day, _month_end(y, mo).day)))
        return d.strftime("%Y-%m-%d")
    words = s.replace("end of ", "").split()
    mon = next((i for i, w in enumerate(words) if w[:3] in MONTHS and w.isalpha()), None)
    if mon is None:
        return ""
    month = MONTHS.index(words[mon][:3]) + 1
    nums = [int(w) for w in words if w.isdigit()]
    year = next((n for n in nums if n >= 2000), None)
    day = next((n for n in nums if 1 <= n <= 31), None)
    y = year or now.year
    end = _month_end(y, month)
    d = end if day is None else datetime(y, month, min(day, end.day))
    if year is None and d.date() < now.date():
        end = _month_end(y + 1, month)
        d = end if day is None else datetime(y + 1, month, min(day, end.day))
    return d.strftime("%Y-%m-%d")


def link_title(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def verify_init_data(init_data: str, bot_token: str, now_ts: float, max_age: int = 86400) -> dict | None:
    """Checks a Telegram Mini App's initData signature (Telegram's documented scheme) and returns the user, or None."""
    try:
        pairs = dict(parse_qsl(init_data or "", keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    given = pairs.pop("hash", "")
    if not given or not bot_token:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    good = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, given):
        return None
    try:
        if now_ts - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user", "{}"))
    except (ValueError, TypeError):
        return None
    return user if isinstance(user, dict) and user.get("id") else None


class GoalBook:
    def __init__(self, db: Callable[..., list[dict]], clock: Callable[[], datetime]):
        self.db, self.clock = db, clock
        for s in SCHEMA:
            db(s)
        for m in MIGRATIONS:  # adding a column that exists fails harmlessly ("duplicate column")
            try:
                db(m)
            except Exception:
                pass

    def _stamp(self) -> str:
        return self.clock().isoformat(timespec="minutes")

    # ----- the goal's own details -----
    def meta(self, ref: str) -> dict:
        r = self.db("SELECT * FROM goal_meta WHERE ref = ?", ref)
        return r[0] if r else {"ref": ref, "description": "", "category": "", "icon": "flag", "deadline": "",
                               "kind": "number", "cover": 0, "checkin": "auto", "done_at": "", "plan_days": "", "plan_time": ""}

    def set_meta(self, ref: str, fields: dict) -> dict:
        m = self.meta(check_ref(ref))
        if "description" in fields:
            m["description"] = clean_text(fields["description"], 500)
        if "category" in fields:
            m["category"] = clean_text(fields["category"], 24)
        if "icon" in fields:
            icon = str(fields["icon"] or "")
            m["icon"] = icon if _ICON.match(icon) else AREAS.get(m["category"].lower(), "flag")
        elif "category" in fields and m["category"].lower() in AREAS:
            m["icon"] = AREAS[m["category"].lower()]
        if "deadline" in fields:
            m["deadline"] = clean_date(fields["deadline"])
        if "kind" in fields:
            if fields["kind"] not in KINDS:
                raise BadInput("Pick how to measure it.")
            m["kind"] = fields["kind"]
        if "checkin" in fields:
            m["checkin"] = fields["checkin"] if fields["checkin"] in CHECKINS else "auto"
        if "plan_days" in fields:  # the if-then plan: which days ("mon,wed,fri") ...
            days = [d.strip().lower()[:3] for d in str(fields["plan_days"] or "").replace(" ", ",").split(",") if d.strip()]
            m["plan_days"] = ",".join(d for d in WEEKDAYS if d in days)
        if "plan_time" in fields:  # ... and at what time ("07:00")
            t = str(fields["plan_time"] or "").strip()
            if t and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", t):
                raise BadInput("That time doesn't look right.")
            m["plan_time"] = t
        if "cover" in fields:
            cid = int(fields["cover"] or 0)
            m["cover"] = cid if not cid or self.db("SELECT 1 AS x FROM goal_media WHERE id = ? AND ref = ?", cid, ref) else m["cover"]
        self.db("""INSERT INTO goal_meta (ref, description, category, icon, deadline, kind, cover, checkin, done_at, plan_days, plan_time)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(ref) DO UPDATE SET description = excluded.description,
                   category = excluded.category, icon = excluded.icon, deadline = excluded.deadline, kind = excluded.kind,
                   cover = excluded.cover, checkin = excluded.checkin, done_at = excluded.done_at,
                   plan_days = excluded.plan_days, plan_time = excluded.plan_time""",
                ref, m["description"], m["category"], m["icon"], m["deadline"], m["kind"], m["cover"], m["checkin"], m["done_at"],
                m.get("plan_days", ""), m.get("plan_time", ""))
        return m

    def mark_done(self, ref: str, done: bool = True) -> None:
        self.set_meta(ref, {})
        self.db("UPDATE goal_meta SET done_at = ? WHERE ref = ?", self._stamp() if done else "", ref)

    # ----- milestones -----
    def milestones(self, ref: str) -> list[dict]:
        return self.db("SELECT * FROM goal_milestones WHERE ref = ? ORDER BY pos, id", ref)

    def add_milestone(self, ref: str, title, due="") -> dict:
        check_ref(ref)
        if len(self.milestones(ref)) >= MAX_MILESTONES:
            raise BadInput(f"Up to {MAX_MILESTONES} milestones per goal.")
        t = clean_text(title, 120, "milestone", required=True)
        pos = (self.db("SELECT COALESCE(MAX(pos), 0) AS p FROM goal_milestones WHERE ref = ?", ref)[0]["p"] or 0) + 1
        self.db("INSERT INTO goal_milestones (ref, title, due, pos) VALUES (?, ?, ?, ?)", ref, t, clean_date(due), pos)
        return self.db("SELECT * FROM goal_milestones WHERE id = (SELECT MAX(id) FROM goal_milestones)")[0]

    def set_milestones(self, ref: str, items: list) -> None:
        """Replace the list of not-yet-done milestones (done ones are kept, in order). Items are titles or
        {"title", "due"} with due as YYYY-MM-DD."""
        check_ref(ref)
        self.db("DELETE FROM goal_milestones WHERE ref = ? AND done_at = ''", ref)
        for x in (items or [])[:MAX_MILESTONES]:
            title, due = (x.get("title"), x.get("due", "")) if isinstance(x, dict) else (x, "")
            if str(title or "").strip():
                self.add_milestone(ref, title, due)

    def toggle_milestone(self, ref: str, mid: int, done: bool, by: str) -> dict:
        r = self.db("SELECT * FROM goal_milestones WHERE id = ? AND ref = ?", int(mid), check_ref(ref))
        if not r:
            raise BadInput("That milestone is gone.")
        self.db("UPDATE goal_milestones SET done_at = ?, done_by = ? WHERE id = ?", self._stamp() if done else "", by if done else "", int(mid))
        if done:
            self.db("INSERT INTO goal_log (ref, what, note, by, at) VALUES (?, 'milestone', ?, ?, ?)", ref, r[0]["title"], by, self._stamp())
        return self.db("SELECT * FROM goal_milestones WHERE id = ?", int(mid))[0]

    def delete_milestone(self, ref: str, mid: int) -> None:
        self.db("DELETE FROM goal_milestones WHERE id = ? AND ref = ?", int(mid), check_ref(ref))

    # ----- progress log -----
    def log(self, ref: str, amount: float, note="", by="", what="progress") -> None:
        self.db("INSERT INTO goal_log (ref, amount, note, what, by, at) VALUES (?, ?, ?, ?, ?, ?)",
                check_ref(ref), float(amount or 0), clean_text(note, 300), what, by, self._stamp())

    def logs(self, ref: str, limit: int = 20) -> list[dict]:
        return self.db("SELECT * FROM goal_log WHERE ref = ? ORDER BY id DESC LIMIT ?", ref, int(limit))

    def month_series(self, ref: str, months: int = 6) -> list[dict]:
        """Activity per month (amount logged, or milestones done) for the last few months, oldest first."""
        now = self.clock()
        out = []
        for back in range(months - 1, -1, -1):
            y, m = now.year, now.month - back
            while m <= 0:
                y, m = y - 1, m + 12
            key = f"{y:04d}-{m:02d}"
            r = self.db("""SELECT COALESCE(SUM(CASE WHEN what = 'progress' THEN amount ELSE 0 END), 0) AS amount,
                           SUM(what = 'milestone') AS milestones FROM goal_log WHERE ref = ? AND substr(at, 1, 7) = ?""", ref, key)[0]
            out.append({"month": key, "label": datetime(y, m, 1).strftime("%b"), "amount": r["amount"] or 0, "milestones": r["milestones"] or 0})
        return out

    def active_days(self, refs: list[str], days: list[str]) -> list[bool]:
        """Which of these days (YYYY-MM-DD) had any progress on any of the refs."""
        if not refs:
            return [False] * len(days)
        marks = ",".join("?" * len(refs))
        hit = {r["d"] for r in self.db(f"SELECT DISTINCT substr(at, 1, 10) AS d FROM goal_log WHERE ref IN ({marks})", *refs)}
        return [d in hit for d in days]

    # ----- links -----
    def links(self, ref: str) -> list[dict]:
        return self.db("SELECT * FROM goal_links WHERE ref = ? ORDER BY id", ref)

    def add_link(self, ref: str, url, title="") -> dict:
        check_ref(ref)
        if len(self.links(ref)) >= MAX_LINKS:
            raise BadInput(f"Up to {MAX_LINKS} links per goal.")
        u = clean_url(url)
        self.db("INSERT INTO goal_links (ref, url, title, at) VALUES (?, ?, ?, ?)", ref, u, clean_text(title, 80) or link_title(u), self._stamp())
        return self.db("SELECT * FROM goal_links WHERE id = (SELECT MAX(id) FROM goal_links)")[0]

    def delete_link(self, ref: str, lid: int) -> None:
        self.db("DELETE FROM goal_links WHERE id = ? AND ref = ?", int(lid), check_ref(ref))

    # ----- photos and videos (Telegram file ids only) -----
    def media(self, ref: str) -> list[dict]:
        return self.db("SELECT * FROM goal_media WHERE ref = ? ORDER BY id", ref)

    def add_media(self, ref: str, file_id: str, kind: str, thumb_id: str = "", by: str = "") -> dict:
        check_ref(ref)
        if len(self.media(ref)) >= MAX_MEDIA:
            raise BadInput(f"Up to {MAX_MEDIA} photos and videos per goal.")
        if kind not in ("photo", "video") or not re.match(r"^[A-Za-z0-9_-]{10,200}$", file_id or ""):
            raise BadInput("That file couldn't be saved.")
        self.db("INSERT INTO goal_media (ref, file_id, kind, thumb_id, by, at) VALUES (?, ?, ?, ?, ?, ?)",
                ref, file_id, kind, thumb_id or "", by, self._stamp())
        row = self.db("SELECT * FROM goal_media WHERE id = (SELECT MAX(id) FROM goal_media)")[0]
        if not self.meta(ref)["cover"] and kind == "photo":
            self.set_meta(ref, {"cover": row["id"]})
        self.db("INSERT INTO goal_log (ref, what, note, by, at) VALUES (?, 'media', ?, ?, ?)", ref, kind, by, self._stamp())
        return row

    def media_item(self, ref: str, mid: int) -> dict | None:
        r = self.db("SELECT * FROM goal_media WHERE id = ? AND ref = ?", int(mid), ref)
        return r[0] if r else None

    def delete_media(self, ref: str, mid: int) -> None:
        self.db("DELETE FROM goal_media WHERE id = ? AND ref = ?", int(mid), check_ref(ref))
        if self.meta(ref)["cover"] == int(mid):
            nxt = self.db("SELECT id FROM goal_media WHERE ref = ? AND kind = 'photo' ORDER BY id LIMIT 1", ref)
            self.db("UPDATE goal_meta SET cover = ? WHERE ref = ?", nxt[0]["id"] if nxt else 0, ref)

    # ----- everything about a goal -----
    def delete(self, ref: str) -> None:
        for table in ("goal_meta", "goal_milestones", "goal_media", "goal_links", "goal_log"):
            self.db(f"DELETE FROM {table} WHERE ref = ?", ref)

    def wipe(self) -> None:
        for table in ("goal_meta", "goal_milestones", "goal_media", "goal_links", "goal_log"):
            self.db(f"DELETE FROM {table}")

    def details(self, ref: str) -> dict:
        return {"meta": self.meta(ref), "milestones": self.milestones(ref), "media": self.media(ref),
                "links": self.links(ref), "log": self.logs(ref), "months": self.month_series(ref)}
