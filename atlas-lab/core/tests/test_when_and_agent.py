import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from atlas_core import TOOL_SPECS, apply_model_output  # noqa: E402
from when import resolve  # noqa: E402

NOW = datetime(2027, 1, 4, 14, 0)  # Monday


def call(name, args):
    return {"choices": [{"message": {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}}]}


class WhenTest(unittest.TestCase):
    def test_the_lab_cases(self):
        rows = [
            ({"day": "Thursday"}, "2027-01-07"),
            ({"day": "Saturday", "time": "11:00"}, "2027-01-09T11:00"),
            ({"day": "tomorrow", "time": "evening"}, "2027-01-05T18:00"),
            ({"day": "tomorrow", "time": "11 am"}, "2027-01-05T11:00"),
            ({"day": "today", "time": "21:00"}, "2027-01-04T21:00"),
            ({"day": "tonight", "time": "9 pm"}, "2027-01-04T21:00"),
            ({"day": "wednesday"}, "2027-01-06"),
            ({"time": "17:00"}, "2027-01-04T17:00"),
            ({"in_minutes": 45}, "2027-01-04T14:45"),
            ({"day": "tomorrow", "time": "5:45"}, "2027-01-05T05:45"),
            ({"day": "next friday", "time": "8 pm"}, "2027-01-08T20:00"),
            ({"day": "2027-02-01", "time": "07:30"}, "2027-02-01T07:30"),
        ]
        for words, want in rows:
            self.assertEqual(resolve(NOW, **words), want, words)

    def test_rules_owned_by_code(self):
        self.assertEqual(resolve(NOW, day="Monday"), "2027-01-11")  # same weekday means next week
        self.assertEqual(resolve(NOW, time="07:00"), "2027-01-05T07:00")  # already past today
        self.assertEqual(resolve(NOW, day="tonight"), "2027-01-04T20:00")
        self.assertIsNone(resolve(NOW))

    def test_nonsense_is_rejected(self):
        for bad in ({"day": "someday"}, {"time": "25:00"}, {"time": "lunchish"}):
            with self.assertRaises(ValueError):
                resolve(NOW, **bad)


class AgentOutputTest(unittest.TestCase):
    def test_code_resolves_the_time_and_writes_the_receipt(self):
        r = apply_model_output(call("set_reminder", {"text": "Check the oven", "in_minutes": 45}), NOW)
        self.assertEqual((r["verdict"], r["at"]), ("allow", "2027-01-04T14:45"))
        self.assertIn("Check the oven", r["receipt"])

    def test_shared_goal_needs_approval(self):
        r = apply_model_output(call("create_goal", {"title": "Cook at home", "scope": "shared"}), NOW)
        self.assertEqual(r["verdict"], "ask")

    def test_unknown_tool_bad_args_and_bad_time_change_nothing(self):
        self.assertEqual(apply_model_output(call("delete_everything", {}), NOW)["verdict"], "refuse")
        self.assertEqual(apply_model_output(call("add_task", {"title": ""}), NOW)["verdict"], "refuse")
        self.assertEqual(apply_model_output(call("add_task", {"title": "x", "day": "someday"}), NOW)["verdict"], "refuse")
        bad_json = {"choices": [{"message": {"tool_calls": [{"function": {"name": "add_task", "arguments": "{oops"}}]}}]}
        self.assertEqual(apply_model_output(bad_json, NOW)["verdict"], "refuse")

    def test_plain_text_is_chat(self):
        self.assertEqual(apply_model_output({"choices": [{"message": {"content": "Hi Boss"}}]}, NOW)["verdict"], "chat")

    def test_tool_schemas_are_plain_for_models(self):
        text = json.dumps(TOOL_SPECS)
        self.assertNotIn("anyOf", text)
        self.assertNotIn('"title": "', text.replace('"title": {', ""))


if __name__ == "__main__":
    unittest.main()
