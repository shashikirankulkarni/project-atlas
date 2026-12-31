"""Cloudflare side of the Atlas core: one Durable Object per person.

The gateway hands each Telegram update to enqueue() and returns 200 at once. The real work
runs in alarm(): read the inbox, answer, send due reminders and the daily messages, then set
the next alarm. Logs carry no message text.
"""

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

from js import Blob, FormData, Object, fetch
from pyodide.ffi import to_js
from workers import DurableObject, Response, WorkerEntrypoint

from atlas import DEFAULT_VOICE, IST, MODELS, TTS_BACKUP_MODEL, TTS_BACKUP_VOICE, TTS_MODEL, TTS_NEURONS_PER_CHAR, VOICES, Atlas, is_quota_error, to_utc_ms
from audio import chunks, join_wavs, speakable
from fmt import to_html, to_plain
from goalbook import verify_init_data
from goalsapp import GoalsApp, household_book, json_or_error
from household import Household

VOICE_PAUSED = ("I can't listen to voice notes right now: Cloudflare's free speech-to-text allowance is paused "
                "(it resets at 5:30 am). Please type it instead, and I'll reply as usual.")

MEDIA_MAX_BYTES = 15 * 1024 * 1024  # what the Mini App accepts per photo or video
SERVE_MAX_BYTES = 20 * 1024 * 1024  # Telegram's limit for bots downloading a file


def js(obj):
    return to_js(obj, dict_converter=Object.fromEntries)


def plain(v):
    return v if isinstance(v, (int, float, str)) else None


def make_db(sql):
    def db(query, *args):
        cur = sql.exec(query, *args)
        cols = list(cur.columnNames)
        return [{c: plain(getattr(r, c)) for c in cols} for r in cur.toArray()]
    return db


def ist_now():
    return datetime.now(timezone.utc).replace(tzinfo=None) + IST


def web_max():
    from websearch import MAX_PAGE_BYTES
    return MAX_PAGE_BYTES


NIGHTLY_CASES = 8
NIGHTLY_ALERT = 0.75


