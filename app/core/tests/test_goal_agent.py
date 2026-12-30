"""The goal agent: automatic progress from chat, the coach (pace, cadence, catch-up, milestones, if-then times,
weekly review) and smart goal drafts. Model answers are scripted; everything else is the real code."""

import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import coach  # noqa: E402
from atlas import Atlas  # noqa: E402
from goalbook import GoalBook  # noqa: E402
from planner import GoalDraft, finish_draft, parse_draft  # noqa: E402
from test_atlas import Clock, Fake, call, run, say, sqlite_db  # noqa: E402

MON = datetime(2027, 1, 4, 14, 0)  # Monday 2 pm


def draft_call(**d):
    return call(("propose_goal", d))


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(MON)
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")
        self.book = GoalBook(self.a.db, self.clock)

    def say(self, text, *answers):
        return run(self.a.handle_text(text, Fake(*answers)))

    def goal(self, title, target=0, unit="", created="2027-01-01T09:00", **meta):
        self.a.db("INSERT INTO goals (title, target, unit, created) VALUES (?, ?, ?, ?)", title, target, unit, created)
        ref = f"p:{self.a.db('SELECT MAX(id) AS id FROM goals')[0]['id']}"
        ms = meta.pop("milestones", None)
        self.book.set_meta(ref, dict({"kind": "number" if target else "milestones"}, **meta))
        if ms:
            self.book.set_milestones(ref, ms)
        return ref

    def tap(self, reply, starts):
        data = next(b["data"] for row in reply["buttons"] for b in row if b.get("data", "").startswith(starts))
        return run(self.a.handle_button_async(data))


class AutoProgressTest(Base):
    def test_amounts_as_people_say_them(self):
        ref = self.goal("Save 1 lakh", 100000, "rupees", deadline="2027-03-31")
        r = self.say("put 20k into savings", call(("log_progress", {"goal": ref, "amount": "20k"})))
        self.assertTrue(r[0]["text"].startswith("✅ Logged ₹20,000 for *Save 1 lakh*"), r[0]["text"])
        self.assertEqual(self.a.goals()[0]["current"], 20000)
        self.assertEqual(self.a.db("SELECT amount FROM goal_log")[0]["amount"], 20000)  # shows in the app too
        self.assertNotIn("passed", r[0]["text"])  # 20%: no quarter crossed yet
        # undo removes both the total and the log entry
        run(self.a.handle_button_async(r[0]["buttons"][0][0]["data"]))
        self.assertEqual(self.a.goals()[0]["current"], 0)
        self.assertEqual(self.a.db("SELECT * FROM goal_log"), [])

    def test_units_are_converted(self):
        ref = self.goal("Study 100 hours", 100, "hours")
        self.say("studied 90 minutes", call(("log_progress", {"goal": ref, "amount": 90, "unit": "minutes"})))
        self.assertEqual(self.a.goals()[0]["current"], 1.5)

    def test_unclear_goal_asks_with_buttons_then_logs(self):
        self.goal("Run 300 km", 300, "km")
        self.goal("Walk 500 km", 500, "km")
        r = self.say("did 5 km", call(("log_progress", {"goal": "km", "amount": 5})))
        self.assertEqual(r[0]["text"], "Which goal is that for?")
        out = self.tap(r[0], "pl:p:2")
        self.assertIn("Walk 500 km", out["text"])
        self.assertEqual([g["current"] for g in self.a.goals()], [0, 5])

    def test_no_amount_is_asked_not_guessed(self):
        ref = self.goal("Run 300 km", 300, "km")
        r = self.say("went running", call(("log_progress", {"goal": ref, "amount": "some"})))
        self.assertIn("How much", r[0]["text"])
        self.assertEqual(self.a.goals()[0]["current"], 0)

    def test_reaching_the_target_celebrates_and_finishes(self):
        ref = self.goal("Read 2 books", 2, "books")
        r = self.say("finished my 2nd book", call(("log_progress", {"goal": ref, "amount": 2})))
        self.assertIn("Goal achieved", r[0]["text"])
        self.assertEqual(self.a.db("SELECT status FROM goals")[0]["status"], "done")

    def test_milestone_by_meaning_and_by_id(self):
        ref = self.goal("Move abroad", milestones=["Update CV", "Book the IELTS exam", "Apply to 20 companies"])
        r = self.say("booked my ielts today", call(("complete_milestone", {"goal": ref, "milestone": "booked IELTS"})))
        self.assertIn("Ticked *Book the IELTS exam*", r[0]["text"])
        self.assertIn("Next: *Update CV*", r[0]["text"])
        r = self.say("cv done", call(("complete_milestone", {"milestone": "#1"})))
        self.assertIn("Ticked *Update CV*", r[0]["text"])
        # undo opens it again
        run(self.a.handle_button_async(r[0]["buttons"][0][0]["data"]))
        self.assertEqual([m["done_at"] == "" for m in self.book.milestones(ref)], [True, False, True])

    def test_unclear_step_offers_the_open_steps_or_adds_it(self):
        ref = self.goal("Move abroad", milestones=["Update CV", "Book the IELTS exam"])
        r = self.say("x", call(("complete_milestone", {"goal": ref, "milestone": "got my passport renewed"})))
        self.assertIn("Which step", r[0]["text"])
        out = self.tap(r[0], "ma:")
        self.assertIn("Ticked *got my passport renewed*", out["text"])
        self.assertEqual(len(self.book.milestones(ref)), 3)

    def test_last_milestone_finishes_the_goal(self):
        ref = self.goal("Get certified", milestones=["Pass the exam"])
        r = self.say("passed!", call(("complete_milestone", {"goal": ref, "milestone": "pass the exam"})))
        self.assertIn("Goal achieved", r[0]["text"])

    def test_forwarded_messages_never_move_goals(self):
        ref = self.goal("Move abroad", milestones=["Book the IELTS exam"])
        r = run(self.a.handle_text("Your IELTS booking is confirmed", Fake(call(("complete_milestone", {"goal": ref, "milestone": "#1"}))), forwarded=True))
        self.assertIn("Nothing changed", r[0]["text"])
        self.assertEqual(self.book.milestones(ref)[0]["done_at"], "")

    def test_minutes_in_any_spelling(self):
        ref = self.goal("Study 100 hours", 100, "hours")
        for unit in ("mins", "min", "minute"):
            self.say("x", call(("log_progress", {"goal": ref, "amount": 30, "unit": unit})))
        self.assertEqual(self.a.goals()[0]["current"], 1.5)

    def test_context_gives_the_model_refs_and_open_steps(self):
        self.goal("Run 300 km", 300, "km")
        self.goal("Move abroad", milestones=["Update CV"])
        ctx = self.a.context_messages("hi")[0]["content"]
        self.assertIn("p:1 Run 300 km: number, 0 km of 300 km", ctx)
        self.assertIn("p:2 Move abroad: milestones, open: #1 Update CV", ctx)


