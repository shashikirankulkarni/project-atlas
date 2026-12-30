"""Live signals from the outside world: weather, earthquakes and top news.

Code fetches free, key-less public feeds and decides what *might* matter; the model then decides whether it is
worth a message and writes it (or skips). No personal data leaves Atlas: the weather call carries only the
coordinates of the city the person chose with /weather, and the news and earthquake feeds carry nothing.
"""
from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime, timedelta
from urllib.parse import quote

WEATHER_EVERY_MIN = 30
QUAKES_EVERY_MIN = 30
NEWS_EVERY_MIN = 60
RAIN_MM = 0.2          # a 15-minute slot with at least this much rain counts as rain
RAIN_AHEAD_MIN = 90    # warn when rain starts within this window
NEWS_CAP = 3           # model-checked news alerts a day
QUAKE_NEAR_KM = 800
QUAKE_NEAR_MAG = 4.5
QUAKE_ANYWHERE_MAG = 7.5

NEWS_FEED = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"
QUAKE_FEED = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"

# A cheap screen before any model call: only headlines with one of these go to the model.
MAJOR = re.compile(
    r"\b(earthquake|tremors?|tsunami|cyclone|hurricane|typhoon|floods?|flash flood|landslide|cloudburst|wildfire|"
    r"volcan\w*|war|invasion|invades?|missiles?|air ?strikes?|drone strikes?|attacks?|blasts?|explosions?|terror\w*|"
    r"hostages?|shooting|curfew|bandh|evacuat\w*|emergency|outbreak|pandemic|epidemic|plane crash|crash(?:es)?|"
    r"derail\w*|stampede|riots?|internet (?:ban|shutdown)|heatwave|red alert|orange alert|martial law|coup|"
    r"nationwide strike|airports? (?:shut|closed)|lockdown)\b", re.I)


def ist_ms(t: datetime) -> int:
    """Milliseconds since 1970 (UTC) for a naive India-time datetime, as the USGS feed reports times."""
    return int((t - datetime(1970, 1, 1, 5, 30)).total_seconds() * 1000)


def geocode_url(place: str) -> str:
    return f"https://geocoding-api.open-meteo.com/v1/search?count=1&language=en&format=json&name={quote(place[:60])}"


def parse_geocode(data: dict) -> dict | None:
    r = (data.get("results") or [None])[0]
    if not r or "latitude" not in r:
        return None
    label = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
    return {"lat": round(float(r["latitude"]), 2), "lon": round(float(r["longitude"]), 2), "label": label}


