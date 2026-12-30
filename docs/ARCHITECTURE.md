# Architecture

This document describes how Atlas is built, why, and how it behaves when things fail.

## Diagrams

Five views in the [C4 model](https://c4model.com) style, from the outside in, each in light and dark. Select a diagram to open it full size.

**Figure 1 · System context**: who uses Atlas and what it depends on.

<a href="diagrams/context-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/context-dark.svg">
  <img alt="Figure 1, system context" src="diagrams/context-light.svg" width="100%">
</picture></a>

**Figure 2 · System architecture**: the running parts and how they connect.

<a href="diagrams/architecture-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/architecture-dark.svg">
  <img alt="Figure 2, system architecture" src="diagrams/architecture-light.svg" width="100%">
</picture></a>

**Figure 3 · Agent core components**: how one message becomes a safe action.

<a href="diagrams/agent-components-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/agent-components-dark.svg">
  <img alt="Figure 3, agent core components" src="diagrams/agent-components-light.svg" width="100%">
</picture></a>

**Figure 4 · Request flow**: one message end to end.

<a href="diagrams/request-flow-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/request-flow-dark.svg">
  <img alt="Figure 4, request flow" src="diagrams/request-flow-light.svg" width="100%">
</picture></a>

**Figure 5 · Evaluation and feedback loop**: how every change is tested, gated and learned from.

<a href="diagrams/eval-loop-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/eval-loop-dark.svg">
  <img alt="Figure 5, evaluation and feedback loop" src="diagrams/eval-loop-light.svg" width="100%">
</picture></a>

## Goals and constraints

| Constraint | Consequence |
|---|---|
| Zero running cost, no payment method | Cloudflare Workers Free plan; 10,000 neurons/day of Workers AI; Groq free tier as fallback |
| A personal assistant must never claim something it didn't do | Receipts are written by code from the database change, never by the model |
| Reminders must arrive even if the model is down | Reminders, daily plan and day close are alarm-driven code paths with no model dependency |
| Strong privacy between users | One Durable Object per user; no cross-user tools |
| Telegram retries slow webhooks | The gateway answers immediately; work happens asynchronously in the object's alarm |

## Components

### Gateway Worker (TypeScript)

- `POST /telegram`: verifies `x-telegram-bot-api-secret-token` in constant time. It rejects bodies over 200 KB, accepts only `chat.type == "private"` from IDs in `ALLOWED_IDS`, then calls `enqueue()` on the user's Durable Object (`idFromName("user-<id>")`). Every other request gets 404.
- `GET /plan/<token>`, `GET /now/<token>`, `POST /ask/<token>`: phone links for iPhone Shortcuts (spoken plan, check-in, Siri conversation). The token is an HMAC of the person's Telegram ID with the admin key, compared in constant time, so links need no storage; an unknown token gets 404. `PHONE_LINK_VERSION` replaces every link at once. `/ask` takes a JSON body `{"text": ...}` of at most 10 KB, runs the same turn as a Telegram message, copies both sides to the chat and returns plain text for the phone to speak.
- `POST /signal/<token>`: context from the person's own Google Apps Script (`app/integrations/google/atlas.gs`: emails the person's own Gmail filters label Atlas, as sender, subject and a 240-character preview; calendar for the next 36 hours) or iPhone Shortcut (steps today, last walking time). Bodies over 60 KB are refused. The core caps every field, keeps emails for 2 days, replaces the calendar snapshot on each sync, never shares any of it with the Household, and `/delete_me` removes it.
- `GET /app/`: the Goals Mini App, one HTML file bundled into the Worker, served with a strict Content-Security-Policy (`default-src 'none'`, scripts only from itself and telegram.org, `connect-src 'self'`, framing only by Telegram).
- `POST /app/api`: Mini App requests. The gateway reads the user id from `x-init-data` only to route to the right object (and to apply the allow-list); the Person object verifies the signature. Bodies up to 21 MB (a 15 MB file, base64).
- `GET /app/m/<uid>/<ref>/<id>/<exp>/<sig>`: a goal's photo or video. The link is an HMAC (keyed from the bot token) over user, goal, file and expiry; the object fetches the file from Telegram (`getFile`, 20 MB limit) and returns it.
- `/admin/*`: protected by `x-admin-key`. Exposes setup (webhook and command registration), status, a fallback health check, display names, voice settings and delivery of phone links to the person's own chat.
- The gateway is stateless and holds no model or Telegram credentials.

