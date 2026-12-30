"""Hard days, decided by code before any model runs.

- Danger phrases (chest pain, can't breathe, self-harm ...) get a fixed reply that points to emergency help, and
  Atlas stays quiet for the rest of the day. No model writes this text, so it cannot be talked out of it.
- Sick mode ("I'm sick", /sick): check-ins and goal nudges pause, flexible tasks for today spread over the days after,
  timed reminders still come. "I'm better" (or the button) ends it; it also ends on its own.
- Serious tone ("Atlas, be serious"): no jokes or banter for the rest of the day.
"""

import re
from datetime import datetime, timedelta

SICK_DAYS = 2  # today and tomorrow, unless they say they're better

_DANGER_BODY = re.compile(
    r"\b(chest pain|pain in (my )?chest|heart attack|can'?t breathe|cannot breathe|can not breathe|(trouble|difficulty) breathing|"
    r"short(ness)? of breath|fainted|fainting|passed out|unconscious|having a stroke|face (is )?drooping|slurred speech|"
    r"seizure|bleeding (heavily|a lot|won'?t stop)|severe bleeding|overdosed?)\b", re.I)
_DANGER_SELF = re.compile(r"\b(suicid\w*|kill myself|end my life|want to die|don'?t want to live|self[- ]harm|hurt myself)\b", re.I)
_SICK = re.compile(
    r"^(atlas,?\s+)?(i'?m|i am|im|feeling|feel)\s+(really\s+|very\s+|so\s+|a bit\s+)?(sick|unwell|ill|not well|not feeling well|feverish|"
    r"down with \w+)(?!\s+of)\b|\b(i have|i'?ve got|i got|having)\s+(a\s+|the\s+)?(fever|flu|cold|covid|migraine|food poisoning|"
    r"stomach (bug|upset)|viral)\b|^not feeling well\b|^sick( today)?\.?$", re.I)
_BETTER = re.compile(r"^(i'?m|i am|im|feeling)\s+(feeling\s+)?(much\s+|a lot\s+)?(better|fine now|okay now|ok now|recovered|well again)\b|^better now\b", re.I)
_SERIOUS = re.compile(r"\b(be serious|no jokes|stop joking|not in the mood for jokes)\b", re.I)


def danger_kind(text: str) -> str:
    if _DANGER_SELF.search(text):
        return "self"
    if _DANGER_BODY.search(text):
        return "body"
    return ""


def emergency_reply(kind: str) -> dict:
    if kind == "self":
        text = ("I'm really glad you told me. You don't have to go through this alone.\n\n"
                "• Talk to someone now: *Tele-MANAS 14416* (free, 24×7, many languages)\n"
                "• If you might act on it or are in danger: call *112*\n"
                "• Tell someone near you, or someone you trust, right now\n\n"
                "I'm an AI, so please reach a person. I'll stay quiet today unless you write to me.")
    else:
        text = ("⚠️ This could be an emergency. Call *112* now (ambulance *108*).\n\n"
                "• Tell someone near you right away\n"
                "• Don't drive yourself\n\n"
                "I'm an AI, not a doctor. I'll stay quiet today unless you write to me.")
    return {"text": text, "markdown": True}


def is_sick_message(text: str) -> bool:
    return bool(_SICK.search(text.strip()))


def is_better_message(text: str) -> bool:
    return bool(_BETTER.search(text.strip()))


def is_serious_message(text: str) -> bool:
    return bool(_SERIOUS.search(text))


def spread_days(after: datetime, n: int) -> list[str]:
    """Flexible tasks go to the days after sick mode, one per day in turn over three days, not all onto one day."""
    days = [(after + timedelta(days=i)).strftime("%Y-%m-%d") for i in (1, 2, 3)]
    return [days[i % 3] for i in range(n)]


_LOW = re.compile(
    r"\b(i'?m|i am|i feel|i'?m feeling|feeling|felt)\s+(so |really |very |a bit |kind of |quite |pretty )?"
    r"(sad|low|down|depressed|lonely|alone|stressed|anxious|overwhelmed|upset|heartbroken|hopeless|miserable|"
    r"empty|not okay|not ok|terrible|awful|exhausted and sad)\b"
    r"(?! (that|about|for) (the|my|our) (match|game|movie|show|series|team|phone|order))", re.I)


def is_low_message(text: str) -> bool:
    """'I'm feeling sad', 'feeling low today'. Not 'sad about the match'. Code only flags it: the reply is the
    model's, and nothing is sent to anyone without a tap."""
    return bool(_LOW.search(text or "")) and not danger_kind(text)
