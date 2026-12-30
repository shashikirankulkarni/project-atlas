"""The Goals Mini App: initData verification, goal details, progress, milestones, media, shared goals and the chat entry points.

Requests go through Person.app() exactly as the gateway sends them, with initData signed the way Telegram signs it.
"""

import base64
import hashlib
import hmac
import json
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_runtime as fr  # noqa: E402

fr.install()
import entry  # noqa: E402
from goalbook import BadInput, GoalBook, clean_url, parse_deadline, verify_init_data  # noqa: E402
from test_entry import say, tool, update  # noqa: E402

TOKEN = "123:TEST"


def init_data(uid, token=TOKEN, age=0, first="Sam"):
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "AAE", "user": json.dumps({"id": uid, "first_name": first})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class InitDataTest(unittest.TestCase):
    def test_valid_signature_gives_the_user(self):
        self.assertEqual(verify_init_data(init_data(7), TOKEN, time.time())["id"], 7)

    def test_wrong_token_tampering_and_old_data_are_refused(self):
        self.assertIsNone(verify_init_data(init_data(7, token="999:OTHER"), TOKEN, time.time()))
        self.assertIsNone(verify_init_data(init_data(7).replace("%22id%22%3A+7", "%22id%22%3A+8"), TOKEN, time.time()))
        self.assertIsNone(verify_init_data(init_data(7, age=3 * 86400), TOKEN, time.time()))
        self.assertIsNone(verify_init_data("", TOKEN, time.time()))
        self.assertIsNone(verify_init_data("hash=abc", TOKEN, time.time()))


class ValidationTest(unittest.TestCase):
    def test_links_must_be_web_links(self):
        self.assertEqual(clean_url("ind.nl/en"), "https://ind.nl/en")
        self.assertEqual(clean_url("https://www.linkedin.com/jobs/?q=ai"), "https://www.linkedin.com/jobs/?q=ai")
        self.assertEqual(clean_url("localhost.dev:8080/x"), "https://localhost.dev:8080/x")
        for bad in ("javascript:alert(1)", "JavaScript://%0aalert(1)", "data:text/html,x", "https://a.com/\"><script>", "ftp://x.org",
                    "https://user:pw@evil.com", "https://nodot", "vbscript:x"):
            with self.assertRaises(BadInput):
                clean_url(bad)


class DeadlineTest(unittest.TestCase):
    def test_the_words_people_use(self):
        now = datetime(2027, 1, 4, 15, 30)
        cases = {"2027-06-30": "2027-06-30", "31 Dec": "2027-12-31", "by December": "2027-12-31", "end of year": "2027-12-31",
                 "Dec 31st, 2028": "2028-12-31", "end of March": "2027-03-31", "March 2028": "2028-03-31", "in 6 months": "2027-07-04",
                 "in 10 weeks": "2027-03-15", "1 Jan": "2028-01-01", "february": "2027-02-28", "someday": ""}
        for words, want in cases.items():
            self.assertEqual(parse_deadline(now, words), want, words)


