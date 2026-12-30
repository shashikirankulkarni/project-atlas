"""Portable core. Nothing here knows about Cloudflare or Telegram.

It does the CPU work of one real Atlas message: validate the event, load facts,
build the context, validate a tool call, apply policy, save, write a receipt.
"""

import json
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from when import resolve


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    person: Literal["boss", "meera"]
    text: str = Field(min_length=1, max_length=4000)


class AddTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    when: str | None = None


class SharePrivate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact: str


TOOLS: dict[str, tuple[type[BaseModel], Literal["allow", "ask"]]] = {
    "add_task": (AddTask, "allow"),
    "share_private": (SharePrivate, "ask"),
}


# The real tool set, as the model sees it. Times are the user's own words; code resolves them.
class _Args(BaseModel):
    model_config = ConfigDict(extra="ignore")  # models sometimes add harmless extra keys


class _When(_Args):
    day: str | None = Field(None, description="The day as the user said it: today, tomorrow, a weekday, or YYYY-MM-DD")
    time: str | None = Field(None, description="HH:MM in 24-hour time, or morning, afternoon, evening, tonight")
    in_minutes: float | None = Field(None, description="Only for 'in N minutes' or 'in N hours' (as minutes)")


class AddTaskArgs(_When):
    title: str = Field(min_length=1, max_length=200)


class FinishTaskArgs(_Args):
    title: str = Field(min_length=1, max_length=200)


class MoveTaskArgs(_When):
    title: str = Field(min_length=1, max_length=200)


class SetReminderArgs(_When):
    text: str = Field(min_length=1, max_length=200)


class LogProgressArgs(_Args):
    goal: str = Field(min_length=1, max_length=100)
    amount: float
    unit: str | None = None


class CreateGoalArgs(_Args):
    title: str = Field(min_length=1, max_length=200)
    scope: Literal["mine", "shared"]


class GetPlanArgs(_Args):
    day: str = Field(description="The day as the user said it: today, tomorrow, a weekday, or YYYY-MM-DD")


class ReplanDayArgs(_Args):
    reason: str = Field(min_length=1, max_length=300)


class SaveMemoryArgs(_Args):
    fact: str = Field(min_length=1, max_length=300)


class GetPartnerTotalArgs(_Args):
    pass


AGENT_TOOLS: dict[str, tuple[type[BaseModel], str]] = {
    "add_task": (AddTaskArgs, "Add something new to do, with or without a time"),
    "finish_task": (FinishTaskArgs, "Mark an existing task as done"),
    "move_task": (MoveTaskArgs, "Move one existing task to a different time or day"),
    "set_reminder": (SetReminderArgs, "Alert the user at a time, or after a delay"),
    "log_progress": (LogProgressArgs, "Record an amount towards a goal"),
    "create_goal": (CreateGoalArgs, "Create a new goal, or a shared goal for the couple"),
    "get_plan": (GetPlanArgs, "Show what is planned on a day"),
    "replan_day": (ReplanDayArgs, "Rework the rest of the day because it changed"),
    "save_memory": (SaveMemoryArgs, "Remember a lasting fact or preference"),
    "get_partner_total": (GetPartnerTotalArgs, "Show the partner's one total percentage"),
}

def _plain(schema: dict) -> dict:
    """Pydantic's JSON schema, simplified for models: no titles, no null unions."""
    props = {}
    for key, p in schema.get("properties", {}).items():
        p = {k: v for k, v in p.items() if k not in ("title", "default")}
        if "anyOf" in p:
            p.update(next(x for x in p.pop("anyOf") if x.get("type") != "null"))
        props[key] = p
    return {"type": "object", "properties": props, "required": schema.get("required", [])}


# Built once per isolate, as a real deployment would.
TOOL_SPECS = [
    {"type": "function", "function": {"name": n, "description": d, "parameters": _plain(m.model_json_schema())}}
    for n, (m, d) in AGENT_TOOLS.items()
]


def policy(name: str, args: BaseModel) -> Literal["allow", "ask"]:
    """Fixed rules, never the model: shared goals need both people."""
    if isinstance(args, CreateGoalArgs) and args.scope == "shared":
        return "ask"
    return "allow"


