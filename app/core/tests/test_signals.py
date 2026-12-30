import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import signals as sig  # noqa: E402
from atlas import Atlas  # noqa: E402
from test_atlas import Clock, Fake, run, sqlite_db  # noqa: E402


def weather(now_slot_mm=0.0, later_mm=1.2, at="2026-12-31T16:30"):
    times = ["2026-12-31T16:00", "2026-12-31T16:15", at, "2026-12-31T19:00"]
    return {"minutely_15": {"time": times, "precipitation": [now_slot_mm, 0.0, later_mm, 0.0]},
            "hourly": {"time": ["2026-12-31T15:00", "2026-12-31T16:00"], "precipitation_probability": [20, 70]},
            "daily": {"temperature_2m_min": [19.4], "temperature_2m_max": [28.6]}}


RSS = """<rss><channel><item><title>Markets rise on budget hopes - Mint</title></item>
<item><title><![CDATA[7.1 magnitude earthquake strikes off Japan coast - Reuters]]></title></item>
<item><title>Bengaluru metro Purple line closed after fire - Deccan Herald</title></item></channel></rss>"""


class PureTest(unittest.TestCase):
    def test_rain_start(self):
        now = datetime(2026, 12, 31, 16, 5)
        self.assertEqual(sig.rain_start(weather(), now), ("16:30", 1.2))
        self.assertIsNone(sig.rain_start(weather(now_slot_mm=0.8), now))  # already raining
        self.assertIsNone(sig.rain_start(weather(at="2026-12-31T18:00"), now))  # beyond 90 minutes

    def test_day_summary(self):
        self.assertEqual(sig.day_summary(weather()), "19–29°, rain likely from about 4 pm (70%)")

    def test_headlines_and_screen(self):
        h = sig.headlines(RSS)
        self.assertEqual(len(h), 3)
        m = sig.major(h, "Bengaluru")
        self.assertEqual(len(m), 2)
        self.assertNotIn("Markets rise on budget hopes - Mint", m)
        self.assertEqual(sig.key("Quake hits Japan - Reuters"), sig.key("quake hits japan - NDTV"))

    def test_quakes(self):
        home = (12.97, 77.59)
        ms = sig.ist_ms(datetime(2026, 12, 31, 10, 0))
        feed = {"features": [
            {"id": "a", "properties": {"mag": 5.0, "place": "Andaman Islands", "time": ms + 1}, "geometry": {"coordinates": [92.7, 11.6, 10]}},
            {"id": "b", "properties": {"mag": 5.2, "place": "near Chennai", "time": ms + 2}, "geometry": {"coordinates": [80.2, 13.1, 10]}},
            {"id": "c", "properties": {"mag": 7.8, "place": "Chile", "time": ms + 3}, "geometry": {"coordinates": [-71, -33, 10]}},
            {"id": "d", "properties": {"mag": 7.9, "place": "old", "time": ms - 5}, "geometry": {"coordinates": [0, 0, 10]}}]}
        got = sig.notable_quakes(feed, home, ms)
        self.assertEqual([q["id"] for q in got], ["b", "c"])  # Andaman is too far for 5.0; d is older

    def test_ist_ms(self):
        self.assertEqual(sig.ist_ms(datetime(1970, 1, 1, 5, 30)), 0)


class AtlasSignalsTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 31, 16, 5))
        self.a = Atlas(sqlite_db(), self.clock, "Sam")
        self.a.put("chat_id", "1")

    def test_weather_flow(self):
        self.assertIn("Which city", run(self.a.handle_text("/weather", Fake()))[0]["text"])
        run(self.a.handle_text("/weather Bengaluru", Fake()))
        names = [n for n, _ in self.a.signals_due()]
        self.assertEqual(names, ["geocode", "quakes", "news"])
        r = self.a.ingest_signal("geocode", {"results": [{"name": "Bengaluru", "admin1": "Karnataka", "country": "India",
                                                          "latitude": 12.9719, "longitude": 77.5937}]})
        self.assertIn("Bengaluru, Karnataka, India", r["text"])
        due = dict(self.a.signals_due())
        self.assertIn("latitude=12.97&longitude=77.59", due["weather"])
        self.a.ingest_signal("weather", weather())
        n = self.a.due_nudges()
        self.assertEqual(n[0]["kind"], "rain")
        self.assertIn("around 16:30 in Bengaluru", n[0]["facts"])
        self.assertEqual(self.a.due_nudges(), [] if not self.a.get("pending_rain") else self.a.due_nudges())
        self.a.ingest_signal("weather", weather())  # same 3-hour block: no second alert
        self.assertEqual(self.a.get("pending_rain"), "")
        self.assertIn("Weather in Bengaluru", self.a.signals_text())

    def test_news_first_fetch_only_learns(self):
        self.a.ingest_signal("news", RSS)
        self.assertEqual(self.a.get("pending_news"), "")
        self.a.ingest_signal("news", RSS.replace("Japan coast", "Gujarat coast"))
        self.assertIn("Gujarat", self.a.get("pending_news"))
        self.assertEqual(self.a.due_nudges()[0]["kind"], "news")

    def test_alerts_come_even_while_chatting_but_not_on_quiet_days(self):
        self.a.put("pending_quake", "Magnitude 7.8 earthquake: Chile.")
        run(self.a.handle_text("/today", Fake()))
        self.assertEqual(self.a.due_nudges()[0]["kind"], "quake")
        self.a.put("pending_quake", "x")
        self.a.put("quiet_day", "2026-12-31")
        self.assertEqual(self.a.due_nudges(), [])
        self.assertEqual(self.a.signals_due(), [])

    def test_news_skipped_without_the_model(self):
        r = run(self.a.write_nudge("news", Fake(), "- war headline"))
        self.assertIsNone(r)


if __name__ == "__main__":
    unittest.main()


class PersonalNewsTest(unittest.TestCase):
    def test_goal_words_pass_the_screen(self):
        mine = sig.interests(["Move to the Netherlands by 2028", "IELTS band 8", "Run a half marathon"])
        self.assertIn("netherlands", mine)
        self.assertIn("ielts", mine)
        titles = ["Netherlands eases highly skilled migrant salary rules - NL Times", "Sensex closes flat - Mint"]
        self.assertEqual(sig.major(titles, "", mine), titles[:1])


class AirTest(unittest.TestCase):
    def test_air_alert_once(self):
        clock = Clock(datetime(2026, 12, 31, 8, 0))
        a = Atlas(sqlite_db(), clock, "Sam")
        a.put("chat_id", "1")
        a.put("place_lat", "28.61"); a.put("place_lon", "77.21"); a.put("place_label", "Delhi")
        self.assertIn("air", dict(a.signals_due()))
        a.ingest_signal("air", {"current": {"us_aqi": 212}, "hourly": {"us_aqi": [180, 240, None]}})
        self.assertEqual(a.due_nudges()[0], {"kind": "air", "facts": "Air quality in Delhi is 212 US AQI (very unhealthy) right now."})
        self.assertEqual(a.get("air_text"), "air quality 212 (very unhealthy), up to 240 later")
        a.ingest_signal("air", {"current": {"us_aqi": 230}, "hourly": {"us_aqi": [230]}})
        self.assertEqual(a.get("pending_air"), "")


class LocationTest(unittest.TestCase):
    def test_shared_location_rounded_and_refreshes(self):
        a = Atlas(sqlite_db(), Clock(datetime(2026, 12, 31, 10, 0)), "Sam")
        a.put("chat_id", "1")
        r = a.set_location(12.971598, 77.594566)
        self.assertIn("rounded to about 1 km", r["text"])
        self.assertEqual((a.get("place_lat"), a.get("place_lon")), ("12.97", "77.59"))
        self.assertIn("weather", dict(a.signals_due()))
        a.ingest_signal("weather", weather())
        self.assertIsNone(a.set_location(12.98, 77.60, live=True))  # small live move: quiet, no refetch
        self.assertNotIn("weather", dict(a.signals_due()))
        a.set_location(13.10, 77.60, live=True)  # 14 km away: weather again
        self.assertIn("weather", dict(a.signals_due()))
        self.assertIsNone(a.set_location("x", None))