class GoalsAppTest(unittest.TestCase):
    def setUp(self):
        fr.NET.__init__()
        self.env = fr.make_env(entry)
        self.p = self.env.PERSON.get("user-1")
        self.p.atlas.clock = lambda: datetime(2027, 1, 4, 15, 30)
        self.say_hi(self.p, 1)

    def say_hi(self, person, uid, first="Sam"):
        self.env.AI.queue(say("Hello"))
        fr.run(person.enqueue(update(uid, "hi", 1, first=first)))
        fr.run(person.alarm())

    def call(self, op, uid=1, person=None, **payload):
        return json.loads(fr.run((person or self.p).app(init_data(uid), json.dumps(dict(payload, op=op)))))

    def test_requests_need_this_persons_own_signature(self):
        out = json.loads(fr.run(self.p.app(init_data(2), json.dumps({"op": "home"}))))
        self.assertFalse(out["auth"])
        out = json.loads(fr.run(self.p.app(init_data(1, token="999:OTHER"), json.dumps({"op": "home"}))))
        self.assertFalse(out["auth"])
        self.assertEqual(self.call("home")["name"], "Sam")

    def test_number_goal_from_creation_to_achieved(self):
        made = self.call("create", title="Run 300 km", category="Health", kind="number", target=300, unit="km",
                         description="Feel strong", deadline="2027-12-31", links=["https://example.org/plan"])
        ref = made["ref"]
        g = made["goal"]
        self.assertEqual((g["icon"], g["category"], g["pct"], g["deadline"]), ("favorite", "Health", 0, "2027-12-31"))
        self.assertEqual(g["links"][0]["title"], "example.org")
        out = self.call("log", ref=ref, amount=120, note="Good week")
        self.assertEqual(out["goal"]["pct"], 40)
        self.assertFalse(out["achieved"])
        self.assertEqual(out["goal"]["activity"][0]["note"], "Good week")
        home = self.call("home")
        self.assertEqual(len(home["mine"]), 1)
        self.assertTrue([d for d in home["week"] if d["date"] == "2027-01-04"][0]["hit"])
        self.assertEqual(home["streak"], 1)
        out = self.call("log", ref=ref, amount=180)
        self.assertTrue(out["achieved"])
        self.assertEqual(out["goal"]["status"], "done")
        self.assertEqual(len(self.call("home")["done"]), 1)
        # the chat side sees the same goal: achieved goals leave the active list
        self.assertEqual(self.p.atlas.db("SELECT status FROM goals")[0]["status"], "done")

    def test_milestone_goal_and_editing(self):
        ref = self.call("create", title="Move abroad", category="Life", kind="milestones", milestones=["Update CV", "Book IELTS"])["ref"]
        g = self.call("goal", ref=ref)
        self.assertEqual([m["title"] for m in g["milestones"]], ["Update CV", "Book IELTS"])
        self.assertEqual(g["progress"], "0 of 2 milestones")
        out = self.call("milestone", ref=ref, id=g["milestones"][0]["id"], done=True)
        self.assertEqual(out["goal"]["pct"], 50)
        out = self.call("milestone_add", ref=ref, title="Apply to 20 companies")
        self.assertEqual(len(out["goal"]["milestones"]), 3)
        out = self.call("update", ref=ref, description="A new start", deadline="2027-11-30", title="Move to the Netherlands")
        self.assertEqual((out["goal"]["title"], out["goal"]["description"]), ("Move to the Netherlands", "A new start"))
        for m in out["goal"]["milestones"][1:]:
            out = self.call("milestone", ref=ref, id=m["id"], done=True)
        self.assertTrue(out["achieved"])

    def test_bad_input_is_refused_cleanly(self):
        self.assertIn("error", self.call("create", title="  "))
        self.assertIn("error", self.call("create", title="X", deadline="31/12/2027"))
        self.assertIn("error", self.call("goal", ref="p:999"))
        self.assertIn("error", self.call("goal", ref="'; DROP TABLE goals; --"))
        self.assertIn("error", self.call("nope"))
        ref = self.call("create", title="Read", kind="number", target=24, unit="books")["ref"]
        self.assertIn("error", self.call("link_add", ref=ref, url="javascript:alert(1)"))
        self.assertIn("error", self.call("log", ref=ref, amount="lots"))
        # a failed create leaves nothing behind
        self.assertIn("error", self.call("create", title="Y", links=["javascript:x"]))
        self.assertEqual([g["title"] for g in self.call("home")["mine"]], ["Read"])

    def test_photo_goes_to_the_chat_and_is_served_by_a_signed_link(self):
        ref = self.call("create", title="Trip", kind="yesno")["ref"]
        fr.NET.on("sendPhoto", lambda u, o: fr.FakeResponse(200, {"ok": True, "result": {"message_id": 5, "photo": [
            {"file_id": "SMALL_file_id_1", "width": 90, "height": 60}, {"file_id": "LARGE_file_id_2", "width": 1280, "height": 853}]}}))
        fr.NET.on("getFile", lambda u, o: fr.FakeResponse(200, {"ok": True, "result": {"file_path": "photos/a.jpg", "file_size": 4}}))
        fr.NET.on("/file/bot", lambda u, o: fr.FakeResponse(200, b"JPEG"))
        out = self.call("media_add", ref=ref, mime="image/jpeg", data=base64.b64encode(b"\xff\xd8 fake").decode())
        g = out["goal"]
        self.assertEqual(len(g["media"]), 1)
        self.assertEqual(g["cover"], g["media"][0]["id"])
        url = g["media"][0]["url"]
        _, _, _, uid, r, mid, exp, sig = url.split("/")
        self.assertEqual((uid, r), ("1", ref))
        served = json.loads(fr.run(self.p.media(r, int(mid), int(exp), sig)))
        self.assertEqual(base64.b64decode(served["b64"]), b"JPEG")
        self.assertIn("error", json.loads(fr.run(self.p.media(r, int(mid), int(exp), "0" * 32))))
        self.assertIn("error", json.loads(fr.run(self.p.media(r, int(mid), 1000, self.p.media_sig(r, int(mid), 1000)))))
        self.assertEqual(self.p.atlas.db("SELECT file_id FROM goal_media")[0]["file_id"], "LARGE_file_id_2")
        self.assertIn("error", self.call("media_add", ref=ref, mime="image/jpeg", data="not base64!!"))

    def test_delete_and_wipe_remove_details(self):
        ref = self.call("create", title="Old", kind="milestones", milestones=["a"])["ref"]
        self.call("delete", ref=ref)
        self.assertEqual(self.call("home")["mine"], [])
        self.assertEqual(self.p.atlas.db("SELECT * FROM goal_milestones"), [])

    def test_shared_goal_with_details_after_partner_says_yes(self):
        partner = self.env.PERSON.get("user-2")
        partner.atlas.clock = self.p.atlas.clock
        self.say_hi(partner, 2, "Meera")
        out = self.call("create", title="Move to the Netherlands", category="Life", kind="milestones",
                        milestones=["Update CV", "Book IELTS"], links=["https://ind.nl/en"], shared=True)
        self.assertTrue(out["pending"])
        ask = [m for m in fr.NET.telegram("sendMessage") if str(m["chat_id"]) == "2" and m.get("reply_markup")][-1]
        data = ask["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        fr.run(partner.enqueue(json.dumps({"update_id": 2, "callback_query": {"id": "q", "data": data, "from": {"id": 2},
                                                                               "message": {"message_id": 9, "chat": {"id": 2, "type": "private"}}}})))
        fr.run(partner.alarm())
        mine = self.call("home")["shared"]
        theirs = self.call("home", uid=2, person=partner)["shared"]
        self.assertEqual([g["title"] for g in mine], ["Move to the Netherlands"])
        self.assertEqual(mine[0]["ref"], theirs[0]["ref"])
        ref = mine[0]["ref"]
        g = self.call("goal", ref=ref)
        self.assertEqual(g["links"][0]["url"], "https://ind.nl/en")
        out = self.call("milestone", ref=ref, id=g["milestones"][0]["id"], done=True, uid=2, person=partner)
        self.assertEqual(out["goal"]["pct"], 50)
        self.assertEqual(self.call("goal", ref=ref)["pct"], 50)  # Sam sees Meera's tick
        self.assertTrue(any("ticked off" in m["text"] for m in fr.NET.telegram("sendMessage") if str(m["chat_id"]) == "1"))
        self.assertEqual(self.call("delete", ref=ref)["message"], "Asked Meera to approve removing Move to the Netherlands.")
        self.assertEqual(self.call("goal", ref=ref)["pct"], 50)  # still there until Meera approves


