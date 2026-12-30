"""The goal agent: what the chat model's goal tools do, the coach's moments and buttons, and smart goal drafts.
Portable Python, like atlas.py. Works for personal goals (this person's store) and shared goals (the Household,
through the household port, with a cached snapshot for reading).

Safety:
- The model only names a goal and what happened, in the person's words; code finds the goal and milestone,
  converts the amount, applies it with Undo, and asks with buttons when the match isn't clear.
- Amounts are never invented: an unclear amount is asked, not guessed.
- Nothing here acts on email or web text; only the person's own messages and taps change goals.
"""

import difflib
import json
import re
from datetime import datetime, timedelta

import coach
from goalbook import BadInput, GoalBook, parse_amount
from goalsapp import GoalsApp
from planner import PLANNER_PROMPT, GoalDraft, draft_card, finish_draft, parse_draft

GOAL_BUTTONS = ("gl", "gn", "md", "mw", "gd", "gt", "gk", "yd", "pl", "pm", "gc", "gx", "gz", "mu", "ma")
UNIT_CONVERT = {("minutes", "hours"): 1 / 60, ("hours", "minutes"): 60, ("meters", "km"): 0.001, ("km", "meters"): 1000,
                ("k", "steps"): 1000, ("lakh", "rupees"): 100000, ("k", "rupees"): 1000}
_UNIT_NAMES = {"min": "minutes", "mins": "minutes", "minute": "minutes", "hr": "hours", "hrs": "hours", "hour": "hours", "h": "hours",
               "m": "meters", "meter": "meters", "metre": "meters", "metres": "meters", "kms": "km", "kilometers": "km",
               "kilometres": "km", "kilometer": "km", "₹": "rupees", "rs": "rupees", "inr": "rupees", "rupee": "rupees",
               "step": "steps", "book": "books", "page": "pages", "chapter": "chapters", "lakhs": "lakh"}


def _unit(u) -> str:
    u = (u or "").lower().strip().rstrip(".")
    return _UNIT_NAMES.get(u, u)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9₹]+", s.lower()) if w not in ("the", "a", "an", "my", "to", "for", "of", "and", "in", "on")}


def similarity(a: str, b: str) -> float:
    """How alike two short phrases are: the better of spelling similarity and shared words."""
    a, b = a.lower().strip(), b.lower().strip()
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 0.9
    wa, wb = _words(a), _words(b)
    overlap = len(wa & wb) / max(1, min(len(wa), len(wb)))
    return max(difflib.SequenceMatcher(None, a, b).ratio(), overlap)


