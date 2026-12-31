#!/usr/bin/env python3
"""Release with an accuracy gate: unit tests -> deploy core and gateway -> setup -> goal eval on the live model.
If the eval is under the gate, both Workers roll back to the version that was live before.

    python3 -I app/scripts/deploy.py [--min 0.9] [--skip-eval] [--only id1,id2]

--only gates on named cases (a smoke test) when the full set cannot run, for example when the day's free model
allowance is too low for it; the full set should run at the next chance."""

import argparse
import json
import time
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
BIN = str(APP / "node_modules/.bin")


def sh(cmd, cwd, env=None):
    print("$", " ".join(cmd), file=sys.stderr)
    return subprocess.run(cmd, cwd=cwd, env=env, check=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min", type=float, default=0.9)
    ap.add_argument("--skip-eval", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated case ids: gate on these only")
    args = ap.parse_args()
    env = dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"])

    sh([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"], APP / "core")
    sh(["uv", "run", "pywrangler", "deploy"], APP / "core", env)
    sh([BIN + "/wrangler", "deploy", "-c", "gateway/wrangler.jsonc"], APP, env)
    cfg = json.loads((APP / ".app.json").read_text())
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/admin/setup", method="POST",
                                 headers={"x-admin-key": cfg["admin"], "user-agent": "atlas-deploy"})
    with urllib.request.urlopen(req, timeout=60) as r:
        print("setup:", r.read().decode()[:200])
    # The nightly self-test: the eval profile keeps the test set and checks itself every morning.
    sys.path.insert(0, str(APP / "scripts"))
    from eval_goals import EVALS, load_cases
    body = json.dumps({"cases": load_cases(), "fixture": json.loads((EVALS / "fixture.json").read_text())}).encode()
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/admin/evalset", data=body, method="POST",
                                 headers={"x-admin-key": cfg["admin"], "content-type": "application/json", "user-agent": "atlas-deploy"})
    for attempt in range(4):  # a new gateway version can take a few seconds to serve its new routes
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                print("self-test:", r.read().decode()[:120])
            break
        except urllib.error.HTTPError as e:
            if e.code != 404 or attempt == 3:
                raise
            time.sleep(10)
    if args.skip_eval:
        return 0
    gate = subprocess.run([sys.executable, "-I", str(APP / "scripts/eval_goals.py"), "--min", str(args.min),
                           *(["--only", args.only] if args.only else [])])
    if gate.returncode == 0:
        print("Eval passed: release kept.")
        return 0
    print("Eval under the gate: rolling back both Workers.")
    for cwd, extra in ((APP / "core", []), (APP, ["-c", "gateway/wrangler.jsonc"])):
        sh([BIN + "/wrangler", "rollback", *extra, "-y", "-m", "goal eval under the gate"], cwd, env)
    return 1


if __name__ == "__main__":
    sys.exit(main())