class ChatEntryTest(unittest.TestCase):
    call = GoalsAppTest.call

    def setUp(self):
        fr.NET.__init__()
        self.env = fr.make_env(entry)
        self.p = self.env.PERSON.get("user-1")
        self.p.atlas.clock = lambda: datetime(2027, 1, 4, 15, 30)
        self.p.atlas.put("app_url", "https://atlas.example/app/")

    def message(self, text, *answers, n=1):
        self.env.AI.queue(*answers)
        fr.run(self.p.enqueue(update(1, text, n)))
        fr.run(self.p.alarm())
        return fr.NET.telegram("sendMessage")[-1]

    def test_set_goal_offers_the_form_and_chat(self):
        m = self.message("set goal")
        rows = m["reply_markup"]["inline_keyboard"]
        self.assertEqual(rows[0][0]["web_app"]["url"], "https://atlas.example/app/?open=new")
        self.assertEqual(rows[1][0]["callback_data"], "goalchat:")
        self.assertEqual(self.p.atlas.traces(), [])  # answered by code, no model call

    def test_goal_from_chat_keeps_details_and_links_to_the_app(self):
        m = self.message("goal: read 24 books by December, because I want to think clearly",
                         tool("create_goal", {"title": "Read 24 books", "target": 24, "unit": "books", "by": "31 Dec",
                                              "why": "I want to think clearly", "area": "reading"}),
                         say("Done"))
        card = [x for x in fr.NET.telegram("sendMessage") if "Draft goal" in x["text"]][-1]
        self.assertIn("Read 24 books", card["text"])
        data = next(b["callback_data"] for row in card["reply_markup"]["inline_keyboard"] for b in row if b.get("callback_data", "").startswith("gc:"))
        fr.run(self.p.enqueue(json.dumps({"update_id": 9, "callback_query": {"id": "q", "data": data, "from": {"id": 1},
                                                                             "message": {"message_id": 60, "chat": {"id": 1, "type": "private"}}}})))
        fr.run(self.p.alarm())
        sent = fr.NET.telegram("sendMessage")[-1]
        self.assertIn("Goal created", sent["text"])
        urls = [b.get("web_app", {}).get("url") for row in sent["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("https://atlas.example/app/?open=p:1", urls)
        meta = GoalBook(self.p.atlas.db, self.p.atlas.clock).meta("p:1")
        self.assertEqual((meta["category"], meta["icon"], meta["description"]), ("Reading", "menu_book", "I want to think clearly"))
        self.assertEqual(meta["deadline"], "2027-12-31")
        self.assertIsNotNone(m)

    def test_photo_in_chat_is_added_to_the_chosen_goal(self):
        self.message("set goal")  # links the chat
        self.call("create", title="Trip to Goa", kind="yesno")
        photo = {"update_id": 5, "message": {"message_id": 5, "from": {"id": 1, "first_name": "Sam"}, "chat": {"id": 1, "type": "private"},
                 "photo": [{"file_id": "thumb_file_id_0001", "width": 90, "height": 90}, {"file_id": "big_file_id_00002", "width": 1280, "height": 960}]}}
        fr.run(self.p.enqueue(json.dumps(photo)))
        fr.run(self.p.alarm())
        ask = fr.NET.telegram("sendMessage")[-1]
        self.assertIn("which goal", ask["text"])
        self.assertEqual(ask["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "gm:p:1")
        tap = {"update_id": 6, "callback_query": {"id": "q", "data": "gm:p:1", "from": {"id": 1},
                                                  "message": {"message_id": 7, "chat": {"id": 1, "type": "private"}}}}
        fr.run(self.p.enqueue(json.dumps(tap)))
        fr.run(self.p.alarm())
        done = fr.NET.telegram("sendMessage")[-1]
        self.assertIn("Trip to Goa", done["text"])
        self.assertEqual(self.p.atlas.db("SELECT file_id FROM goal_media")[0]["file_id"], "big_file_id_00002")
        self.assertEqual(self.call("goal", ref="p:1")["cover"], 1)
        # the same tap again does nothing twice
        fr.run(self.p.enqueue(json.dumps(dict(tap, update_id=7))))
        fr.run(self.p.alarm())
        self.assertEqual(len(self.p.atlas.db("SELECT * FROM goal_media")), 1)

    def test_setup_sets_the_menu_button(self):
        fr.run(self.p.setup("https://atlas.example/telegram", "s3cret"))
        menu = fr.NET.telegram("setChatMenuButton")[-1]["menu_button"]
        self.assertEqual((menu["type"], menu["web_app"]["url"]), ("web_app", "https://atlas.example/app/"))


if __name__ == "__main__":
    unittest.main()