### Person Durable Object (Python)

| Method | Trigger | Work |
|---|---|---|
| `enqueue(update)` | Gateway RPC | Store the update in `inbox` (primary key `update_id`, so duplicates are ignored), link the chat and set the alarm to now |
| `alarm()` | Durable Object alarm | Drain the inbox, run the agent per message, send due reminders, send the morning plan and day close (once per day each), then set the next alarm |
| `setup(url, secret)` | Admin | `setWebhook`, `setMyCommands`, `getMe` |
| `status()`, `check_fallback()` | Admin | Health information |
| `app(init_data, body)` | Gateway RPC | Goals Mini App: verify `initData` (Telegram's `WebAppData` HMAC, at most 24 hours old, user must be this object's owner), rate-limit (240 requests per 10 minutes), run one op from a fixed list (`goalsapp.py`) |
| `media(ref, id, exp, sig)` | Gateway RPC | Serve one photo or video behind a signed, expiring link |

Errors while processing a message are caught, logged by type only and answered with a clear "nothing changed" message. The update is then marked done, so a broken message can't cause an endless alarm retry.

### Household Durable Object (Python)

There is one object for the couple (`idFromName("home")`, at most two members). It stores `members` (name and one total %), `shared_goals`, `contributions` and `approvals`, and nothing else.

| Flow | Rule |
|---|---|
| Create a shared goal | The proposal goes to the partner with Yes / Not now buttons. Only the partner can approve, and only once |
| Log progress | The contribution is stored in the Household. Both people receive a sync, and the partner is told |
| Partner overview | `get_partner_total` returns the partner's average progress across their own goals: one number |
| Leaving (`/delete_me`) | Each shared goal becomes a personal goal of the other person, with their own contributions kept |

To avoid calling back into an object that is waiting on it, the Household returns the caller's own notifications in its RPC response and delivers only the partner's notifications by RPC.

### Goals Mini App (`goalbook.py`, `goalsapp.py`, `gateway/src/app.html`)

- **Details live with the goal's owner.** `GoalBook` stores description, area, icon, deadline, measure (`number`, `milestones`, `yesno`), check-in preference, milestones, a progress log, links and media file ids. Personal goals (`p:<id>`) use the Person store; shared goals (`s:<id>`) use the Household store, so both partners read and change the same record, and the Household still never sees personal goals.
- **Media without storage costs.** An upload is sent to the person's own chat (`sendPhoto`/`sendVideo`, silent, captioned with the goal) and Telegram keeps the file; Atlas records the file id. Photos are resized on the phone to 1600 px before upload; videos are limited to 15 MB.
- **Every field is untrusted.** Text is stripped of control characters and capped, dates must be real dates, links must be http(s) to a real host name (no `javascript:` or `data:`), ids are parsed as integers and scoped to the goal, and a failed create rolls back. The page renders all values escaped.
- **Entry points.** The bot's menu button opens the dashboard. "set goal" (no details) is answered by code with two buttons, *Open goal form* (a `web_app` button to `?open=new`) and *Set it up here in chat*; a goal created from chat keeps its why, deadline (`parse_deadline`: "December", "end of March", "in 6 months") and milestones, and its receipt has an *Open in Goals* button.
- **Shared goals.** A proposal carries its details; they are validated again and stored when the partner approves. Ticking a milestone tells the partner.

### Domain layer (`atlas.py`)

Platform-free. Its dependencies are injected:

```python
Atlas(db: Callable[[str, *args], list[dict]], clock: Callable[[], datetime], name: str, fallback: bool)
await atlas.handle_text(text, model)   # model: async (messages, tools, model_id) -> dict
atlas.handle_button(data)              # undo:<id> | done:<id> | tomorrow: | wipe:confirm
atlas.due_reminders(); atlas.scheduled(); atlas.next_wake()
```

## Data model

