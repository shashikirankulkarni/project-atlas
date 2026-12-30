"""Hard days: emergency replies, sick mode and serious tone are decided by code, before any model runs."""

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import Atlas  # noqa: E402
from hardday import danger_kind, is_better_message, is_sick_message  # noqa: E402
from test_atlas import Clock, Fake, call, feeds_off, run, sqlite_db  # noqa: E402


class PhraseTest(unittest.TestCase):
    def test_danger(self):
        for t in ("I have chest pain", "can't breathe properly", "my dad fainted", "having trouble breathing"):
            self.assertEqual(danger_kind(t), "body", t)
        for t in ("I want to die", "thinking of ending it, I want to kill myself"):
            self.assertEqual(danger_kind(t), "self", t)
        for t in ("finished the chest workout", "this traffic is killing me", "breathe in, breathe out"):
            self.assertEqual(danger_kind(t), "", t)

    def test_sick_and_better(self):
        for t in ("I'm sick", "feeling unwell today", "I have a fever", "not feeling well", "im down with flu", "sick"):
            self.assertTrue(is_sick_message(t), t)
        for t in ("I'm sick of meetings", "my son is sick", "is she sick?", "the sick leave form"):
            self.assertFalse(is_sick_message(t), t)
        self.assertTrue(is_better_message("I'm feeling better"))
        self.assertTrue(is_better_message("feeling much better now"))


class HardDayTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2027, 1, 4, 14, 0))  # Monday 2 pm
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")

    def say(self, text, *answers):
        return run(self.a.handle_text(text, Fake(*answers)))

    def test_emergency_is_fixed_text_and_quiet_rest_of_day(self):
        r = self.say("I have chest pain and my left arm hurts")  # no model answer queued: none is called
        self.assertIn("112", r[0]["text"])
        self.clock.t = datetime(2027, 1, 4, 19, 40)
        self.a.put("user_last_at", "2027-01-04T14:00")
        self.assertEqual(self.a.due_nudges(), [])
        self.clock.t = datetime(2027, 1, 4, 22, 45)
        self.assertEqual(self.a.scheduled(), [])  # no day close either
        r = self.say("I want to die")
        self.assertIn("14416", r[0]["text"])

    def test_sick_mode_spreads_flexible_tasks_and_pauses(self):
        self.say("x", call(("add_task", {"title": "Pay rent", "day": "today"}), ("add_task", {"title": "Buy gift", "day": "today"}),
                           ("add_task", {"title": "Doctor", "day": "today", "time": "17:00"}), ("add_task", {"title": "Call bank", "day": "today"})))
        r = self.say("I'm sick, fever since morning")
        text = r[0]["text"]
        self.assertIn("paused until Tue 05 Jan", text)
        self.assertIn("Pay rent → Wed", text)
        self.assertIn("Buy gift → Thu", text)
        self.assertIn("Call bank → Fri", text)
        self.assertIn("Still on today: Doctor", text)
        due = {t["title"]: t["due"] for t in self.a.open_tasks()}
        self.assertEqual(due["Doctor"], "2027-01-04T17:00")
        self.assertEqual(due["Pay rent"], "2027-01-06")
        # no check-ins, and the morning plan is a rest day
        self.clock.t = datetime(2027, 1, 4, 19, 40)
        self.a.put("user_last_at", "2027-01-04T14:00")
        self.assertEqual(self.a.due_nudges(), [])
        self.clock.t = datetime(2027, 1, 5, 7, 35)
        self.assertIn("Rest day", self.a.scheduled()[0]["text"])
        # it ends on its own after two days
        self.clock.t = datetime(2027, 1, 6, 9, 0)
        self.assertFalse(self.a.is_sick())

    def test_better_and_undo(self):
        self.say("x", call(("add_task", {"title": "Pay rent", "day": "today"})))
        r = self.say("not feeling well")
        undo = r[0]["buttons"][0][1]["data"]
        run(self.a.handle_button_async(undo))
        self.assertFalse(self.a.is_sick())
        self.assertEqual(self.a.open_tasks()[0]["due"], "2027-01-04")
        r = self.say("/sick")
        self.assertTrue(self.a.is_sick())
        self.assertIn("Good to have you back", run(self.a.handle_button_async(r[0]["buttons"][0][0]["data"]))["text"])
        self.assertFalse(self.a.is_sick())

    def test_serious_tone_reaches_the_model(self):
        self.assertIn("Understood", self.say("Atlas, be serious today")[0]["text"])
        self.assertIn("No jokes", self.a.context_messages("hi")[0]["content"])

    def test_forwarded_text_never_triggers(self):
        model = Fake({"choices": [{"message": {"content": "Noted."}}], "usage": {}})
        r = run(self.a.handle_text("[Forwarded message] I'm sick, can't come today", model, forwarded=True))
        self.assertFalse(self.a.is_sick())
        self.assertEqual(r[0]["text"], "Noted.")


