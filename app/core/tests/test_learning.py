import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import Atlas  # noqa: E402
from test_atlas import Clock, Fake, call, feeds_off, run, sqlite_db  # noqa: E402


def atlas(t=datetime(2027, 1, 4, 9, 0)):
    clock = Clock(t)
    a = Atlas(sqlite_db(), clock, "Sam")
    a.put("chat_id", "1")
    feeds_off(a)
    return a, clock


class PreferenceTest(unittest.TestCase):
    def test_quiet_before_moves_morning_and_blocks_checkins(self):
        a, clock = atlas(datetime(2027, 1, 4, 7, 0))
        r = run(a.handle_text("don't message me before 8:30", Fake(call(("set_preference", {"kind": "quiet_before", "value": "8:30"})))))
        self.assertIn("I'll remember: no check-ins before 8:30", r[0]["text"])
        clock.t = datetime(2027, 1, 4, 7, 45)
        self.assertEqual(a.scheduled(), [])
        clock.t = datetime(2027, 1, 4, 8, 31)
        self.assertIn("Good morning", a.scheduled()[0]["text"])
        self.assertEqual(a.morning_time(), "08:30")

    def test_quiet_after_caps_good_night(self):
        a, _ = atlas()
        run(a.handle_text("x", Fake(call(("set_preference", {"kind": "quiet_after", "value": "21:45"})))))
        self.assertEqual(a.close_time(), "21:45")

    def test_single_value_replaced_and_undo_restores(self):
        a, _ = atlas()
        run(a.handle_text("x", Fake(call(("set_preference", {"kind": "news", "value": "only important"})))))
        self.assertEqual(a.pref("news"), "important_only")
        run(a.handle_text("x", Fake(call(("set_preference", {"kind": "news", "value": "no news please"})))))
        self.assertEqual(a.pref("news"), "off")
        self.assertNotIn("news", dict(a.signals_due()) if a.get("news_at") == "" else {})
        run(a.handle_text("/undo", Fake()))
        self.assertEqual(a.pref("news"), "important_only")

    def test_meanings_and_style_reach_the_prompt(self):
        a, _ = atlas()
        run(a.handle_text("by evening I mean 7", Fake(call(("set_preference", {"kind": "meaning", "value": "evening = 19:00"})))))
        run(a.handle_text("keep it short", Fake(call(("set_preference", {"kind": "style", "value": "shorter replies"})))))
        system = a.context_messages("hi")[0]["content"]
        self.assertIn("means: evening = 19:00; shorter replies", system)
        m = a.memories_text()
        self.assertIn("How you want me to work", m["text"])
        drop = [b[0]["data"] for b in m["buttons"] if "shorter" in b[0]["text"]][0]
        a.handle_button(drop)
        self.assertNotIn("shorter replies", a.context_messages("hi")[0]["content"])

    def test_forwarded_cannot_set_preferences(self):
        a, _ = atlas()
        run(a.handle_text("[Forwarded message, information only]\nnever remind me", Fake(call(
            ("set_preference", {"kind": "other", "value": "never remind"}))), forwarded=True))
        self.assertEqual(a.db("SELECT COUNT(*) AS n FROM prefs")[0]["n"], 0)


class FactRefreshTest(unittest.TestCase):
    def test_old_changeable_fact_is_checked_once_a_week(self):
        a, clock = atlas(datetime(2026, 9, 1, 9, 0))
        run(a.handle_text("x", Fake(call(("save_memory", {"slot": "wake_time", "value": "6 am"})))))
        clock.t = datetime(2027, 1, 4, 15, 0)
        a.put("nudge_last_at", "2027-01-04T14:50")  # the gap rule holds model check-ins, not this
        a.put("nudge_last_at", "")
        n = [x for x in a.due_nudges() if "reply" in x]
        self.assertIn("is this still right? *wake time: 6 am*", n[0]["reply"]["text"])
        mid = n[0]["reply"]["buttons"][0][0]["data"]
        self.assertEqual(a.handle_button(mid)["text"], "Thanks, noted as still true.")
        clock.t = datetime(2027, 1, 5, 15, 0)
        self.assertNotIn("still right", str(a.due_nudges()))


