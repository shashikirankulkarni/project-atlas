#!/usr/bin/env python3
"""Mistakes become tests: turn recent 👎 replies into draft eval cases.

    python3 -I app/scripts/cases_from_feedback.py

Reads /admin/feedback (owner only; URL and admin key from .app.json, never printed) and appends drafts to
core/evals/private/from_feedback.jsonl. That folder is gitignored and never published: the drafts hold real messages.
Each draft has "expect": "TODO"; replace it with the right expectation (same format as goal_cases.jsonl) and the case
joins the deploy gate and the nightly self-test. Already-drafted messages are skipped."""

import hashlib
import json
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
OUT = APP / "core/evals/private/from_feedback.jsonl"


def main() -> int:
    cfg = json.loads((APP / ".app.json").read_text())
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/admin/feedback?limit=50",
                                 headers={"x-admin-key": cfg["admin"], "user-agent": "atlas-eval"})
    with urllib.request.urlopen(req, timeout=60) as r:
        bad = json.loads(r.read()).get("thumbs_down", [])
    OUT.parent.mkdir(exist_ok=True)
    have = {json.loads(x)["id"] for x in OUT.read_text().splitlines() if x.strip()} if OUT.exists() else set()
    added = 0
    with OUT.open("a") as f:
        for b in bad:
            say = (b.get("user_text") or "").strip()
            if not say:
                continue
            cid = "fb-" + hashlib.sha1(say.encode()).hexdigest()[:8]
            if cid in have:
                continue
            have.add(cid)
            f.write(json.dumps({"id": cid, "say": say, "expect": "TODO", "bad_reply": (b.get("reply_text") or "")[:300],
                                "at": b.get("at", "")}, ensure_ascii=False) + "\n")
            added += 1
    print(f"{added} new draft case(s) in {OUT.relative_to(APP)} ({len(have)} in total). Fill in each \"expect\" to activate it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
