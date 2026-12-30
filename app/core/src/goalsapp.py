"""The Goals Mini App's API, run inside the person's own object. Portable Python, like atlas.py.

Personal goals ("p:<id>") live in the person's store: the existing goals table plus a GoalBook for the details.
Shared goals ("s:<id>") live in the Household, which keeps their details in its own GoalBook; this module reaches
them through the household port, so both partners always see the same goal.

Every request is untrusted input: ops are a fixed list, fields are validated in goalbook.py, and errors that are
safe to show come back as {"error": "..."}.
"""

import json
from datetime import datetime, timedelta

from goalbook import AREAS, KINDS, BadInput, check_ref, clean_text, GoalBook

MAX_GOALS = 60


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise BadInput("That number doesn't look right.")
    if v != v or abs(v) > 1e12:
        raise BadInput("That number doesn't look right.")
    return v


def _fmt(x: float) -> str:
    x = float(x or 0)
    if x.is_integer():
        return f"{int(x):,}"
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def summarize(core: dict, meta: dict, milestones: list[dict], now: datetime, created: str) -> dict:
    """One goal as the dashboard shows it: progress, status and a short progress line."""
    kind = meta["kind"] if meta["kind"] in KINDS else "number"
    target, current, unit = float(core.get("target") or 0), float(core.get("current") or 0), core.get("unit") or ""
    if kind == "milestones":
        total, done = len(milestones), sum(1 for m in milestones if m["done_at"])
        pct = round(100 * done / total) if total else 0
        line = f"{done} of {total} milestones" if total else "Add your first milestone"
    elif kind == "yesno":
        pct = 100 if meta["done_at"] else 0
        line = "Done" if meta["done_at"] else "Not done yet"
    else:
        pct = min(100, round(100 * current / target)) if target else 0
        money = unit.lower() in ("rupees", "rs", "inr", "₹")
        if money:
            line = f"₹{_fmt(current)}" + (f" of ₹{_fmt(target)}" if target else "")
        else:
            line = f"{_fmt(current)}" + (f" of {_fmt(target)}" if target else "") + (f" {unit}" if unit else "")
    achieved = bool(meta["done_at"]) or (pct >= 100 and (kind != "number" or target > 0))
    status = "done" if achieved else "ok"
    days_left = None
    if meta["deadline"]:
        end = datetime.strptime(meta["deadline"], "%Y-%m-%d") + timedelta(days=1)
        days_left = max(0, (end - now).days)
        try:
            start = datetime.strptime(created[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            start = now
        span = (end - start).total_seconds()
        if not achieved and span > 0:
            expected = 100 * min(1, max(0, (now - start).total_seconds() / span))
            if pct < expected - 10:
                status = "behind"
    return {"ref": core["ref"], "title": core["title"], "kind": kind, "target": target, "current": current, "unit": unit,
            "pct": pct, "status": status, "progress": line, "deadline": meta["deadline"], "days_left": days_left,
            "category": meta["category"], "icon": meta["icon"] or "flag", "description": meta["description"],
            "checkin": meta["checkin"], "cover": meta["cover"], "shared": core["ref"].startswith("s:"), "created": created,
            "plan_days": meta.get("plan_days", ""), "plan_time": meta.get("plan_time", "")}


class GoalsApp:
    """Runs one Mini App request for this person. `atlas` is the person's Atlas; `media_url(ref, media_id)` signs links."""

    def __init__(self, atlas, media_url=None, suggest=None):
        self.a = atlas
        self.suggest = suggest  # async (wish, hints, avoid) -> draft, from the planner
        self.book = GoalBook(atlas.db, atlas.clock)
        self.media_url = media_url or (lambda ref, mid: "")

    # ----- reading -----
    def _own_rows(self) -> list[dict]:
        rows = self.a.db("SELECT * FROM goals WHERE status IN ('active', 'done') ORDER BY id")
        for r in rows:
            r["ref"] = f"p:{r['id']}"
        return rows

    async def _shared(self, op: str, payload: dict) -> dict:
        if not self.a.household:
            raise BadInput("Shared goals start once your partner joins Atlas.")
        out = await self.a.household.book(op, payload)
        if out.get("error"):
            raise BadInput(out["error"])
        return out

    async def _summaries(self) -> list[dict]:
        now = self.a.clock()
        out = []
        for r in self._own_rows():
            meta = self.book.meta(r["ref"])
            s = summarize(r, meta, self.book.milestones(r["ref"]), now, r["created"])
            if r["status"] == "done":
                s["status"] = "done"
            out.append(s)
        if self.a.household:
            shared = await self._shared("list", {})
            for g in shared.get("goals", []):
                core = {"ref": g["ref"], "title": g["title"], "target": g["target"], "current": g["total"], "unit": g["unit"]}
                out.append(summarize(core, g["meta"], g["milestones"], now, g["created"]))
        for s in out:
            s["cover_url"] = self.media_url(s["ref"], s["cover"]) if s["cover"] else ""
        return out

    async def home(self) -> dict:
        goals = await self._summaries()
        now = self.a.clock()
        monday = now - timedelta(days=now.weekday())
        days = [(monday + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
        own_refs = [g["ref"] for g in goals if not g["shared"]]
        hits = self.book.active_days(own_refs, days)
        streak, d = 0, now
        while streak < 365:
            if not self.book.active_days(own_refs, [d.strftime("%Y-%m-%d")])[0]:
                break
            streak, d = streak + 1, d - timedelta(days=1)
        active = [g for g in goals if g["status"] != "done"]
        on_track = sum(1 for g in active if g["status"] == "ok")
        behind = [g for g in active if g["status"] == "behind"]
        tip = ""
        if behind:
            g = behind[0]
            tip = f"“{g['title']}” is a little behind. A small step this week keeps it moving."
        return {"name": self.a.name, "partner": self.a.get("partner_name", ""), "has_partner": bool(self.a.household),
                "today": now.strftime("%Y-%m-%d"), "hour": now.hour,
                "mine": [g for g in goals if not g["shared"] and g["status"] != "done"],
                "shared": [g for g in goals if g["shared"] and g["status"] != "done"],
                "done": [g for g in goals if g["status"] == "done"],
                "summary": f"{on_track} of {len(active)} goals on track" if active else "No goals yet",
                "week": [{"day": datetime.strptime(x, "%Y-%m-%d").strftime("%a")[0], "date": x, "hit": h, "today": x == days[now.weekday()]}
                         for x, h in zip(days, hits)],
                "streak": streak, "tip": tip, "areas": [{"key": k, "icon": v} for k, v in AREAS.items()]}

    async def goal(self, ref: str) -> dict:
        ref = check_ref(ref)
        now = self.a.clock()
        if ref.startswith("p:"):
            rows = [r for r in self._own_rows() if r["ref"] == ref]
            if not rows:
                raise BadInput("That goal is gone.")
            d = self.book.details(ref)
            s = summarize(rows[0], d["meta"], d["milestones"], now, rows[0]["created"])
            if rows[0]["status"] == "done":
                s["status"] = "done"
            names = {self.a.get("user_id", ""): "You"}
        else:
            g = await self._shared("details", {"ref": ref})
            d = g["details"]
            core = {"ref": ref, "title": g["title"], "target": g["target"], "current": g["total"], "unit": g["unit"]}
            s = summarize(core, d["meta"], d["milestones"], now, g["created"])
            names = g.get("names", {})
            names[self.a.get("user_id", "")] = "You"
        s["cover_url"] = self.media_url(ref, s["cover"]) if s["cover"] else ""
        s["milestones"] = [{"id": m["id"], "title": m["title"], "done": bool(m["done_at"]), "when": m["done_at"][:10] or m["due"], "due": m["due"]}
                           for m in d["milestones"]]
        s["media"] = [{"id": m["id"], "kind": m["kind"], "url": self.media_url(ref, m["id"])} for m in d["media"]]
        s["links"] = [{"id": x["id"], "url": x["url"], "title": x["title"]} for x in d["links"]]
        s["months"] = d["months"]
        s["activity"] = [{"who": names.get(x["by"], "Your partner" if x["by"] else "You"), "what": x["what"], "amount": x["amount"],
                          "note": x["note"], "at": x["at"]} for x in d["log"][:8]]
        return s

    # ----- changing -----
    async def create(self, p: dict) -> dict:
        title = clean_text(p.get("title"), 120, "goal name", required=True)
        kind = p.get("kind") if p.get("kind") in KINDS else "number"
        target = _num(p.get("target") or 0) if kind == "number" else 0
        unit = clean_text(p.get("unit"), 20) if kind == "number" else ""
        extra = {"description": p.get("description", ""), "category": p.get("category", ""), "icon": p.get("icon", ""),
                 "deadline": p.get("deadline", ""), "kind": kind, "checkin": p.get("checkin", "auto"),
                 "plan_days": p.get("plan_days", ""), "plan_time": p.get("plan_time", "")}
        milestones = []
        for m in (p.get("milestones") or [])[:30]:  # titles, or {"title", "due"}; number goals may have checkpoints too
            if isinstance(m, dict):
                milestones.append({"title": clean_text(m.get("title"), 120), "due": clean_date_or_empty(m.get("due"))})
            else:
                milestones.append({"title": clean_text(m, 120), "due": ""})
        milestones = [m for m in milestones if m["title"]] if kind == "milestones" else []
        links = [str(u) for u in (p.get("links") or [])][:12]
        if p.get("shared"):
            out = await self._shared("propose", {"title": title, "target": target, "unit": unit, "extra": extra,
                                                 "milestones": milestones, "links": links})
            return {"pending": True, "message": out.get("text", "Sent for approval.")}
        if len(self._own_rows()) >= MAX_GOALS:
            raise BadInput(f"Up to {MAX_GOALS} goals.")
        stamp = self.a.clock().isoformat(timespec="minutes")
        self.a.db("INSERT INTO goals (title, target, unit, created) VALUES (?, ?, ?, ?)", title, target, unit, stamp)
        gid = self.a.db("SELECT MAX(id) AS id FROM goals")[0]["id"]
        ref = f"p:{gid}"
        try:
            self.book.set_meta(ref, extra)
            self.book.set_milestones(ref, milestones)
            for u in links:
                self.book.add_link(ref, u)
        except BadInput:
            self.book.delete(ref)
            self.a.db("DELETE FROM goals WHERE id = ?", gid)
            raise
        return {"ref": ref, "goal": await self.goal(ref)}

    async def update(self, ref: str, p: dict) -> dict:
        ref = check_ref(ref)
        fields = {k: p[k] for k in ("description", "category", "icon", "deadline", "kind", "checkin", "cover", "plan_days", "plan_time") if k in p}
        if ref.startswith("p:"):
            gid = int(ref[2:])
            if "title" in p:
                self.a.db("UPDATE goals SET title = ? WHERE id = ?", clean_text(p["title"], 120, "goal name", required=True), gid)
            if "target" in p:
                self.a.db("UPDATE goals SET target = ? WHERE id = ?", _num(p["target"] or 0), gid)
            if "unit" in p:
                self.a.db("UPDATE goals SET unit = ? WHERE id = ?", clean_text(p["unit"], 20), gid)
            if fields:
                self.book.set_meta(ref, fields)
            if "milestones" in p:
                self.book.set_milestones(ref, p["milestones"])
        else:
            await self._shared("update", {"ref": ref, "fields": fields, "milestones": p.get("milestones")})
        return {"goal": await self.goal(ref)}

    async def log(self, ref: str, p: dict) -> dict:
        ref = check_ref(ref)
        before = await self.goal(ref)
        note = clean_text(p.get("note"), 300)
        if before["kind"] == "yesno":
            await self._mark(ref, bool(p.get("done", True)))
        else:
            amount = _num(p.get("amount") or 0)
            if amount == 0 and not note:
                raise BadInput("Add an amount or a note.")
            if ref.startswith("p:"):
                gid = int(ref[2:])
                self.a.db("UPDATE goals SET current = current + ? WHERE id = ?", amount, gid)
                self.book.log(ref, amount, note, self.a.get("user_id", ""))
            else:
                await self._shared("log", {"ref": ref, "amount": amount, "note": note})
        after = await self.goal(ref)
        achieved = before["status"] != "done" and after["status"] == "done"
        if achieved and ref.startswith("p:"):
            self.a.db("UPDATE goals SET status = 'done' WHERE id = ?", int(ref[2:]))
            self.book.mark_done(ref)
        return {"goal": after, "achieved": achieved, "stats": self.stats(ref, after) if achieved else None}

    async def _mark(self, ref: str, done: bool) -> None:
        if ref.startswith("p:"):
            self.book.mark_done(ref, done)
            self.a.db("UPDATE goals SET status = ? WHERE id = ?", "done" if done else "active", int(ref[2:]))
        else:
            await self._shared("mark", {"ref": ref, "done": done})

    def stats(self, ref: str, g: dict) -> dict:
        try:
            start = datetime.strptime(g["created"][:10], "%Y-%m-%d")
        except ValueError:
            start = self.a.clock()
        logs = self.book.logs(ref, 500) if ref.startswith("p:") else []
        return {"days": max(1, (self.a.clock() - start).days), "entries": len(logs)}

    async def milestone(self, ref: str, p: dict) -> dict:
        ref = check_ref(ref)
        before = await self.goal(ref)
        if ref.startswith("p:"):
            self.book.toggle_milestone(ref, int(p.get("id") or 0), bool(p.get("done")), self.a.get("user_id", ""))
        else:
            await self._shared("milestone", {"ref": ref, "id": int(p.get("id") or 0), "done": bool(p.get("done"))})
        after = await self.goal(ref)
        achieved = before["status"] != "done" and after["status"] == "done"
        if achieved:
            await self._mark(ref, True)
            after = await self.goal(ref)
        return {"goal": after, "achieved": achieved, "stats": self.stats(ref, after) if achieved else None}

    async def edit_list(self, ref: str, what: str, p: dict) -> dict:
        """milestone_add, milestone_del, link_add, link_del, media_del, cover."""
        ref = check_ref(ref)
        if ref.startswith("s:"):
            await self._shared(what, dict(p, ref=ref))
        elif what == "milestone_add":
            self.book.add_milestone(ref, p.get("title"), p.get("due", ""))
        elif what == "milestone_del":
            self.book.delete_milestone(ref, int(p.get("id") or 0))
        elif what == "link_add":
            self.book.add_link(ref, p.get("url"), p.get("title", ""))
        elif what == "link_del":
            self.book.delete_link(ref, int(p.get("id") or 0))
        elif what == "media_del":
            self.book.delete_media(ref, int(p.get("id") or 0))
        elif what == "cover":
            self.book.set_meta(ref, {"cover": int(p.get("id") or 0)})
        return {"goal": await self.goal(ref)}

    async def add_media(self, ref: str, file_id: str, kind: str, thumb_id: str = "") -> dict:
        ref = check_ref(ref)
        if ref.startswith("p:"):
            self.book.add_media(ref, file_id, kind, thumb_id, self.a.get("user_id", ""))
        else:
            await self._shared("media_add", {"ref": ref, "file_id": file_id, "kind": kind, "thumb_id": thumb_id})
        return {"goal": await self.goal(ref)}

    async def media_file(self, ref: str, mid: int) -> dict | None:
        """The Telegram file id behind a photo or video, for the signed media link."""
        ref = check_ref(ref)
        if ref.startswith("p:"):
            return self.book.media_item(ref, int(mid))
        out = await self._shared("media_item", {"ref": ref, "id": int(mid)})
        return out.get("item")

    async def delete(self, ref: str) -> dict:
        ref = check_ref(ref)
        if ref.startswith("s:"):
            if not self.a.household:
                raise BadInput("Shared goals are removed together once your partner is on Atlas.")
            return {"deleted": None, "message": await self.a.household.propose_remove(int(ref[2:]))}
        self.a.db("UPDATE goals SET status = 'deleted' WHERE id = ?", int(ref[2:]))
        self.book.delete(ref)
        return {"deleted": ref}

    async def run(self, op: str, p: dict) -> dict:
        try:
            if op == "home":
                return await self.home()
            if op == "goal":
                return await self.goal(p.get("ref", ""))
            if op == "create":
                return await self.create(p)
            if op == "update":
                return await self.update(p.get("ref", ""), p)
            if op == "log":
                return await self.log(p.get("ref", ""), p)
            if op == "milestone":
                return await self.milestone(p.get("ref", ""), p)
            if op in ("milestone_add", "milestone_del", "link_add", "link_del", "media_del", "cover"):
                return await self.edit_list(p.get("ref", ""), op, p)
            if op == "complete":
                ref = check_ref(p.get("ref", ""))
                await self._mark(ref, bool(p.get("done", True)))
                return {"goal": await self.goal(ref)}
            if op == "delete":
                return await self.delete(p.get("ref", ""))
            if op == "draft":  # the latest chat draft, to finish in the form
                d = self.a.goal_agent.current_draft()
                return {"draft": d} if d else {"error": "No draft. Start a new goal here."}
            if op == "suggest":  # milestones (and the rest) for what's typed so far
                if not self.suggest:
                    return {"error": "Suggestions aren't available right now."}
                wish = clean_text(p.get("title"), 120, "goal name", required=True)
                hints = {k: p[k] for k in ("title", "target", "unit", "kind") if p.get(k)}
                if p.get("deadline"):
                    hints["by"] = p["deadline"]
                if p.get("description"):
                    hints["why"] = clean_text(p["description"], 300)
                d = await self.suggest(wish, hints, [str(x) for x in (p.get("avoid") or [])][:10])
                return {"draft": d}
            return {"error": "Unknown request."}
        except BadInput as e:
            return {"error": str(e)}


def household_book(hh, user_id: str, op: str, p: dict) -> tuple[dict, list]:
    """The Household side of shared goal details. Returns (answer, notes for the partner)."""
    book = GoalBook(hh.db, hh.clock)
    if not hh._is_member(user_id):
        return {"error": "Shared goals need both of you on Atlas."}, []

    def goal_row(ref):
        gid = int(check_ref(ref)[2:]) if ref.startswith("s:") else -1
        g = [x for x in hh.goals() if x["id"] == gid]
        if not g:
            raise BadInput("That shared goal is gone.")
        return g[0]

    try:
        if op == "list":
            goals = []
            for g in hh.goals():
                ref = f"s:{g['id']}"
                goals.append({"ref": ref, "title": g["title"], "target": g["target"], "unit": g["unit"], "total": g["total"],
                              "created": g["created"], "meta": book.meta(ref), "milestones": book.milestones(ref)})
            return {"goals": goals}, []
        if op == "propose":
            text, notes = hh.propose(user_id, p.get("title", ""), float(p.get("target") or 0), p.get("unit", ""),
                                     extra={"meta": p.get("extra") or {}, "milestones": p.get("milestones") or [], "links": p.get("links") or []})
            return {"text": text}, notes
        ref = p.get("ref", "")
        g = goal_row(ref)
        if op == "details":
            names = {m["user_id"]: m["name"] for m in hh.members()}
            return {"title": g["title"], "target": g["target"], "unit": g["unit"], "total": g["total"], "created": g["created"],
                    "details": book.details(ref), "names": names}, []
        if op == "update":
            if p.get("fields"):
                book.set_meta(ref, p["fields"])
            if p.get("milestones") is not None:
                book.set_milestones(ref, p["milestones"])
            return {"ok": True}, hh._sync_all()
        if op == "log":
            notes = []
            book.log(ref, float(p.get("amount") or 0), p.get("note", ""), user_id)
            if float(p.get("amount") or 0):
                _, notes = hh.contribute(user_id, g["id"], float(p["amount"]))  # includes a sync for both
            return {"ok": True}, notes or hh._sync_all()
        if op == "unlog":
            amount = float(p.get("amount") or 0)
            notes = hh.undo_contribution(user_id, g["id"], amount)
            r = hh.db("SELECT id FROM goal_log WHERE ref = ? AND by = ? AND amount = ? ORDER BY id DESC LIMIT 1", ref, user_id, amount)
            if r:
                hh.db("DELETE FROM goal_log WHERE id = ?", r[0]["id"])
            return {"ok": True}, hh._sync_all()
        if op == "milestone_due":
            hh.db("UPDATE goal_milestones SET due = ? WHERE id = ? AND ref = ?", clean_date_or_empty(p.get("due")), int(p.get("id") or 0), ref)
            return {"ok": True}, hh._sync_all()
        if op == "mark":
            book.mark_done(ref, bool(p.get("done")))
            return {"ok": True}, hh._sync_all()
        if op == "milestone":
            m = book.toggle_milestone(ref, int(p.get("id") or 0), bool(p.get("done")), user_id)
            partner = hh._partner(user_id)
            notes = [(partner["user_id"], {"type": "message", "text": f"{hh._name(user_id)} ticked off “{m['title']}” in {g['title']} ✅"})] \
                if partner and p.get("done") else []
            return {"ok": True}, notes + hh._sync_all()
        if op == "milestone_add":
            book.add_milestone(ref, p.get("title"), p.get("due", ""))
        elif op == "milestone_del":
            book.delete_milestone(ref, int(p.get("id") or 0))
        elif op == "link_add":
            book.add_link(ref, p.get("url"), p.get("title", ""))
        elif op == "link_del":
            book.delete_link(ref, int(p.get("id") or 0))
        elif op == "media_add":
            book.add_media(ref, p.get("file_id", ""), p.get("kind", ""), p.get("thumb_id", ""), user_id)
        elif op == "media_del":
            book.delete_media(ref, int(p.get("id") or 0))
        elif op == "cover":
            book.set_meta(ref, {"cover": int(p.get("id") or 0)})
        elif op == "media_item":
            return {"item": book.media_item(ref, int(p.get("id") or 0))}, []
        else:
            return {"error": "Unknown request."}, []
        return {"ok": True}, hh._sync_all() if op.startswith("milestone") else []
    except BadInput as e:
        return {"error": str(e)}, []


def clean_date_or_empty(v) -> str:
    from goalbook import clean_date
    try:
        return clean_date(v)
    except BadInput:
        return ""


def json_or_error(raw: str) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}
