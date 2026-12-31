# Atlas operations guide

All commands run from `app/`. Local configuration is kept in `.app.json` (file mode 600, excluded from version control). It holds the gateway URL, the webhook secret and the admin key, and must never be shared.

## Components

| Component | Worker | Purpose |
|---|---|---|
| Gateway | `atlas-gateway` (TypeScript, public) | Validates Telegram webhooks, enforces the user allow-list, forwards updates |
| Core | `atlas-core` (Python, private) | One SQLite-backed Durable Object per user: inbox, agent loop, reminders, schedules |

### Secrets

| Worker | Secret | Set by |
|---|---|---|
| atlas-core | `TELEGRAM_TOKEN` | Owner, in the Cloudflare dashboard |
| atlas-core | `GROQ_API_KEY` (optional fallback model) | Owner, in the Cloudflare dashboard |
| atlas-gateway | `WEBHOOK_SECRET`, `ADMIN_KEY` | Generated locally, written with `wrangler secret put` |
| atlas-gateway | `ALLOWED_IDS` (comma-separated Telegram user IDs) | `wrangler secret put` |

## Gmail (labelled mail only)

Atlas reads only mail carrying the Gmail label *Atlas*. In Gmail: create the label, then filters that apply it (bank, electricity board, insurer, airline). After changing `integrations/google/atlas.gs`, paste it into the Apps Script project again and Save; the 15-minute trigger keeps running.

## Web search and link reading

