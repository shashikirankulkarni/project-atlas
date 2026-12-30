"""Multi-part messages: every request in one message gets done, questions get answered, lookups too."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import Atlas, is_question, looks_multipart  # noqa: E402
from test_atlas import Clock, Fake, call, feeds_off, run, say, sqlite_db  # noqa: E402


def fresh():
    a = Atlas(sqlite_db(), Clock(datetime(2027, 1, 4, 15, 30)), "Sam")
    feeds_off(a)
    return a


def titles(a):
    return sorted(t["title"] for t in a.open_tasks())


class SplitTest(unittest.TestCase):
    def test_parts(self):
        self.assertEqual(looks_multipart("ran 5 km and studied 1 hour"), 2)
        self.assertEqual(looks_multipart("buy bread and butter"), 1)
        self.assertEqual(looks_multipart("add buy milk, call the bank tomorrow, then pay rent"), 3)
        self.assertEqual(looks_multipart("remind me to call mom"), 1)

    def test_question(self):
        self.assertTrue(is_question("add milk, and what time is the dentist?"))
        self.assertTrue(is_question("add milk. when is my next meeting"))
        self.assertFalse(is_question("add milk and call the bank"))


class MultipartTest(unittest.TestCase):
    def test_missing_part_is_found_by_the_completeness_check(self):
        a = fresh()
        fake = Fake(call(("add_task", {"title": "Buy milk"})),
                    call(("add_task", {"title": "Buy milk"}), ("add_task", {"title": "Call the bank"})))
        run(a.handle_text("add buy milk and call the bank", fake))
        self.assertEqual(titles(a), ["Buy milk", "Call the bank"])  # the repeat of "Buy milk" is dropped

    def test_no_second_call_when_every_part_was_done(self):
        a = fresh()
        fake = Fake(call(("add_task", {"title": "Buy milk"}), ("add_task", {"title": "Call the bank"})))
        run(a.handle_text("add buy milk and call the bank", fake))
        self.assertEqual(len(fake.seen), 1)

    def test_nothing_left_means_nothing_more(self):
        a = fresh()
        fake = Fake(call(("add_task", {"title": "Buy milk"})), say("done"))
        r = run(a.handle_text("add buy milk and also oat milk", fake))
        self.assertEqual(titles(a), ["Buy milk"])
        self.assertEqual(len(r), 1)

    def test_question_is_answered_next_to_the_action(self):
        a = fresh()
        msg = call(("add_task", {"title": "Buy milk"}))
        msg["choices"][0]["message"]["content"] = "Your dentist is at 6:00 pm."
        r = run(a.handle_text("add buy milk, and what time is the dentist?", Fake(msg, say("done"))))
        self.assertEqual(titles(a), ["Buy milk"])
        self.assertIn("Your dentist is at 6:00 pm.", [x["text"] for x in r])

    def test_lookup_next_to_an_action(self):
        a = fresh()
        a.put("google_at", "2027-01-04T15:00")
        a.db("INSERT INTO emails (id, sender, subject, preview, at) VALUES ('1', 'Bank <x@bank.in>', 'Statement ready', 'x', '2027-01-04T14:00')")
        r = run(a.handle_text("add buy milk and check mail from Bank",
                              Fake(call(("add_task", {"title": "Buy milk"}), ("search_email", {"query": "Bank"})), say("done"))))
        self.assertEqual(titles(a), ["Buy milk"])
        self.assertTrue(any("Statement ready" in x["text"] for x in r))

    def test_more_than_six_says_so(self):
        a = fresh()
        many = call(*[("add_task", {"title": f"Task {i}"}) for i in range(8)])
        r = run(a.handle_text("add task 0, task 1, task 2, task 3, task 4, task 5, task 6, task 7", Fake(many)))
        self.assertEqual(len(a.open_tasks()), 6)
        self.assertIn("I did the first 6 things", r[-1]["text"])

    def test_forwarded_text_skips_the_check(self):
        a = fresh()
        fake = Fake(call(("add_task", {"title": "Pay rent"})))
        run(a.handle_text("[Forwarded] pay rent and buy a gift and book tickets", fake, forwarded=True))
        self.assertEqual(len(fake.seen), 1)
