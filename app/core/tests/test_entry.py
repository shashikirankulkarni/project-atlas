"""Integration tests for entry.py, the Cloudflare glue, against the fake runtime in fake_runtime.py.

These cover the paths that only failed in production before: Telegram formatting fallbacks, the wrapped Workers AI
Response, Groq text-to-speech, signals from Google and the phone, Siri, voice notes and the Household round trip.
"""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_runtime as fr  # noqa: E402

fr.install()
import entry  # noqa: E402


def tool(name, args):
    return {"choices": [{"message": {"content": None, "tool_calls": [{"id": "c0", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}]}}], "usage": {"prompt_tokens": 1200, "completion_tokens": 40}}


def say(text):
    return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1200, "completion_tokens": 30}}


def update(uid, text, n=1, first="Sam"):
    return json.dumps({"update_id": n, "message": {"message_id": n, "from": {"id": uid, "first_name": first},
                                                   "chat": {"id": uid, "type": "private"}, "text": text}})


class EntryTest(unittest.TestCase):
    def setUp(self):
        fr.NET.__init__()
        self.env = fr.make_env(entry)
        self.p = self.env.PERSON.get("user-1")
        # A fixed afternoon with no daily message or check-in due, so tests see only what they cause.
        self.p.atlas.clock = lambda: datetime(2027, 1, 4, 15, 30)

    def message(self, text, *answers, n=1):
        self.env.AI.queue(*answers)
        self.assertEqual(fr.run(self.p.enqueue(update(1, text, n))), "queued")
        fr.run(self.p.alarm())

    def sent(self):
        return fr.NET.telegram("sendMessage")

    def test_text_message_end_to_end(self):
        self.message("add buy milk", tool("add_task", {"title": "Buy milk"}))
        last = self.sent()[-1]
        self.assertEqual(last["parse_mode"], "HTML")
        self.assertIn("Buy milk", last["text"])
        self.assertEqual(last["reply_markup"]["inline_keyboard"][0][0]["text"], "Undo")
        self.assertEqual(self.p.atlas.traces()[0]["outcome"], "tools")
        self.assertIsNotNone(self.p.ctx.storage.alarm)
        self.assertEqual(self.p.atlas.name, "Sam")  # Telegram first name, not the "Boss" default

    def test_duplicate_update_is_ignored(self):
        self.message("hi", say("Hello!"))
        self.assertEqual(fr.run(self.p.enqueue(update(1, "hi", 1))), "duplicate")

    def test_model_markdown_is_sent_as_clean_html(self):
        self.message("what's up", say("**Today:** gym at *7*\n- call amma"))
        self.assertEqual(self.sent()[-1]["text"], "<b>Today:</b> gym at <b>7</b>\n• call amma")

    def test_html_rejected_falls_back_to_plain(self):
        state = {"n": 0}

        def flaky(url, opts):
            state["n"] += 1
            body = json.loads(opts["body"])
            if body.get("parse_mode") == "HTML":
                return fr.FakeResponse(400, {"ok": False})
            return fr.FakeResponse(200, {"ok": True, "result": {"message_id": 7}})
        fr.NET.on("/sendMessage", flaky)
        self.message("hi", say("**Hello** there"))
        plain = self.sent()[-1]
        self.assertNotIn("parse_mode", plain)
        self.assertEqual(plain["text"], "Hello there")

    def test_model_failure_tells_the_user_nothing_changed(self):
        self.message("add x", RuntimeError("network"))
        self.assertIn("nothing changed", self.sent()[-1]["text"])

    def test_gemma_gets_thinking_off_and_main_gets_reasoning(self):
        fr.run(self.p.model([{"role": "user", "content": "x"}], [], entry.MODELS["cheap"])) if self.env.AI.queue(say("a")) is None else None
        fr.run(self.p.model([{"role": "user", "content": "x"}], [], entry.MODELS["main"])) if self.env.AI.queue(say("b")) is None else None
        (m1, b1), (m2, b2) = self.env.AI.calls[-2:]
        self.assertEqual(b1["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(b2["reasoning_effort"], "medium")

    def test_aura_backup_reads_the_wrapped_response(self):
        fr.run(self.p.speak_aura("1", "Good morning"))
        voice = [o for u, o in fr.NET.calls if u.endswith("/sendVoice")]
        self.assertEqual(len(voice), 1)

    def test_orpheus_429_marks_the_day_and_uses_backup_only_when_allowed(self):
        fr.NET.on("audio/speech", lambda u, o: fr.FakeResponse(429, "rate limited"))
        fr.run(self.p.speak("1", "Hello there", backup=False))
        self.assertEqual(self.p.atlas.get("tts_out"), "2027-01-04")
        self.assertEqual([u for u, o in fr.NET.calls if u.endswith("/sendVoice")], [])
        fr.run(self.p.speak("1", "Reminder", backup=True))
        self.assertEqual(len([u for u, o in fr.NET.calls if u.endswith("/sendVoice")]), 1)

    def test_orpheus_joins_wav_chunks_and_sends_audio(self):
        import struct
        pcm = b"\x01\x00" * 100
        wav = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE" + b"fmt " + struct.pack("<I", 16)
               + struct.pack("<HHIIHH", 1, 1, 24000, 48000, 2, 16) + b"data" + struct.pack("<I", len(pcm)) + pcm)
        fr.NET.on("audio/speech", lambda u, o: fr.FakeResponse(200, wav))
        fr.run(self.p.speak_orpheus("1", "One sentence. " * 30, "troy"))
        self.assertGreater(len([u for u, o in fr.NET.calls if "audio/speech" in u]), 1)
        self.assertEqual(len([u for u, o in fr.NET.calls if u.endswith("/sendAudio")]), 1)

    def test_signals_from_google_and_phone(self):
        fr.run(self.p.enqueue(update(1, "hi", 1)))
        out = json.loads(fr.run(self.p.signal(json.dumps({"source": "google", "emails": [
            {"id": "a", "from": "HDFC", "subject": "Statement", "preview": "Due ₹5,000", "at": "2027-01-04T15:00"}], "events": []}))))
        self.assertEqual(out["emails_new"], 1)
        self.assertEqual(json.loads(fr.run(self.p.signal("not json")))["error"], "bad json")
        status = json.loads(fr.run(self.p.status()))
        self.assertEqual(status["emails_kept"], 1)

    def test_siri_ask_copies_both_sides_and_returns_speech(self):
        fr.run(self.p.enqueue(update(1, "/start", 1)))
        fr.run(self.p.alarm())
        self.env.AI.queue(say("You have **gym** at 7 pm."))
        spoken = fr.run(self.p.ask("how should I prepare for gym"))
        self.assertEqual(spoken, "You have gym at 7 pm")  # speech drops the final full stop
        texts = [m["text"] for m in self.sent()]
        self.assertTrue(any("(Siri) how should I prepare for gym" in t for t in texts))

    def test_voice_note_is_transcribed_and_handled(self):
        fr.NET.on("/getFile", lambda u, o: fr.FakeResponse(200, {"ok": True, "result": {"file_path": "voice/1.oga"}}))
        fr.NET.on("/file/bot", lambda u, o: fr.FakeResponse(200, b"OggS"))
        self.env.AI.queue("add milk", tool("add_task", {"title": "Milk"}))
        raw = json.dumps({"update_id": 5, "message": {"message_id": 5, "from": {"id": 1, "first_name": "Sam"},
                                                      "chat": {"id": 1, "type": "private"}, "voice": {"file_id": "f", "duration": 3}}})
        fr.run(self.p.enqueue(raw))
        fr.run(self.p.alarm())
        texts = [m["text"] for m in self.sent()]
        self.assertTrue(any("add milk" in t for t in texts))
        self.assertTrue(any("Milk" in t for t in texts[-1:]))

    def voice_note(self, n=7):
        fr.NET.on("/getFile", lambda u, o: fr.FakeResponse(200, {"ok": True, "result": {"file_path": "voice/1.oga"}}))
        fr.NET.on("/file/bot", lambda u, o: fr.FakeResponse(200, b"OggS"))
        raw = json.dumps({"update_id": n, "message": {"message_id": n, "from": {"id": 1, "first_name": "Sam"},
                                                      "chat": {"id": 1, "type": "private"}, "voice": {"file_id": "f", "duration": 11}}})
        fr.run(self.p.enqueue(raw))
        fr.run(self.p.alarm())
        return [m["text"] for m in self.sent()]

    def test_voice_note_when_cloudflare_refuses_says_so_and_pauses(self):
        # 31 Dec: Whisper failed with 4006 and the person got "Something went wrong on my side"
        self.env.AI.queue(RuntimeError("4006: you have used up your daily free allocation of 10,000 neurons"))
        texts = self.voice_note()
        self.assertIn("can't listen to voice notes right now", texts[-1])
        self.assertFalse(any("Something went wrong" in t for t in texts))
        self.assertTrue(self.p.atlas.ai_blocked())
        calls = len(self.env.AI.calls)
        texts = self.voice_note(n=8)  # while paused: no Whisper call at all, same clear message
        self.assertEqual(len(self.env.AI.calls), calls)
        self.assertIn("can't listen to voice notes right now", texts[-1])

    def test_voice_note_other_whisper_error_is_clear(self):
        self.env.AI.queue(RuntimeError("network reset"))
        texts = self.voice_note()
        self.assertIn("couldn't listen to that voice note", texts[-1])
        self.assertFalse(self.p.atlas.ai_blocked())

    def test_household_shared_goal_reaches_the_partner(self):
        partner = self.env.PERSON.get("user-2")
        partner.atlas.clock = self.p.atlas.clock
        self.message("hi", say("Hello"), n=1)
        self.env.AI.queue(say("Hi"))
        fr.run(partner.enqueue(update(2, "hi", 1, first="Meera")))
        fr.run(partner.alarm())
        self.message("new goal for both of us: trip fund 60000 rupees",
                     tool("create_goal", {"title": "Trip fund", "target": 60000, "unit": "rupees", "shared": True}), n=2)
        card = [m for m in self.sent() if "Draft goal" in m["text"]][-1]
        data = next(b["callback_data"] for row in card["reply_markup"]["inline_keyboard"] for b in row if b.get("callback_data", "").startswith("gc:"))
        fr.run(self.p.enqueue(json.dumps({"update_id": 3, "callback_query": {"id": "q", "data": data, "from": {"id": 1},
                                                                             "message": {"message_id": 50, "chat": {"id": 1, "type": "private"}}}})))
        fr.run(self.p.alarm())
        partner_msgs = [m for m in self.sent() if str(m["chat_id"]) == "2"]
        self.assertTrue(any("Trip fund" in m["text"] and m.get("reply_markup") for m in partner_msgs))


if __name__ == "__main__":
    unittest.main()


class NightlySelfTestTest(unittest.TestCase):
    def setUp(self):
        fr.NET.__init__()
        self.env = fr.make_env(entry)
        self.ev = self.env.PERSON.get("eval")
        self.ev.atlas.clock = lambda: datetime(2027, 1, 4, 5, 45)

    def test_next_run_is_0545_ist(self):
        self.assertEqual(entry.nightly_at(datetime(2027, 1, 4, 5, 0)), "2027-01-04T05:45")
        self.assertEqual(entry.nightly_at(datetime(2027, 1, 4, 5, 45)), "2027-01-05T05:45")

    def test_rotates_and_alerts_owner_only_when_accuracy_drops(self):
        cases = [{"id": f"c{i}", "say": "ran 5 km", "expect": [{"log": "p:1", "amount": 5}]} for i in range(10)]
        self.env.PERSON.get("user-1").atlas.put("chat_id", "1")
        out = json.loads(fr.run(self.ev.store_evalset(json.dumps({"cases": cases, "fixture": {"goals": [], "facts": []}, "owner": "1"}))))
        self.assertEqual(out["stored"], 10)
        fr.run(self.ev.alarm())  # the model gives no tool call: every case fails
        last = json.loads(self.ev.atlas.get("eval_last"))
        self.assertEqual((last["accuracy"], len(last["failed"])), (0.0, 8))
        self.assertEqual(self.ev.atlas.get("eval_cursor"), "8")
        self.assertIn("Self-test this morning: 0/8 passed", json.dumps(fr.NET.telegram("sendMessage")))

    def test_refuses_a_persons_profile(self):
        p = self.env.PERSON.get("user-1")
        p.atlas.put("chat_id", "1")
        self.assertIn("error", fr.run(p.store_evalset(json.dumps({"cases": [], "fixture": {}}))))
