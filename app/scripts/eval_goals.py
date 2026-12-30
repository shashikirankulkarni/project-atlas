#!/usr/bin/env python3
"""Run the goal agent's accuracy test set against the live deployment (on its own eval profile, never a person's).

    python3 -I app/scripts/eval_goals.py [--min 0.9] [--only run-basic,ms-cv]

Reads the gateway URL and admin key from .app.json (never printed). Exit code 1 if accuracy is under --min."""

import argparse
import json
import sys
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
EVALS = APP / "core/evals"
BATCH = 8  # cases per request: keeps each request well inside the Worker's limits


def post(cfg, body):
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/admin/eval", data=json.dumps(body).encode(), method="POST",
                                 headers={"x-admin-key": cfg["admin"], "content-type": "application/json", "user-agent": "atlas-eval"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def load_cases() -> list[dict]:
    """The public test set plus private cases drafted from 👎 feedback (core/evals/private/, gitignored).
    A private draft counts once someone has replaced its "TODO" with the right expectation."""
    cases = [json.loads(x) for x in (EVALS / "goal_cases.jsonl").read_text().splitlines() if x.strip()]
    for f in sorted((EVALS / "private").glob("*.jsonl")) if (EVALS / "private").is_dir() else []:
        cases += [c for c in (json.loads(x) for x in f.read_text().splitlines() if x.strip()) if c.get("expect") != "TODO"]
    return cases


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min", type=float, default=0.9)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    cfg = json.loads((APP / ".app.json").read_text())
    cases = load_cases()
    if args.only:
        keep = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    fixture = json.loads((EVALS / "fixture.json").read_text())
    results, neurons = [], 0.0
    for i in range(0, len(cases), BATCH):
        out = post(cfg, {"cases": cases[i:i + BATCH], "fixture": fixture})
        if "error" in out:
            print("eval refused:", out["error"])
            return 2
        results += out["results"]
        neurons += out["neurons"]
        print(f"  {len(results)}/{len(cases)} cases", file=sys.stderr)
    passed = sum(r["ok"] for r in results)
    for r in results:
        if not r["ok"]:
            print(f"FAIL {r['id']}: {r['why']}\n     reply: {r['reply']}")
    acc = passed / max(1, len(results))
    print(f"\nAccuracy {passed}/{len(results)} = {acc:.0%} (gate {args.min:.0%}) · model budget used: {neurons:.0f} neurons")
    return 0 if acc >= args.min else 1


if __name__ == "__main__":
    sys.exit(main())