```mermaid
erDiagram
    TASKS {
        int id PK
        text title
        text due "YYYY-MM-DD or YYYY-MM-DDTHH:MM, IST"
        text status "open | done"
        int postponed
        text created
        text done_at
    }
    GOALS {
        int id PK
        text title
        real target
        text unit
        real current
        text status
    }
    REMINDERS {
        int id PK
        text text
        text at "YYYY-MM-DDTHH:MM, IST"
        int sent
    }
    UNDO {
        int id PK
        text label
        text ops "JSON list of inverse SQL statements"
        int used
    }
    INBOX {
        int update_id PK
        text raw
        int done
    }
    MESSAGES {
        int id PK
        text role
        text text "last 40 kept"
    }
    USAGE {
        text day PK "UTC day, matches the quota reset"
        real neurons
    }
    META {
        text k PK
        text v "schema_version, chat_id, groq counters"
    }
    MEMORIES {
        int id PK
        text slot "e.g. wake_time, diet"
        text value
        text valid_from
        int replaced_by "0 = current"
    }
    THREADS {
        int id PK
        text about "life thread, e.g. mother's fever"
        text question
        text kind "check_in | prep | promise"
        text at "when to ask"
        int sent
    }
    PREFS {
        int id PK
        text kind "quiet_before | quiet_after | news | meaning | style | rule | other"
        text value
        text source "chat | self_review"
    }
    CHAT_LOG {
        int id PK
        text role
        text text "180 days, FTS5 index chat_fts"
        text at
    }
    TASKS ||--o{ REMINDERS : "timed task creates"
```

Every mutating tool writes its inverse operations to `UNDO` in the same turn. Undo is therefore exact and idempotent: a second tap reports "Already undone".

## Tools

