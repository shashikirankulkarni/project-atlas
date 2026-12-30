"""Bills and trips in labelled email, found by code so dates are never guessed."""
from __future__ import annotations

import re
from datetime import date, datetime

_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", re.I)
_DUE = re.compile(r"(?:due(?: date| on| by)?|payable by|pay by|last date(?: of payment)?|before)\s*[:\-]?\s*(?:on\s+)?"
                  r"(\d{1,2}(?:st|nd|rd|th)?[\s/.\-](?:[A-Za-z]{3,9}|\d{1,2})(?:[\s/.\-,]+\d{2,4})?)", re.I)
_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%B-%Y",
            "%d %b, %Y", "%d %B, %Y", "%d %b %y", "%d-%b-%y")


def _date(text: str, today: date) -> date | None:
    t = re.sub(r"(\d)(st|nd|rd|th)", r"\1", text.strip().rstrip(",."), flags=re.I)
    t = re.sub(r"\s+", " ", t)
    for f in _FORMATS:
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            pass
    for f in ("%d %b", "%d %B", "%d-%b", "%d/%m", "%d-%m"):
        try:
            d = datetime.strptime(t, f).date().replace(year=today.year)
        except ValueError:
            continue
        return d if d >= today else d.replace(year=today.year + 1)
    return None


def find_bill(subject: str, preview: str, today: date) -> dict | None:
    text = f"{subject} {preview}"
    amount, due = _AMOUNT.search(text), _DUE.search(text)
    if not amount or not due:
        return None
    d = _date(due.group(1), today)
    if not d or d < today or (d - today).days > 120:
        return None
    return {"amount": "₹" + amount.group(1).rstrip("."), "due": d.isoformat()}


_FLIGHT = re.compile(r"\b(6E|AI|UK|SG|QP|IX|I5|EK|QR|EY|KL|LH|BA|SQ|AF|TK|G8)[ -]?(\d{2,4})\b")
_PNR = re.compile(r"\bPNR(?: No\.?| number)?\s*[:\-]?\s*([A-Z0-9]{6,10})\b", re.I)
_TRIP_WORDS = re.compile(r"\b(flight|boarding|itinerary|e-?ticket|booking confirmed|journey|train|departure|depart)\b", re.I)
_ON = re.compile(r"(?:on|date|departure|depart(?:s|ing)?|journey date)\s*[:\-]?\s*(?:[A-Za-z]{3,9},?\s+)?"
                 r"(\d{1,2}(?:st|nd|rd|th)?[\s/.\-](?:[A-Za-z]{3,9}|\d{1,2})(?:[\s/.\-,]+\d{2,4})?)", re.I)


def find_trip(subject: str, preview: str, today: date) -> dict | None:
    """A flight or train booking: what it is and the travel date."""
    text = f"{subject} {preview}"
    if not _TRIP_WORDS.search(text):
        return None
    f, p = _FLIGHT.search(text), _PNR.search(text)
    if not f and not p:
        return None
    on = _ON.search(text)
    d = _date(on.group(1), today) if on else None
    if not d or d < today or (d - today).days > 200:
        return None
    what = f"flight {f.group(1)} {f.group(2)}" if f else "train journey"
    return {"what": what, "date": d.isoformat(), "key": (f.group(0) if f else p.group(1)).replace(" ", "") + d.isoformat()}