def nightly_at(now) -> str:
    """Next 05:45 IST, just after the free daily AI allowance resets."""
    from datetime import timedelta
    t = now.replace(hour=5, minute=45, second=0, microsecond=0)
    return (t if t > now else t + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")


def person_stub(env, uid):
    return env.PERSON.get(env.PERSON.idFromName(f"user-{uid}"))


def home_stub(env):
    return env.HOUSEHOLD.get(env.HOUSEHOLD.idFromName("home"))


class HouseholdPort:
    """The person's side of the Household: calls it, and applies notes meant for this person locally
    (so the Household never calls back into an object that is waiting on it)."""

    def __init__(self, person, uid):
        self.person, self.uid = person, uid

    async def _call(self, method, *args):
        out = json.loads(await getattr(home_stub(self.person.env), method)(self.uid, *args))
        for note in out.get("mine", []):
            for reply in self.person.atlas.on_household(note):
                await self.person.send(reply)
        return out.get("text", "")

    async def propose(self, title, target, unit, extra=None):
        return await self._call("propose", title, float(target), unit, json.dumps(extra or {}))

    async def book(self, op, payload):
        """Shared goal details for the Goals app."""
        out = json.loads(await home_stub(self.person.env).book(self.uid, op, json.dumps(payload)))
        for note in out.get("mine", []):
            for reply in self.person.atlas.on_household(note):
                await self.person.send(reply)
        return out.get("answer", {})

    async def decide(self, aid, yes):
        return await self._call("decide", int(aid), bool(yes))

    async def contribute(self, gid, amount):
        return await self._call("contribute", int(gid), float(amount))

    async def undo_contribution(self, gid, amount):
        return await self._call("undo_contribution", int(gid), float(amount))

    async def care(self, name):
        return await self._call("care", name)

    async def propose_remove(self, gid):
        return await self._call("propose_remove", int(gid))

    async def set_total(self, pct):
        return await self._call("set_total", int(pct))

    async def partner_total(self):
        return await self._call("partner_total")

    async def add_usage(self, day, neurons):
        out = json.loads(await home_stub(self.person.env).add_usage(day, float(neurons)))
        return float(out["total"])

    async def join(self, name):
        return await self._call("join", name)

    async def leave(self):
        return await self._call("leave")


class Person(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.atlas = Atlas(make_db(ctx.storage.sql), ist_now, getattr(env, "OWNER_NAME", "") or "Boss",
                           fallback=bool(getattr(env, "GROQ_API_KEY", "")))
        uid = self.atlas.get("user_id")
        if uid:
            name = self.atlas.get("display_name") or self.atlas.get("first_name")
            if name:
                self.atlas.name = name
            self.atlas.household = HouseholdPort(self, uid)
        self.atlas.guard = self.guard
        self.atlas.http = self.http
        self.atlas.google_search = bool(getattr(env, "GEMINI_API_KEY", ""))
        self.atlas.tavily = bool(getattr(env, "TAVILY_API_KEY", ""))
        self.atlas.model_fn = self.model

    # ---------- outside world ----------
    async def tg(self, method, payload):
        res = await fetch(
            f"https://api.telegram.org/bot{self.env.TELEGRAM_TOKEN}/{method}",
            js({"method": "POST", "headers": {"content-type": "application/json"}, "body": json.dumps(payload)}),
        )
        return json.loads(await res.text())

    def voice_on(self):
        return self.atlas.get("voice_morning", "0") == "1"

    async def send(self, reply, important=False):
        """Send a reply. With voice on, the text goes first and is then read aloud; `important` (reminders, scheduled
        messages) may use the Aura backup, ordinary replies only the free Orpheus allowance."""
        chat = self.atlas.get("chat_id")
        if not chat:
            return
        if reply.get("speak"):
            if reply.get("text"):
                await self.tg("sendMessage", {"chat_id": chat, "text": reply["text"]})
            await self.speak(chat, reply["speak"], reply.get("voice"), backup=True, title=reply.get("title", "Atlas"))
            return
        mid = await self.send_text(chat, reply)
        if mid and reply.get("trace"):
            self.atlas.link_message(mid, reply["trace"])
        if self.voice_on() and not reply.get("quiet") and not reply.get("document"):
            words = speakable(reply.get("text", ""))
            if words:
                try:
                    await self.speak(chat, words, backup=important)
                except Exception as e:  # voice is extra: never let it break the reply
                    print(json.dumps({"event": "error", "where": "speak", "type": type(e).__name__}))

    async def send_text(self, chat, reply):
        if reply.get("document"):
            form = FormData.new()
            form.append("chat_id", chat)
            form.append("caption", reply.get("text", ""))
            form.append("document", Blob.new(to_js([reply["document"]]), js({"type": "application/json"})), "atlas-export.json")
            await fetch(f"https://api.telegram.org/bot{self.env.TELEGRAM_TOKEN}/sendDocument", js({"method": "POST", "body": form}))
            return
        payload = {"chat_id": chat, "link_preview_options": {"is_disabled": True}}
        if reply.get("buttons"):
            payload["reply_markup"] = {"inline_keyboard": [[
                {"text": b["text"], "web_app": {"url": b["web_app"]}} if b.get("web_app") else {"text": b["text"], "callback_data": b["data"]}
                for b in row] for row in reply["buttons"]]}
        # Everything goes out as Telegram HTML (robust to underscores); plain text if Telegram rejects it.
        out = await self.tg("sendMessage", payload | {"text": to_html(reply["text"])[:4096], "parse_mode": "HTML"})
        if not out.get("ok"):
            out = await self.tg("sendMessage", payload | {"text": to_plain(reply["text"])[:4096]})
        return (out.get("result") or {}).get("message_id")

    async def speak(self, chat, text, voice=None, backup=True, title="Atlas"):
        """Speak `text` to the chat with Orpheus on Groq. If Groq fails or its daily allowance is used up, `backup`
        decides whether Aura-2 on Workers AI (which costs neurons) speaks instead or the reply stays text only."""
        voice = voice or self.atlas.get("voice_speaker", DEFAULT_VOICE)
        if voice not in VOICES:
            voice = DEFAULT_VOICE
        day = self.atlas.clock().strftime("%Y-%m-%d")
        if self.atlas.get("tts_out") != day:
            try:
                return await self.speak_orpheus(chat, text, voice, title)
            except Exception as e:
                if "429" in str(e):  # Groq's daily voice allowance is used up: stop asking until tomorrow
                    self.atlas.put("tts_out", day)
                print(json.dumps({"event": "error", "where": "speak_orpheus", "type": str(e)[:40]}))
        if backup and self.atlas.pick_model() is not None:
            await self.speak_aura(chat, text)

    async def speak_orpheus(self, chat, text, voice, title="Atlas"):
        """Orpheus on Groq (free tier: 200 characters a request, WAV only), joined and sent as one audio file."""
        parts = []
        for piece in chunks(text, 200):
            res = await fetch("https://api.groq.com/openai/v1/audio/speech", js({
                "method": "POST",
                "headers": {"content-type": "application/json", "authorization": f"Bearer {self.env.GROQ_API_KEY}"},
                "body": json.dumps({"model": TTS_MODEL, "voice": voice, "input": piece, "response_format": "wav"}),
            }))
            if res.status != 200:
                raise RuntimeError(f"groq tts status {res.status}")
            parts.append((await res.arrayBuffer()).to_bytes())
        form = FormData.new()
        form.append("chat_id", chat)
        form.append("title", title[:40])
        form.append("performer", "Atlas · " + VOICES[voice].split(" ·")[0])
        form.append("audio", Blob.new(to_js([join_wavs(parts)]), js({"type": "audio/wav"})), "atlas.wav")
        out = json.loads(await (await fetch(f"https://api.telegram.org/bot{self.env.TELEGRAM_TOKEN}/sendAudio", js({"method": "POST", "body": form}))).text())
        if not out.get("ok"):
            raise RuntimeError("telegram sendAudio failed")

    async def speak_aura(self, chat, text):
        """Backup: Aura-2 on Workers AI as OGG/Opus, sent as a Telegram voice note."""
        res = await self.env.AI.run(TTS_BACKUP_MODEL, js({"text": text, "speaker": TTS_BACKUP_VOICE, "encoding": "opus", "container": "ogg", "bit_rate": 64000}),
                                    js({"returnRawResponse": True}))
        raw = getattr(res, "js_object", res)  # the Python SDK wraps the JS Response
        if not raw.ok:
            print(json.dumps({"event": "error", "where": "speak_aura", "type": f"status {raw.status}"}))
            return
        audio = await raw.arrayBuffer()
        self.atlas.spend_neurons(len(text) * TTS_NEURONS_PER_CHAR)
        form = FormData.new()
        form.append("chat_id", chat)
        form.append("voice", Blob.new(to_js([audio]), js({"type": "audio/ogg"})), "plan.ogg")
        await fetch(f"https://api.telegram.org/bot{self.env.TELEGRAM_TOKEN}/sendVoice", js({"method": "POST", "body": form}))

    async def plan_for_shortcut(self):
        """The spoken morning plan as plain text, for the phone's own voice (iPhone Shortcuts)."""
        if not self.atlas.allow("plan", 30):
            return ""
        return self.atlas.spoken_plan()

    async def signal(self, raw):
        """Gmail/Calendar (Apps Script) or Health (Shortcut) data arrives; decide in the alarm, answer at once."""
        try:
            data = json.loads(raw)
        except Exception:
            return json.dumps({"error": "bad json"})
        if not self.atlas.allow("signal", 12):
            return json.dumps({"error": "rate limited"})
        result = self.atlas.ingest(data if isinstance(data, dict) else {})
        await self.ctx.storage.setAlarm(to_utc_ms(self.atlas.clock().strftime("%Y-%m-%dT%H:%M")))
        return json.dumps(result)

    async def send_health_shortcut(self):
        """Admin: the iPhone Health shortcut steps, in the person's own chat."""
        await self.tg("sendMessage", {"chat_id": self.atlas.get("chat_id"), "text": (
            "❤️ Steps and movement for Atlas (iPhone Health → Atlas)\n\n"
            "Shortcuts → + → name it: Atlas Health. Add these actions in order:\n\n"
            "1. Find Health Samples → Type: Steps → Start Date: is today.\n"
            "2. Calculate Statistics → Sum (of Health Samples).\n"
            "3. Find Health Samples → Type: Steps → add filter Value is greater than 30 → Sort by End Date, Latest First → Limit 1.\n"
            "4. Get Details of Health Sample → End Date.\n"
            "5. Format Date → Custom → yyyy-MM-dd'T'HH:mm\n"
            "6. Get Contents of URL → paste the 🔗 link → Method POST → Request Body JSON, three fields:\n"
            "   • source (Text) = health\n"
            "   • steps_today (Number) = Statistics (from step 2)\n"
            "   • last_move (Text) = Formatted Date (from step 5)\n"
            "   No headers.\n"
            "7. Tap ▶︎ once and allow Health access.\n\n"
            "Then two automations (Automation → + → Run Immediately → Run Shortcut: Atlas Health):\n"
            "• App → pick apps you open often (WhatsApp, Instagram, Chrome…) → Is Opened. This keeps Atlas up to date during the day.\n"
            "• Time of Day → 6:00 PM, Daily. For the evening steps check.")})
        return json.dumps({"sent": True})

    async def checkin_for_shortcut(self):
        """What to say at a check-in, as plain text (empty means stay silent)."""
        if not self.atlas.allow("plan", 30):
            return ""
        return self.atlas.spoken_checkin()

    async def send_checkin_shortcut(self, link):
        """Admin: send the check-in link and steps for iPhone Shortcuts, in the person's own Telegram chat."""
        await self.tg("sendMessage", {"chat_id": self.atlas.get("chat_id"), "text": (
            "🔊 Check-ins: your iPhone says what's coming up, by itself\n\n"
            "Your private check-in link (keep it to yourself):\n" + link + "\n\n"
            "Make one automation for each check-in time you want. Suggested: 10 AM, 1 PM, 4 PM, 7 PM.\n"
            "1. Shortcuts → Automation → + → Time of Day → set the time, Daily → Run Immediately → Next.\n"
            "2. New Blank Automation → add \"Get Contents of URL\" → paste the link.\n"
            "3. Add \"If\" → condition \"has any value\" (on the Contents of URL).\n"
            "4. Inside the If, add \"Speak Text\" → tap the arrow → Voice → pick a male voice if you like.\n"
            "5. Done. Repeat for the other times.\n\n"
            "If nothing is due, the phone stays silent. Keep the ringer on and the volume up.")})
        return json.dumps({"sent": True})

    async def send_shortcut(self, link):
        """Admin: send this person their private plan link and the iPhone Shortcuts steps, in their own Telegram chat."""
        await self.tg("sendMessage", {"chat_id": self.atlas.get("chat_id"), "text": (
            "🔊 Morning plan read aloud on your iPhone, even when it's locked\n\n"
            "Your private link (keep it to yourself, it reads your plan):\n" + link + "\n\n"
            "1. Open Shortcuts → Automation → + → Time of Day → 7:30 AM, Daily → choose Run Immediately → Next.\n"
            "2. New Blank Automation → add action \"Get Contents of URL\" → paste the link.\n"
            "3. Add action \"Speak Text\" (it uses the contents from step 2).\n"
            "4. Done. To test now: open the automation and tap ▶︎.\n\n"
            "Turn the ringer on and the volume up; the phone reads it out loud through the speaker.")})
        return json.dumps({"sent": True})

    # ---------- Goals Mini App ----------
    def media_sig(self, ref, mid, exp):
        key = hashlib.sha256(("media:" + self.env.TELEGRAM_TOKEN).encode()).digest()
        return hmac.new(key, f"{self.atlas.get('user_id')}:{ref}:{mid}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]

    def media_url(self, ref, mid):
        exp = (int(time.time()) // 21600 + 2) * 21600  # 6-12 hours, stable within a window so the phone can cache it
        return f"/app/m/{self.atlas.get('user_id')}/{ref}/{mid}/{exp}/{self.media_sig(ref, mid, exp)}"

    async def app(self, init_data, body):
        """One request from the Goals Mini App. Telegram signs initData with the bot token; only this person's own,
        fresh signature is accepted."""
        user = verify_init_data(init_data, self.env.TELEGRAM_TOKEN, time.time())
        if not user or str(user.get("id")) != self.atlas.get("user_id"):
            return json.dumps({"error": "Please open Goals from your Atlas chat.", "auth": False})
        if not self.atlas.allow("app", 240):
            return json.dumps({"error": "That's a lot of taps in a short time. Try again in a minute."})
        p = json_or_error(body)
        op = str(p.get("op", ""))
        app = GoalsApp(self.atlas, self.media_url, self.suggest_goal)
        if op == "suggest" and not self.atlas.allow("suggest", 10):
            return json.dumps({"error": "Plenty of suggestions for now. Try again in a few minutes."})
        if op == "client_log":
            code = "".join(c for c in str(p.get("code", ""))[:40] if c.isalnum() or c in "_-:.")
            print(json.dumps({"event": "app_client", "code": code}))
            return json.dumps({})
        if op == "media_add":
            out = await self.upload_media(app, p)
        else:
            out = await app.run(op, p)
        print(json.dumps({"event": "app", "op": op[:20], "ok": "error" not in out}))
        return json.dumps(out, ensure_ascii=False)

    async def suggest_goal(self, wish, hints, avoid):
        return await self.atlas.goal_agent.plan(wish, self.model, avoid, hints)

    async def upload_media(self, app, p):
        """Photos and videos go into the person's own Telegram chat; Telegram keeps the file, Atlas keeps its id."""
        kind = "video" if str(p.get("mime", "")).startswith("video/") else "photo"
        try:
            raw = base64.b64decode(str(p.get("data", "")), validate=True)
        except ValueError:
            return {"error": "That file couldn't be read."}
        if not raw or len(raw) > MEDIA_MAX_BYTES:
            return {"error": "Files up to 15 MB, please."}
        goal = await app.goal(p.get("ref", "")) if p.get("ref") else None
        if not goal or goal.get("error"):
            return {"error": "That goal is gone."}
        form = FormData.new()
        form.append("chat_id", self.atlas.get("chat_id"))
        form.append("caption", f"📎 Added to {goal['title']}"[:200])
        form.append("disable_notification", "true")
        mime = str(p.get("mime", "")) if kind == "video" else "image/jpeg"
        name = ("goal.mov" if "quicktime" in mime else "goal.mp4") if kind == "video" else "goal.jpg"
        form.append(kind, Blob.new(to_js([raw]), js({"type": mime or "video/mp4"})), name)
        res = await fetch(f"https://api.telegram.org/bot{self.env.TELEGRAM_TOKEN}/send{kind.capitalize()}", js({"method": "POST", "body": form}))
        out = json.loads(await res.text())
        msg = out.get("result") or {}
        if not out.get("ok"):
            print(json.dumps({"event": "error", "where": "media_upload", "type": str(out.get("error_code", ""))}))
            return {"error": "Telegram didn't accept that file."}
        if kind == "photo":
            sizes = msg.get("photo") or []
            best = [s for s in sizes if max(s.get("width", 0), s.get("height", 0)) <= 1600] or sizes
            file_id, thumb = (best[-1]["file_id"] if best else ""), ""
        else:
            v = msg.get("video") or msg.get("document") or {}
            file_id, thumb = v.get("file_id", ""), (v.get("thumbnail") or v.get("thumb") or {}).get("file_id", "")
        from goalbook import BadInput
        try:
            return await app.add_media(p.get("ref", ""), file_id, kind, thumb)
        except BadInput as e:
            return {"error": str(e)}

    async def offer_chat_media(self, msg):
        """A photo or video sent in chat: ask which goal it belongs to (Telegram already keeps the file)."""
        if msg.get("photo"):
            sizes = msg["photo"]
            best = [s for s in sizes if max(s.get("width", 0), s.get("height", 0)) <= 1600] or sizes
            item = {"file_id": best[-1]["file_id"], "kind": "photo", "thumb": ""}
        else:
            v = msg["video"]
            if int(v.get("file_size") or 0) > SERVE_MAX_BYTES:
                return {"text": "That video is over 20 MB, so the Goals app couldn't play it. It stays here in the chat."}
            item = {"file_id": v["file_id"], "kind": "video", "thumb": (v.get("thumbnail") or {}).get("file_id", "")}
        goals = [g for g in await GoalsApp(self.atlas, self.media_url)._summaries() if g["status"] != "done"]
        if not goals:
            return {"text": "Nice. Set a goal first, then send it again and I'll add it: \"set goal\"."}
        self.atlas.put("pending_media", json.dumps(item))
        rows = [[{"text": ("🤝 " if g["shared"] else "") + g["title"][:40], "data": f"gm:{g['ref']}"}] for g in goals[:8]]
        rows.append([{"text": "Not for a goal", "data": "gm:none"}])
        return {"text": f"Add this {item['kind']} to which goal?", "buttons": rows}

    async def attach_chat_media(self, ref):
        from goalbook import BadInput
        item = json.loads(self.atlas.get("pending_media", "") or "{}")
        self.atlas.put("pending_media", "")
        if ref == "none":
            return {"text": "OK, it stays in the chat only."}
        if not item:
            return {"text": "That one has already been handled. Send the photo again to add it to a goal."}
        try:
            out = await GoalsApp(self.atlas, self.media_url).add_media(ref, item["file_id"], item["kind"], item.get("thumb", ""))
        except BadInput as e:
            return {"text": str(e)}
        g = out["goal"]
        return self.atlas.with_app_button({"text": f"Added to *{g['title']}* 📎 ({len(g['media'])} in its gallery)", "markdown": True},
                                          g["ref"], "🎯 Open in Goals")

    async def media(self, ref, mid, exp, sig):
        """Bytes of one photo or video for the Mini App, behind a signed, expiring link."""
        try:
            if int(exp) < time.time() or not hmac.compare_digest(self.media_sig(ref, int(mid), int(exp)), str(sig)):
                return json.dumps({"error": "expired"})
            item = await GoalsApp(self.atlas, self.media_url).media_file(ref, int(mid))
        except Exception:
            return json.dumps({"error": "not found"})
        if not item:
            return json.dumps({"error": "not found"})
        info = await self.tg("getFile", {"file_id": item["file_id"]})
        path = (info.get("result") or {}).get("file_path", "")
        if not path or int((info.get("result") or {}).get("file_size") or 0) > SERVE_MAX_BYTES:
            return json.dumps({"error": "too large"})
        res = await fetch(f"https://api.telegram.org/file/bot{self.env.TELEGRAM_TOKEN}/{path}")
        data = (await res.arrayBuffer()).to_bytes()
        mime = "video/mp4" if item["kind"] == "video" else "image/jpeg"
        return json.dumps({"mime": mime, "b64": base64.b64encode(data).decode()})

    async def ops(self, what, limit=30):
        """Admin: traces (no message text) or the feedback summary per prompt version."""
        if what == "traces":
            return json.dumps(self.atlas.traces(int(limit)))
        if what == "failures":
            return json.dumps(self.atlas.failure_report())
        return json.dumps({"by_prompt_version": self.atlas.feedback_summary(),
                           "thumbs_down": self.atlas.db("SELECT at, prompt_version, user_text, reply_text FROM feedback WHERE score < 0 ORDER BY id DESC LIMIT 20")})

    async def set_voice(self, voice):
        """Admin: set the voice (same as tapping it in /voice pick), without playing a sample."""
        if voice not in VOICES:
            return json.dumps({"error": "unknown voice"})
        self.atlas.put("voice_speaker", voice)
        return json.dumps({"voice": voice})

    async def preview_voice(self):
        """Admin: send the voice picker, so the person can hear samples and choose."""
        for reply in await self.atlas.handle_text("/voice pick", self.model):
            await self.send(reply)
        return json.dumps({"sent": True})

    async def http(self, url, body=None, google=False):
        """Outbound HTTP for web search and link reading. The Gemini key goes in a header (never in the URL) and only to
        Google's API. Pages are capped in size; redirects are followed by the runtime."""
        headers = {"user-agent": "Mozilla/5.0 (compatible; atlas-assistant/1.0)", "accept-language": "en-IN,en;q=0.8"}
        if google == "tavily":  # each key goes only to its own service, in a header
            headers.update({"content-type": "application/json", "authorization": f"Bearer {self.env.TAVILY_API_KEY}"})
        elif google:
            headers.update({"content-type": "application/json", "x-goog-api-key": self.env.GEMINI_API_KEY})
        res = await fetch(url, js({"method": "POST" if body else "GET", "headers": headers, **({"body": body} if body else {})}))
        text = await res.text()
        return int(res.status), text[:web_max()]

    async def web_check(self, model="", tool="search"):
        """Admin: one test request, reporting Google's status and error text (never the key)."""
        from websearch import GEMINI_URL, dumps, gemini_link_body, gemini_search_body, parse_gemini
        if not getattr(self.env, "GEMINI_API_KEY", ""):
            return json.dumps({"key": False})
        url = GEMINI_URL if not model else f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = gemini_link_body("https://en.wikipedia.org/wiki/Bengaluru", "population") if tool == "link" else gemini_search_body("weather in Bengaluru today")
        status, text = await self.http(url, dumps(body), True)
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        err = data.get("error") or {}
        return json.dumps({"key": True, "status": status, "error": str(err.get("message", ""))[:300], "reason": err.get("status", ""),
                           "answer": parse_gemini(data)[0][:200] if status == 200 else ""})

    async def guard(self, user_text, reply):
        """Llama Guard 3 on Workers AI: classifies the reply in context. Returns (safe, neurons used)."""
        out = await self.env.AI.run("@cf/meta/llama-guard-3-8b", js({"messages": [
            {"role": "user", "content": user_text}, {"role": "assistant", "content": reply}], "max_tokens": 16}))
        out = out.to_py() if hasattr(out, "to_py") else out
        verdict = str(out.get("response") if isinstance(out, dict) else out).strip().lower()
        if isinstance(out, dict) and isinstance(out.get("response"), dict):
            verdict = "unsafe" if out["response"].get("safe") is False else "safe"
        return not verdict.startswith("unsafe"), (len(user_text) + len(reply)) / 4 * 0.044

    async def model(self, messages, tools, model_id):
        if model_id.startswith("groq/"):
            res = await fetch("https://api.groq.com/openai/v1/chat/completions", js({
                "method": "POST",
                "headers": {"content-type": "application/json", "authorization": f"Bearer {self.env.GROQ_API_KEY}"},
                "body": json.dumps({"model": model_id[5:], "messages": messages, **({"tools": tools, "tool_choice": "auto"} if tools else {}),
                                    "max_completion_tokens": 1800 if any((x.get("function") or {}).get("name") == "propose_goal" for x in tools or []) else 900,
                                    "reasoning_effort": "low"}),
            }))
            if res.status != 200:
                wait = res.headers.get("retry-after") or ""
                raise RuntimeError(f"groq {res.status} retry-after={wait}")
            return json.loads(await res.text())
        # A goal plan (up to 8 milestones, after reasoning) needs more room than a chat turn.
        limit = 1800 if any((x.get("function") or {}).get("name") == "propose_goal" for x in tools or []) else 900
        body = {"messages": messages, "tools": tools, "tool_choice": "auto", "max_completion_tokens": limit}
        if model_id == MODELS["main"]:
            body["reasoning_effort"] = getattr(self.env, "REASONING", "") or "medium"
        else:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        out = await self.env.AI.run(model_id, js(body))
        return out.to_py() if hasattr(out, "to_py") else out

    # ---------- called by the gateway ----------
    async def enqueue(self, raw):
        update = json.loads(raw)
        msg = update.get("message") or (update.get("callback_query") or {}).get("message") or update.get("message_reaction") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat and not self.atlas.get("chat_id"):
            self.atlas.put("chat_id", str(chat))
        sender = (update.get("message") or update.get("callback_query") or {}).get("from") or (update.get("message_reaction") or {}).get("user") or {}
        if sender.get("id") and not self.atlas.get("user_id"):
            self.atlas.put("user_id", str(sender["id"]))
            self.atlas.household = HouseholdPort(self, str(sender["id"]))
        first = (sender.get("first_name") or "").strip()[:40]
        if first and first != self.atlas.get("first_name"):
            self.atlas.put("first_name", first)
        if first:
            self.atlas.name = first
        if self.atlas.get("display_name"):  # chosen with /name, wins over the Telegram name
            self.atlas.name = self.atlas.get("display_name")
        fresh = self.atlas.enqueue(int(update["update_id"]), raw)
        if fresh:
            await self.ctx.storage.setAlarm(js_now_ms())
        return "queued" if fresh else "duplicate"

    async def setup(self, url, secret):
        """Point Telegram at the gateway and list the commands. Called once by the gateway's admin route."""
        hook = await self.tg("setWebhook", {"url": url, "secret_token": secret, "allowed_updates": ["message", "edited_message", "callback_query", "message_reaction"]})
        app_url = url.rsplit("/telegram", 1)[0] + "/app/"
        self.atlas.put("app_url", app_url)
        await self.tg("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Goals", "web_app": {"url": app_url}}})
        cmds = [["today", "Today's plan"], ["tomorrow", "Tomorrow's plan"], ["goals", "Goals and progress"], ["memories", "What I remember"], ["checkins", "How often I check in"], ["voice", "Morning plan as voice"], ["name", "What I call you"],
                ["undo", "Undo the last change"], ["usage", "AI used today"], ["export", "Download my data"], ["help", "What I can do"]]
        await self.tg("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in cmds]})
        me = await self.tg("getMe", {})
        await self.ctx.storage.setAlarm(js_now_ms() + 5000)
        return json.dumps({"webhook": hook.get("ok"), "bot": (me.get("result") or {}).get("username")})

    async def check_fallback(self):
        """One tiny Groq call, to prove the key works. Uses 1 of the 100 free daily requests."""
        if not self.atlas.fallback:
            return json.dumps({"groq": "no key"})
        try:
            out = await self.model([{"role": "user", "content": "Reply with the word ok."}], [], "groq/openai/gpt-oss-120b")
            return json.dumps({"groq": "ok" if out.get("choices") else "no answer"})
        except Exception as e:
            return json.dumps({"groq": str(e)[:80]})

    async def set_name(self, name):
        """Admin: set the name Atlas uses (same as the user sending /name)."""
        name = str(name).strip()[:30]
        self.atlas.put("display_name", name)
        self.atlas.name = name
        if self.atlas.household:
            await self.atlas.household.join(name)
            self.atlas.put("joined", name)
        return json.dumps({"name": name})

    async def refresh_name(self):
        """Admin: re-send this person's own name (display name, else Telegram first name) to the Household."""
        name = self.atlas.get("display_name") or self.atlas.get("first_name")
        if name and self.atlas.household:
            self.atlas.name = name
            await self.atlas.household.join(name)
            self.atlas.put("joined", name)
        return json.dumps({"refreshed": bool(name)})

    async def notify(self, raw):
        """A note from the Household for this person (sync, approval request, message, adopted goal)."""
        for reply in self.atlas.on_household(json.loads(raw)):
            await self.send(reply)
        return "ok"

    async def run_eval(self, body):
        """The goal agent's accuracy test set, on the eval profile only: never on a person's own data."""
        from evalrun import run_cases
        if self.atlas.get("chat_id") or self.atlas.get("user_id"):
            return json.dumps({"error": "This profile belongs to a person. Evals run on the eval profile only."})
        p = json.loads(body)
        out = await run_cases(self.atlas, p["cases"][:12], p["fixture"], self.model)
        return json.dumps(out)

    async def store_evalset(self, body):
        """Deploy stores the test set on the eval profile, which then tests itself every morning at 05:45 IST."""
        if self.atlas.get("chat_id") or self.atlas.get("user_id"):
            return json.dumps({"error": "This profile belongs to a person."})
        p = json.loads(body)
        self.atlas.put("evalset", json.dumps({"cases": p["cases"], "fixture": p["fixture"]}))
        self.atlas.put("eval_owner", str(p.get("owner", ""))[:20])
        await self.ctx.storage.setAlarm(to_utc_ms(nightly_at(self.atlas.clock())))
        return json.dumps({"stored": len(p["cases"]), "next": nightly_at(self.atlas.clock())})

    async def nightly_eval(self):
        """Nightly self-test: 8 rotating cases on the eval profile; the owner hears about it only when accuracy drops."""
        from evalrun import run_cases
        a = self.atlas
        s = json.loads(a.get("evalset"))
        cases, start = s["cases"], int(a.get("eval_cursor", "0"))
        batch = [cases[(start + i) % len(cases)] for i in range(min(NIGHTLY_CASES, len(cases)))]
        a.put("eval_cursor", str((start + len(batch)) % max(1, len(cases))))
        out = await run_cases(a, batch, s["fixture"], self.model)
        res = out.get("results", [])
        acc = sum(r["ok"] for r in res) / max(1, len(res))
        a.put("eval_last", json.dumps({"at": a.clock().isoformat(timespec="minutes"), "accuracy": round(acc, 2),
                                        "failed": [r["id"] for r in res if not r["ok"]]}))
        print(json.dumps({"event": "nightly_eval", "accuracy": round(acc, 2), "cases": len(res)}))
        owner = a.get("eval_owner")
        if owner and res and acc < NIGHTLY_ALERT:
            fails = ", ".join(r["id"] for r in res if not r["ok"])[:300]
            await person_stub(self.env, owner).notify(json.dumps({"type": "message", "text":
                f"🔧 Self-test this morning: {sum(r['ok'] for r in res)}/{len(res)} passed ({acc:.0%}). Failed: {fails}. "
                "Run the full eval before the next deploy."}))

    async def status(self):
        a = self.atlas
        return json.dumps({"open_tasks": len(a.open_tasks()), "goals": len(a.goals()), "neurons_today": round(a.spent()),
                           "pending": len(a.pending()), "chat_linked": bool(a.get("chat_id")),
                           "household_joined": bool(a.get("joined")), "shared_goals": len(a.shared_goals()), "memories": len(a.memories()),
                           "voice": a.get("voice_speaker", DEFAULT_VOICE), "voice_on": self.voice_on(), "orpheus_out_today": a.get("tts_out") == a.clock().strftime("%Y-%m-%d"),
                           "google_synced_at": a.get("google_at"), "emails_kept": len(a.db("SELECT id FROM emails")),
                           "events_next_36h": len(a.db("SELECT id FROM events")), "health_at": a.get("health_at"),
                           "checkins_today": a.get("nudges:" + a.clock().strftime("%Y-%m-%d"), "0")})

    # ---------- the work ----------
    async def alarm(self, alarm_info=None):
        if self.atlas.get("evalset") and not self.atlas.get("chat_id"):  # the eval profile: its only job is the self-test
            try:
                await self.nightly_eval()
            except Exception as e:  # noqa: BLE001
                print(json.dumps({"event": "error", "where": "nightly_eval", "type": type(e).__name__}))
            await self.ctx.storage.setAlarm(to_utc_ms(nightly_at(self.atlas.clock())))
            return
        for item in self.atlas.pending():
            try:
                await self.process(json.loads(item["raw"]))
            except Exception as e:  # never retry a message forever, never go silent
                print(json.dumps({"event": "error", "where": "process", "type": type(e).__name__}))
                try:
                    await self.send({"text": "Something went wrong on my side, so nothing changed. Please try again."})
                except Exception:
                    pass
            self.atlas.mark_done(item["update_id"])
        try:
            for r in self.atlas.due_reminders():
                await self.send(self.atlas.reminder_reply(r), important=True)
            for r in self.atlas.scheduled():
                if "goodnight" in r:
                    await self.send_good_night(r)
                    continue
                await self.send(r, important=True)
            await self.refresh_signals()
            for n in self.atlas.due_nudges():
                r = n.get("reply") or await self.atlas.write_nudge(n["kind"], self.model, n.get("facts", ""))
                if r and n.get("buttons") and not r.get("buttons"):
                    r = {**r, "buttons": n["buttons"]}
                if r:
                    await self.send(r)
            await self.atlas.sync_usage()
        except Exception as e:
            print(json.dumps({"event": "error", "where": "schedule", "type": type(e).__name__}))
        nxt = self.atlas.next_wake().strftime("%Y-%m-%dT%H:%M")
        await self.ctx.storage.setAlarm(to_utc_ms(nxt))

    async def send_good_night(self, r):
        """Text with the open list and button first, then the same greeting as a voice note."""
        head = r["speak"]
        if r["goodnight"]:
            written = await self.atlas.write_nudge("goodnight", self.model, r["goodnight"])
            if written and written.get("text"):
                head = written["text"]
        text = head + (f"\n\n{r['tail']}" if r.get("tail") else "")
        await self.send({"text": text, "buttons": r.get("buttons"), "quiet": True} if r.get("buttons") else {"text": text, "quiet": True})
        try:
            await self.send({"speak": speakable(head), "title": "Good night"}, important=True)
        except Exception as e:  # voice is extra
            print(json.dumps({"event": "error", "where": "goodnight_voice", "type": type(e).__name__}))

    async def refresh_signals(self):
        """Fetch the outside feeds that are due (weather, earthquakes, top news); each one fails on its own."""
        for name, url in self.atlas.signals_due():
            try:
                res = await fetch(url, js({"headers": {"user-agent": "atlas-assistant/1.0"}}))
                if not res.ok:
                    raise ValueError(f"http {res.status}")
                body = await res.text()
                reply = self.atlas.ingest_signal(name, body if name == "news" else json.loads(body))
                if reply:
                    await self.send(reply)
            except Exception as e:
                self.atlas.put(name + "_at", self.atlas.clock().isoformat(timespec="minutes"))  # wait a full interval
                if name == "geocode":
                    self.atlas.put("place_query", "")
                print(json.dumps({"event": "error", "where": "signal:" + name, "type": type(e).__name__}))

    async def process(self, update):
        if update.get("message_reaction"):
            r = update["message_reaction"]
            self.atlas.react(int(r.get("message_id") or 0), [x.get("emoji", "") for x in (r.get("new_reaction") or []) if x.get("type") == "emoji"])
            return
        if update.get("callback_query"):
            q = update["callback_query"]
            await self.tg("answerCallbackQuery", {"callback_query_id": q["id"]})
            m = q.get("message") or {}
            if m.get("message_id"):  # buttons work once
                await self.tg("editMessageReplyMarkup", {"chat_id": m["chat"]["id"], "message_id": m["message_id"], "reply_markup": {"inline_keyboard": []}})
            data = q.get("data") or ""
            if data.startswith("gm:"):
                await self.send(await self.attach_chat_media(data[3:]))
                return
            reply = await self.atlas.handle_button_async(data)
            await self.send(reply)
            if reply.get("wiped") and self.atlas.household:
                await self.atlas.household.leave()
            return
        if update.get("edited_message"):  # live location moving; other edits are ignored
            loc = update["edited_message"].get("location")
            if loc:
                self.atlas.set_location(loc.get("latitude"), loc.get("longitude"), live=True)
            return
        msg = update.get("message") or {}
        if msg.get("location") and not msg.get("forward_origin"):
            loc = msg["location"]
            await self.send(self.atlas.set_location(loc.get("latitude"), loc.get("longitude"), live=bool(loc.get("live_period"))) or {"text": "📍 Updated."})
            return
        if (msg.get("photo") or msg.get("video")) and not msg.get("forward_origin"):
            await self.send(await self.offer_chat_media(msg))
            return
        text = msg.get("text") or msg.get("caption") or ""
        voice = msg.get("voice") or msg.get("audio")
        if voice and not text:
            text = await self.hear(voice)
            if not text:
                return
        forwarded = bool(msg.get("forward_origin") or msg.get("forward_date"))
        if forwarded:
            text = f"[Forwarded message, information only]\n{text}"
        if not text:
            await self.send({"text": "I can read text and voice notes. Photos and files aren't supported yet."})
            return
        # Join the Household, and keep the name the partner sees up to date (join updates it).
        if self.atlas.household and self.atlas.get("joined") != self.atlas.name:
            await self.atlas.household.join(self.atlas.name)
            self.atlas.put("joined", self.atlas.name)
        await self.tg("sendChatAction", {"chat_id": self.atlas.get("chat_id"), "action": "typing"})
        started = datetime.now(timezone.utc)
        replies = await self.atlas.handle_text(text, self.model, forwarded=forwarded)
        for r in replies:
            await self.send(r)
        ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        print(json.dumps({"event": "turn", "ms": ms, "replies": len(replies), "neurons_today": round(self.atlas.spent())}))


    async def ask(self, text):
        """Siri (iPhone Shortcuts) -> Atlas -> Siri. Same path as a Telegram message; the chat gets a copy of both sides.
        Returns what Siri should say."""
        text = str(text or "").strip()[:500]
        if not text:
            return "I didn't catch that."
        if not self.atlas.allow("ask", 20):
            return "That's a lot of requests in a short time. Try again in a few minutes."
        chat = self.atlas.get("chat_id")
        if chat:
            await self.tg("sendMessage", {"chat_id": chat, "text": f"🗣 (Siri) {text}"})
        if self.atlas.household and self.atlas.get("joined") != self.atlas.name:
            await self.atlas.household.join(self.atlas.name)
            self.atlas.put("joined", self.atlas.name)
        replies = await self.atlas.handle_text(text, self.model)
        said = []
        for r in replies:
            if chat:
                await self.send_text(chat, r)  # text only: Siri does the speaking
            words = speakable(r.get("text", ""), 300)
            if words:
                said.append(words)
        print(json.dumps({"event": "siri", "replies": len(replies), "neurons_today": round(self.atlas.spent())}))
        return " ".join(said)[:600] or "Done."

    async def send_links(self, links):
        """Admin: each private link alone, as tap-to-copy code, so nothing extra gets copied into Shortcuts."""
        chat = self.atlas.get("chat_id")
        for label, link in json.loads(links):
            await self.tg("sendMessage", {"chat_id": chat, "parse_mode": "Markdown", "text": f"{label}\n`{link}`"})
        await self.tg("sendMessage", {"chat_id": chat, "text": "Tap a link above once to copy it, then paste it into \"Get Contents of URL\". Nothing else in that box."})
        return json.dumps({"sent": True})

    async def send_siri_shortcut(self, link):
        """Admin: send the "Atlas" Siri shortcut steps, in the person's own Telegram chat."""
        await self.tg("sendMessage", {"chat_id": self.atlas.get("chat_id"), "text": (
            "🗣 Talk to Atlas through Siri: say \"Hey Siri, Atlas\"\n\n"
            "Your private link (keep it to yourself, it can act for you):\n" + link + "\n\n"
            "1. Shortcuts → My Shortcuts → + (new shortcut). Name it: Atlas\n"
            "2. Add \"Dictate Text\" (language English (India), Stop Listening: After Pause).\n"
            "3. Add \"Get Contents of URL\" → paste the link → tap the arrow → Method: POST → "
            "Request Body: JSON → add field: key text, type Text, value = Dictated Text.\n"
            "4. Add \"Speak Text\" (it speaks the Contents of URL) → arrow → Voice → pick one you like.\n"
            "5. Done. Now say: \"Hey Siri, Atlas\" → speak after the beep → Siri reads Atlas's answer.\n\n"
            "Everything you say and Atlas's reply also appear here in this chat.")})
        return json.dumps({"sent": True})

    async def hear(self, voice):
        """Voice note -> text with Whisper. Returns '' after telling the user why, if it can't."""
        seconds = int(voice.get("duration") or 0)
        if seconds > 90:
            await self.send({"text": "That note is over 90 seconds. Could you send a shorter one, or type it?"})
            return ""
        if self.atlas.pick_model() is None or self.atlas.ai_blocked():  # speech-to-text runs only on Workers AI
            await self.send({"text": VOICE_PAUSED})
            return ""
        await self.tg("sendChatAction", {"chat_id": self.atlas.get("chat_id"), "action": "typing"})
        info = await self.tg("getFile", {"file_id": voice["file_id"]})
        path = (info.get("result") or {}).get("file_path")
        if not path:
            await self.send({"text": "I couldn't download that voice note. Try again?"})
            return ""
        res = await fetch(f"https://api.telegram.org/file/bot{self.env.TELEGRAM_TOKEN}/{path}")
        audio = (await res.arrayBuffer()).to_bytes()
        try:
            out = await self.env.AI.run("@cf/openai/whisper-large-v3-turbo", js({"audio": base64.b64encode(audio).decode(), "language": "en"}))
        except Exception as e:  # never the generic "something went wrong" for a voice note
            print(json.dumps({"event": "error", "where": "whisper", "type": type(e).__name__, "message": str(e)[:200]}))
            if is_quota_error(e):
                self.atlas.ai_block()
                await self.send({"text": VOICE_PAUSED})
            else:
                await self.send({"text": "I couldn't listen to that voice note just now. Please try again, or type it."})
            return ""
        heard = (out.to_py() if hasattr(out, "to_py") else out).get("text", "").strip()
        self.atlas.spend_neurons(max(seconds, 1) / 60 * 46.63)
        if not heard:
            await self.send({"text": "I couldn't make out any words. Try again, a bit closer to the mic?"})
            return ""
        await self.send({"text": f"🎙 \"{heard[:300]}\"", "quiet": True})
        return heard


def js_now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


class HouseholdObject(DurableObject):
    """One object for the couple. Holds only shared goals, contributions, approvals and one total per person."""

    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.hh = Household(make_db(ctx.storage.sql), ist_now)

    async def _finish(self, uid, text, notes):
        mine = [n for u, n in notes if u == uid]
        for u, n in notes:
            if u != uid:
                try:
                    await person_stub(self.env, u).notify(json.dumps(n))
                except Exception as e:
                    print(json.dumps({"event": "error", "where": "household_notify", "type": type(e).__name__}))
        return json.dumps({"text": text, "mine": mine})

    async def join(self, uid, name):
        return await self._finish(uid, "", self.hh.join(uid, name))

    async def leave(self, uid):
        return await self._finish(uid, "", self.hh.leave(uid))

    async def propose(self, uid, title, target, unit, extra="{}"):
        return await self._finish(uid, *self.hh.propose(uid, title, target, unit, json.loads(extra or "{}") or None))

    async def book(self, uid, op, payload):
        answer, notes = household_book(self.hh, uid, op, json.loads(payload or "{}"))
        out = json.loads(await self._finish(uid, "", notes))
        return json.dumps({"answer": answer, "mine": out["mine"]})

    async def decide(self, uid, aid, yes):
        return await self._finish(uid, *self.hh.decide(uid, int(aid), bool(yes)))

    async def contribute(self, uid, gid, amount):
        return await self._finish(uid, *self.hh.contribute(uid, int(gid), float(amount)))

    async def undo_contribution(self, uid, gid, amount):
        return await self._finish(uid, "", self.hh.undo_contribution(uid, int(gid), float(amount)))

    async def care(self, uid, name):
        return await self._finish(uid, *self.hh.care(uid, name))

    async def propose_remove(self, uid, gid):
        return await self._finish(uid, *self.hh.propose_remove(uid, int(gid)))

    async def set_total(self, uid, pct):
        return await self._finish(uid, "", self.hh.set_total(uid, int(pct)))

    async def partner_total(self, uid):
        return json.dumps({"text": self.hh.partner_total(uid), "mine": []})

    async def add_usage(self, day, neurons):
        return json.dumps({"total": self.hh.add_usage(day, float(neurons))})


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return Response("Not found", status=404)
