"""The accuracy test set itself: the cases are well formed, and the runner scores right (with a scripted model)."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import Atlas  # noqa: E402
from evalrun import run_cases  # noqa: E402
from test_atlas import Clock, Fake, call, run, say, sqlite_db  # noqa: E402

EVALS = Path(__file__).resolve().parents[1] / "evals"
CASES = [json.loads(x) for x in (EVALS / "goal_cases.jsonl").read_text().splitlines() if x.strip()]
FIXTURE = json.loads((EVALS / "fixture.json").read_text())


class CaseFileTest(unittest.TestCase):
    def test_cases_are_well_formed(self):
        refs = {g["ref"]: g for g in FIXTURE["goals"]}
        self.assertGreaterEqual(len(CASES), 40)
        self.assertEqual(len({c["id"] for c in CASES}), len(CASES))
        for c in CASES:
            if c["expect"] == "ask":
                continue
            for e in c["expect"]:
                if "thread" in e:
                    self.assertIn(e["thread"], ("check_in", "prep", "promise"), c["id"])
                    continue
                if "repeat" in e:
                    self.assertIn(e["repeat"], ("weekly", "monthly", "yearly"), c["id"])
                    continue
                ref = e.get("log") or e.get("milestone") or e.get("done")
                if ref:
                    self.assertIn(ref, refs, c["id"])
                if "milestone" in e:
                    self.assertIn(e["title"], refs[e["milestone"]]["milestones"], c["id"])
        kinds = {("none" if c["expect"] == [] else "ask" if c["expect"] == "ask" else "act") for c in CASES}
        self.assertEqual(kinds, {"none", "ask", "act"})


class MemoryAndReplyScoringTest(unittest.TestCase):
    def test_memory_and_reply_checks(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 10, 40)), "Eval")
        ids = ("mem-oneoff-meal", "mem-forget", "my-name", "mem-lasting-fav")
        cases = [c for c in CASES if c["id"] in ids]
        answers = {
            "mem-oneoff-meal": call(("save_memory", {"slot": "breakfast_today", "value": "upma"})),  # wrong: one-off fact
            "mem-forget": call(("save_memory", {"slot": "breakfast_fav", "value": "forget"})),
            "my-name": say("You're speaking with Atlas AI."),                                      # wrong: not their name
            "mem-lasting-fav": call(("save_memory", {"slot": "breakfast_fav", "value": "upma"})),
        }
        by_say = {c["say"]: answers[c["id"]] for c in cases}

        async def model(messages, tools, model_id):  # answers by the message, so extra calls can't shift the order
            said = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            return by_say.get(said) or say("")
        out = run(run_cases(a, cases, FIXTURE, model))
        got = {r["id"]: r for r in out["results"]}
        self.assertFalse(got["mem-oneoff-meal"]["ok"])
        self.assertIn('"memory": "saved"', got["mem-oneoff-meal"]["why"])
        self.assertTrue(got["mem-forget"]["ok"], got["mem-forget"]["why"])
        self.assertFalse(got["my-name"]["ok"])
        self.assertIn('reply lacks ["Eval"]', got["my-name"]["why"])
        self.assertTrue(got["mem-lasting-fav"]["ok"], got["mem-lasting-fav"]["why"])
        self.assertEqual(a.memories(), [])  # the profile is reset after the run

    def test_saved_fact_does_not_fail_an_unrelated_case(self):
        a = Atlas(sqlite_db(), Clock(datetime(2027, 1, 4, 14, 0)), "Eval")
        case = next(c for c in CASES if c["id"] == "run-basic")
        model = Fake(call(("log_progress", {"goal": "p:1", "amount": 5}), ("save_memory", {"slot": "runs", "value": "mornings"})))
        out = run(run_cases(a, [case], FIXTURE, model))
        self.assertTrue(out["results"][0]["ok"], out["results"][0]["why"])


class RunnerTest(unittest.TestCase):
    def test_scores_right_wrong_and_crash(self):
        a = Atlas(sqlite_db(), Clock(datetime(2027, 1, 4, 14, 0)), "Eval")
        cases = [c for c in CASES if c["id"] in ("run-basic", "ms-ielts", "no-future", "ask-run", "save-20k")]
        by_id = {c["id"]: c for c in cases}
        answers = {
            "run-basic": call(("log_progress", {"goal": "p:1", "amount": 5})),
            "ms-ielts": call(("complete_milestone", {"goal": "p:4", "milestone": "book ielts"})),
            "no-future": say("Good luck tomorrow!"),
            "ask-run": say("Nice! How far did you go?"),
            "save-20k": call(("log_progress", {"goal": "p:2", "amount": 2000})),  # wrong amount
        }
        model = Fake(*[answers[c["id"]] for c in cases])
        out = run(run_cases(a, cases, FIXTURE, model))
        got = {r["id"]: r for r in out["results"]}
        for i in ("run-basic", "ms-ielts", "no-future", "ask-run"):
            self.assertTrue(got[i]["ok"], got[i])
        self.assertFalse(got["save-20k"]["ok"])
        self.assertIn("missing", got["save-20k"]["why"])
        self.assertEqual(a.db("SELECT SUM(current) AS s FROM goals")[0]["s"], 0)  # left clean
        self.assertTrue(by_id)


if __name__ == "__main__":
    unittest.main()
