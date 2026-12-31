"""Regression tests for the issues found in the 31 Dec 2026 chat review. Each test failed before its fix."""

import asyncio
import contextlib
import io
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import DAILY_NEURONS, MODELS, SYSTEM, Atlas, clean_mail_text, clip, plan_question, weather_question  # noqa: E402
from test_atlas import Clock, Fake, call, say, sqlite_db  # noqa: E402


def run(coro):
    return asyncio.run(coro)


QUOTA = RuntimeError("4006: you have used up your daily free allocation of 10,000 neurons, please upgrade")


class QuotaPauseTest(unittest.TestCase):
    """A4/A5: a Cloudflare 4006 paused Atlas on the backup model for the whole day, and the error text was never logged."""

    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 31, 7, 33))
        self.a = Atlas(sqlite_db(), self.clock, "Sam", fallback=True)
        self.a.put("chat_id", "1")

    def test_refusal_pauses_for_30_minutes_then_tries_workers_ai_again(self):
        calls = []

        async def model(messages, tools, model_id):
            calls.append(model_id)
            if not model_id.startswith("groq/"):
                raise QUOTA
            return say("from groq")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run(self.a.handle_text("hi", model))[0]["text"], "from groq")
        self.assertIn("4006: you have used up", out.getvalue())           # the real error is logged
        self.assertLess(self.a.spent(), DAILY_NEURONS * 0.5)              # our own count is not overwritten
        self.assertEqual(self.a.pick_model(), MODELS["fallback"])        # paused...
        self.clock.t += timedelta(minutes=29)
        self.assertEqual(self.a.pick_model(), MODELS["fallback"])
        self.clock.t += timedelta(minutes=2)
        self.assertEqual(self.a.pick_model(), MODELS["main"])            # ...then Workers AI is tried again
        calls.clear()
        run(self.a.handle_text("hello again", Fake(say("from workers ai"))))
        self.assertEqual(self.a.traces()[0]["model"], MODELS["main"])

    def test_paused_without_backup_says_used_up(self):
        a = Atlas(sqlite_db(), self.clock, "Sam")

        async def broken(*_):
            raise QUOTA
        with contextlib.redirect_stdout(io.StringIO()):
            r = run(a.handle_text("hi", broken))
        self.assertIn("nothing changed", r[0]["text"])
        self.assertIsNone(a.pick_model())


class SpokenPlanTest(unittest.TestCase):
    """B1: the 7:30 am voice said "Nothing is planned today" with an 8:30 pm calendar event."""

    def test_calendar_events_are_spoken(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 7, 30)), "Sam")
        a.ingest({"source": "google", "events": [{"id": "e1", "title": "Study session", "start": "2026-12-31T20:30",
                                                  "end": "2026-12-31T21:30"}]})
        text = a.spoken_plan()
        self.assertIn("Study session at 8:30 pm", text)
        self.assertNotIn("Nothing is planned", text)

    def test_tomorrows_event_is_not_today(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 7, 30)), "Sam")
        a.ingest({"source": "google", "events": [{"id": "e1", "title": "Trip", "start": "2027-01-01T09:00", "end": "2027-01-01T10:00"}]})
        self.assertIn("Nothing is planned today", a.spoken_plan())


class MailAlertTest(unittest.TestCase):
    """B2: alerts showed invisible padding, raw &#39; entities and text cut mid-word."""

    PAD = " \u034f" * 40 + "\u200c\ufeff"

    def test_clean_mail_text(self):
        self.assertEqual(clean_mail_text("We&#39;re sharing this alert" + self.PAD), "We're sharing this alert")
        self.assertEqual(clean_mail_text("₹1,240 due &amp; payable 👍"), "₹1,240 due & payable 👍")
        self.assertEqual(clean_mail_text("ಕನ್ನಡ ಹಿಂದಿ"), "ಕನ್ನಡ ಹಿಂದಿ")  # real script marks stay

    def test_clip_never_cuts_mid_word(self):
        self.assertEqual(clip("short", 10), "short")
        self.assertEqual(clip("one two three four", 12), "one two…")

    def test_template_alert_is_a_clean_list(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 10, 29)), "Sam")
        a.put("chat_id", "1")
        a.ingest({"source": "google", "emails": [
            {"id": "1", "from": "Acme Bank Alerts <alerts@acmebank.example>", "subject": "❗ You have done a UPI txn. Check details!",
             "preview": "Dear Customer, We&#39;re sharing this alert" + self.PAD, "at": "2026-12-31T10:20"},
            {"id": "2", "from": "ChatGPT", "subject": "Create more images with Plus", "preview": "You&#39;ve reached your plan&#39;s limit",
             "at": "2026-12-31T10:21"}]})
        stored = [r["preview"] for r in a.db("SELECT preview FROM emails ORDER BY id")]
        self.assertEqual(stored, ["Dear Customer, We're sharing this alert", "You've reached your plan's limit"])
        due = a.due_nudges()
        a.db("INSERT INTO usage (day, neurons) VALUES (?, ?)", "2026-12-31", DAILY_NEURONS)  # backup model: template path
        r = run(a.write_nudge("email", Fake(), due[0]["facts"]))
        self.assertEqual(r["text"], "New mail, Sam:\n• Acme Bank Alerts: ❗ You have done a UPI txn. Check details!\n"
                                    "• ChatGPT: Create more images with Plus")
        self.assertIn("We're sharing", due[0]["facts"])  # the model still gets the details


