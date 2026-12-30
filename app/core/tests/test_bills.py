import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas import Atlas  # noqa: E402
from bills import find_bill  # noqa: E402
from test_atlas import Clock, run, sqlite_db  # noqa: E402
from test_atlas import Fake  # noqa: E402,F401


class FindBillTest(unittest.TestCase):
    today = date(2026, 12, 30)

    def test_formats(self):
        cases = [
            ("Your electricity bill", "Amount ₹2,340.00 due on 12 Jan 2027. Pay online.", ("₹2,340.00", "2027-01-12")),
            ("Credit card statement", "Total Amount Due Rs. 18,450 Payment Due Date: 05/01/2027", ("₹18,450", "2027-01-05")),
            ("Policy renewal", "Premium INR 12500 payable by 3rd February", ("₹12500", "2027-02-03")),
            ("Broadband", "Rs 799 due by 2-Jan", ("₹799", "2027-01-02")),
        ]
        for subject, preview, (amount, due) in cases:
            self.assertEqual(find_bill(subject, preview, self.today), {"amount": amount, "due": due}, preview)

    def test_not_bills(self):
        self.assertIsNone(find_bill("Sale!", "Flat ₹500 off on shoes", self.today))
        self.assertIsNone(find_bill("Paid", "₹2,340 paid. Thanks. Was due on 12 Nov 2026", self.today))  # in the past


class BillFlowTest(unittest.TestCase):
    def test_button_adds_task_with_heads_up(self):
        clock = Clock(datetime(2026, 12, 30, 12, 0))
        a = Atlas(sqlite_db(), clock, "Sam")
        a.put("chat_id", "1")
        a.ingest({"source": "google", "emails": [{"id": "m1", "from": "BESCOM <bills@x.in>", "subject": "Your bill",
                                                    "preview": "Amount ₹2,340 due on 12 Jan 2027", "at": "2026-12-30T11:50"}]})
        n = [x for x in a.due_nudges() if x.get("kind") == "email"][0]
        self.assertEqual(n["buttons"][0][0]["data"], "bill:0")
        self.assertIn("Pay BESCOM ₹2,340 due 2027-01-12", n["facts"])
        r = a.handle_button("bill:0")
        self.assertIn("Added: Pay BESCOM ₹2,340", r["text"])
        self.assertIn("heads-up 2 days before", r["text"])


class TripTest(unittest.TestCase):
    def test_find_trip(self):
        from bills import find_trip
        t = find_trip("Your IndiGo itinerary", "Booking confirmed. Flight 6E 2134 BLR-DEL departure on Fri, 15 Jan 2027 06:10", date(2026, 12, 30))
        self.assertEqual(t["what"], "flight 6E 2134")
        self.assertEqual(t["date"], "2027-01-15")
        t = find_trip("IRCTC e-ticket", "PNR: 4512345678 Journey date: 20-01-2027 SBC to MAS", date(2026, 12, 30))
        self.assertEqual((t["what"], t["date"]), ("train journey", "2027-01-20"))
        self.assertIsNone(find_trip("Offer", "Fly 6E to Goa from ₹2,999", date(2026, 12, 30)))

    def test_threads_booked_once(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 30, 12, 0)), "Sam")
        a.put("chat_id", "1")
        mail = {"id": "t1", "from": "IndiGo", "subject": "Your itinerary", "at": "2026-12-30T11:50",
                "preview": "Booking confirmed. Flight 6E 2134 departure on 15 Jan 2027"}
        a.ingest({"source": "google", "emails": [mail]})
        a.due_nudges()
        a.ingest({"source": "google", "emails": [{**mail, "id": "t2"}]})
        a.due_nudges()
        rows = a.db("SELECT kind, at FROM threads ORDER BY at")
        self.assertEqual([(r["kind"], r["at"]) for r in rows], [("prep", "2027-01-14T19:00"), ("check_in", "2027-01-16T19:30")])
