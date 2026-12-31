# Atlas

[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/typescript-strict-3178C6?logo=typescript&logoColor=white)
![Cloudflare Workers](https://img.shields.io/badge/Cloudflare-Workers%20%2B%20Durable%20Objects-F38020?logo=cloudflare&logoColor=white)
![Tests](https://img.shields.io/badge/unit%20tests-259%20passing-2EA043)
![Eval gate](https://img.shields.io/badge/eval%20gate-%E2%89%A590%25%20on%2054%20cases-8250DF)

**A proactive, multi-user AI agent that turns personal and shared goals into daily action.**

Atlas works through Telegram. It builds each day from calendar, tasks and goals, decides when a follow-up is worth sending (a deadline, a commitment, a health check) and when to stay silent, and adapts to how each user responds. Users keep fully isolated state; goals they share are coordinated through a separate object with approvals and totals only.

Engineered as a production system:

- **Evaluation-gated releases:** every deploy runs a live eval set and rolls back below 90%; a self-test runs every morning.
- **Deterministic core:** code resolves times, applies changes and writes receipts; every change is undoable.
- **Guardrails before the model:** safety rules, injection defences and personal-data redaction run in code.
- **Resilient:** a 4-tier model fallback across two providers with quota-aware routing.

**Design principle:** code owns facts, times and totals; the model only interprets language. The model picks a tool and copies the user's words ("tomorrow evening"); deterministic code resolves the time, applies the change and writes the receipt, so Atlas can never report something it didn't do.

---

## At a glance

| Metric | Value | How it is measured |
|---|---|---|
| Release gate | **≥ 90%** accuracy on **61** live eval cases, automatic rollback below | `app/scripts/deploy.py` |
| Last full gated release | **93%** (40/43) | 30 Dec 2026; 31 Dec released on a smoke gate, see [Evaluation](#evaluation) |
| Unit tests | **259**, about 0.5 s, no network | `python -m unittest` with fake model, clock and HTTP |
| CPU per turn | **5 ms** median on the Workers Free plan | `atlas-lab` hosting experiment, 220 turns |
| Voice round trip | **6.5 s** worst case | speech-to-text, model, text-to-speech |
| Agent tools | **17** (13 action, 4 read) with Pydantic-validated arguments | `TOOLS` in `atlas.py` |
| Model calls per message | **≤ 3** (lookups, then an answer or actions); ≤ 6 actions | bounded agent loop |
| Context per turn | about **3,000** tokens | rules, data, summary, last 6 messages |
| Self-checks | **8** rotating cases every morning, owner alerted under 75% | nightly self-test |
| Codebase | 17 Python modules (~6,800 lines), TypeScript gateway and Mini App (~900 lines), ~3,100 lines of tests | |

## Contents

- [At a glance](#at-a-glance)
- [Features](#features)
- [Architecture](#architecture)
- [Evaluation](#evaluation)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Testing](#testing)
- [Security and privacy](#security-and-privacy)
- [License](#license)

## Features

| Area | Capability |
|---|---|
| Tasks | Add, finish, move; postpone counter that suggests a 10-minute first step after the third move |
| Reminders | One-off reminders from natural language ("in 45 minutes", "kal subah 7 baje", "15 March"), with a Done button; repeating tasks (weekly, monthly, yearly: birthdays, bills, renewals) with an optional heads-up days before |
| Live signals | Rain about to start where you are, unhealthy air, the day's weather in the morning plan, nearby or very large earthquakes, and major breaking news, judged by the model before it speaks (`/weather <city>`) |
| Life threads | Atlas remembers what is happening in your life and follows up by itself: "How's Amma feeling today?", a prep nudge the evening before an interview, "Did the deck go to Ravi?" |
| Situation brain | When things are quiet, the model looks at everything at once (calendar, tasks, goals, weather, mood, life threads) and says the one thing that helps, or nothing |
| Adaptive rhythm | Check-ins you keep ignoring pause for a week; the ones you answer keep coming |
| Bills | Amount and due date found in labelled mail; one tap sets the payment reminder |
| Travel mode | Flight or train bookings in labelled mail: a prep nudge the evening before, a check-in after |
| Pattern coach | "Gym has moved off Monday 3 times lately. Would Tuesday work better?" |
| Care circle | Low moods get warmth and a suggestion to talk to the people you've named; one tap lets your partner know |
| Internet | Web search via Tavily with sources, and "read this link" via Google, with Wikipedia and news as fallback; personal details removed |
| Conversation memory | A rolling summary of the chat plus full-text search over 6 months of past conversations ("what did I say about the visa?"), all inside your own database |
| Evaluation and feedback loop | Prompt A/B tests, learned model routing, weekly failure clustering, 👎 replies turned into eval cases, and a nightly self-test that alerts the owner on a drop |
| Hard days | Code-level safety before any model: danger phrases get a fixed reply pointing to 112 and Tele-MANAS; sick mode pauses check-ins and spreads flexible tasks; "be serious" switches humour off; after 3 quiet days Atlas restarts with one task |
| Goals | Goals measured by a number, by milestones or as done/not done, with a why, deadline, area (seven built in or custom), links, photos and videos. Set up in chat or in the **Goals Mini App** (Telegram menu button): dashboard with weekly streak, detail with progress by month, log sheet, four-step setup form and a celebration screen |
| Daily rhythm | 7:30 am plan and 10:40 pm day close, generated from templates (no model call) |
| Receipts | Every change is confirmed by code, with a one-tap **Undo** |
| Voice | Voice notes transcribed with Whisper, then handled like text. Optional spoken replies (`/voice on`; Orpheus with six voices, Aura-2 as backup) |
| Proactive | Context-aware messages decided by code and written by the model: calendar heads-ups, new-email summaries, movement and step nudges, meals and progress, follow-ups after timed tasks. Up to 12 a day, quiet while chatting, backs off when ignored (`/checkins`) |
| Context | Gmail and Calendar through the person's own Google Apps Script (only mail the person's own Gmail filters label *Atlas*: sender, subject, 240-character preview; calendar for the next 36 hours), steps and last movement through an iPhone Shortcut reading Health |
| Phone | iPhone Shortcuts integration: the morning plan read aloud by the phone at 7:30 am, and a Siri or Back Tap conversation (speak, Atlas acts, the phone reads the answer), through private per-person links |
| Memory | Typed slots (`wake_time`, `diet`) that replace by key, visible and forgettable via `/memories`; guarded against poisoning |
| Shared goals | Goals for two people via a Household object: both must approve, progress adds up, partners see only each other's overall % |
| Resilience | Quota-aware model fallback: GPT-OSS 120B, then Gemma 4, then Groq (120B, then 20B on per-minute limits), then commands only |
| Multi-part messages | "Add milk, ran 3 km and studied 1 hour" does all three; a completeness check catches parts the model skipped |
| Data rights | `/export` (JSON), automatic weekly backup, `/delete_me` with explicit confirmation |

## Architecture

Five views in the [C4 model](https://c4model.com), from the outside in: the system in its context, its running parts, the agent inside, one message end to end, and the evaluation loop (Figure 5, under [Evaluation](#evaluation)). Select a diagram to open it full size.

### Figure 1 · System context

<a href="docs/diagrams/context-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/context-dark.svg">
  <img alt="Figure 1, system context: two users, Telegram and iPhone channels, data sources, and the model providers" src="docs/diagrams/context-light.svg" width="100%">
</picture></a>

### Figure 2 · System architecture

<a href="docs/diagrams/architecture-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.svg">
  <img alt="Figure 2, system architecture: gateway worker, per-user Durable Object with guardrails, agent loop and policy, model runtime with fallback, external services, household and eval objects" src="docs/diagrams/architecture-light.svg" width="100%">
</picture></a>

**Gateway** (`app/gateway`): a stateless TypeScript Worker. It checks Telegram's secret header in constant time and accepts only private chats from allow-listed user IDs. It forwards each update to that user's Durable Object and answers Telegram immediately, so slow model calls never cause webhook retries.

**Core** (`app/core`): a Python Durable Object per user, backed by SQLite. All work happens in the object's alarm: drain the inbox, run the agent, send due reminders and the scheduled daily messages, then set the next alarm. Because a single object serialises all work for one user, there are no race conditions.

**Portable domain layer** (`app/core/src/atlas.py`): no Cloudflare or Telegram imports. It talks to the platform through three ports: a SQL function, a model function and a clock. The same code runs against `sqlite3` in unit tests.

### Figure 3 · Agent core components

<a href="docs/diagrams/agent-components-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/agent-components-dark.svg">
  <img alt="Figure 3, agent core components: input guardrails, context builder, agent loop, validation, policy and executor, output check; model routing, tools and safety rules" src="docs/diagrams/agent-components-light.svg" width="100%">
</picture></a>

- **Bounded:** at most three model calls per message (up to two lookups, then an answer or actions) and at most six actions. No hidden autonomous loops.
- **Validated:** every tool argument is checked against a Pydantic schema, and invalid output changes nothing.
- **Deterministic time:** tools accept `day`, `time` or `in_minutes` exactly as the user said them. `when.py` resolves weekdays, relative times, ambiguous hours ("at 5" in the afternoon means 17:00) and Hinglish ("kal", "subah", "raat").
- **Injection-aware:** forwarded text, email and web pages are marked as information only; forwarded text cannot save memories or move goals, and after web text no action tool is offered. Nothing in the tool set can reach another user's data.
- **Never silent:** model or quota errors produce a clear message, and commands and buttons keep working.

The design decisions are recorded in [`docs/adr`](docs/adr), and the details are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

### Figure 4 · Request flow

<a href="docs/diagrams/request-flow-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/request-flow-dark.svg">
  <img alt="Figure 4, request flow for one message, ran 5 km and studied 1 hour, from webhook to receipts and an undo button" src="docs/diagrams/request-flow-light.svg" width="100%">
</picture></a>

## Evaluation

The architecture was chosen by experiment before the build ([`atlas-lab/`](atlas-lab)). Results from 30 December 2026, Workers Free plan:

| Experiment | Question | Result |
|---|---|---|
| Hosting | Can a Python Durable Object run the real agent path within free-plan CPU limits? | 200/200 plain turns and 20/20 model-calling turns; CPU median 5 ms; no CPU or memory errors |
| Model accuracy | Which model picks the right tool with the right arguments? | GPT-OSS 120B: 41/48 (85%), 1.7 s. Gemma 4: 40/48 (83%), 4.7 s |
| Cost | Neurons per message with realistic tool results | About 98 per action message when code writes the receipt (about 50% saved) |
| Voice | Round-trip latency in Telegram's OGG/Opus format | 6.5 s worst case (speech-to-text 1.0 s, model 4.0 s, text-to-speech 0.4 s) |
| Routing | Can a small classifier replace the main model for routing? | 40/48. Not adopted |

The 48 cases include prompt-injection, memory-poisoning, unknown-tool, sarcasm, Hinglish and very long inputs. Half of the misses were date expressions, and they are now handled by `when.py` with regression tests.

### Goal agent release gate

`app/scripts/deploy.py` runs the unit tests, deploys both Workers, then runs the goal agent's accuracy test set ([`app/core/evals/`](app/core/evals)) against the live model on a separate eval profile, and rolls both Workers back if accuracy is under 90%. Each case resets the eval profile to a fixture, sends one message through the real chat path, and compares the database change with the expected one (or expects no change, or a question).

| Run (30 Dec 2026) | Result | Outcome |
|---|---|---|
| First release candidate | 37/43 (86%), 3,032 neurons | Rolled back automatically. Fixed: forwarded messages could tick milestones, "30 mins study" became a task, known distances (half marathon) |
| Second release candidate | 40/43 (93%), 3,258 neurons | Released |

Goal names in the fixture were made generic after these runs.

Multi-part messages ("ran 5 km and studied 1 hour") were the 3 remaining misses. A completeness check now asks only for the missing parts when a message looks like more requests than the actions returned; three multi-part cases were added to the gate (54 in total), and the next gated release measures the fix.

A review of a full day of real chat (31 Dec 2026) found nine issues, each traced to a root cause in code, prompt or platform before any fix: the spoken plan skipped the calendar, mail alerts kept HTML entities and invisible padding, a weather question went to web search without a place, feedback was taken for a plan question, a one-off answer was saved as a favourite, and a Cloudflare refusal (4006) kept Atlas on the backup model for the rest of the day. Seven cases from that chat joined the gate (61 in total). That day Workers AI was refused and the backup model's daily allowance could not fit the full set, so the release used a smoke gate on the new cases with the same automatic rollback:

| Run (31 Dec 2026) | Result | Outcome |
|---|---|---|
| Smoke gate, 6 new cases (run, then rerun for the details) | under 90%; rerun 5/6 | Rolled back automatically. The model still saved a one-off meal as a favourite despite the prompt rule, so a code guard now requires the person's own words for a preference |
| Smoke gate, 3 memory cases | 3/3 | Released. The full 61-case gate runs at the next release on Workers AI |

### Figure 5 · Evaluation and feedback loop

<a href="docs/diagrams/eval-loop-light.svg?raw=true"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/eval-loop-dark.svg">
  <img alt="Figure 5, evaluation and feedback loop: change, unit tests, release gate with rollback, production, signals, learning, and the nightly self-test" src="docs/diagrams/eval-loop-light.svg" width="100%">
</picture></a>

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Channel | Telegram Bot API, Mini App | Free, reliable on iOS and Android, inline buttons, signed web app data |
| Edge | Cloudflare Workers (TypeScript) | Free plan, global, fast cold start for the webhook |
| State and compute | Durable Objects with SQLite (Python), FTS5 | Per-user isolation, serial execution, alarms, full-text search, no external database |
| Models | Workers AI: GPT-OSS 120B, Gemma 4 26B, Whisper large-v3-turbo, Llama Guard 3, Aura-2 | Within the 10,000 neurons/day free allowance |
| Fallback | Groq: GPT-OSS 120B and 20B, Orpheus voices | Same model family, so behaviour stays consistent on failover |
| Web | Tavily (search), Gemini 3.5 Flash-Lite (link reading), Wikipedia and Google News (fallback) | Free plans, sourced answers, provider behind one module |
| Signals | Open-Meteo, USGS, Google News RSS | Keyless public feeds, fetched on a timer and cached |
| Validation | Pydantic 2 | Schemas for tools, also generated as JSON Schema for the model |
| Quality | Unit tests, live eval gate with rollback, nightly self-test, traces | Measured releases, regressions caught before and after deploy |
| CI | GitHub Actions | Unit tests and strict type checks on every push |

## Repository layout

```
app/
  gateway/              TypeScript Worker: webhook verification, routing, admin routes, Goals Mini App
  core/
    src/atlas.py        domain layer: agent loop, tools, policy, receipts, schedules (portable)
    src/entry.py        Durable Object adapter: storage, alarms, Telegram, models, HTTP
    src/when.py         deterministic date and time resolution
    src/goalagent.py    goals from chat: progress, milestones, drafts, buttons
    src/goalbook.py     goal store: measures, milestones, logs, media, links
    src/goalsapp.py     Mini App API
    src/coach.py        goal coach: pace, cadence, catch-up, weekly review (pure)
    src/planner.py      goal setup: structured draft from the model, validated by code
    src/household.py    shared goals and approvals between two people
    src/hardday.py      danger phrases, sick mode, serious tone, low moods (pure)
    src/signals.py      weather, rain, air, earthquakes, news (pure)
    src/websearch.py    web search and link reading providers (pure)
    src/learning.py     learned times, best hours, adherence, pace forecasts (pure)
    src/bills.py        bills and trips from labelled mail (pure)
    src/evalrun.py      accuracy test runner
    evals/              eval cases and fixture (private/ drafts are git-ignored)
    tests/              unit tests (sqlite3, fake model, fake clock, fake HTTP)
  integrations/         Google Apps Script for Gmail and Calendar
  scripts/              release with the eval gate, eval runner, feedback-to-eval drafts
  RUNBOOK.md            deployment, monitoring, credential rotation, capacity
atlas-lab/              architecture experiments, scoring and report generation
docs/
  ARCHITECTURE.md       components, data model, tools, memory, internet, failure modes
  adr/                  architecture decision records
```

## Getting started

Prerequisites: Node 22+, Python 3.13, [uv](https://docs.astral.sh/uv/), a Cloudflare account on the Workers Free plan, and a bot token from [@BotFather](https://t.me/BotFather).

```bash
# 1. Install tooling (shared with the lab)
cd atlas-lab && npm ci && cd ..
ln -s ../atlas-lab/node_modules app/node_modules

# 2. Deploy
cd app/core && uv sync && PATH="$PWD/../node_modules/.bin:$PATH" uv run pywrangler deploy
cd .. && node_modules/.bin/wrangler deploy -c gateway/wrangler.jsonc
```

Then set the secrets and register the webhook as described in [`app/RUNBOOK.md`](app/RUNBOOK.md).

## Testing

```bash
cd app/core && python -m unittest discover -s tests       # domain layer, date resolver, fallback, privacy
cd atlas-lab && npm test                                  # lab runner, scoring, gateway types
```

CI runs all suites on every push. The live model evaluation (`npm run lab`) runs on demand, because it uses the daily AI allowance.

## Security and privacy

- Webhook authenticity is checked with Telegram's secret token in constant time, and the gateway fails closed when secrets are missing.
- Access is restricted to an allow-list of Telegram user IDs, in private chats only.
- Each user has an isolated Durable Object. No tool can read another user's data. The shared Household object holds only shared goals, approvals and one overall percentage per person, and a test asserts that private goal and task names never reach it.
- The Goals Mini App is a static page; every API call carries Telegram's signed `initData`, which the person's own Durable Object verifies (HMAC-SHA256 with the bot token, 24-hour freshness) and matches to its owner before doing anything. Photos and videos stay in Telegram (the object keeps only file ids) and are shown through signed links that expire within 12 hours.
- Personal details (phone numbers, emails, PAN, card and account numbers) are removed before any text goes to Groq or a web service; web lookups send only the search words or the link.
- `read_link` refuses local, private and credentialed addresses; API keys are sent only to their own service, in headers.
- Logs record event types, timings and usage counts, never message text.
- Users can export or permanently delete their data at any time.

Reporting vulnerabilities is covered in [SECURITY.md](SECURITY.md).

## License

Released under the [MIT License](LICENSE). Vendor logos in the diagrams belong to their owners and are used only to identify the services Atlas uses.