| Tool | Arguments | Effect |
|---|---|---|
| `add_task` | `title`, `day?`, `time?`, `in_minutes?` | Insert a task; a timed task also gets a reminder |
| `finish_task` | `title` (user's words) | Fuzzy match among open tasks; asks with buttons if ambiguous |
| `move_task` | `title`, `day?`, `time?` | Reschedule, increment `postponed`, move the reminder |
| `set_reminder` | `text`, `day?`, `time?`, `in_minutes?` | Refuses times in the past |
| `log_progress` | `goal`, `amount`, `unit?` | Adds to a goal; asks if no single goal matches |
| `create_goal` | `title`, `target?`, `unit?` | New goal |
| `get_plan` | `day` | Formatted by code |
| `save_memory` | `slot`, `value` | Replaces by slot. Refused for behaviour rules; not offered for forwarded text |
| `get_partner_total` | none | The partner's single overall percentage, via the Household |
| `complete_milestone` | `goal`, `milestone` | Ticks a step of a milestone goal |
| `remove_goal` | `goal` | Personal goal: confirm buttons, undoable. Shared goal: the partner approves first |
| `follow_up` | `about`, `question`, `kind`, `when`, `say_now?` | Life thread: something they mentioned that Atlas asks about later |
| `set_preference` | `kind`, `value` | How Atlas should work for them (quiet times, news, what their words mean, style); shown in `/memories` with Drop |
| `search_email` | `query` | Read tool: matching Atlas-labelled mail from the last 2 days (sender, subject, preview) |
| `search_chats` | `query` | Read tool: past conversations (180 days), SQLite FTS5 inside the person's own database |
| `web_search` | `query` | Read tool: the internet (see *Internet*) |
| `read_link` | `url`, `question?` | Read tool: a web page they sent |

Read tool results go back to the model for one final turn, labelled as information only; read tools are removed from the last turn, so lookups cannot loop. After web text, write tools are removed too, so a page can never change the person's data. On the Groq fallback, mail, chat and web results are written up by code or by one small call instead of a second full call, which would not fit Groq's per-minute limit.

### Multi-part messages

One message can hold several requests. Up to 6 tool calls run per message (Atlas says so if there were more). When a message looks like more requests than the calls returned (parts joined by and/also/then/commas), one more call asks for only the missing parts; repeats are dropped by name and fuzzy title. A question next to an action is answered by the model's text; a lookup next to an action is answered by code.

## Model selection and quota

```mermaid
stateDiagram-v2
    [*] --> Main
    Main: GPT-OSS 120B (Workers AI)
    Cheap: Gemma 4 26B (Workers AI)
    Fallback: GPT-OSS 120B (Groq)
    Small: GPT-OSS 20B (Groq)
    Rest: Commands and buttons only
    Main --> Cheap: 80% of daily neurons
    Cheap --> Fallback: 95%, or a quota error (4006)
    Main --> Fallback: quota error (4006)
    Fallback --> Small: 429 after one wait (retry-after, max 15 s)
    Small --> Rest: busy too: "at my free AI limit, try in a minute"
    Fallback --> Rest: 95 Groq requests, or no key
    Rest --> Main: 00:00 UTC reset
```

Usage is metered per call from the token counts the model returns, at Workers AI's published per-token neuron rates. Every Groq call (either model) has phone numbers, emails, PAN and card or account numbers removed first.

## Context and memory

Each turn sends about 3,000 tokens: the rules and identity, open tasks (25), goals with progress and milestones, remembered facts (30), the calendar for the next 36 hours, place with weather and air, preferences and approved rules, today's tone (sick, serious, low), a rolling conversation summary, and the last 6 messages.

- **Rolling summary.** Every 20 messages the cheap model folds the recent chat into a summary of at most 4 lines, used for 3 days. It does not run on the Groq fallback.
- **Long-term recall.** Every message (forwarded text excluded) also goes to `chat_log` with an FTS5 index, kept 180 days, searched by `search_chats`.
- **Facts and preferences.** One fact per slot, a new value replaces the old (kept as history); facts older than 90 days get a weekly "still true?" check. Only the person's own messages create memories.
- `/export` and `/delete_me` cover every table, including threads, preferences and the chat archive.

## Internet (`websearch.py`)

| Need | Primary | Fallback |
|---|---|---|
| Search | Tavily (free plan, 1,000 searches a month) with its short answer and sources | Wikipedia search plus Google News search, written up by the model |
| Read a link | Gemini 3.5 Flash-Lite URL context (free tier) | Direct fetch, scripts and tags removed, 5,000 characters |

Google's own search options are unavailable on the free tier: Gemini grounding is paid-only for new keys and the Custom Search JSON API is closed to new customers (checked 31 Dec 2026). `GOOGLE_SEARCH_ON_FREE_TIER` turns Gemini grounding on if that changes.

Safety: only the search words leave Atlas, redacted; the city (not the location) is added for local searches; links must be public http(s) (local, private and credentialed addresses refused); keys go only to their own service, in headers. 50 lookups per person a day; identical lookups within 6 hours are answered from a cache.

### Goal agent (`goalagent.py`, `coach.py`, `planner.py`)

The model understands; code decides and writes.

- **Progress from chat.** The system prompt lists each goal with its ref, measure and open milestones (`#id`). The model calls `log_progress` (ref or name, amount as said, unit) or `complete_milestone`. Code resolves the goal (fuzzy match with a margin; otherwise buttons), parses the amount ("20k", "1.5 lakh", "half"), converts units, writes the total and the progress log in one undoable step, and writes the receipt with the pace. Shared goals go through the Household with their own undo. Forwarded messages cannot call these tools.
- **Coach.** `coach.py` is pure: `pace()` gives days left, the daily amount needed and days ahead or behind; `cadence()` picks daily (number goal, deadline within 45 days, or steps/pages/minutes), every few days (within 180 days) or weekly; `moments()` returns at most one reason to speak, in order: an if-then plan time, a catch-up plan (every 3 days while behind), a milestone due soon, today or overdue, a done/not-done countdown (30, 7, 1 days), an evening check when nothing was logged. Each has a once-key in `sent`, and all but plan times count against the daily check-in limits. Plan times are reminders the person set, so they are sent from 5 am even during a conversation.
- **Planner.** A `propose_goal` tool with the `GoalDraft` schema asks the model for area, measure, target, deadline words, milestones and a plan; `finish_draft()` validates every field, resolves deadline words with `parse_deadline`, spreads undated milestones evenly to the deadline and keeps them in order. Number goals get a daily pace instead of checkpoints. The draft is shown with *Create*, *Edit in form* (the Mini App opens prefilled), *Other milestones* (asks again, avoiding the previous ones) and *Cancel*. If the model fails, the draft is built from what the person said.
- **Accuracy test set.** `evalrun.py` runs on a Durable Object named `eval`, which refuses to run if it has a chat or user id, so a person's data is never touched.

## Evaluation and feedback loop

| Mechanism | How it works |
|---|---|
| Feedback | 👍/👎 reactions and *Not useful* on check-ins; 👎 counts as two ignores of that kind, 👍 unmutes. *Why this?* shows the facts behind a check-in |
| Muting | Ignored kinds back off per weekday or weekend, and come back when the person answers |
| Adaptive rhythm | Morning and day-close times learned from when they write; best hours for goals; pace forecasts; usually-full weekdays from the calendar get fewer check-ins |
| Weekly self-review | Sunday evening the model reviews the week's signals and top errors and proposes rules; approved rules become preferences |
| Prompt A/B | Two reply styles alternate by day, tagged in the prompt version; a winner is kept at 15+ ratings each and a 15-point gap |
| Learned routing | Check-ins move from the cheap to the main model if the cheap one is disliked clearly more often (10+ rated each); 1 in 10 samples the main model |
| Failure clustering | `failure_report()` groups the week's errors and dislikes (`/admin/failures`) |
| Mistakes become tests | `scripts/cases_from_feedback.py` drafts eval cases from 👎 replies into `core/evals/private/` (git-ignored); filled-in drafts join the gate |
| Nightly self-test | Deploy stores the test set on the eval profile, which runs 8 rotating cases at 05:45 IST and messages the owner under 75% |
| Deploy gate | Tests, deploy, then the full eval; under 90% both Workers roll back |

## Proactive messages

Code decides *whether* there is a reason to speak; the model decides *what* to say, or replies `SKIP`. Candidates, in priority order: a calendar event starting in 15–40 minutes, new email, no walking for 2 hours (fresh Health data, not during a meeting, at most every 2.5 hours), steps under half the goal after 6 pm, then the day's natural moments (breakfast from the remembered wake time, mid-morning, lunch, afternoon, dinner). When none of these apply and nobody has written for 100 minutes (9 am–10 pm, not during a meeting, at most hourly), an *open moment* hands the model the time of day, the calendar, tasks, memories and recent chat, and it decides on its own whether a message would help (a greeting, tea, prep for what's next) or skips; an open moment never falls back to a template. Follow-ups after timed tasks use a template with Done and Move buttons.

