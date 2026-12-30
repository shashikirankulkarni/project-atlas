"""Goal coach: pace, check-in cadence and the coaching moments for every goal. Plain code, no AI, so every
number is exact and testable. Portable Python, like atlas.py.

Design, from the research behind it:
- Monitoring progress raises goal attainment, more so when it is frequent and recorded (Harkin et al., 2016),
  so each goal gets a cadence from its type and deadline and a one-tap way to record progress.
- If-then plans ("on weekdays at 7:00 I study") help people act (Gollwitzer & Sheeran, 2006; Sheeran et al., 2025),
  so a goal's plan days and time become its reminder moment.
- Early on, progress done motivates more; near the end, what is left does (Koo & Fishbach, 2012; Kivetz et al., 2006),
  so the wording follows the goal's stage.
- Falling behind gets a re-plan with options, not nagging.

A goal here is a plain dict (see `goal_view`): ref, title, kind, target, current, unit, deadline, created,
checkin, plan_days, plan_time, description, milestones [{id, title, due, done}], last_log (YYYY-MM-DD or ""), shared.
"""

from datetime import datetime, timedelta

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVENING = ("19:30", "21:30")  # the evening progress check
WEEKLY_REVIEW = ("sun", "18:00", "21:30")
BEHIND_AGAIN_DAYS = 3  # a catch-up plan for the same goal at most this often
MONEY_UNITS = ("rupees", "rs", "inr", "₹")


def money(g: dict) -> bool:
    return str(g.get("unit", "")).lower() in MONEY_UNITS


def fmt(x: float, g: dict | None = None) -> str:
    x = float(x or 0)
    if g is not None and money(g):
        return "₹" + _num(round(x))  # money in whole rupees
    s = _num(x)
    unit = (g or {}).get("unit", "")
    return f"{s} {unit}".strip()


def _num(x: float) -> str:
    x = float(x)
    if abs(x) >= 100000 and x % 1000 == 0:
        lakhs = x / 100000
        return (f"{lakhs:g}" if lakhs < 100 else f"{x:,.0f}") + (" lakh" if lakhs < 100 else "")
    if abs(x) >= 1000:
        return f"{x:,.0f}"
    return f"{x:g}" if x == int(x) else f"{x:.1f}"


def _date(s: str) -> datetime | None:
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d")
    except ValueError:
        return None