class CoachTest(Base):
    def view(self, ref):
        return next(g for g in self.a.goal_agent.views() if g["ref"] == ref)

    def test_pace_cadence_and_framing(self):
        ref = self.goal("100K in January", 100000, "rupees", created="2027-01-01T09:00", deadline="2027-01-31")
        self.a.db("UPDATE goals SET current = 20000")
        g = self.view(ref)
        p = coach.pace(g, MON)
        self.assertEqual(coach.cadence(g, MON), "daily")
        self.assertEqual(p["days_left"], 28)
        self.assertAlmostEqual(p["per_day"], 80000 / 28)
        self.assertGreater(p["ahead_days"], 0)  # 20K by day 3 of 31 is ahead
        self.assertEqual(coach.framing(g, p), "₹20,000 done (20%)")
        self.a.db("UPDATE goals SET current = 80000")
        self.assertEqual(coach.framing(self.view(ref), coach.pace(self.view(ref), MON)), "only ₹20,000 to go")
        self.assertEqual(coach.cadence(dict(g, deadline="2027-12-31"), MON), "weekly")
        self.assertEqual(coach.cadence(dict(g, deadline="2027-04-30"), MON), "few_days")

    def test_morning_plan_shows_goals_for_today(self):
        self.goal("100K in January", 100000, "rupees", deadline="2027-01-31")
        self.goal("Yearly reading", 24, "books", deadline="2027-12-31")  # weekly: not every morning
        text = self.a.plan_text("today")
        self.assertIn("🎯 *Goals*", text)
        self.assertIn("100K in January", text)
        self.assertIn("/day", text)
        self.assertNotIn("Yearly reading", text)

    def test_evening_check_only_when_nothing_logged(self):
        ref = self.goal("100K in January", 100000, "rupees", deadline="2027-01-31")
        self.clock.t = MON.replace(hour=19, minute=40)
        n = self.a.due_nudges()
        self.assertEqual(len(n), 1)
        msg = n[0]["reply"]
        self.assertIn("Anything for *100K in January* today", msg["text"])
        out = self.tap(msg, "gl:")
        self.assertIn("Logged", out["text"])
        self.assertEqual(self.a.due_nudges(), [])  # once a day
        self.assertEqual(self.a.get("nudges:2027-01-04"), "1")  # counted like any check-in
        self.assertTrue(ref)

    def test_behind_gets_a_catch_up_plan_with_options(self):
        ref = self.goal("Run 300 km", 300, "km", created="2026-12-01T09:00", deadline="2027-02-28")
        self.a.db("UPDATE goals SET current = 10")
        self.clock.t = MON.replace(hour=11)
        msg = self.a.due_nudges()[0]["reply"]
        self.assertIn("days behind", msg["text"])
        self.assertIn("a day", msg["text"])
        out = self.tap(msg, "gd:")
        self.assertIn("now runs to", out["text"])
        self.assertEqual(self.book.meta(ref)["deadline"], "2027-03-14")
        self.assertEqual(self.a.due_nudges(), [])  # not again for a few days

    def test_lower_target_button(self):
        ref = self.goal("Run 300 km", 300, "km", created="2026-12-01T09:00", deadline="2027-02-28")
        self.clock.t = MON.replace(hour=11)
        msg = self.a.due_nudges()[0]["reply"]
        self.tap(msg, "gt:")
        self.assertLess(self.a.goals()[0]["target"], 300)
        self.assertTrue(ref)

    def test_milestone_due_soon_today_and_overdue_once_each(self):
        ref = self.goal("Move abroad", milestones=[{"title": "Book IELTS", "due": "2027-01-06"}])
        self.clock.t = MON.replace(hour=10)
        msg = self.a.due_nudges()[0]["reply"]
        self.assertIn("Coming up", msg["text"])
        self.assertEqual(self.a.due_nudges(), [])
        self.a.put("nudge_last_at", "")
        self.clock.t = datetime(2027, 1, 6, 10, 0)
        self.assertIn("Due today", self.a.due_nudges()[0]["reply"]["text"])
        self.a.put("nudge_last_at", "")
        self.clock.t = datetime(2027, 1, 8, 10, 0)
        msg = self.a.due_nudges()[0]["reply"]
        self.assertIn("was due", msg["text"])
        out = self.tap(msg, "mw:")
        self.assertIn("moved to", out["text"])
        self.assertEqual(self.book.milestones(ref)[0]["due"], "2027-01-15")

    def test_if_then_time_reminds_even_while_chatting(self):
        self.goal("Study 100 hours", 100, "hours", deadline="2027-06-30", plan_days="mon,wed,fri", plan_time="07:00")
        self.clock.t = MON.replace(hour=7, minute=5)
        self.a.put("user_last_at", "2027-01-04T07:00")  # chatting just now
        msg = self.a.due_nudges()[0]["reply"]
        self.assertIn("It's 07:00, your time for *Study 100 hours*", msg["text"])
        self.assertEqual(self.a.due_nudges(), [])
        self.clock.t = MON.replace(hour=5)
        self.assertIn(datetime(2027, 1, 4, 7, 0), [self.a.next_wake()])

    def test_sunday_review(self):
        ref = self.goal("Run 300 km", 300, "km", deadline="2027-12-31")
        self.book.log(ref, 12, "", "")
        self.clock.t = datetime(2027, 1, 10, 18, 30)  # Sunday
        n = self.a.due_nudges()
        texts = [x["reply"]["text"] for x in n]
        self.assertTrue(any("Your week in goals" in t and "12 km this week" in t for t in texts), texts)