def weather_url(lat: float, lon: float) -> str:
    return ("https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat:.2f}&longitude={lon:.2f}&timezone=Asia%2FKolkata&forecast_days=1"
            "&minutely_15=precipitation&forecast_minutely_15=12"
            "&hourly=precipitation_probability,weather_code"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max")


AIR_EVERY_MIN = 120
AQI_ALERT = 150  # US AQI: 151+ is "unhealthy" for everyone


def air_url(lat: float, lon: float) -> str:
    return ("https://air-quality-api.open-meteo.com/v1/air-quality"
            f"?latitude={lat:.2f}&longitude={lon:.2f}&current=us_aqi&hourly=us_aqi&forecast_days=1&timezone=Asia%2FKolkata")


def aqi_words(aqi: int) -> str:
    return ("good" if aqi <= 50 else "moderate" if aqi <= 100 else "unhealthy for sensitive people" if aqi <= 150
            else "unhealthy" if aqi <= 200 else "very unhealthy" if aqi <= 300 else "hazardous")


def air(data: dict) -> tuple[int, int] | None:
    """(now, worst later today) US AQI."""
    try:
        now = int(round((data.get("current") or {})["us_aqi"]))
        worst = max(int(round(x)) for x in (data.get("hourly") or {}).get("us_aqi") or [now] if x is not None)
        return now, worst
    except (KeyError, TypeError, ValueError):
        return None


def rain_start(data: dict, now: datetime) -> tuple[str, float] | None:
    """When rain starts within the next RAIN_AHEAD_MIN minutes, if it isn't already raining: (HH:MM, mm)."""
    m = data.get("minutely_15") or {}
    slots = [(t, p or 0.0) for t, p in zip(m.get("time") or [], m.get("precipitation") or [])]
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    end = (now + timedelta(minutes=RAIN_AHEAD_MIN)).strftime("%Y-%m-%dT%H:%M")
    current = [p for t, p in slots if t <= stamp][-1:]
    if current and current[0] >= RAIN_MM:
        return None  # already raining: nothing new to say
    for t, p in slots:
        if stamp < t <= end and p >= RAIN_MM:
            return t[11:16], p
    return None


def heavy(mm: float) -> str:
    return "heavy rain" if mm >= 2.5 else "rain" if mm >= 0.6 else "light rain"


def day_summary(data: dict) -> str:
    """'22–31°, rain likely from about 4 pm (70%)' for the morning plan."""
    d = data.get("daily") or {}
    try:
        lo, hi = round(d["temperature_2m_min"][0]), round(d["temperature_2m_max"][0])
    except (KeyError, IndexError, TypeError):
        return ""
    text = f"{lo}–{hi}°"
    h = data.get("hourly") or {}
    wet = [(t, p) for t, p in zip(h.get("time") or [], h.get("precipitation_probability") or []) if (p or 0) >= 50]
    if wet:
        t, p = wet[0]
        hour = int(t[11:13])
        text += f", rain likely from about {hour % 12 or 12} {'am' if hour < 12 else 'pm'} ({max(p for _, p in wet)}%)"
    if hi >= 38:
        text += ", very hot: drink water and avoid the afternoon sun"
    return text


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def notable_quakes(data: dict, home: tuple[float, float] | None, since_ms: int) -> list[dict]:
    out = []
    for f in data.get("features") or []:
        p, g = f.get("properties") or {}, (f.get("geometry") or {}).get("coordinates") or []
        mag, at = p.get("mag") or 0, p.get("time") or 0
        if at <= since_ms or len(g) < 2:
            continue
        dist = km(home[0], home[1], g[1], g[0]) if home else None
        if mag >= QUAKE_ANYWHERE_MAG or (dist is not None and dist <= QUAKE_NEAR_KM and mag >= QUAKE_NEAR_MAG):
            out.append({"id": str(f.get("id", ""))[:40], "mag": round(float(mag), 1), "place": str(p.get("place", ""))[:120],
                        "km": round(dist) if dist is not None else None, "time": at})
    return out


def headlines(rss: str) -> list[str]:
    items = re.findall(r"<item>.*?<title>(.*?)</title>", rss or "", re.S)
    out = []
    for t in items[:40]:
        t = re.sub(r"<!\[CDATA\[|\]\]>", "", t)
        t = t.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'")
        t = re.sub(r"\s+", " ", t).strip()
        if t:
            out.append(t[:200])
    return out


_STOP = set("about after again being below could doing every first from going have into just like more most much "
            "need other over really should since some still than that their them then there these they thing this "
            "those through time very want what when where which while with would your goal goals complete finish "
            "learn start read save daily weekly month months year years".split())


def interests(texts: list[str]) -> list[str]:
    """Distinctive words from their goals and what they told Atlas (Netherlands, IELTS, marathon), for news that
    touches their own life."""
    words: list[str] = []
    for t in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z+.-]{3,}", t or ""):
            lw = w.lower().strip(".-")
            if lw not in _STOP and lw not in words and (len(lw) >= 5 or w.isupper()):
                words.append(lw)
    return words[:40]


def major(titles: list[str], city: str = "", personal: list[str] | None = None) -> list[str]:
    city_re = re.compile(rf"\b{re.escape(city)}\b", re.I) if city else None
    mine = re.compile(r"\b(" + "|".join(re.escape(w) for w in personal) + r")\b", re.I) if personal else None
    return [t for t in titles if MAJOR.search(t) or (mine and mine.search(t)) or (city_re and city_re.search(t) and re.search(
        r"\b(rain|traffic|metro|power cut|water cut|closed|shut|alert|fire|protest)\b", t, re.I))]


def key(text: str) -> str:
    """A stable key for a story: the headline without its source, lowercased, hashed."""
    core = re.sub(r"\s+-\s+[^-]+$", "", text).lower()
    return hashlib.sha1(re.sub(r"[^a-z0-9 ]", "", core).encode()).hexdigest()[:12]