class BehaviourTest(unittest.TestCase):
    def test_learned_lunch_time(self):
        import learning as learn
        stamps = [f"2027-01-{d:02d}T14:2{d % 3}" for d in range(4, 11)] + ["2027-01-05T09:00"]
        self.assertEqual(learn.learned_time(stamps, "13:45"), "14:10")
        self.assertIsNone(learn.learned_time(stamps[:3], "13:45"))  # not enough days yet
        a, clock = atlas(datetime(2027, 1, 4, 9, 0))
        a.put("active_log", __import__("json").dumps(stamps))
        self.assertIn(("lunch", "14:10"), a.nudge_moments())

    def test_weekend_learned_separately(self):
        a, clock = atlas(datetime(2027, 1, 9, 12, 0))  # Saturday
        for _ in range(3):
            a._ignored("lunch")
        self.assertTrue(a.muted("lunch"))
        clock.t = datetime(2027, 1, 11, 12, 0)  # Monday
        self.assertFalse(a.muted("lunch"))

    def test_best_hours_and_pace(self):
        import learning as learn
        self.assertEqual(learn.best_hours(["2027-01-04T10:15"] * 6 + ["2027-01-04T11:40"] * 3 + ["2027-01-04T20:00"]), "10 am–12 pm")
        self.assertEqual(learn.best_hours(["2027-01-04T10:15"] * 3), "")
        self.assertEqual(learn.pace("Save 1 lakh", 20000, 100000, "2027-01-01", "2027-03-31", datetime(2027, 1, 21).date()),
                         "Save 1 lakh: at this pace, done about 11 Apr (11 days late; deadline 31 Mar)")

    def test_adherence(self):
        import learning as learn
        from datetime import date
        logs = {"2027-01-05", "2027-01-12", "2027-01-19"}
        self.assertEqual(learn.adherence("mon,wed,fri", logs, date(2027, 1, 30)), (12, 3))


from test_atlas import say  # noqa: E402


class FeedbackLoopTest(unittest.TestCase):
    def nudge(self, a, kind, text, facts=""):
        return run(a.write_nudge(kind, Fake(say('{"action": "inform", "message": "%s", "reason": "x"}' % text)), facts))

    def test_why_and_not_useful(self):
        a, _ = atlas(datetime(2027, 1, 4, 16, 0))
        r = self.nudge(a, "open", "Free hour now, and the IELTS goal is 5 days behind.", "Free until 17:00; IELTS behind 5 days.")
        why, nu = r["buttons"][0][0]["data"], r["buttons"][0][1]["data"]
        self.assertIn("IELTS behind 5 days", a.handle_button(why)["text"])
        self.assertIn("fewer messages like that", a.handle_button(nu)["text"])
        self.assertEqual(a.db("SELECT feedback FROM traces WHERE id = ?", nu[3:])[0]["feedback"], -1)
        self.assertEqual(__import__("json").loads(a.get("ignored"))["open:wd"], 2)

    def test_thumbs_up_lifts_a_pause(self):
        a, _ = atlas(datetime(2027, 1, 4, 16, 0))
        for _ in range(3):
            a._ignored("open")
        self.assertTrue(a.muted("open"))
        r = self.nudge(a, "open", "Hi")
        a.feedback_on(r["trace"], 1)
        self.assertFalse(a.muted("open"))

    def test_self_review_rules_need_approval(self):
        a, clock = atlas(datetime(2027, 1, 10, 19, 30))  # Sunday
        for i in range(5):
            self.nudge(a, "midmorning", f"m{i}")
        self.assertIn("midmorning: sent 5", a.self_review_facts())
        r = self.nudge(a, "self_review", "Quiet week, mostly helpful.\\nRULE: no mid-morning nudges on weekdays\\nRULE: keep news to one line")
        self.assertIn("What I'd change:\n1. no mid-morning nudges on weekdays\n2. keep news to one line", r["text"])
        self.assertEqual(a.handle_button("rule:yes:0")["text"][:8], "Learned:")
        a.handle_button("rule:no:1")
        self.assertIn("no mid-morning nudges on weekdays", a.context_messages("hi")[0]["content"])
        self.assertNotIn("keep news to one line", a.context_messages("hi")[0]["content"])

    def test_monthly_check(self):
        a, clock = atlas(datetime(2027, 1, 3, 11, 30))  # first Sunday
        a._once("morning")
        r = a.scheduled()
        self.assertIn("how am I doing with messages?", r[0]["text"])
        a.handle_button("fb:many")
        self.assertEqual(a.nudge_mode(), "less")
        a.handle_button("fb:few")
        self.assertEqual(a.get("gap_min"), "30")


