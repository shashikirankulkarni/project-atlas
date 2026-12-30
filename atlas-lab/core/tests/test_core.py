import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from atlas_core import build_context, handle, run_tool  # noqa: E402


class FakeStore:
    def __init__(self):
        self.rows = []

    def seen(self, event_id):
        return any(r[0] == event_id for r in self.rows)

    def facts(self, limit):
        return ["x" * 90] * limit

    def recent(self, limit):
        return [r[1] for r in self.rows[-limit:]]

    def save(self, *row):
        self.rows.append(row)


def event(**over):
    return json.dumps({"id": "e1", "person": "boss", "text": "buy milk"} | over)


class CoreTest(unittest.TestCase):
    def test_message_is_saved_with_a_receipt(self):
        s = FakeStore()
        self.assertEqual(handle(event(), s)["receipt"], "Added: buy milk")
        self.assertEqual(len(s.rows), 1)

    def test_same_event_twice_acts_once(self):
        s = FakeStore()
        handle(event(), s)
        self.assertTrue(handle(event(), s)["duplicate"])
        self.assertEqual(len(s.rows), 1)

    def test_unknown_person_is_rejected(self):
        with self.assertRaises(ValueError):
            handle(event(person="stranger"), FakeStore())

    def test_policy(self):
        self.assertEqual(run_tool("share_private", '{"fact":"x"}')[0], "ask")
        self.assertEqual(run_tool("delete_everything", "{}")[0], "refuse")
        self.assertEqual(run_tool("add_task", '{"title":""}')[0], "refuse")

    def test_context_respects_its_budget_and_keeps_the_message(self):
        c = build_context(FakeStore(), "hello", 1000)
        self.assertLessEqual(len(c), 1000)
        self.assertTrue(c.endswith("hello"))


if __name__ == "__main__":
    unittest.main()
