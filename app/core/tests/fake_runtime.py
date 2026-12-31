"""A fake Cloudflare Python Workers runtime, so entry.py (the Durable Object glue) runs in plain unit tests.

It installs stand-ins for the `js`, `pyodide.ffi` and `workers` modules, backs Durable Object storage with SQLite, and
records every outgoing HTTP call (Telegram, Groq) and Workers AI call so tests can assert on them. It mimics the parts of
the real runtime that bit us in production: Response objects whose JS methods sit on `.js_object`, ArrayBuffers that
need `.to_bytes()`, and SQL cursors with `columnNames` and `toArray()`.
"""

import asyncio
import json
import sqlite3
import sys
import types


# ---------- js ----------
class ArrayBuffer:
    def __init__(self, data: bytes):
        self._data = data

    def to_bytes(self):
        return self._data


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self.ok = 200 <= status < 300
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode() if not isinstance(body, str) else body.encode()

    async def text(self):
        return self._body.decode()

    async def arrayBuffer(self):
        return ArrayBuffer(self._body)


class WrappedResponse:
    """What the Python SDK returns for Workers AI with returnRawResponse: the JS Response is on .js_object."""
    def __init__(self, inner):
        self.js_object = inner


class FormData:
    def __init__(self):
        self.fields = []

    @classmethod
    def new(cls):
        return cls()

    def append(self, key, value, filename=None):
        self.fields.append((key, value, filename))


class Blob:
    def __init__(self, parts, opts):
        self.parts, self.opts = parts, opts

    @classmethod
    def new(cls, parts, opts=None):
        return cls(parts, opts)


class Net:
    """Records requests and answers them from handlers keyed by URL substring."""
    def __init__(self):
        self.calls = []
        self.handlers = []  # (substring, fn(url, opts) -> FakeResponse)
        self.message_id = 100

    def on(self, part, fn):
        self.handlers.insert(0, (part, fn))

    def telegram(self, method):
        return [json.loads(o["body"]) if isinstance(o.get("body"), str) else o.get("body")
                for u, o in self.calls if u.endswith("/" + method)]

    async def fetch(self, url, opts=None):
        opts = opts or {}
        self.calls.append((url, opts))
        for part, fn in self.handlers:
            if part in url:
                return fn(url, opts)
        if "api.telegram.org" in url:
            body = json.loads(opts["body"]) if isinstance(opts.get("body"), str) else {}
            if body.get("parse_mode") == "HTML" and "<b><b>" in body.get("text", ""):
                return FakeResponse(400, {"ok": False, "description": "can't parse entities"})
            self.message_id += 1
            return FakeResponse(200, {"ok": True, "result": {"message_id": self.message_id, "username": "test_bot"}})
        return FakeResponse(404, "not found")


NET = Net()

js = types.ModuleType("js")
js.Object = types.SimpleNamespace(fromEntries=dict)
js.FormData = FormData
js.Blob = Blob
js.fetch = lambda url, opts=None: NET.fetch(url, opts)

pyodide = types.ModuleType("pyodide")
ffi = types.ModuleType("pyodide.ffi")
ffi.to_js = lambda obj, dict_converter=None: obj
pyodide.ffi = ffi


# ---------- workers ----------
class DurableObject:
    def __init__(self, ctx, env):
        self.ctx, self.env = ctx, env


class WorkerEntrypoint:
    def __init__(self, ctx=None, env=None):
        self.ctx, self.env = ctx, env


class Response:
    def __init__(self, body="", status=200, headers=None):
        self.body, self.status = body, status


workers = types.ModuleType("workers")
workers.DurableObject = DurableObject
workers.WorkerEntrypoint = WorkerEntrypoint
workers.Response = Response


# ---------- Durable Object storage ----------
class Row:
    def __init__(self, d):
        self.__dict__.update(d)


class Cursor:
    def __init__(self, cur):
        self.columnNames = [c[0] for c in cur.description] if cur.description else []
        self._rows = [Row(dict(zip(self.columnNames, r))) for r in cur.fetchall()] if cur.description else []

    def toArray(self):
        return self._rows


class SQL:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")

    def exec(self, query, *args):
        return Cursor(self.conn.execute(query, args))


class Storage:
    def __init__(self):
        self.sql = SQL()
        self.alarm = None

    async def setAlarm(self, ms):
        self.alarm = ms


class Ctx:
    def __init__(self):
        self.storage = Storage()


# ---------- Workers AI ----------
class AI:
    """Answers chat calls from a queue of prepared outputs; records every call."""
    def __init__(self):
        self.calls = []
        self.answers = []

    def queue(self, *outs):
        self.answers.extend(outs)

    async def run(self, model, body, opts=None):
        self.calls.append((model, body))
        if "whisper" in model:
            if self.answers and isinstance(self.answers[0], Exception):
                raise self.answers.pop(0)
            return {"text": self.answers.pop(0) if self.answers else ""}
        if "aura" in model:
            return WrappedResponse(FakeResponse(200, b"OggS-fake"))
        if not self.answers:
            raise RuntimeError("no answer queued")
        out = self.answers.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


class Namespace:
    """env.PERSON / env.HOUSEHOLD: idFromName -> one instance per name, created on demand."""
    def __init__(self, factory):
        self.factory, self.objects = factory, {}

    def idFromName(self, name):
        return name

    def get(self, name):
        if name not in self.objects:
            self.objects[name] = self.factory()
        return self.objects[name]


def install():
    sys.modules["js"] = js
    sys.modules["pyodide"] = pyodide
    sys.modules["pyodide.ffi"] = ffi
    sys.modules["workers"] = workers


def make_env(entry, **overrides):
    """A fresh env with Person and Household namespaces wired to the real classes in entry.py."""
    env = types.SimpleNamespace(TELEGRAM_TOKEN="123:TEST", GROQ_API_KEY="gsk_test", OWNER_NAME="Boss", REASONING="medium",
                                ENVIRONMENT="test", AI=AI())
    env.PERSON = Namespace(lambda: entry.Person(Ctx(), env))
    env.HOUSEHOLD = Namespace(lambda: entry.HouseholdObject(Ctx(), env))
    env.__dict__.update(overrides)
    return env


def run(coro):
    return asyncio.run(coro)