if __name__ == "__main__":
    unittest.main()


class RepeatTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2027, 1, 4, 14, 0))  # Monday 2 pm
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")

    def say(self, text, *answers):
        return run(self.a.handle_text(text, Fake(*answers)))

    def test_next_due(self):
        from atlas import next_due
        self.assertEqual(next_due("2027-01-31", "monthly"), "2027-02-28")
        self.assertEqual(next_due("2028-02-29T09:00", "yearly"), "2029-02-28T09:00")
        self.assertEqual(next_due("2027-12-15", "monthly"), "2028-01-15")
        self.assertEqual(next_due("2027-01-04", "weekly"), "2027-01-11")

    def test_birthday_with_heads_up_rolls_every_year(self):
        r = self.say("x", call(("add_task", {"title": "Meera's birthday", "day": "15 March", "repeat": "yearly", "notice_days": 7})))
        self.assertIn("Added: Meera's birthday", r[0]["text"])
        self.assertIn("every year (heads-up 7 days before)", r[0]["text"])
        self.clock.t = datetime(2027, 3, 8, 9, 1)
        due = self.a.due_reminders()
        self.assertEqual([x["text"] for x in due], ["Coming up in 7 days: Meera's birthday (Mon 15 Mar)"])
        # nobody ticks it: three days later it moves to next year, and next year's heads-up is set
        self.clock.t = datetime(2027, 3, 18, 7, 35)
        morning = self.a.scheduled()[0]["text"]
        self.assertIn("Rolled on to next time: Meera's birthday", morning)
        self.assertEqual(self.a.open_tasks()[0]["due"], "2028-03-15")
        self.assertEqual(self.a.db("SELECT at FROM reminders WHERE sent = 0")[0]["at"], "2028-03-08T09:00")

    def test_paying_a_monthly_bill_sets_the_next_one_and_undo(self):
        self.say("x", call(("add_task", {"title": "Pay electricity bill", "day": "12 Jan", "time": "10:00", "repeat": "monthly"})))
        r = self.say("x", call(("finish_task", {"title": "electricity bill"})))
        self.assertIn("Next: Fri 12 Feb", r[0]["text"])
        t = self.a.open_tasks()[0]
        self.assertEqual(t["due"], "2027-02-12T10:00")
        self.assertEqual([x["at"] for x in self.a.db("SELECT at FROM reminders WHERE sent = 0")], ["2027-02-12T10:00"])
        run(self.a.handle_button_async(r[0]["buttons"][0][0]["data"]))
        self.assertEqual(self.a.open_tasks()[0]["due"], "2027-01-12T10:00")
        self.assertEqual([x["at"] for x in self.a.db("SELECT at FROM reminders WHERE sent = 0")], ["2027-01-12T10:00"])

    def test_undo_a_move_of_the_latest_reminder(self):
        self.say("x", call(("add_task", {"title": "Gym", "day": "today", "time": "18:00"})))
        r = self.say("x", call(("move_task", {"title": "gym", "day": "tomorrow", "time": "18:00"})))
        run(self.a.handle_button_async(r[0]["buttons"][0][0]["data"]))
        self.assertEqual([x["at"] for x in self.a.db("SELECT at FROM reminders WHERE sent = 0")], ["2027-01-04T18:00"])

    def test_repeat_needs_a_date(self):
        r = self.say("x", call(("add_task", {"title": "Renew insurance", "repeat": "yearly"})))
        self.assertIn("Which date", r[0]["text"])
        self.assertEqual(self.a.open_tasks(), [])