def pace(g: dict, now: datetime) -> dict:
    """Where a goal stands against a straight line from its start to its deadline."""
    out = {"days_left": None, "per_day": None, "ahead_days": None, "behind": False, "pct": 0, "stage": "start"}
    target, current = float(g.get("target") or 0), float(g.get("current") or 0)
    if g["kind"] == "number" and target:
        out["pct"] = min(100, round(100 * current / target))
    elif g["kind"] == "milestones" and g.get("milestones"):
        done = sum(1 for m in g["milestones"] if m["done"])
        out["pct"] = round(100 * done / len(g["milestones"]))
    out["stage"] = "start" if out["pct"] < 50 else "end"
    end, start = _date(g.get("deadline", "")), _date(g.get("created", "")) or now
    if not end:
        return out
    end = end + timedelta(days=1)  # through the deadline day
    today = datetime(now.year, now.month, now.day)
    out["days_left"] = max(0, (end - today).days)
    total = max(1, (end - datetime(start.year, start.month, start.day)).days)
    elapsed = min(total, max(0, (today - datetime(start.year, start.month, start.day)).days))
    if g["kind"] == "number" and target:
        expected = target * elapsed / total
        rate = target / total
        out["expected"] = expected
        out["ahead_days"] = round((current - expected) / rate, 1) if rate else 0
        left = max(0.0, target - current)
        out["per_day"] = left / max(1, out["days_left"]) if left else 0
        # behind only once the goal has had time to start, and by more than a tenth of its length (at least 2 days)
        out["behind"] = current < target and elapsed >= min(5, total // 3 + 1) and out["ahead_days"] <= -max(2, total * 0.1)
    elif g["kind"] == "milestones" and g.get("milestones"):
        overdue = [m for m in g["milestones"] if not m["done"] and m.get("due") and m["due"] < now.strftime("%Y-%m-%d")]
        out["overdue"] = len(overdue)
        out["behind"] = bool(overdue)
    return out


def cadence(g: dict, now: datetime) -> str:
    """daily, few_days, weekly or when_behind: chosen, or from the goal's type and deadline."""
    if g.get("checkin") in ("daily", "few_days", "weekly", "when_behind"):
        return g["checkin"]
    end, start = _date(g.get("deadline", "")), _date(g.get("created", "")) or now
    if g["kind"] == "number" and end:
        span = (end - start).days
        return "daily" if span <= 45 else "few_days" if span <= 180 else "weekly"
    if g["kind"] == "number" and float(g.get("target") or 0) and str(g.get("unit", "")).lower() in ("steps", "pages", "minutes", "hours"):
        return "daily"
    return "weekly"


def nice_amounts(g: dict, per_day: float | None) -> list[float]:
    """Three one-tap amounts around today's need, rounded the way people count."""
    base = per_day or (float(g.get("target") or 0) / 30) or 1
    out = []
    for k in (0.5, 1, 2):
        v = base * k
        step = 1 if v < 20 else 5 if v < 100 else 50 if v < 1000 else 500 if v < 10000 else 5000
        out.append(max(step, round(v / step) * step))
    return sorted(set(out))[:3]


def framing(g: dict, p: dict) -> str:
    """Progress said the motivating way for its stage: what's done early on, what's left near the end."""
    target, current = float(g.get("target") or 0), float(g.get("current") or 0)
    if g["kind"] == "number" and target:
        if p["stage"] == "start":
            return f"{fmt(current, g)} done ({p['pct']}%)"
        return f"only {fmt(max(0, target - current), g)} to go"
    if g["kind"] == "milestones" and g.get("milestones"):
        done = sum(1 for m in g["milestones"] if m["done"])
        left = len(g["milestones"]) - done
        return f"{done} of {len(g['milestones'])} milestones done" if p["stage"] == "start" else f"only {left} milestone{'s' if left != 1 else ''} left"
    return "not done yet"


def next_milestone(g: dict) -> dict | None:
    open_ = [m for m in g.get("milestones", []) if not m["done"]]
    dated = sorted([m for m in open_ if m.get("due")], key=lambda m: m["due"])
    return (dated or open_ or [None])[0]


def short_date(s: str, now: datetime) -> str:
    d = _date(s)
    if not d:
        return ""
    days = (d - datetime(now.year, now.month, now.day)).days
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if 1 < days < 7:
        return d.strftime("%a")
    return d.strftime("%-d %b")


def plan_says(g: dict) -> str:
    days = [d for d in str(g.get("plan_days", "")).split(",") if d]
    if not days or not g.get("plan_time"):
        return ""
    names = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
    if days == list(WEEKDAYS[:5]):
        when = "weekdays"
    elif days == list(WEEKDAYS):
        when = "every day"
    elif days == ["sat", "sun"]:
        when = "weekends"
    else:
        when = ", ".join(names[d] for d in days)
    return f"{when} at {g['plan_time']}"


def morning_line(g: dict, now: datetime) -> str:
    """One line per goal for the morning plan."""
    p = pace(g, now)
    head = f"• *{g['title']}*: "
    if g["kind"] == "number" and float(g.get("target") or 0):
        bits = [framing(g, p)]
        if p["per_day"] is not None and p["days_left"]:
            bits.append(f"need {fmt(p['per_day'], g)}/day")
        if p["ahead_days"] is not None:
            a = p["ahead_days"]
            if a >= 1:
                bits.append(f"✅ {round(a)} day{'s' if round(a) != 1 else ''} ahead")
            elif p["behind"]:
                bits.append(f"⚠️ {round(abs(a))} days behind")
        return head + " · ".join(bits)
    if g["kind"] == "milestones":
        m = next_milestone(g)
        if not m:
            return head + framing(g, p)
        due = f" (due {short_date(m['due'], now)})" if m.get("due") else ""
        return head + f"next: {m['title']}{due}"
    return head + (f"{p['days_left']} days left" if p["days_left"] is not None else "not done yet")


def morning_section(goals: list[dict], now: datetime) -> list[str]:
    """Goals worth seeing this morning: daily ones, ones planned for today, behind, or with a milestone due soon."""
    today, wd = now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()]
    soon = (now + timedelta(days=3)).strftime("%Y-%m-%d")
    picked = []
    for g in goals:
        p = pace(g, now)
        m = next_milestone(g)
        planned = wd in str(g.get("plan_days", "")).split(",")
        if cadence(g, now) == "daily" or planned or p["behind"] or (m and m.get("due") and m["due"] <= soon) \
                or (g["kind"] == "yesno" and p["days_left"] is not None and p["days_left"] <= 7):
            picked.append(morning_line(g, now) + (f"  ⏰ {g['plan_time']}" if planned and g.get("plan_time") else ""))
    return picked[:5]