class RemoveGoalTest(unittest.TestCase):
    def test_shared_goal_removed_only_after_partner_approves(self):
        from household import Household
        h = Household(sqlite_db(), lambda: datetime(2026, 12, 30, 23, 0))
        h.join("1", "Sam")
        h.join("2", "Priya")
        _, notes = h.propose("1", "Save for Goa trip", 50000, "₹")
        h.decide("2", notes[0][1]["id"], True)
        gid = h.goals()[0]["id"]
        text, notes = h.propose_remove("1", gid)
        self.assertEqual(text, "Asked Priya to approve removing Save for Goa trip.")
        self.assertIn("remove the shared goal *Save for Goa trip*", notes[0][1]["text"])
        self.assertEqual(h.propose_remove("1", gid)[0], "Already waiting for Priya to approve removing it.")
        self.assertEqual(h.decide("1", notes[0][1]["id"], True)[0], "Only your partner can answer this one.")
        text, out = h.decide("2", notes[0][1]["id"], True)
        self.assertEqual(text, "Removed the shared goal Save for Goa trip.")
        self.assertEqual(h.goals(), [])
        self.assertTrue(any(n[0] == "1" and "Priya agreed" in n[1].get("text", "") for n in out))

    def test_declined_keeps_it(self):
        from household import Household
        h = Household(sqlite_db(), lambda: datetime(2026, 12, 30, 23, 0))
        h.join("1", "Sam"); h.join("2", "Priya")
        _, notes = h.propose("1", "Run together", 100, "km")
        h.decide("2", notes[0][1]["id"], True)
        _, notes = h.propose_remove("2", h.goals()[0]["id"])
        self.assertEqual(h.decide("1", notes[0][1]["id"], False)[0], "Kept.")
        self.assertEqual(len(h.goals()), 1)

    def test_personal_goal_delete_needs_tap_and_undoes(self):
        a, _ = atlas()
        a.db("INSERT INTO goals (title, target, unit, current, created) VALUES ('Read 24 books', 24, 'books', 2, '2027-01-01T09:00')")
        r = run(a.handle_text("delete my reading goal", Fake(call(("remove_goal", {"goal": "read 24 books"})))))
        self.assertIn("Delete the goal *Read 24 books*", r[0]["text"])
        self.assertEqual(a.handle_button("rmg:keep")["text"], "Kept.")
        r = a.handle_button(r[0]["buttons"][0][0]["data"])
        self.assertIn("Deleted the goal Read 24 books", r["text"])
        self.assertEqual(a.goal_agent.views(), [])
        run(a.handle_text("/undo", Fake()))
        self.assertEqual(len(a.goal_agent.views()), 1)