def tool_schema(model) -> dict:
    """A pydantic model as a plain JSON schema for tool calling: nested models inlined, titles and nulls dropped."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def clean(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return clean(defs[node["$ref"].split("/")[-1]])
            props = node.get("properties")
            # "title" and "default" are schema metadata, except as field names inside "properties"
            node = {k: clean(v) for k, v in node.items() if k not in ("title", "default", "properties")}
            if isinstance(props, dict):
                node["properties"] = {name: clean(field) for name, field in props.items()}
            if "anyOf" in node:
                options = [x for x in node.pop("anyOf") if x.get("type") != "null"]
                node.update(options[0] if len(options) == 1 else {"type": "string"})  # "100000" or "1 lakh": code parses it
            return node
        if isinstance(node, list):
            return [clean(x) for x in node]
        return node
    return clean(schema)


class GoalAgent:
    def __init__(self, atlas):
        self.a = atlas
        self.book = GoalBook(atlas.db, atlas.clock)

    # ---------- reading ----------
    def views(self) -> list[dict]:
        """Every active goal as the coach sees it: personal ones from this store, shared ones from the snapshot."""
        out = []
        for r in self.a.db("SELECT * FROM goals WHERE status = 'active' ORDER BY id"):
            ref = f"p:{r['id']}"
            m = self.book.meta(ref)
            last = self.a.db("SELECT MAX(substr(at, 1, 10)) AS d FROM goal_log WHERE ref = ?", ref)[0]["d"] or ""
            out.append({"ref": ref, "title": r["title"], "kind": m["kind"], "target": r["target"], "current": r["current"],
                        "unit": r["unit"], "deadline": m["deadline"], "created": r["created"], "checkin": m["checkin"],
                        "plan_days": m.get("plan_days", ""), "plan_time": m.get("plan_time", ""), "description": m["description"],
                        "milestones": [{"id": x["id"], "title": x["title"], "due": x["due"], "done": bool(x["done_at"])}
                                       for x in self.book.milestones(ref)], "last_log": last, "shared": False})
        for g in json.loads(self.a.get("shared_book", "[]") or "[]"):
            m = g.get("meta") or {}
            out.append({"ref": g["ref"], "title": g["title"], "kind": m.get("kind", "number"), "target": g.get("target", 0),
                        "current": g.get("total", 0), "unit": g.get("unit", ""), "deadline": m.get("deadline", ""),
                        "created": g.get("created", ""), "checkin": m.get("checkin", "auto"), "plan_days": m.get("plan_days", ""),
                        "plan_time": m.get("plan_time", ""), "description": m.get("description", ""),
                        "milestones": [{"id": x["id"], "title": x["title"], "due": x.get("due", ""), "done": bool(x.get("done_at"))}
                                       for x in g.get("milestones", [])], "last_log": g.get("last_log", ""), "shared": True})
        return out

    def context_text(self) -> str:
        """Goals for the chat model: ref, measure and open milestones, so it can name exactly what moved."""
        lines = []
        for g in self.views():
            head = f"{g['ref']} {g['title']}" + (" (shared)" if g["shared"] else "")
            if g["kind"] == "number":
                lines.append(f"{head}: number, {coach.fmt(g['current'], g)} of {coach.fmt(g['target'], g)}")
            elif g["kind"] == "milestones":
                open_ = [m for m in g["milestones"] if not m["done"]][:8]
                lines.append(f"{head}: milestones, open: " + ("; ".join(f"#{m['id']} {m['title']}" for m in open_) or "none"))
            else:
                lines.append(f"{head}: done or not")
        return "\n".join(lines) or "none"

    def find_goal(self, words: str, kinds: tuple = ()) -> list[dict]:
        goals = [g for g in self.views() if not kinds or g["kind"] in kinds]
        w = (words or "").strip()
        exact = [g for g in goals if g["ref"] == w.lower() or g["ref"] == w.split()[0].lower()] if w else []
        if exact:
            return exact
        if not w:
            return goals if len(goals) == 1 else []
        scored = sorted(((similarity(w, g["title"]), g) for g in goals), key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.45:
            return []
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.1:
            return [g for s, g in scored if scored[0][0] - s < 0.1]
        return [scored[0][1]]

    def find_milestone(self, g: dict, words: str) -> dict | None:
        open_ = [m for m in g["milestones"] if not m["done"]]
        m = re.search(r"#?(\d+)", words or "")
        if m:
            hit = [x for x in open_ if x["id"] == int(m.group(1))]
            if hit:
                return hit[0]
        scored = sorted(((similarity(words, x["title"]), x) for x in open_), key=lambda s: -s[0])
        if scored and scored[0][0] >= 0.5 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
            return scored[0][1]
        return None

    # ---------- the chat tools ----------
    async def log(self, goal_words: str, amount_raw, unit: str | None, note: str = "") -> dict:
        hits = self.find_goal(goal_words, ("number", "yesno"))
        if len(hits) != 1:
            return self._choose_goal(hits or [g for g in self.views() if g["kind"] in ("number", "yesno")], "pl",
                                     {"amount": str(amount_raw), "unit": unit or "", "note": note}, "Which goal is that for?")
        g = hits[0]
        if g["kind"] == "yesno":
            return await self.mark_yes(g)
        try:
            amount = self.convert(parse_amount(amount_raw), unit, g)
        except BadInput:
            return {"text": f"How much was it for *{g['title']}*? Say it with a number, e.g. \"5 {g['unit'] or 'more'}\".", "markdown": True}
        return await self.apply_log(g, amount, note)

    def convert(self, amount: float, unit: str | None, g: dict) -> float:
        u, gu = _unit(unit), _unit(g["unit"])
        if not u or u == gu:
            return amount
        return amount * UNIT_CONVERT.get((u, gu), 1)

    async def apply_log(self, g: dict, amount: float, note: str = "", quiet_undo: bool = False) -> dict:
        if amount == 0:
            return {"text": "Nothing to log there."}
        ref = g["ref"]
        before = coach.pace(g, self.a.clock())
        if g["shared"]:
            out = await self.a.household.book("log", {"ref": ref, "amount": amount, "note": note})
            if out.get("error"):
                return {"text": out["error"]}
            buttons = [[{"text": "Undo", "data": f"mu:{ref}:l{amount:g}"}]]
        else:
            gid = int(ref[2:])
            self.a.db("UPDATE goals SET current = current + ? WHERE id = ?", amount, gid)
            self.book.log(ref, amount, note, self.a.get("user_id", ""))
            lid = self.a.db("SELECT MAX(id) AS id FROM goal_log")[0]["id"]
            u = self.a._undoable(f"logged {coach.fmt(amount, g)} for {g['title']}",
                                 [["UPDATE goals SET current = current - ?, status = 'active' WHERE id = ?", [amount, gid]],
                                  ["DELETE FROM goal_log WHERE id = ?", [lid]], ["UPDATE goal_meta SET done_at = '' WHERE ref = ?", [ref]]])
            buttons = [[{"text": "Undo", "data": f"undo:{u}"}]]
        g = dict(g, current=float(g["current"]) + amount, last_log=self.a.clock().strftime("%Y-%m-%d"))
        return self._progress_reply(g, f"✅ Logged {coach.fmt(amount, g)} for *{g['title']}*", buttons, before)

    def _progress_reply(self, g: dict, lead: str, buttons: list, before: dict | None = None) -> dict:
        now = self.a.clock()
        p = coach.pace(g, now)
        target = float(g.get("target") or 0)
        if g["kind"] == "number" and target and float(g["current"]) >= target:
            if not g["shared"]:
                self.a.db("UPDATE goals SET status = 'done' WHERE id = ?", int(g["ref"][2:]))
                self.book.mark_done(g["ref"])
            r = {"text": f"🏆 *Goal achieved: {g['title']}!* {coach.fmt(g['current'], g)} of {coach.fmt(target, g)}. "
                         f"You showed up for this, {self.a.name}.", "markdown": True, "buttons": buttons}
            return self.a.with_app_button(r, g["ref"], "🎉 See it in Goals")
        bits = [coach.framing(g, p)]
        if p.get("per_day") and p["days_left"]:
            bits.append(f"{coach.fmt(p['per_day'], g)}/day from here")
        if p.get("ahead_days") is not None:
            a = p["ahead_days"]
            n = round(abs(a))
            bits.append(f"{n} day{'s' if n != 1 else ''} ahead ✅" if a >= 1 else f"{n} day{'s' if n != 1 else ''} behind" if a <= -1 else "on pace")
        crossed = before is not None and any(before["pct"] < q <= p["pct"] for q in (25, 50, 75))
        extra = f"\n🎉 You just passed {max(q for q in (25, 50, 75) if before['pct'] < q <= p['pct'])}%!" if crossed else ""
        return {"text": f"{lead}\n{' · '.join(bits)}{extra}", "markdown": True, "buttons": buttons}

    async def complete(self, goal_words: str | None, milestone_words: str) -> dict:
        goals = self.find_goal(goal_words or "", ("milestones",)) if goal_words else []
        candidates = goals or [g for g in self.views() if g["kind"] == "milestones"]
        best = []
        for g in candidates:
            m = self.find_milestone(g, milestone_words)
            if m:
                best.append((similarity(milestone_words, m["title"]), g, m))
        best.sort(key=lambda x: -x[0])
        if best and (len(best) == 1 or best[0][0] - best[1][0] >= 0.1):
            return await self.apply_milestone(best[0][1], best[0][2])
        if len(goals) == 1:  # the goal is clear, the step isn't: show its open steps
            g = goals[0]
            open_ = [m for m in g["milestones"] if not m["done"]][:5]
            self.a.put("pending_milestone", json.dumps({"ref": g["ref"], "title": milestone_words[:120]}))
            rows = [[{"text": f"✅ {m['title']}"[:40], "data": f"md:{g['ref']}:{m['id']}"}] for m in open_]
            rows.append([{"text": "➕ Add it as a done step", "data": f"ma:{g['ref']}"}])
            return {"text": f"Which step of *{g['title']}* was that?", "markdown": True, "buttons": rows}
        if best:
            self.a.put("pending_milestone", json.dumps({"title": milestone_words[:120]}))
            return {"text": "Which one did you finish?", "buttons": [[{"text": f"✅ {m['title']} ({g['title']})"[:60], "data": f"md:{g['ref']}:{m['id']}"}]
                                                                    for _, g, m in best[:4]]}
        if not candidates:
            return {"text": "You don't have a goal with steps yet. Say \"set goal\" to make one."}
        return self._choose_goal(candidates, "pm", {"title": milestone_words[:120]}, "Which goal was that step for?")

    async def apply_milestone(self, g: dict, m: dict) -> dict:
        ref = g["ref"]
        if g["shared"]:
            out = await self.a.household.book("milestone", {"ref": ref, "id": m["id"], "done": True})
            if out.get("error"):
                return {"text": out["error"]}
            buttons = [[{"text": "Undo", "data": f"mu:{ref}:m{m['id']}"}]]
        else:
            self.book.toggle_milestone(ref, m["id"], True, self.a.get("user_id", ""))
            lid = self.a.db("SELECT MAX(id) AS id FROM goal_log")[0]["id"]
            u = self.a._undoable(f"ticked {m['title']}", [["UPDATE goal_milestones SET done_at = '', done_by = '' WHERE id = ?", [m["id"]]],
                                                         ["DELETE FROM goal_log WHERE id = ?", [lid]],
                                                         ["UPDATE goals SET status = 'active' WHERE id = ?", [int(ref[2:])]],
                                                         ["UPDATE goal_meta SET done_at = '' WHERE ref = ?", [ref]]])
            buttons = [[{"text": "Undo", "data": f"undo:{u}"}]]
        ms = [dict(x, done=True) if x["id"] == m["id"] else x for x in g["milestones"]]
        g = dict(g, milestones=ms)
        left = [x for x in ms if not x["done"]]
        if not left:
            if not g["shared"]:
                self.a.db("UPDATE goals SET status = 'done' WHERE id = ?", int(ref[2:]))
                self.book.mark_done(ref)
            else:
                await self.a.household.book("mark", {"ref": ref, "done": True})
            r = {"text": f"🏆 *Goal achieved: {g['title']}!* Every step done, {self.a.name}. That's real follow-through.",
                 "markdown": True, "buttons": buttons}
            return self.a.with_app_button(r, ref, "🎉 See it in Goals")
        nxt = coach.next_milestone(g)
        p = coach.pace(g, self.a.clock())
        tail = f"\nNext: *{nxt['title']}*" + (f", by {coach.short_date(nxt['due'], self.a.clock())}" if nxt.get("due") else "") if nxt else ""
        return {"text": f"✅ Ticked *{m['title']}* in *{g['title']}* · {coach.framing(g, p)}{tail}", "markdown": True, "buttons": buttons}

    async def mark_yes(self, g: dict) -> dict:
        if g["shared"]:
            await self.a.household.book("mark", {"ref": g["ref"], "done": True})
        else:
            self.a.db("UPDATE goals SET status = 'done' WHERE id = ?", int(g["ref"][2:]))
            self.book.mark_done(g["ref"])
        r = {"text": f"🏆 *Goal achieved: {g['title']}!*", "markdown": True}
        return self.a.with_app_button(r, g["ref"], "🎉 See it in Goals")

    def _choose_goal(self, goals: list[dict], kind: str, pending: dict, question: str) -> dict:
        if not goals:
            return {"text": "You don't have a goal for that yet. Say \"set goal\" to make one."}
        self.a.put("pending_" + kind, json.dumps(pending))
        return {"text": question, "buttons": [[{"text": (("🤝 " if g["shared"] else "") + g["title"])[:40], "data": f"{kind}:{g['ref']}"}]
                                              for g in goals[:6]]}

    # ---------- buttons ----------
    async def button(self, kind: str, arg: str) -> dict:
        if kind in ("gc", "gx", "gz"):
            return await self.draft_button(kind, arg)
        views = {g["ref"]: g for g in self.views()}
        m = re.match(r"^([ps]:\d+)(?::(.*))?$", arg)  # refs contain a colon: "p:3:2.5" is goal p:3, value 2.5
        if not m:
            return {"text": "That button is out of date."}
        ref, rest = m.group(1), m.group(2) or ""
        g = views.get(ref)
        if not g:
            return {"text": "That goal isn't active any more."}
        if kind == "gl":
            try:
                return await self.apply_log(g, float(rest))
            except ValueError:
                return {"text": "That button is out of date."}
        if kind == "gn":
            return {"text": "Okay. Rest days count too. Tomorrow's a fresh one."}
        if kind == "gk":
            return {"text": f"💪 Plan kept for *{g['title']}*. I'll show today's step each morning.", "markdown": True}
        if kind == "yd":
            return await self.mark_yes(g)
        if kind in ("md", "mw"):
            m = [x for x in g["milestones"] if str(x["id"]) == rest]
            if not m:
                return {"text": "That step is already handled."}
            if kind == "md":
                return await self.apply_milestone(g, m[0])
            now = self.a.clock()
            today = datetime(now.year, now.month, now.day)
            due = datetime.strptime(m[0]["due"], "%Y-%m-%d") if m[0].get("due") else today
            later = (max(due, today) + timedelta(days=7)).strftime("%Y-%m-%d")  # overdue: a week from today
            if g["shared"]:
                await self.a.household.book("milestone_due", {"ref": ref, "id": m[0]["id"], "due": later})
            else:
                self.a.db("UPDATE goal_milestones SET due = ? WHERE id = ? AND ref = ?", later, m[0]["id"], ref)
            return {"text": f"📅 *{m[0]['title']}* moved to {coach.short_date(later, self.a.clock())}.", "markdown": True}
        if kind == "gd":
            base = datetime.strptime(g["deadline"], "%Y-%m-%d") if g.get("deadline") else self.a.clock()
            new = (base + timedelta(days=int(rest or 14))).strftime("%Y-%m-%d")
            await self._set_meta(g, {"deadline": new})
            g = dict(g, deadline=new)
            p = coach.pace(g, self.a.clock())
            return {"text": f"📅 *{g['title']}* now runs to {coach.short_date(new, self.a.clock())}: "
                            f"{coach.fmt(p['per_day'] or 0, g)} a day keeps you on track.", "markdown": True}
        if kind == "gt":
            try:
                new = float(rest)
            except ValueError:
                return {"text": "That button is out of date."}
            if g["shared"]:
                return {"text": "Shared targets change together: open it in Goals to edit."}
            self.a.db("UPDATE goals SET target = ? WHERE id = ?", new, int(ref[2:]))
            g = dict(g, target=new)
            p = coach.pace(g, self.a.clock())
            return {"text": f"🎯 *{g['title']}* target is now {coach.fmt(new, g)}: {coach.fmt(p['per_day'] or 0, g)} a day from here.", "markdown": True}
        if kind in ("pl", "pm", "ma"):
            pending = json.loads(self.a.get("pending_" + ("pl" if kind == "pl" else "milestone" if kind == "ma" else "pm"), "") or "{}")
            self.a.put("pending_" + ("pl" if kind == "pl" else "milestone" if kind == "ma" else "pm"), "")
            if not pending:
                return {"text": "That one has already been handled."}
            if kind == "pl":
                return await self.log(ref, pending.get("amount"), pending.get("unit"), pending.get("note", ""))
            if kind == "pm":
                return await self.complete(ref, pending.get("title", ""))
            title = pending.get("title", "").strip() or "Step"  # ma: add it as a new, done milestone
            if g["shared"]:
                return {"text": "Add steps to shared goals in the Goals app."}
            new = self.book.add_milestone(ref, title)
            return await self.apply_milestone(g, {"id": new["id"], "title": new["title"], "due": "", "done": False})
        if kind == "mu":
            what, val = rest[:1], rest[1:]
            if what == "l":
                await self.a.household.book("unlog", {"ref": ref, "amount": float(val)})
                return {"text": "Undone: that shared progress is removed."}
            await self.a.household.book("milestone", {"ref": ref, "id": int(val), "done": False})
            return {"text": "Undone: that step is open again."}
        return {"text": "That button is out of date."}

    async def _set_meta(self, g: dict, fields: dict) -> None:
        if g["shared"]:
            await self.a.household.book("update", {"ref": g["ref"], "fields": fields})
        else:
            self.book.set_meta(g["ref"], fields)

    # ---------- smart goal setup ----------
    async def plan(self, wish: str, model, avoid: list[str] | None = None, hints: dict | None = None) -> dict:
        """A validated, dated draft for a wish in the person's words. Falls back to the hints alone if the model fails."""
        now = self.a.clock()
        mems = "; ".join(f"{m['slot']}: {m['value']}" for m in self.a.memories()[:20]) or "nothing yet"
        cal = self.a.google_context("")
        count = "3 to 8"
        av = ("\n- Suggest different milestones from these earlier ones: " + "; ".join(avoid[:8])) if avoid else ""
        system = PLANNER_PROMPT.format(today=now.strftime("%A %d %B %Y"), name=self.a.name, memories=mems,
                                       calendar=cal[:600], count=count, avoid=av)
        user = wish + (f"\n(Details already given: {json.dumps(hints, ensure_ascii=False)})" if hints else "")
        draft = None
        model_id = self.a.pick_model()
        if model_id is not None and model is not None:
            trace = self.a.trace_start("plan_goal", model_id)
            try:
                out, _ = await self.a.call_model(model, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                                 [{"type": "function", "function": {"name": "propose_goal", "description": "Propose the complete goal draft",
                                                                                    "parameters": tool_schema(GoalDraft)}}], model_id, trace)
                draft = parse_draft(((out.get("choices") or [{}])[0].get("message")) or {})
                self.a.trace_end(trace, "draft" if draft else "invalid")
            except Exception:
                self.a.trace_end(trace, "error")
        if draft is None:
            h = hints or {}
            draft = GoalDraft(title=(h.get("title") or wish)[:100], area=h.get("area") or "life",
                              kind="number" if h.get("target") else "milestones", target=h.get("target"), unit=h.get("unit"),
                              by=h.get("by"), why=h.get("why"),
                              milestones=[{"title": t} for t in (h.get("milestones") or [])])
        if (hints or {}).get("kind") in ("number", "milestones", "yesno"):
            draft.kind = hints["kind"]  # the person already chose how to measure it (the form): keep their choice
        return finish_draft(draft, now, wish)

    async def draft_reply(self, wish: str, model, hints: dict | None = None, shared: bool = False, avoid: list[str] | None = None) -> dict:
        d = await self.plan(wish, model, avoid, hints)
        d["shared"] = bool(shared)
        did = int(self.a.get("goal_draft_seq", "0")) + 1
        self.a.put("goal_draft_seq", str(did))
        d["id"] = did
        self.a.put("goal_draft", json.dumps(d, ensure_ascii=False))
        rows = [[{"text": "✅ Create" + (" and send for approval" if shared else ""), "data": f"gc:{did}"}]]
        if self.a.get("app_url", ""):
            rows.append([{"text": "✏️ Edit in form", "web_app": f"{self.a.get('app_url')}?open=draft"}])
        rows.append(([{"text": "🔄 Other milestones", "data": f"gx:{did}"}] if d.get("kind") == "milestones" else [])
                    + [{"text": "✖️ Cancel", "data": f"gz:{did}"}])
        return {"text": draft_card(d, self.a.clock()), "markdown": True, "buttons": rows}

    def current_draft(self) -> dict | None:
        d = json.loads(self.a.get("goal_draft", "") or "{}")
        return d or None

    async def draft_button(self, kind: str, arg: str) -> dict:
        d = self.current_draft()
        if not d or str(d.get("id")) != arg:
            return {"text": "That draft has already been handled. Say \"set goal\" to start a new one."}
        if kind == "gz":
            self.a.put("goal_draft", "")
            return {"text": "Draft dropped. Nothing was created."}
        if kind == "gx":
            avoid = [m["title"] for m in d["milestones"]]
            hints = {k: d.get(k) for k in ("title", "target", "unit") if d.get(k)}
            if d.get("deadline"):
                hints["by"] = d["deadline"]
            return await self.draft_reply(d.get("asked") or d["title"], getattr(self.a, "model_fn", None), hints, d.get("shared", False), avoid)
        return await self.create_from_draft(d)

    async def create_from_draft(self, d: dict) -> dict:
        app = GoalsApp(self.a)
        payload = {k: d.get(k) for k in ("title", "description", "category", "icon", "deadline", "kind", "target", "unit",
                                         "checkin", "plan_days", "plan_time")}
        payload["milestones"] = d.get("milestones") or []
        payload["shared"] = d.get("shared", False)
        out = await app.run("create", payload)
        if out.get("error"):
            return {"text": out["error"]}
        self.a.put("goal_draft", "")
        if out.get("pending"):
            return {"text": out.get("message", "Sent for approval.")}
        g = out["goal"]
        plan = coach.plan_says(d)
        lines = [f"🎯 Goal created: *{g['title']}*"]
        if plan:
            lines.append(f"I'll remind you {plan}.")
        lines.append({"daily": "I'll check in every day.", "few_days": "I'll check in every few days.", "weekly": "I'll check in weekly.",
                      "when_behind": "I'll only check in if you fall behind."}[coach.cadence(self.views_by_ref(out["ref"]), self.a.clock())])
        return self.a.with_app_button({"text": "\n".join(lines), "markdown": True}, out["ref"], "🎯 Open in Goals")

    def views_by_ref(self, ref: str) -> dict:
        return next((g for g in self.views() if g["ref"] == ref), {"kind": "number", "checkin": "auto"})

    # ---------- coach ----------
    def morning_lines(self) -> list[str]:
        return coach.morning_section(self.views(), self.a.clock())

    def moments(self, once) -> list[dict]:
        return coach.moments(self.views(), self.a.clock(), once)

    def weekly(self) -> str:
        now = self.a.clock()
        monday = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
        prev = (now - timedelta(days=now.weekday() + 7)).strftime("%Y-%m-%d")

        def sums(start, end):
            rows = self.a.db("SELECT ref, SUM(CASE WHEN what = 'milestone' THEN 1 ELSE amount END) AS s FROM goal_log "
                             "WHERE substr(at, 1, 10) >= ? AND substr(at, 1, 10) < ? GROUP BY ref", start, end)
            return {r["ref"]: r["s"] or 0 for r in rows}
        tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        return coach.weekly_review(self.views(), now, sums(monday, tomorrow), sums(prev, monday))
