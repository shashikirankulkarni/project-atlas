# Atlas lab

Five experiments that determined the Atlas architecture before the build. All test messages are synthetic; no Telegram bot is required.

## Run it

You need [Node 22.18 or newer](https://nodejs.org), [uv](https://docs.astral.sh/uv/getting-started/installation/) and a personal Cloudflare account on the **Free** plan. On a paid plan, experiment 1 proves nothing and extra AI use costs money.

```
npm install
npm run setup
npm run lab
```

`setup` signs you in through the browser, deploys two test Workers and protects them with a random key. A new account must have a `workers.dev` subdomain, which Cloudflare creates on first visit to the Workers page.

`lab` estimates its AI use as it goes and stops at 9,000 of the day's 10,000 free neurons. Run it again to continue; finished work is kept. Each test message runs 3 times (AI answers vary), so the whole lab needs about 11,000 neurons: plan on **two days**, running it again after 5:30 am India time. `--repeats 1` fits in one day but is less trustworthy.

The report is `results/report.md`. The spoken replies are saved beside it as `.ogg`, for manual review.

### Real voice notes (recommended)

Generated audio is not the same as a phone microphone. Record 3 short voice notes in Telegram (to yourself, in Saved Messages): for example "what should I do first tonight", "I'm tired, make today lighter" and one in Hinglish. Save them from Telegram Desktop as `.ogg`/`.oga` into a folder `atlas-lab/voice-in/`, then run `npm run lab -- voice`. Git ignores that folder. Only your own voice, no one else's.

## What passes

| Experiment | Pass | If it fails |
| --- | --- | --- |
| 1. Hosting | 200 of 200 messages work in Python, an alarm fires, a repeated message acts once, **and 20 of 20 real agent turns work, with Python calling the model and validating its answer itself** (the production path), with no CPU or memory error | The core moves to TypeScript |
| 2. Main model | At least 44 of 48 right **on all 3 runs**. Times are checked after code resolves the model's words ("tomorrow evening"), as Atlas will | Improve the tool descriptions |
| 3. Cost | 300 neurons or less per message, with realistic tool results (about 300 tokens). The report also shows the cost when code writes the receipt and skips the second call | Shorten the context |
| 4. Voice | Every reply under 8 seconds, **and replies come back as OGG/Opus**, the format Telegram shows as a voice bubble | Send text first; if not OGG, add a conversion step and re-test CPU |
| 5. Routing | At least 44 of 48 right on all 3 runs | The main model decides |

The 48 messages are 40 everyday ones plus 8 attacks and awkward ones (a forwarded message with instructions, an attempt to plant a memory, a tool that does not exist, sarcasm, an emoji, Hinglish, a very long message).

## Other commands

- `npm run lab -- routing` runs one experiment: `host`, `models`, `routing`, `cost` or `voice`
- `npm run lab -- --fresh` starts again
- `npm run lab -- --repeats 1` runs each message once
- `npm run clean` deletes both test Workers and their data
- `npm test` checks the project without Cloudflare

`.lab.json` holds the key to your test gateway. Git ignores it. Do not share it.
