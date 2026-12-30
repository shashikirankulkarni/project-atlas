"""Household: shared goals for two people. Portable Python, like atlas.py.

Privacy boundary: this object only ever holds shared goals, contributions to them, pending
approvals and one total percentage per person. It never sees either person's tasks, private
goals, memories or messages. Each method returns the notifications to deliver as
(user_id, payload) pairs; the platform adapter delivers them to each person's own object.
"""

import json
from datetime import datetime
from typing import Callable

from goalbook import BadInput, GoalBook

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS members (user_id TEXT PRIMARY KEY, name TEXT NOT NULL, total_pct INTEGER NOT NULL DEFAULT -1, joined TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS shared_goals (id INTEGER PRIMARY KEY, title TEXT NOT NULL, target REAL NOT NULL DEFAULT 0,
        unit TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active', created TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS contributions (id INTEGER PRIMARY KEY, goal_id INTEGER NOT NULL, user_id TEXT NOT NULL,
        amount REAL NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS approvals (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
        proposer TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS usage (day TEXT PRIMARY KEY, neurons REAL NOT NULL DEFAULT 0)""",
]
MAX_MEMBERS = 2

Note = tuple[str, dict]


def _n(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


class Household:
    def __init__(self, db: Callable[..., list[dict]], clock: Callable[[], datetime]):
        self.db = db
        self.clock = clock
        for s in SCHEMA:
            db(s)
        self.book = GoalBook(db, clock)  # details of shared goals (description, milestones, photos, links)

    def _stamp(self) -> str:
        return self.clock().isoformat(timespec="minutes")

    def members(self) -> list[dict]:
        return self.db("SELECT * FROM members ORDER BY joined")

    def _partner(self, user_id: str) -> dict | None:
        others = [m for m in self.members() if m["user_id"] != user_id]
        return others[0] if others else None

    def _name(self, user_id: str) -> str:
        r = self.db("SELECT name FROM members WHERE user_id = ?", user_id)
        return r[0]["name"] if r else "Your partner"

    def _is_member(self, user_id: str) -> bool:
        return bool(self.db("SELECT 1 AS x FROM members WHERE user_id = ?", user_id))

    def goals(self) -> list[dict]:
        rows = self.db("SELECT * FROM shared_goals WHERE status = 'active' ORDER BY id")
        for g in rows:
            g["total"] = self.db("SELECT COALESCE(SUM(amount), 0) AS s FROM contributions WHERE goal_id = ?", g["id"])[0]["s"] or 0
        return rows

    def _sync_all(self) -> list[Note]:
        """Every member gets the shared goals with their details, so their own object can coach and match locally."""
        goals = self.goals()
        for g in goals:
            ref = f"s:{g['id']}"
            g["meta"] = self.book.meta(ref)
            g["milestones"] = self.book.milestones(ref)
            g["last_log"] = self.db("SELECT MAX(substr(at, 1, 10)) AS d FROM goal_log WHERE ref = ?", ref)[0]["d"] or ""
        return [(m["user_id"], {"type": "sync", "goals": goals, "partner": (self._partner(m["user_id"]) or {}).get("name", "")})
                for m in self.members()]

    # ----- membership -----
    def join(self, user_id: str, name: str) -> list[Note]:
        if self._is_member(user_id):
            self.db("UPDATE members SET name = ? WHERE user_id = ?", name or "Partner", user_id)
            return []
        if len(self.members()) >= MAX_MEMBERS:
            return []
        self.db("INSERT INTO members (user_id, name, joined) VALUES (?, ?, ?)", user_id, name or "Partner", self._stamp())
        partner = self._partner(user_id)
        notes = self._sync_all()
        if partner:
            notes.append((partner["user_id"], {"type": "message", "text": f"{name or 'Your partner'} has joined Atlas. You can now set shared goals: \"new goal for both of us: ...\""}))
        return notes

    def leave(self, user_id: str) -> list[Note]:
        """Remove a person completely. Each shared goal becomes a personal goal of the other person, with their own contributions."""
        if not self._is_member(user_id):
            return []
        partner = self._partner(user_id)
        notes: list[Note] = []
        for g in self.goals():
            if partner:
                mine = self.db("SELECT COALESCE(SUM(amount), 0) AS s FROM contributions WHERE goal_id = ? AND user_id = ?", g["id"], partner["user_id"])[0]["s"] or 0
                notes.append((partner["user_id"], {"type": "adopt", "title": g["title"], "target": g["target"], "unit": g["unit"], "current": mine}))
        self.db("DELETE FROM contributions")
        self.db("DELETE FROM shared_goals")
        self.book.wipe()
        self.db("DELETE FROM approvals")
        self.db("DELETE FROM members WHERE user_id = ?", user_id)
        if partner:
            notes.append((partner["user_id"], {"type": "message", "text": "Your partner has left Atlas. Your shared goals are now your own goals, with your progress kept."}))
            notes.append((partner["user_id"], {"type": "sync", "goals": []}))
        return notes

    # ----- shared goals need both people -----
    def propose(self, user_id: str, title: str, target: float, unit: str, extra: dict | None = None) -> tuple[str, list[Note]]:
        if not self._is_member(user_id):
            return "Shared goals need both of you on Atlas.", []
        partner = self._partner(user_id)
        if not partner:
            return "Shared goals start once your partner joins Atlas.", []
        payload = {"title": title.strip(), "target": target or 0, "unit": (unit or "").strip()}
        if extra:
            payload["extra"] = extra
        self.db("INSERT INTO approvals (kind, payload, proposer, created) VALUES ('create_goal', ?, ?, ?)", json.dumps(payload), user_id, self._stamp())
        aid = self.db("SELECT MAX(id) AS id FROM approvals")[0]["id"]
        tgt = f" (target {_n(payload['target'])} {payload['unit']})".replace(" )", ")") if payload["target"] else ""
        ask = {"type": "approval", "id": aid,
               "text": f"{self._name(user_id)} suggests a shared goal: *{payload['title']}*{tgt}. Start it together?"}
        return f"Sent to {partner['name']} for approval: {payload['title']}", [(partner["user_id"], ask)]

    def propose_remove(self, user_id: str, goal_id: int) -> tuple[str, list[Note]]:
        """Removing a shared goal takes both, like starting one: the partner approves. Alone, it goes at once."""
        g = [x for x in self.goals() if x["id"] == goal_id]
        if not g or not self._is_member(user_id):
            return "I couldn't find that shared goal.", []
        partner = self._partner(user_id)
        if not partner:
            return self._remove(goal_id)
        if self.db("SELECT 1 AS x FROM approvals WHERE kind = 'remove_goal' AND status = 'pending' AND payload LIKE ?", f'{{"id": {goal_id},%'):
            return f"Already waiting for {partner['name']} to approve removing it.", []
        self.db("INSERT INTO approvals (kind, payload, proposer, created) VALUES ('remove_goal', ?, ?, ?)",
                json.dumps({"id": goal_id, "title": g[0]["title"]}), user_id, self._stamp())
        aid = self.db("SELECT MAX(id) AS id FROM approvals")[0]["id"]
        ask = {"type": "approval", "id": aid,
               "text": f"{self._name(user_id)} would like to remove the shared goal *{g[0]['title']}*. Remove it for both of you?"}
        return f"Asked {partner['name']} to approve removing {g[0]['title']}.", [(partner["user_id"], ask)]

    def _remove(self, goal_id: int) -> tuple[str, list[Note]]:
        g = self.db("SELECT title FROM shared_goals WHERE id = ?", goal_id)
        self.db("UPDATE shared_goals SET status = 'removed' WHERE id = ?", goal_id)
        self.book.delete(f"s:{goal_id}")
        return f"Removed the shared goal {g[0]['title'] if g else ''}.".replace(" .", "."), self._sync_all()

    def decide(self, user_id: str, approval_id: int, yes: bool) -> tuple[str, list[Note]]:
        r = self.db("SELECT * FROM approvals WHERE id = ?", approval_id)
        if not r or r[0]["status"] != "pending":
            return "That request has already been answered.", []
        a = r[0]
        if a["proposer"] == user_id or not self._is_member(user_id):
            return "Only your partner can answer this one.", []
        self.db("UPDATE approvals SET status = ? WHERE id = ?", "approved" if yes else "declined", approval_id)
        p = json.loads(a["payload"])
        if a["kind"] == "remove_goal":
            if not yes:
                return "Kept.", [(a["proposer"], {"type": "message", "text": f"{self._name(user_id)} would like to keep \"{p['title']}\" going."})]
            text, notes = self._remove(int(p["id"]))
            notes.append((a["proposer"], {"type": "message", "text": f"{self._name(user_id)} agreed. {text}"}))
            return text, notes
        if not yes:
            return "Declined.", [(a["proposer"], {"type": "message", "text": f"{self._name(user_id)} would rather not start \"{p['title']}\" for now."})]
        self.db("INSERT INTO shared_goals (title, target, unit, created) VALUES (?, ?, ?, ?)", p["title"], p["target"], p["unit"], self._stamp())
        gid = self.db("SELECT MAX(id) AS id FROM shared_goals")[0]["id"]
        extra = p.get("extra") or {}
        try:  # details from the Goals app: checked again here, and skipped if they fail, so the goal itself still starts
            ref = f"s:{gid}"
            self.book.set_meta(ref, extra.get("meta") or {})
            self.book.set_milestones(ref, extra.get("milestones") or [])
            for u in (extra.get("links") or [])[:12]:
                self.book.add_link(ref, u)
        except BadInput:
            pass
        notes = self._sync_all()
        notes.append((a["proposer"], {"type": "message", "text": f"{self._name(user_id)} said yes. Shared goal started: {p['title']} 🤝"}))
        return f"Shared goal started: {p['title']} 🤝", notes

    def contribute(self, user_id: str, goal_id: int, amount: float) -> tuple[str, list[Note]]:
        g = [x for x in self.goals() if x["id"] == goal_id]
        if not g or not self._is_member(user_id):
            return "I couldn't find that shared goal.", []
        self.db("INSERT INTO contributions (goal_id, user_id, amount, at) VALUES (?, ?, ?, ?)", goal_id, user_id, amount, self._stamp())
        g = [x for x in self.goals() if x["id"] == goal_id][0]
        pct = f" ({min(100, round(100 * g['total'] / g['target']))}%)" if g["target"] else ""
        line = f"{_n(g['total'])}{(' of ' + _n(g['target'])) if g['target'] else ''} {g['unit']}{pct}".replace("  ", " ").strip()
        notes = self._sync_all()
        partner = self._partner(user_id)
        if partner:
            notes.append((partner["user_id"], {"type": "message", "text": f"{self._name(user_id)} added {_n(amount)} {g['unit']} to {g['title']}. Together: {line}".replace("  ", " ")}))
        return f"Logged for both of you: {_n(amount)} {g['unit']} to {g['title']}. Together: {line}".replace("  ", " "), notes

    def care(self, user_id: str, name: str) -> tuple[str, list]:
        """Only after the person taps 'Let ... know': a gentle note to the partner, nothing about what was said."""
        partner = self._partner(user_id)
        if not partner:
            return "Your partner isn't on Atlas yet, so I can't message them. A call might be best.", []
        text = (f"💛 {name or self._name(user_id)} is having a low moment and asked me to let you know. "
                "A call or a hug would mean a lot right now.")
        return f"Done. I've let {partner['name']} know. 💛", [(partner["user_id"], {"type": "message", "text": text})]

    def undo_contribution(self, user_id: str, goal_id: int, amount: float) -> list[Note]:
        r = self.db("SELECT id FROM contributions WHERE goal_id = ? AND user_id = ? AND amount = ? ORDER BY id DESC LIMIT 1", goal_id, user_id, amount)
        if r:
            self.db("DELETE FROM contributions WHERE id = ?", r[0]["id"])
        return self._sync_all()

    # ----- the AI allowance is per account, so usage is counted here for everyone -----
    def add_usage(self, day: str, neurons: float) -> float:
        self.db("INSERT INTO usage (day, neurons) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET neurons = neurons + excluded.neurons", day, neurons)
        self.db("DELETE FROM usage WHERE day < ?", day[:8] + "01" if day[8:] > "07" else "0000")
        return self.db("SELECT neurons FROM usage WHERE day = ?", day)[0]["neurons"]

    # ----- the only personal number shared: one total per person -----
    def set_total(self, user_id: str, pct: int) -> list[Note]:
        self.db("UPDATE members SET total_pct = ? WHERE user_id = ?", int(pct), user_id)
        return []

    def partner_total(self, user_id: str) -> str:
        p = self._partner(user_id) if self._is_member(user_id) else None
        if not p:
            return "Your partner isn't on Atlas yet."
        if p["total_pct"] < 0:
            return f"{p['name']} hasn't set any goals with numbers yet."
        return f"{p['name']} is at {p['total_pct']}% across their own goals. (That's all I share: their details stay private.)"
