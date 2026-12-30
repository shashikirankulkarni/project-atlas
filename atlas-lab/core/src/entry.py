import json
import time
from datetime import datetime

from js import Object
from pyodide.ffi import to_js
from workers import DurableObject, Response, WorkerEntrypoint

from atlas_core import agent_request, apply_model_output, handle

LAB_NOW = datetime(2027, 1, 4, 14, 0)  # matches "Now" in the gateway's test prompt


class SqlStore:
    """Cloudflare storage behind the core's Store interface."""

    def __init__(self, sql):
        self.sql = sql
        sql.exec("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, text TEXT, task TEXT)")
        sql.exec("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT)")
        sql.exec("CREATE TABLE IF NOT EXISTS alarms (due_ms INTEGER, fired_ms INTEGER)")
        if sql.exec("SELECT COUNT(*) AS n FROM facts").one().n == 0:
            for i in range(80):
                sql.exec(
                    "INSERT INTO facts (text) VALUES (?)",
                    f"Invented fact {i}: prefers short plans, the gym at seven and quiet evenings after ten",
                )

    def _texts(self, query, *args):
        return [row.text for row in self.sql.exec(query, *args).toArray()]

    def seen(self, event_id):
        return self.sql.exec("SELECT COUNT(*) AS n FROM events WHERE id = ?", event_id).one().n > 0

    def facts(self, limit):
        return self._texts("SELECT text FROM facts ORDER BY id LIMIT ?", limit)

    def recent(self, limit):
        return self._texts("SELECT text FROM events ORDER BY rowid DESC LIMIT ?", limit)

    def save(self, event_id, text, task):
        self.sql.exec("INSERT INTO events (id, text, task) VALUES (?, ?, ?)", event_id, text, task or "")


class Person(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.store = SqlStore(ctx.storage.sql)

    async def message(self, raw_event):
        return json.dumps(handle(raw_event, self.store))

    async def agent_turn(self, raw):
        """The production path: Python builds the request, calls Workers AI itself,
        then validates the tool call, applies policy and resolves the time in code."""
        req = json.loads(raw)
        started = time.time()
        body = agent_request(self.store, req["text"])
        if req.get("extra"):
            body.update(req["extra"])
        out = await self.env.AI.run(req["model"], to_js(body, dict_converter=Object.fromEntries))
        data = out.to_py() if hasattr(out, "to_py") else out
        ai_ms = int((time.time() - started) * 1000)
        result = apply_model_output(data, LAB_NOW)
        usage = data.get("usage") or {}
        return json.dumps(
            result
            | {
                "ai_ms": ai_ms,
                "total_ms": int((time.time() - started) * 1000),
                "usage": {"in": usage.get("prompt_tokens"), "out": usage.get("completion_tokens")},
            }
        )

    async def set_test_alarm(self, delay_ms):
        due = int(time.time() * 1000) + int(delay_ms)
        self.ctx.storage.sql.exec("DELETE FROM alarms")
        self.ctx.storage.sql.exec("INSERT INTO alarms VALUES (?, 0)", due)
        await self.ctx.storage.setAlarm(due)
        return json.dumps({"due_ms": due})

    async def alarm_result(self):
        rows = self.ctx.storage.sql.exec("SELECT due_ms, fired_ms FROM alarms").toArray()
        return json.dumps([{"due_ms": r.due_ms, "fired_ms": r.fired_ms} for r in rows])

    async def alarm(self, alarm_info=None):
        self.ctx.storage.sql.exec("UPDATE alarms SET fired_ms = ?", int(time.time() * 1000))

    async def wipe(self):
        await self.ctx.storage.deleteAlarm()
        for table in ("events", "facts", "alarms"):
            self.ctx.storage.sql.exec(f"DELETE FROM {table}")
        return "ok"


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return Response("Not found", status=404)