def moments(goals: list[dict], now: datetime, once) -> list[dict]:
    """Coaching messages due now. `once(key)` returns True the first time a key is seen (and records it).
    Returns replies; buttons use: gl:<ref>:<amount> (log), gn:<ref> (nothing today), md:<ref>:<id> (milestone done),
    mw:<ref>:<id> (milestone a week later), gd:<ref>:<days> (move deadline), gt:<ref>:<target> (new target), gk:<ref> (keep going)."""
    hm, today, wd = now.strftime("%H:%M"), now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()]
    out = []
    for g in goals:
        p = pace(g, now)
        ref, title = g["ref"], g["title"]
        why = f"\n\nRemember why: _{g['description'][:160]}_" if g.get("description") else ""
        # 1. The if-then plan's moment (within 20 minutes after the planned time).
        if g.get("plan_time") and wd in str(g.get("plan_days", "")).split(","):
            start = g["plan_time"]
            end = (datetime.strptime(start, "%H:%M") + timedelta(minutes=20)).strftime("%H:%M")
            if start <= hm < end and once(f"plan:{ref}:{today}"):
                need = f" Today's step: {fmt(p['per_day'], g)}." if p.get("per_day") else ""
                m = next_milestone(g)
                if g["kind"] == "milestones" and m:
                    need = f" Next: {m['title']}."
                out.append({"text": f"⏰ It's {start}, your time for *{title}*.{need}", "markdown": True, "coach": "plan",
                            "buttons": _log_buttons(g, p) if g["kind"] == "number" else _milestone_buttons(g, m) if m else []})
                continue
        # 2. Behind: a catch-up plan with options, at most every few days per goal.
        if p["behind"] and g["kind"] == "number" and once(f"behind:{ref}:{_bucket(now, BEHIND_AGAIN_DAYS)}"):
            target, current = float(g["target"]), float(g["current"])
            days = p["days_left"] or 1
            lower = target - (target - current) * 0.25  # a quarter less of what's left
            step = 1 if lower < 100 else 100 if lower < 10000 else 1000
            lower = max(current + step, round(lower / step) * step)
            out.append({"text": f"📉 *{title}* is {round(abs(p['ahead_days']))} days behind. To still make it by the deadline: "
                                f"*{fmt(p['per_day'], g)} a day* for the next {days} days.\n\nHow do you want to handle it?{why}",
                        "markdown": True, "coach": "behind", "buttons": [
                            [{"text": "💪 Keep the plan", "data": f"gk:{ref}"}],
                            [{"text": "📅 Give it 2 more weeks", "data": f"gd:{ref}:14"}],
                            [{"text": f"🎯 Lower target to {fmt(lower, g)}"[:40], "data": f"gt:{ref}:{lower:g}"}]]})
            continue
        # 3. Milestones: 3 days before, on the day, and once overdue.
        if g["kind"] == "milestones":
            m = next_milestone(g)
            if m and m.get("due"):
                days = (_date(m["due"]) - datetime(now.year, now.month, now.day)).days
                stage = "soon" if 1 <= days <= 3 else "today" if days == 0 else "overdue" if days < 0 else ""
                if stage and "09:00" <= hm < "21:00" and once(f"ms:{ref}:{m['id']}:{stage}"):
                    lead = {"soon": f"📌 Coming up for *{title}*: *{m['title']}*, due {short_date(m['due'], now)}.",
                            "today": f"📌 Due today for *{title}*: *{m['title']}*.",
                            "overdue": f"📌 *{m['title']}* ({title}) was due {short_date(m['due'], now)}. Still on it?"}[stage]
                    out.append({"text": lead + (f" {framing(g, p).capitalize()}." if stage != "overdue" else "") + (why if stage == "overdue" else ""),
                                "markdown": True, "coach": "milestone", "buttons": _milestone_buttons(g, m)})
                    continue
        # 4. Done/not-done goals: countdown at 30, 7 and 1 days.
        if g["kind"] == "yesno" and p["days_left"] in (30, 7, 1) and "09:00" <= hm < "21:00" and once(f"yn:{ref}:{p['days_left']}"):
            out.append({"text": f"⏳ {p['days_left']} day{'s' if p['days_left'] > 1 else ''} left for *{title}*.{why}", "markdown": True,
                        "coach": "countdown", "buttons": [[{"text": "✅ It's done", "data": f"yd:{ref}"}]]})
            continue
        # 5. Evening progress check for number goals, by cadence, only if nothing was logged.
        if g["kind"] == "number" and EVENING[0] <= hm < EVENING[1]:
            c = cadence(g, now)
            last = g.get("last_log", "")
            quiet_days = (datetime(now.year, now.month, now.day) - _date(last)).days if _date(last) else 99
            due = (c == "daily" and last != today) or (c == "few_days" and quiet_days >= 3) or \
                  (c == "weekly" and wd == WEEKLY_REVIEW[0] and quiet_days >= 7)
            if due and once(f"evening:{ref}:{today}"):
                need = f" Today's pace: {fmt(p['per_day'], g)}." if p.get("per_day") else ""
                out.append({"text": f"🎯 Anything for *{title}* {'today' if c == 'daily' else 'lately'}? {framing(g, p).capitalize()}.{need}",
                            "markdown": True, "coach": "evening", "buttons": _log_buttons(g, p)})
    return out