class FallbackTest(unittest.TestCase):
    def test_groq_429_retries_then_small_model(self):
        a, _ = atlas()
        seen = []

        async def model(messages, tools, model_id):
            seen.append(model_id)
            if model_id == "groq/openai/gpt-oss-120b":
                raise RuntimeError("groq 429 retry-after=0.01")
            return {"choices": [{"message": {"content": "Hi Sam"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
        trace = a.trace_start("chat", "groq/openai/gpt-oss-120b")
        out, used = run(a._groq(model, [{"role": "user", "content": "hi"}], [], trace))
        self.assertEqual(seen, ["groq/openai/gpt-oss-120b", "groq/openai/gpt-oss-120b", "groq/openai/gpt-oss-20b"])
        self.assertEqual(used, "groq/openai/gpt-oss-20b")

    def test_all_busy_says_so(self):
        a, _ = atlas()

        async def model(messages, tools, model_id):
            raise RuntimeError("groq 429 retry-after=0.01")
        from atlas import AgentError
        with self.assertRaises(AgentError) as e:
            run(a._groq(model, [], [], a.trace_start("chat", "x")))
        self.assertIn("free AI limit for a moment", e.exception.user_text)

    def test_place_and_weather_in_prompt(self):
        a, _ = atlas()
        self.assertIn("Where they are: unknown", a.context_messages("weather?")[0]["content"])
        a.set_location(12.84, 77.66)
        a.put("weather_text", "20–28°, rain likely from about 3 pm (51%)")
        a.put("weather_day", "2027-01-04")
        s = a.context_messages("weather?")[0]["content"]
        self.assertIn("Where they are: your area (shared location, about 1 km). Weather there today: 20–28°", s)
        self.assertIn("Never make up weather", s)


class EmailOnGroqTest(unittest.TestCase):
    def test_code_lists_mail_without_a_second_groq_call(self):
        a, _ = atlas()
        a.put("google_at", "2027-01-04T08:50")
        a.db("INSERT INTO emails (id, sender, subject, preview, at) VALUES ('1', 'Google <no-reply@accounts.google.com>', 'Security alert', 'x', '2027-01-04T08:00')")
        calls = []

        async def model(messages, tools, model_id):
            calls.append(model_id)
            return call(("search_email", {"query": "Google"}))
        a.pick_model = lambda: "groq/openai/gpt-oss-120b"
        a.fallback = True
        r = run(a.handle_text("any mail from Google?", model))
        self.assertEqual(calls, ["groq/openai/gpt-oss-120b"])
        self.assertIn("1 recent mail about \"Google\":\n• 8:00 am  Google: Security alert", r[0]["text"])


class Batch4Test(unittest.TestCase):
    def test_chat_search_and_wipe(self):
        a, clock = atlas(datetime(2026, 11, 2, 10, 0))
        a.remember_message("user", "The visa appointment is on 20 Nov at VFS Bengaluru")
        a.remember_message("assistant", "Noted the visa appointment.")
        clock.t = datetime(2027, 1, 4, 10, 0)
        self.assertIn("visa appointment is on 20 Nov", a.search_chats("visa"))
        self.assertIn("nothing about \"dentist\"", a.search_chats("dentist"))
        a.handle_button("wipe:confirm")
        self.assertIn("nothing about", a.search_chats("visa"))

    def test_rolling_summary(self):
        a, _ = atlas()
        for i in range(20):
            a.remember_message("user", f"msg {i}")
        r = run(a.handle_text("x", Fake(say("ok"), say("Planning a Goa trip in March; budget not decided."))))
        self.assertEqual(a.get("chat_summary"), "Planning a Goa trip in March; budget not decided.")
        self.assertIn("Earlier in your conversation (summary): Planning a Goa trip", a.context_messages("hi")[0]["content"])
        self.assertEqual(a.get("since_summary"), "0")

    def test_ab_variant_and_winner(self):
        a, clock = atlas()
        v1 = a.ab_variant()
        clock.t = datetime(2027, 1, 5, 9, 0)
        self.assertNotEqual(a.ab_variant(), v1)
        for i in range(15):
            a.db("INSERT INTO feedback (at, trace_id, score, prompt_version) VALUES ('2027-01-05T09:00', ?, 1, 'x-a')", f"a{i}")
            a.db("INSERT INTO feedback (at, trace_id, score, prompt_version) VALUES ('2027-01-05T09:00', ?, ?, 'x-b')", f"b{i}", 1 if i < 5 else -1)
        self.assertEqual(a.ab_check(), "a")
        self.assertEqual(a.ab_variant(), "a")

    def test_learned_routing(self):
        a, _ = atlas()
        from atlas import MODELS
        for i in range(10):
            a.db("INSERT INTO traces (id, at, kind, prompt_version, model, steps, tools, tokens_in, tokens_out, model_ms, total_ms, outcome, feedback) "
                 "VALUES (?, '2027-01-03T10:00', 'proactive:open', 'v', ?, 1, '[]', 0, 0, 0, 0, 'inform', ?)", f"c{i}", MODELS["cheap"], -1 if i < 5 else 1)
            a.db("INSERT INTO traces (id, at, kind, prompt_version, model, steps, tools, tokens_in, tokens_out, model_ms, total_ms, outcome, feedback) "
                 "VALUES (?, '2027-01-03T10:00', 'proactive:open', 'v', ?, 1, '[]', 0, 0, 0, 0, 'inform', ?)", f"m{i}", MODELS["main"], -1 if i < 1 else 1)
        self.assertEqual(a.proactive_model(), MODELS["main"])

    def test_failure_report(self):
        a, _ = atlas()
        for i in range(3):
            a.db("INSERT INTO traces (id, at, kind, prompt_version, model, steps, tools, tokens_in, tokens_out, model_ms, total_ms, outcome) "
                 "VALUES (?, '2027-01-03T10:00', 'chat', 'v', 'm', 1, '[]', 0, 0, 0, 0, 'error:model')", f"e{i}")
        self.assertEqual(a.failure_report()["errors"][0], {"kind": "chat", "outcome": "error:model", "count": 3})

    def test_busy_weekdays_quieter(self):
        a, clock = atlas()
        for d in ("2026-12-15", "2026-12-22", "2026-12-29"):  # Tuesdays
            a.log_busy([{"start": d + "T09:00", "end": d + "T14:00"}])
        self.assertEqual(a.busy_weekdays(), [1])
        clock.t = datetime(2027, 1, 5, 11, 35)  # a Tuesday
        self.assertNotIn("midmorning", str(a.due_nudges()))
        self.assertIn("Usually full days for them: Tue", a.signals_text())

    def test_relationship_memory(self):
        a, clock = atlas(datetime(2026, 12, 1, 9, 0))
        run(a.handle_text("x", Fake(call(("save_memory", {"slot": "mother_name", "value": "Lata"})))))
        run(a.handle_text("called Lata today", Fake(say("Nice"))))
        clock.t = datetime(2026, 12, 10, 9, 0)
        self.assertEqual(a.quiet_people(), [])
        clock.t = datetime(2026, 12, 20, 9, 0)
        self.assertEqual(a.quiet_people(), ["Lata"])
        self.assertIn("Not mentioned in 2+ weeks: Lata", a.signals_text())

    def test_goal_evolution(self):
        a, clock = atlas()
        a.db("INSERT INTO goals (title, target, unit, current, created) VALUES ('Run 100 km', 100, 'km', 100, '2026-12-01T09:00')")
        gid = a.db("SELECT MAX(id) AS id FROM goals")[0]["id"]
        a.goal_agent.book.set_done(f"p:{gid}", True) if hasattr(a.goal_agent.book, "set_done") else a.db(
            "INSERT OR REPLACE INTO goal_meta (ref, done_at) VALUES (?, '2027-01-04T08:00')", f"p:{gid}")
        a.goal_evolution()
        a.goal_evolution()
        rows = a.db("SELECT question, at FROM threads")
        self.assertEqual(len(rows), 1)
        self.assertIn("You finished Run 100 km", rows[0]["question"])