class PlannerTest(Base):
    def test_finish_draft_dates_milestones_and_plan(self):
        d = GoalDraft(title="Save ₹1 lakh", area="money", kind="number", target="1 lakh", unit="rupees", by="March",
                      milestones=[{"title": "₹25,000 saved"}], days=["Mon", "fri"], time="21:00")
        out = finish_draft(d, MON)
        self.assertEqual((out["target"], out["deadline"], out["icon"], out["milestones"]), (100000, "2027-03-31", "savings", []))
        d = GoalDraft(title="Move abroad", area="life", kind="milestones", by="end of June",
                      milestones=[{"title": "Update CV"}, {"title": "Book IELTS", "by": "February"}, {"title": "Apply"}, {"title": "Get offer"}])
        out2 = finish_draft(d, MON)
        dues = [m["due"] for m in out2["milestones"]]
        self.assertEqual(dues[1], "2027-02-28")
        self.assertEqual(dues, sorted(dues))
        self.assertEqual(dues[-1], "2027-06-30")
        self.assertEqual((out["plan_days"], out["plan_time"]), ("mon,fri", "21:00"))

    def test_bad_values_are_cleaned(self):
        d = GoalDraft(title="Run", area="Fitness", kind="number", target=None, unit="km", time="25:99", days=["mon"])
        out = finish_draft(d, MON)
        self.assertEqual(out["kind"], "milestones")  # a number goal needs a number
        self.assertEqual((out["plan_days"], out["plan_time"]), ("", ""))
        self.assertIsNone(parse_draft({"content": "sure!"}))

    def test_set_goal_drafts_then_creates_everything(self):
        r = self.say("I want to save 1 lakh by March", call(("create_goal", {"title": "Save 1 lakh", "target": 100000, "unit": "rupees", "by": "March"})),
                     draft_call(title="Save ₹1 lakh", area="money", kind="number", target=100000, unit="rupees", by="March",
                                milestones=[{"title": "₹25,000 saved", "by": "end of January"}, {"title": "₹60,000 saved"}, {"title": "₹1 lakh saved"}],
                                days=["sun"], time="20:00"))
        card = r[0]
        self.assertIn("*Draft goal*", card["text"])
        self.assertIn("about ₹1,149/day", card["text"])
        self.assertIn("When: Sun at 20:00", card["text"])
        made = self.tap(card, "gc:")
        self.assertIn("Goal created", made["text"])
        self.assertIn("I'll remind you Sun at 20:00", made["text"])
        meta = self.book.meta("p:1")
        self.assertEqual((meta["deadline"], meta["plan_time"]), ("2027-03-31", "20:00"))
        self.assertEqual(self.tap(card, "gc:")["text"][:24], "That draft has already b")

    def test_other_milestones_and_cancel(self):
        self.a.model_fn = Fake(draft_call(title="Move abroad", area="life", kind="milestones", milestones=[{"title": "Get job offer"}, {"title": "Apply for visa"}, {"title": "Find a home"}]))
        r = self.say("goal: move abroad", call(("create_goal", {"title": "Move abroad"})),
                     draft_call(title="Move abroad", area="life", kind="milestones", milestones=[{"title": "Update CV"}, {"title": "Book IELTS"}, {"title": "Apply"}]))
        again = self.tap(r[0], "gx:")
        self.assertIn("Get job offer", again["text"])
        seen = self.a.model_fn.seen[0][0][0]["content"]
        self.assertIn("different milestones", seen)
        self.assertIn("Update CV", seen)
        self.assertIn("Nothing was created", self.tap(again, "gz:")["text"])

    def test_tool_schema_is_valid_for_strict_providers(self):
        from goalagent import tool_schema

        def check(node):  # every required field is defined: Groq rejects the request otherwise
            if isinstance(node, dict):
                for name in node.get("required", []):
                    self.assertIn(name, node.get("properties", {}), name)
                for v in node.values():
                    check(v)
            elif isinstance(node, list):
                for v in node:
                    check(v)
        s = tool_schema(GoalDraft)
        check(s)
        self.assertIn("title", s["properties"])
        self.assertIn("title", s["properties"]["milestones"]["items"]["properties"])
        self.assertNotIn("$defs", json.dumps(s))

    def test_form_suggestions_keep_the_chosen_measure(self):
        from goalsapp import GoalsApp
        model = Fake(draft_call(title="IELTS band 8", area="learning", kind="number", target=8, unit="band",
                                milestones=[{"title": "Take a diagnostic test"}, {"title": "Book the exam"}, {"title": "Two mock tests a week"}]))

        async def suggest(wish, hints, avoid):
            return await self.a.goal_agent.plan(wish, model, avoid, hints)
        out = run(GoalsApp(self.a, None, suggest).run("suggest", {"title": "Pass the IELTS exam with band 8", "kind": "milestones"}))
        self.assertEqual(out["draft"]["kind"], "milestones")
        self.assertEqual([m["title"] for m in out["draft"]["milestones"]], ["Take a diagnostic test", "Book the exam", "Two mock tests a week"])

    def test_model_failure_still_gives_a_draft(self):
        r = self.say("goal: read 24 books", call(("create_goal", {"title": "Read 24 books", "target": 24, "unit": "books"})))
        self.assertIn("*Read 24 books*", r[0]["text"])  # the planner failed (no answer): the hints carry it


if __name__ == "__main__":
    unittest.main()