- Search: Tavily (free plan, 1,000 searches a month, no card), secret `TAVILY_API_KEY` on `atlas-core` (`pbpaste | npx wrangler secret put TAVILY_API_KEY` from `app/core`, then redeploy); on any Tavily failure, Wikipedia plus Google News.
- Links: Gemini URL context on `gemini-3.5-flash-lite` (free tier). Search: Tavily (above), with Wikipedia plus Google News as the fallback. Checked 31 Dec 2026 with a new free key: Grounding with Google Search is paid-only on every model and 2.5 Flash-Lite is closed to new keys (`/admin/web-check?model=...&tool=search|link` shows Google's answer). `GOOGLE_SEARCH_ON_FREE_TIER` in `websearch.py` switches Google search on if the plan ever allows it. Secret `GEMINI_API_KEY` on `atlas-core` (create a free key in Google AI Studio; set it with `cd app/core && npx wrangler secret put GEMINI_API_KEY`). The key goes in a request header, never in a URL.
- Without the key, or when Google refuses: Wikipedia search plus Google News search, written up by the chat model; links are fetched directly (public http(s) only; local and private addresses refused).
- Free tier note: Google may use free-tier requests to improve its products. Atlas sends only the search words (personal details redacted) or the link and question, never memories, tasks or chat history.
- Limits: 50 lookups per person per day; identical lookups within 6 hours come from a cache. Web text is marked untrusted and a turn that read web text cannot change the person's data.
- To switch provider (Tavily, Brave), change `websearch.py` and `_web_fetch` only.

## Deployment

Preferred: the release with the accuracy gate (tests, deploy both, setup, goal eval on the live model, automatic rollback under 90%). One full eval uses about 3,300 neurons, a third of the daily allowance:

```
python3 -I scripts/deploy.py            # from app/
python3 -I scripts/eval_goals.py --only run-basic,ms-cv   # a few cases, after a prompt change
```

By hand, run the tests first, then deploy the core, then the gateway:

```
cd core && python3 -m unittest discover -s tests
PATH="$PWD/../node_modules/.bin:$PATH" uv run pywrangler deploy
cd .. && node_modules/.bin/wrangler deploy -c gateway/wrangler.jsonc
```

After the first deployment, register the webhook:

```
node -e 'const c=require("./.app.json");fetch(c.url+"/admin/setup",{method:"POST",headers:{"x-admin-key":c.admin}}).then(r=>r.text()).then(console.log)'
```

Expected response: `{"webhook":true,"bot":"<bot username>"}`.

## Monitoring

- Status: `GET /admin/status` with the `x-admin-key` header. Returns open tasks, goals, today's AI usage and pending updates.
- Fallback check: `GET /admin/fallback` makes one Groq request and reports whether the key works.
- Per person: add `?user=<index in ALLOWED_IDS>` (0 = first) to any admin route. Status also reports the voice, whether voice is on, and whether today's Orpheus allowance is used up.
- Failures: `GET /admin/failures` groups the week's errors and dislikes. `GET /admin/web-check?model=<gemini model>&tool=search|link` shows Google's answer for the key.
- Self-test: the eval profile runs 8 rotating cases at 05:45 IST and messages the owner under 75%. Deploy refreshes its test set.
- Feedback to tests: `python3 -I scripts/cases_from_feedback.py` drafts cases from 👎 replies into `core/evals/private/` (never committed); replace each `"expect": "TODO"` to activate it.
- Logs: `node_modules/.bin/wrangler tail atlas-core`. Logs contain event types, timings and usage counts only, never message text.

## Credential rotation

### Telegram bot token

Rotate immediately if the token is exposed anywhere: chat, screenshot, commit or log.

1. In @BotFather, run `/revoke` and select the bot. The old token stops working at once.
2. Update `TELEGRAM_TOKEN` on `atlas-core` in the Cloudflare dashboard and deploy.
3. Rotate the webhook secret and re-register the webhook:
   ```
   node -e 'const c=require("crypto"),fs=require("fs"),p="./.app.json",a=require(p);a.webhook=c.randomBytes(32).toString("hex");fs.writeFileSync(p,JSON.stringify(a),{mode:0o600})'
   node -e "process.stdout.write(require('./.app.json').webhook)" | node_modules/.bin/wrangler secret put WEBHOOK_SECRET -c gateway/wrangler.jsonc
   node -e 'const c=require("./.app.json");fetch(c.url+"/admin/setup",{method:"POST",headers:{"x-admin-key":c.admin}}).then(r=>r.text()).then(console.log)'
   ```
4. Verify by sending `/today` to the bot.

### Groq API key

Delete the key in the Groq console, create a new one, update `GROQ_API_KEY` on `atlas-core` and deploy.

### Gemini and Tavily keys

Delete the key in Google AI Studio (key "atlas", Default Gemini Project) or the Tavily dashboard (key "atlas"), create a new one, copy it, then from `app/core` run `pbpaste | npx wrangler secret put GEMINI_API_KEY` (or `TAVILY_API_KEY`), clear the clipboard and deploy. Keep billing off on both.

### Phone links (iPhone Shortcuts)

Raise `PHONE_LINK_VERSION` in `gateway/wrangler.jsonc` (for example from `"1"` to `"2"`), deploy the gateway, then send each person their new links (they re-paste them into their Shortcuts). The value lives in the config file so a later deploy cannot bring old links back.

```bash
node_modules/.bin/wrangler deploy -c gateway/wrangler.jsonc
node -e 'const c=require("./.app.json");fetch(c.url+"/admin/links?user=0",{method:"POST",headers:{"x-admin-key":c.admin}}).then(r=>r.text()).then(console.log)'
```

Rotating the admin key also replaces every phone link.

### Admin key or webhook secret

Generate a new value as in step 3 above (use `admin` and `ADMIN_KEY` for the admin key), then re-register the webhook.

## Adding a user

1. Obtain the person's informed consent. Their data is stored in the account owner's Cloudflare account, and the account owner can technically access it.
2. Add their Telegram user ID to `ALLOWED_IDS` (comma-separated).

Each user is given a separate Durable Object automatically. No user can read another user's data.

## Data handling

- `/export` sends the user a JSON file with everything stored about them. A backup is also sent automatically every Sunday morning.
- `/delete_me` permanently deletes the user's data after an explicit confirmation.
- To decommission the service entirely, run `wrangler delete` for both Workers, then `/deletebot` in @BotFather.

## Capacity and cost

The service runs on Cloudflare's Workers Free plan, with no payment method on the account.

- Workers AI allows 10,000 neurons a day, reset at 00:00 UTC.
- Atlas switches to Gemma 4 at 80% of that allowance. At 95% it switches to GPT-OSS on Groq's free tier (about 100 requests a day; per-minute token limits, then GPT-OSS 20B). After that, only commands and buttons work until the reset.
- Tavily: 1,000 searches a month (resets on the 1st). Gemini free tier: link reading. Atlas caps web lookups at 50 per person a day.
- Free-plan limits fail closed with an error, so the service can't incur charges.