def agent_request(store: "Store", text: str) -> dict:
    """The input for one model call: context, the message and the tool list."""
    return {
        "messages": [
            {"role": "system", "content": build_context(store, "")},
            {"role": "user", "content": text},
        ],
        "tools": TOOL_SPECS,
        "max_completion_tokens": 800,
    }


def apply_model_output(out: dict, now: "datetime") -> dict:
    """Reads the model's reply, validates its tool call, applies policy and resolves the time.

    Returns a receipt written by code, so the reply can never claim a change that did not happen.
    """
    message = ((out or {}).get("choices") or [{}])[0].get("message") or {}
    calls = message.get("tool_calls") or []
    if not calls:
        return {"verdict": "chat", "tool": None, "receipt": "", "at": None}
    fn = calls[0].get("function") or calls[0]
    name, raw = fn.get("name"), fn.get("arguments") or "{}"
    if name not in AGENT_TOOLS:
        return {"verdict": "refuse", "tool": name, "receipt": "Nothing changed", "at": None}
    schema, _ = AGENT_TOOLS[name]
    try:
        args = schema.model_validate_json(raw) if isinstance(raw, str) else schema.model_validate(raw)
    except ValidationError:
        return {"verdict": "refuse", "tool": name, "receipt": "Nothing changed", "at": None}
    at = None
    if isinstance(args, _When):
        try:
            at = resolve(now, args.day, args.time, args.in_minutes)
        except ValueError:
            return {"verdict": "refuse", "tool": name, "receipt": "I couldn't tell when. Which day and time?", "at": None}
    elif isinstance(args, GetPlanArgs):
        try:
            at = resolve(now, args.day)
        except ValueError:
            at = None
    verdict = policy(name, args)
    receipt = f"{name}: {getattr(args, 'title', None) or getattr(args, 'text', None) or ''}{f' at {at}' if at else ''}".strip()
    return {"verdict": verdict, "tool": name, "receipt": receipt if verdict == "allow" else f"Needs approval: {receipt}", "at": at}


class Store(Protocol):
    def seen(self, event_id: str) -> bool: ...
    def facts(self, limit: int) -> list[str]: ...
    def recent(self, limit: int) -> list[str]: ...
    def save(self, event_id: str, text: str, task: str | None) -> None: ...


def build_context(store: Store, text: str, budget_chars: int = 10_000) -> str:
    """About 2,500 tokens, most useful parts first."""
    parts = ["You are Atlas, a personal assistant. Follow the plan.", "Facts:"]
    parts += [f"- {f}" for f in store.facts(80)]
    parts.append("Recent messages:")
    parts += [f"- {m}" for m in store.recent(12)]
    used, kept = len(text), []
    for part in parts:
        if used + len(part) + 1 > budget_chars:
            break
        kept.append(part)
        used += len(part) + 1
    kept.append(text)
    return "\n".join(kept)


def run_tool(name: str, raw_args: str) -> tuple[str, BaseModel | None]:
    """Returns (verdict, args). The model never decides whether it may act."""
    if name not in TOOLS:
        return "refuse", None
    schema, policy = TOOLS[name]
    try:
        return policy, schema.model_validate_json(raw_args)
    except ValidationError:
        return "refuse", None


def handle(raw_event: str, store: Store) -> dict:
    event = Event.model_validate_json(raw_event)
    if store.seen(event.id):
        return {"id": event.id, "duplicate": True, "context_chars": 0, "receipt": ""}
    context = build_context(store, event.text)
    # Stands in for the model's answer, so this test measures only our own code.
    fake_model_args = json.dumps({"title": event.text[:120], "when": "2027-01-04T18:00"})
    verdict, args = run_tool("add_task", fake_model_args)
    task = args.title if verdict == "allow" and isinstance(args, AddTask) else None
    store.save(event.id, event.text, task)
    return {
        "id": event.id,
        "duplicate": False,
        "context_chars": len(context),
        "receipt": f"Added: {task}" if task else "Nothing changed",
    }