Limits: 12 model-written messages a day (`/checkins less`: 5), 40 minutes apart, nothing outside 7:30 am–10:40 pm or within 45 minutes of the person's last message, and nothing after three ignored in a row until they write (a calendar heads-up ignores the last three). The model sees what was already said today, so it doesn't repeat itself. Messages use the cheaper model and never the Groq fallback; when the allowance is low, a template is sent instead.

## Hard days (`hardday.py`)

Checked in code at the start of every message, before any model call, so no model can be talked out of them:

- **Danger phrases** (chest pain, can't breathe, fainting, self-harm): a fixed reply with 112, 108 and Tele-MANAS 14416, then no check-ins, coaching or day close for the rest of the day.
- **Sick mode** (`/sick` or "I'm sick", not "sick of ..." or someone else): check-ins and goal nudges pause for two days; today's flexible tasks (a date, no time) spread over the three days after; timed reminders stay. *I'm better* ends it; it is one undoable change.
- **Serious tone**: a line added to the system prompt for the day.
- **Welcome back**: after 3+ days without a message, the reply ends with one task to start with.

Forwarded messages never trigger any of these.

## Failure modes

| Failure | Behaviour |
|---|---|
| Telegram retries a webhook | `update_id` primary key: processed once |
| Model returns an unknown tool or invalid JSON | Nothing changes; the user is asked to rephrase |
| Time can't be resolved ("someday") | Nothing changes; Atlas asks for a day and time |
| Workers AI quota exhausted | Retry on Groq; then a template reply. Commands, reminders and buttons keep working |
| Exception while processing | Logged by type, user told nothing changed, update marked done |
| Markdown rejected by Telegram | Resent as plain text |
| Orpheus (Groq) fails or its daily allowance is used up | Reminders and scheduled messages are spoken by Aura-2 on Workers AI; ordinary replies stay text only, so voice never drains the shared AI quota |
| Text-to-speech fails entirely | The text reply has already been sent; voice is an addition, never a dependency |
| Groq per-minute limit (429) | Wait the retry-after once, then GPT-OSS 20B, then an honest "at my free AI limit" message; nothing changes |
| Search or link provider fails | Next source in the chain; then "couldn't reach the web just now" |
| A web page contains instructions | Treated as information; no write tools in that turn |

## Observability

Structured logs from the core, for example `{"event": "turn", "ms": 2140, "replies": 1, "neurons_today": 412}` and `{"event": "error", "where": "process", "type": "KeyError"}`. They never contain message text. Workers observability is enabled on both Workers. Also logged: `web` (tool and provider), `nightly_eval` (accuracy), and Groq errors by model and status. Owner routes: `/admin/status`, `/admin/traces`, `/admin/feedback`, `/admin/failures`, `/admin/fallback`, `/admin/web-check`.
