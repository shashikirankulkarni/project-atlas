"""Accuracy test set for the goal agent: real model, real code, a test profile that is never a person's.

Each case resets the eval profile to the fixture, sends one chat message through handle_text exactly as a person's
message would go, then compares what changed in the database with what the case expects:
  [{"log": ref, "amount": n}, {"milestone": ref, "title": t}, {"done": ref}, {"task": title}]  these changes and no others
  []                                                                                            nothing may change
  "ask"                                                                                         nothing changes, and Atlas asks
Memory: {"memory": "saved"} a new fact was saved; {"forgot": slot} a seeded fact (case "memories") was forgotten.
Saved facts only count against a case that is about memory or sets "no_memory". Optional reply checks:
"reply_has" / "reply_not", lists of text that must or must not be in the reply ("{name}" is the profile's name).
"""

import json

SEEDED = "seeded"  # valid_from of the memories a case starts with
RESET = ("goals", "tasks", "reminders", "undo", "messages", "sent", "memories", "goal_meta", "goal_milestones",
         "goal_media", "goal_links", "goal_log", "traces", "sent_messages")


def seed(atlas, fixture: dict) -> None:
    for t in RESET:
        atlas.db(f"DELETE FROM {t}")
    atlas.db("DELETE FROM meta WHERE k LIKE 'pending_%' OR k LIKE 'goal_draft%' OR k = 'shared_book'")
    if _has_seq(atlas):  # so the fixture's refs (p:1, p:2, ...) come out the same every time
        atlas.db("DELETE FROM sqlite_sequence WHERE name IN ('goals', 'tasks', 'goal_milestones')")
    now = atlas.clock().strftime("%Y-%m-%dT%H:%M")
    for g in fixture["goals"]:
        atlas.db("INSERT INTO goals (title, target, unit, created) VALUES (?, ?, ?, ?)", g["title"], g.get("target", 0), g.get("unit", ""), now)
        ref = f"p:{atlas.db('SELECT MAX(id) AS id FROM goals')[0]['id']}"
        if ref != g["ref"]:
            raise RuntimeError(f"fixture ref {g['ref']} became {ref}")
        atlas.goal_agent.book.set_meta(ref, {"kind": g["kind"], "deadline": g.get("deadline", "")})
        if g.get("milestones"):
            atlas.goal_agent.book.set_milestones(ref, g["milestones"])
    for title in fixture.get("tasks", []):
        atlas.db("INSERT INTO tasks (title, created) VALUES (?, ?)", title, now)


def _has_seq(atlas) -> bool:
    try:
        return bool(atlas.db("SELECT name FROM sqlite_master WHERE name = 'sqlite_sequence'"))
    except Exception:  # noqa: BLE001
        return False


def observe(atlas) -> list[dict]:
    """Every change since the seed, in the same shape as a case's expectations."""
    out = []
    for r in atlas.db("SELECT id, current FROM goals WHERE current != 0 ORDER BY id"):  # the fixture starts every total at 0
        out.append({"log": f"p:{r['id']}", "amount": round(r["current"], 3)})
    for r in atlas.db("SELECT ref, title FROM goal_milestones WHERE done_at != '' ORDER BY id"):
        out.append({"milestone": r["ref"], "title": r["title"]})
    for r in atlas.db("SELECT id FROM goals WHERE status = 'done'"):
        ref = f"p:{r['id']}"
        if not any(m.get("milestone") == ref for m in out) and not any(x.get("log") == ref for x in out):
            out.append({"done": ref})
    for r in atlas.db("SELECT title FROM tasks WHERE status = 'done'"):
        out.append({"task": r["title"]})
    for r in atlas.db("SELECT kind FROM threads ORDER BY id"):  # the fixture has none
        out.append({"thread": r["kind"]})
    for r in atlas.db("SELECT repeat, notice FROM tasks WHERE repeat != '' ORDER BY id"):  # the fixture has none
        out.append({"repeat": r["repeat"], **({"notice": r["notice"]} if r["notice"] else {})})
    for r in atlas.db("SELECT slot FROM memories WHERE valid_from = ? AND replaced_by != 0 ORDER BY id", SEEDED):
        out.append({"forgot": r["slot"]})  # a fact the case seeded is gone (forgotten or replaced)
    for _ in atlas.db("SELECT id FROM memories WHERE valid_from != ? AND replaced_by = 0", SEEDED):
        out.append({"memory": "saved"})  # a new fact
    return out


def _same(want: dict, got: dict) -> bool:
    if set(want) != set(got):
        return False
    for k, v in want.items():
        if k == "amount":
            if abs(float(got[k]) - float(v)) > max(0.01, abs(float(v)) * 0.01):
                return False
        elif str(got[k]).lower() != str(v).lower():
            return False
    return True


def score(case: dict, got: list[dict], replies: list[dict]) -> tuple[bool, str]:
    want = case["expect"]
    text = " ".join(r.get("text", "") for r in replies)
    if want == "ask":
        ok = not got and "?" in text
        return ok, "" if ok else ("changed " + json.dumps(got) if got else "did not ask")
    missing = [w for w in want if not any(_same(w, g) for g in got)]
    # A follow-up or a saved fact on top of the right action is a judgement call, not an error, unless the case is
    # about threads or memory.
    strict = any("thread" in w for w in want) or case.get("no_thread")
    strict_mem = any("memory" in w or "forgot" in w for w in want) or case.get("no_memory")
    extra = [g for g in got if not any(_same(w, g) for w in want) and (strict or "thread" not in g)
             and (strict_mem or "memory" not in g)]
    low = text.lower()
    lacks = [t for t in case.get("reply_has", []) if t.lower() not in low]
    has = [t for t in case.get("reply_not", []) if t.lower() in low]
    if not missing and not extra and not lacks and not has:
        return True, ""
    return False, "; ".join(x for x in (f"missing {json.dumps(missing)}" if missing else "",
                                       f"unexpected {json.dumps(extra)}" if extra else "",
                                       f"reply lacks {json.dumps(lacks)}" if lacks else "",
                                       f"reply has {json.dumps(has)}" if has else "") if x)


async def run_cases(atlas, cases: list[dict], fixture: dict, model) -> dict:
    """Run cases in order; returns per-case results and the model budget they used."""
    atlas.guard = None  # the safety check is tested on its own; here it would only spend budget
    before = atlas.spent()
    results = []
    for case in cases:
        seed(atlas, fixture)
        for m in case.get("memories", []):
            atlas.db("INSERT INTO memories (slot, value, valid_from) VALUES (?, ?, ?)", m["slot"], m["value"], SEEDED)
        case = {**case, "reply_has": [t.replace("{name}", atlas.name) for t in case.get("reply_has", [])]}
        try:
            replies = await atlas.handle_text(case["say"], model, forwarded=bool(case.get("forwarded")))
            got = observe(atlas)
            ok, why = score(case, got, replies)
        except Exception as e:  # noqa: BLE001  a crash is a failed case, not a failed run
            replies, got, ok, why = [], [], False, f"error {type(e).__name__}: {str(e)[:120]}"
        results.append({"id": case["id"], "ok": ok, "why": why, "reply": (" | ".join(r.get("text", "") for r in replies))[:200]})
    seed(atlas, fixture)
    return {"results": results, "neurons": round(atlas.spent() - before, 1)}