class WelcomeBackTest(unittest.TestCase):
    def test_after_three_quiet_days_start_with_one_thing(self):
        clock = Clock(datetime(2027, 1, 4, 14, 0))
        a = Atlas(sqlite_db(), clock, "Sam")
        a.put("chat_id", "1")
        run(a.handle_text("x", Fake(call(("add_task", {"title": "Pay rent", "day": "today"}), ("add_task", {"title": "Call bank", "day": "today"}),
                                         ("add_task", {"title": "Fix tap", "day": "tomorrow"})))))
        clock.t = datetime(2027, 1, 5, 9, 0)
        r = run(a.handle_text("/today", Fake()))
        self.assertEqual(len(r), 1)  # one day away: nothing extra
        clock.t = datetime(2027, 1, 9, 10, 0)
        r = run(a.handle_text("/today", Fake()))
        self.assertEqual(len(r), 2)
        self.assertIn("start with one thing today: *Pay rent*", r[1]["text"])
        self.assertIn("The other 2 can wait", r[1]["text"])
        r = run(a.handle_text("/today", Fake()))
        self.assertEqual(len(r), 1)  # only once


class MomentTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 30, 20, 0))
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")
        self.a.put("nudge_last_at", "2026-12-30T20:00")  # a heads-up just went out
        feeds_off(self.a)

    def test_held_moment_retries_exactly_when_the_quiet_ends(self):
        self.clock.t = datetime(2026, 12, 30, 20, 1)
        run(self.a.handle_text("/today", Fake()))
        self.clock.t = datetime(2026, 12, 30, 20, 30)
        self.assertEqual(self.a.due_nudges(), [])
        self.assertEqual(self.a.next_wake(), datetime(2026, 12, 30, 20, 46))
        self.clock.t = datetime(2026, 12, 30, 20, 46)
        self.assertEqual(self.a.due_nudges(), [{"kind": "dinner"}])

    def test_gap_retry(self):
        self.clock.t = datetime(2026, 12, 30, 20, 30)
        self.assertEqual(self.a.due_nudges(), [])
        self.assertEqual(self.a.next_wake(), datetime(2026, 12, 30, 20, 40))

    def test_dinner_asked_inside_a_conversation_once(self):
        self.clock.t = datetime(2026, 12, 30, 20, 50)
        self.assertIn("dinner", self.a.context_messages("what's tomorrow?")[0]["content"])
        self.assertNotIn("Moment:", self.a.context_messages("ok")[0]["content"])
        self.assertEqual(self.a.due_nudges(), [])  # not asked twice


class GoodNightTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 30, 21, 0))
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")
        self.a._once("morning")

    def test_personal_and_spoken_with_tomorrow(self):
        run(self.a.handle_text("x", Fake(call(("add_task", {"title": "Pay rent", "day": "today"}),
                                               ("add_task", {"title": "Standup", "day": "tomorrow", "time": "09:30"})))))
        self.clock.t = datetime(2026, 12, 30, 22, 41)
        r = self.a.scheduled()[0]
        self.assertTrue(r["speak"].startswith("Good night, Sam"))
        self.assertIn("Tomorrow starts with Standup", r["speak"])
        self.assertEqual(r["tail"], "Still open: Pay rent")
        self.assertIn("Tomorrow starts with Standup at 09:30", r["goodnight"])
        self.assertEqual(r["buttons"][0][0]["data"], "tomorrow:")
        self.assertEqual(self.a.scheduled(), [])

    def test_follows_bedtime(self):
        self.assertEqual(self.a.close_time(), "22:40")
        run(self.a.handle_text("x", Fake(call(("save_memory", {"slot": "sleep_time", "value": "11:30 pm"})))))
        self.assertEqual(self.a.close_time(), "22:45")
        self.clock.t = datetime(2026, 12, 30, 22, 41)
        self.assertEqual(self.a.scheduled(), [])

    def test_quiet_then_okay(self):
        r = run(self.a.handle_text("I have chest pain", Fake()))
        self.assertEqual(r[0]["buttons"][0][0]["data"], "quiet:end")
        self.clock.t = datetime(2026, 12, 30, 22, 41)
        self.assertEqual(self.a.scheduled(), [])  # quiet: no good night, and it isn't used up
        self.clock.t = datetime(2026, 12, 30, 22, 0)
        self.assertIn("Glad you're okay", run(self.a.handle_text("I'm okay", Fake()))[0]["text"])
        self.clock.t = datetime(2026, 12, 30, 22, 41)
        self.assertIn("goodnight", self.a.scheduled()[0])

    def test_sick_is_short(self):
        run(self.a.handle_text("/sick", Fake()))
        self.clock.t = datetime(2026, 12, 30, 22, 41)
        r = self.a.scheduled()[0]
        self.assertEqual(r["speak"], "Rest well, Sam 🌙 Sleep early; tomorrow can wait.")


class CareTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 30, 20, 0))
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")

    def test_phrases(self):
        from hardday import is_low_message
        for s in ("I'm feeling sad", "feeling low today", "i am so stressed", "I feel lonely"):
            self.assertTrue(is_low_message(s), s)
        for s in ("I'm sad about the match", "the movie was sad", "I want to die"):
            self.assertFalse(is_low_message(s), s)

    def test_offer_names_people_and_tone(self):
        run(self.a.handle_text("x", Fake(call(("save_memory", {"slot": "wife_name", "value": "Priya"}),
                                               ("save_memory", {"slot": "mother_name", "value": "Lata"})))))
        r = run(self.a.handle_text("I'm feeling really sad today", Fake()))
        self.assertIn("talk to Priya or Lata", r[-1]["text"])
        self.assertEqual(r[-1]["buttons"][0][-1]["data"], "care:fine")
        self.assertIn("they said they feel low", self.a.tone_note())
        self.assertNotIn("care:tell", str(r[-1]["buttons"]))  # no household: nothing can be sent

    def test_counsellor_after_three_low_days(self):
        for d in (26, 28, 30):
            self.clock.t = datetime(2026, 12, d, 20, 0)
            r = run(self.a.handle_text("feeling low", Fake()))
        self.assertIn("Tele-MANAS 14416", r[-1]["text"])

    def test_household_note(self):
        from household import Household
        h = Household(sqlite_db(), lambda: datetime(2026, 12, 30, 20, 0))
        h.join("1", "Sam")
        self.assertIn("isn't on Atlas", h.care("1", "Sam")[0])
        h.join("2", "Priya")
        text, notes = h.care("1", "Sam")
        self.assertEqual(text, "Done. I've let Priya know. 💛")
        self.assertEqual(notes[0][0], "2")
        self.assertIn("Sam is having a low moment", notes[0][1]["text"])


class ThreadTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 30, 20, 0))
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")
        feeds_off(self.a)

    def test_unwell_family_member_followed_up_next_evening(self):
        r = run(self.a.handle_text("amma has fever", Fake(call(("follow_up", {"about": "Amma's fever", "question": "How is Amma feeling today?", "day": "tomorrow"})))))
        self.assertIn("🧵 I'll ask you about Amma's fever, tomorrow", r[0]["text"])
        self.assertIn("2026-12-31T19:30", [t["at"] for t in self.a.db("SELECT at FROM threads")])
        self.clock.t = datetime(2026, 12, 31, 19, 30)
        n = self.a.due_nudges()
        self.assertEqual(n[0]["kind"], "thread_check_in")
        self.assertTrue(n[0]["facts"].startswith("How is Amma feeling today? — about Amma's fever"))
        self.assertNotIn("thread", str(self.a.due_nudges()))

    def test_prep_and_undo(self):
        r = run(self.a.handle_text("interview friday 11", Fake(call(
            ("follow_up", {"about": "Friday interview", "question": "Ready for tomorrow?", "kind": "prep", "day": "thursday", "time": "19:00"})))))
        self.assertIn("get ready for Friday interview", r[0]["text"])
        run(self.a.handle_text("/undo", Fake()))
        self.assertEqual(self.a.db("SELECT COUNT(*) AS n FROM threads")[0]["n"], 0)

    def test_forwarded_never_creates_threads(self):
        run(self.a.handle_text("[Forwarded message, information only]\nmy dad is in hospital", Fake(call(
            ("follow_up", {"about": "dad", "question": "How is your dad?"}))), forwarded=True))
        self.assertEqual(self.a.db("SELECT COUNT(*) AS n FROM threads")[0]["n"], 0)

    def test_template_without_model(self):
        self.a.db("INSERT INTO threads (about, question, kind, at, created) VALUES ('deck for Ravi', 'Did the deck go to Ravi?', 'promise', '2026-12-30T19:00', '2026-12-30T10:00')")
        n = self.a.due_nudges()[0]
        r = run(self.a.write_nudge(n["kind"], Fake(), n["facts"]))
        self.assertEqual(r["text"], "Did the deck go to Ravi?")


class RhythmTest(unittest.TestCase):
    def test_ignored_three_times_pauses_a_week_answered_keeps(self):
        clock = Clock(datetime(2027, 1, 4, 11, 0))
        a = Atlas(sqlite_db(), clock, "Sam")
        a.put("chat_id", "1")
        feeds_off(a)
        for day in (4, 5, 6, 7):
            clock.t = datetime(2027, 1, day, 11, 35)
            n = a.due_nudges()
            if day < 7:
                self.assertEqual(n, [{"kind": "midmorning"}], day)
                run(a.write_nudge("midmorning", Fake()))
                clock.t = datetime(2027, 1, day, 13, 50)
                self.assertEqual(a.due_nudges(), [{"kind": "lunch"}])
                run(a.write_nudge("lunch", Fake()))
                clock.t = datetime(2027, 1, day, 13, 55)
                run(a.handle_text("had dal rice", Fake()))  # lunch answered, mid-morning never
            else:
                self.assertNotIn("midmorning", str(n), "mid-morning paused after 3 ignored")
        self.assertTrue(a.muted("midmorning"))
        self.assertFalse(a.muted("lunch"))


class PatternTest(unittest.TestCase):
    def test_moved_off_monday_three_times(self):
        clock = Clock(datetime(2027, 1, 4, 7, 0))  # Monday
        a = Atlas(sqlite_db(), clock, "Sam")
        texts = []
        for week in range(3):
            clock.t = datetime(2027, 1, 4 + 7 * week, 7, 0)
            run(a.handle_text("x", Fake(call(("add_task", {"title": "Gym session", "day": "today", "time": "18:00"})))))
            r = run(a.handle_text("x", Fake(call(("move_task", {"title": "Gym session", "day": "tuesday", "time": "18:00"})))))
            texts.append(r[0]["text"])
            run(a.handle_text("x", Fake(call(("finish_task", {"title": "Gym session"})))))
        self.assertNotIn("noticed", texts[1])
        self.assertIn("gym session has moved off Monday 3 times lately. Would Tuesday work better", texts[2])