def weekly_review(goals: list[dict], now: datetime, logs_this_week: dict, logs_last_week: dict) -> str:
    """Sunday summary: each goal's week, compared with the week before."""
    lines = ["*Your week in goals* 🗓"]
    best, stalled = None, []
    for g in goals:
        p = pace(g, now)
        this, last = logs_this_week.get(g["ref"], 0), logs_last_week.get(g["ref"], 0)
        if g["kind"] == "number":
            trend = "↑" if this > last else "↓" if this < last else "→"
            lines.append(f"• *{g['title']}*: {fmt(this, g)} this week {trend} · {framing(g, p)}")
        else:
            lines.append(f"• *{g['title']}*: {framing(g, p)}")
        if this and (best is None or this > logs_this_week.get(best["ref"], 0)):
            best = g
        if not this:
            stalled.append(g["title"])
    if stalled:
        lines.append(f"\nNo progress this week: {', '.join(stalled[:3])}. Pick one for Monday?")
    return "\n".join(lines)


def _bucket(now: datetime, days: int) -> str:
    return str(now.toordinal() // days)


def _log_buttons(g: dict, p: dict) -> list:
    row = [{"text": ("+" if not money(g) else "+₹") + _num(a).replace(" lakh", "L"), "data": f"gl:{g['ref']}:{a:g}"} for a in nice_amounts(g, p.get("per_day"))]
    return [row, [{"text": "Nothing today", "data": f"gn:{g['ref']}"}]]


def _milestone_buttons(g: dict, m: dict) -> list:
    return [[{"text": "✅ Done", "data": f"md:{g['ref']}:{m['id']}"}, {"text": "📅 A week later", "data": f"mw:{g['ref']}:{m['id']}"}]]