class ShortcutTest(unittest.TestCase):
    """B8: feedback that mentioned the calendar got a plan dump. B4: weather was web-searched without a place."""

    def test_feedback_is_not_a_plan_question(self):
        self.assertIsNone(plan_question("Ideally it should tell what's also there on calendar"))
        self.assertIsNone(plan_question("why didn't you tell my calendar"))
        self.assertEqual(plan_question("What's on my calendar?"), "today")
        self.assertEqual(plan_question("my day tomorrow"), "tomorrow")

    def test_weather_questions(self):
        for t in ("How's the weather", "will it rain today?", "whats the weather like here", "AQI today?"):
            self.assertTrue(weather_question(t), t)
        for t in ("weather in Goa tomorrow", "I have a cold", "the weather app didn't update",
                  "how is the weather in the morning"):
            self.assertFalse(weather_question(t), t)

    def test_weather_without_a_place_asks_for_one_and_never_searches(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 7, 34)), "Sam")

        async def never(*_):
            raise AssertionError("no model or search for this")
        r = run(a.handle_text("How's the weather", never))
        self.assertIn("I don't know where you are", r[0]["text"])
        self.assertIn("/weather", r[0]["text"])

    def test_weather_with_a_place_comes_from_the_feed(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 7, 34)), "Sam")
        for k, v in (("place_label", "Bengaluru"), ("weather_day", "2026-12-31"), ("weather_text", "18 to 30°C, some clouds")):
            a.put(k, v)

        async def never(*_):
            raise AssertionError("no model needed")
        self.assertEqual(run(a.handle_text("how's the weather?", never))[0]["text"], "Bengaluru: 18 to 30°C, some clouds")


class MemoryTest(unittest.TestCase):
    """B7: "remove that" stored "breakfast fav = removed" instead of forgetting."""

    def setUp(self):
        self.a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 10, 39)), "Sam")
        run(self.a.handle_text("upma is my favourite breakfast", Fake(call(("save_memory", {"slot": "breakfast_fav", "value": "upma"})))))

    def test_forget_removes_and_undo_restores(self):
        r = run(self.a.handle_text("remove that", Fake(call(("save_memory", {"slot": "breakfast_fav", "value": "forget"})))))
        self.assertIn("Forgotten: breakfast fav", r[0]["text"])
        self.assertEqual(self.a.memories(), [])
        self.a.handle_button(r[0]["buttons"][0][0]["data"])
        self.assertEqual([m["value"] for m in self.a.memories()], ["upma"])

    def test_a_one_off_answer_is_not_saved_as_a_favourite(self):
        # live eval 31 Dec: the model still saved "favourite food = upma" from this message despite the prompt rule
        r = run(self.a.handle_text("You hit the bull's eye, how did you get it right? Yes it's Upma",
                                   Fake(call(("save_memory", {"slot": "favourite_food", "value": "upma"})))))
        self.assertIn("won't save upma as a favourite", r[0]["text"])
        self.assertEqual([m["slot"] for m in self.a.memories()], ["breakfast_fav"])  # only the one from setUp

    def test_a_stated_favourite_is_saved(self):
        run(self.a.handle_text("Dosa is my favourite dinner", Fake(call(("save_memory", {"slot": "dinner_fav", "value": "dosa"})))))
        self.assertIn("dinner_fav", [m["slot"] for m in self.a.memories()])
        run(self.a.handle_text("I wake at 6", Fake(call(("save_memory", {"slot": "wake_time", "value": "6 am"})))))
        self.assertIn("wake_time", [m["slot"] for m in self.a.memories()])

    def test_forget_something_not_saved(self):
        r = run(self.a.handle_text("forget my gym days", Fake(call(("save_memory", {"slot": "gym_days", "value": "removed"})))))
        self.assertIn("nothing to forget", r[0]["text"])
        self.assertEqual(len(self.a.memories()), 1)


class PromptRulesTest(unittest.TestCase):
    """B4-B7, B10, B11: the rules the model now gets (their behaviour is checked by the eval cases)."""

    def test_rules_present(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 1, 10)), "Sam")
        system = a.context_messages("hi")[0]["content"]
        self.assertIn('means their name, Sam, never yours', system)
        self.assertIn("not the weather or air where they are", system)
        self.assertIn("can't see whether the partner is awake", system)
        self.assertIn("never say staying up is fine", system)
        self.assertIn("never invent a reason", system)
        self.assertIn('"yes, it\'s upma today" is not a favourite', system)
        self.assertIn('value "forget" straight away', system)
        self.assertNotIn("{name}", system)
        self.assertIn("{name}", SYSTEM)


if __name__ == "__main__":
    unittest.main()
