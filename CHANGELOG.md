# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.6.0] - Unreleased

### Added
- Internet: `read_link` (Gemini URL context, free tier) and `web_search` (Tavily, with Wikipedia plus Google News search as fallback; Google grounding supported but off, as it is paid-only for new keys), with a page-fetch fallback, an owner `/admin/web-check` diagnostic, redaction of personal details, a 50-a-day cap, a 6-hour cache, private-address blocking, and no data changes in a turn that read web text.
- Conversation memory: a rolling summary (cheap model, every 20 messages, kept 3 days) goes into each prompt, so long chats stay coherent beyond the last 6 messages.
- Chat search: a `search_chats` read tool over a 6-month archive with SQLite FTS5 full-text search, inside the person's own database (no external service, no AI cost); forwarded text is not archived.
- Prompt A/B testing: two reply-style variants alternate by day, tagged in the prompt version; the Sunday check promotes a winner at 15+ ratings each and a 15-point difference.
- Learned routing: check-ins go to the main model instead of the cheap one when the cheap model's messages are disliked clearly more often; one in ten samples the main model to keep both rated.
- Failure clustering: `failure_report()` groups the week's errors and dislikes; `/admin/failures` route; the weekly self-review sees the top errors.
- Life chapters: hours of calendar events per day (8 weeks) find usually-full weekdays, which get fewer check-ins.
- Relationship memory: close people not mentioned for 2+ weeks are flagged to the check-in writer.
- Goal evolution: a finished personal goal gets a follow-up two days later about what comes next.
- Mistakes become tests: `scripts/cases_from_feedback.py` drafts eval cases from 👎 replies into `core/evals/private/` (gitignored, never published); filled-in drafts join the deploy gate and the self-test.
- Nightly self-test: deploy stores the test set on the eval profile, which runs 8 rotating cases at 05:45 IST and messages the owner when accuracy is under 75%.
- Hard days, decided by code before any model runs: danger phrases (chest pain, can't breathe, self-harm) get a fixed reply pointing to 112, 108 and Tele-MANAS 14416, and Atlas stays quiet for the day; "I'm sick" or `/sick` pauses check-ins and goal nudges for two days and spreads today's flexible tasks over the days after (timed reminders still come), with *I'm better* and *Undo*; "Atlas, be serious" turns humour off for the day.
- Repeating tasks: weekly, monthly or yearly (birthdays, bills, renewals), with an optional heads-up days before; finishing one moves it to its next date, and one left 3 days past its date rolls on by itself.
- Live signals from outside, checked by code and judged by the model: rain about to start in the person's city (Open-Meteo, `/weather <city>`), the day's weather in the morning plan, earthquakes near them or very large anywhere (USGS), and major top news (Google News India, screened by keywords, then the model says it or skips; at most 3 a day). Free, key-less feeds; only the chosen city's coordinates leave Atlas.
- Personal good night, also as a voice note: 45 minutes before the person's bedtime when Atlas knows it (else 10:40 pm), the model writes it from the day's facts (what was finished, the first thing tomorrow); open tasks keep their *Move all to tomorrow* button; a short "Rest well" on sick days.
- *I'm okay* button and `/okay` after an emergency reply end the quiet day (false alarms).
- Life threads: when the person mentions something a caring friend would ask about later (someone unwell, an interview, an exam, a promise to someone), the model books a follow-up (`follow_up` tool) and Atlas asks at the right time, in its own words; important events also get a prep nudge the evening before. Undoable; never from forwarded text.
- Care circle: "I'm feeling low" gets a warm reply, a suggestion to talk to the people they've named (from memory), and a *Let my partner know* button that sends the partner a gentle note through the Household, only on tap; after 3 low days in a week it mentions Tele-MANAS 14416.
- Situation brain: the open moment now reasons across calendar, tasks, overdue items, goals, weather, mood and life threads to find the one thing worth saying (a clash, a gap, a risk, a person, a kindness), or stays silent.
- Adaptive rhythm: a kind of check-in left unanswered 3 times in a row pauses for a week; answered kinds keep coming.
- Bills from email: an amount and a due date in labelled mail are found by code, and a *Remind* button adds the payment with a heads-up 2 days before.
- Air quality (Open-Meteo, free): in the morning plan when it isn't good, and an alert when it turns unhealthy (US AQI above 150), connected to their plans.
- Travel mode: a flight or train booking in labelled mail (flight number or PNR, plus the date) books a prep follow-up the evening before and a "How was the trip?" the day after.
- Pattern coach: the same task moved off the same weekday 3 times in 6 weeks gets a suggestion for a better regular day.
- Preference learning: what the person says about how Atlas should behave or what their words mean (`set_preference`: quiet times, news, meanings, style) is kept visibly under `/memories`, undoable, enforced in code where possible (quiet times move the morning plan and cap the good night; news off stops the feed) and given to the model otherwise. Only from their own messages.
- Fact refresh: a changeable fact older than 90 days is checked with *Still true / It changed*, at most once a week.
- Learned timing: breakfast, lunch and dinner check-ins move to when the person is actually around (after 5 days of history).
- Adaptive rhythm now learns weekdays and weekends separately.
- Realistic plans: an if-then goal plan kept less than 60% of the time over 4 weeks gets an offer to resize it.
- Best hours and goal pace ("at this pace, done about 11 Apr, 11 days late") feed the situation brain.
- Location: a location shared in Telegram (one-off or live) drives weather, air and nearby alerts; only the latest point is kept, rounded to about 1 km.
- Feedback that teaches: 👎 on a check-in counts as two ignores of that kind, 👍 clears them and lifts a pause; model-written proactive messages carry *Why this?* (the facts behind it) and *Not useful*.
- Weekly self-review (Sunday evening): the model reviews its own week (sent, liked, disliked, ignored, corrected) and proposes up to 3 rules for itself; each is applied only after the person taps ✅, and shows under `/memories`.
- Monthly check (first Sunday): *Too many / About right / Too few* adjusts how often Atlas checks in.
- Goals: delete a goal from chat ("delete my reading goal", with a confirm and Undo); a shared goal is removed after the partner approves, from chat or the Goals app.
- Personal news: headlines that touch the person's own goals and interests pass the screen too, and the model says why it matters to them.
- Welcome back: after 3 or more quiet days, Atlas starts again with one task and lets the rest wait.
- Dates such as "15 March", "Mar 3rd" or "12 Feb" are understood (the next time that date comes).

### Changed
- Gmail: only mail that the person's own Gmail filters label *Atlas* is read (was: the Primary inbox).

### Fixed
- Workers AI refusal (Cloudflare error 4006) locked Atlas on the backup model for the rest of the day, so check-ins fell back to templates and voice notes failed. A refusal now pauses Workers AI for 30 minutes, then tries again; Atlas's own usage count is no longer overwritten, and the full error text is logged (`where: workers_ai`, `where: whisper`).
- Voice notes: a failed speech-to-text call replied "Something went wrong on my side"; it now says plainly that listening is paused (or failed) and asks to type instead, and no call is made while paused.
- The spoken morning plan read only tasks and said "Nothing is planned today" over a calendar event; it now reads today's events first.
- Mail alerts showed raw HTML entities (`&#39;`) and invisible preview padding (U+034F, zero-width characters), cut mid-word. Mail text is cleaned when stored, and the fallback alert is a tidy list of sender and subject.
- Feedback that mentioned the calendar ("ideally it should tell what's on the calendar") got the plan layout; the plan shortcut now answers questions only.
- Weather: "how's the weather" with no saved place went to web search and could answer for another country. Weather questions about where the person is are answered from the weather feed, or Atlas asks for a location or `/weather <city>`; the prompt's weather and search rules no longer conflict.
- Memory: a one-off fact ("yes, it's upma") was saved as a favourite, and "remove that" stored the value "removed". The prompt separates lasting facts from today's, and since the live model still saved it, code now saves a favourite or preference only when the person's own words say so; `save_memory` with "forget" forgets the fact, with Undo.
- Prompt rules for "what's my name" (the user's name), partner questions Atlas can't see (awake, where), late-night questions (honest, caring) and why-questions about Atlas itself (say not sure, never invent).
- Release: `deploy.py --only` gates on named cases (a smoke gate, same automatic rollback) for a day when the full set cannot run.
- Eval: memory changes (`memory`, `forgot`), seeded memories per case and reply checks (`reply_has`, `reply_not`); seven new cases from the 31 Dec chat review (61 in total).
- Multi-part messages: a completeness check asks the model once more for only the missing parts when a message looks like several requests but fewer actions came back (repeats are dropped); a question next to an action is answered; a lookup next to an action ("add milk and check mail from the bank") is answered from code; up to 6 actions per message, and Atlas says so when there were more. Three new multi-part eval cases (54 in total).
- `/delete_me` and `/export` now include life threads, preferences and the chat archive.
- Privacy: when the smaller Groq model took over mid-turn, its next step skipped the personal-data redaction; every Groq call is now redacted and routed through the same retry.
- Mail questions on the backup model list the matching mail from code (no second model call), which fits Groq's per-minute allowance.
- Backup model refusals: Groq's free tier limits tokens per minute, so quick messages failed with "I couldn't think". Atlas now waits what Groq asks (up to 15 s) and retries, then uses the smaller GPT-OSS 20B (its own limits), and says plainly when both are busy.
- The model could invent weather for a place; it now gets where the person is and the real weather and air in every turn, with a rule never to make up facts it wasn't given.
- "Delete goal" was confirmed in text instead of with the tool; the model now calls `remove_goal` at once, which confirms (or asks the partner) itself.
- A check-in held back while the person was chatting, or by the 40-minute gap, was retried up to 46 minutes later and could miss its window (dinner was skipped); it now retries the minute the hold ends, and a meal moment that falls during a conversation is asked inside the reply, once.
- Undo of a change that both removed and added a reminder could fail when the new reminder reused the old id; undo now removes before it restores.

## [0.5.0] - 2026-12-30

### Added
- Goal agent: progress from chat ("ran 5 km", "put 20k into savings", "booked my IELTS") updates the right goal or ticks the right milestone, with Undo; unclear goals or steps are asked with buttons, amounts are never guessed, and forwarded messages never move goals.
- Goal coach: pace against the deadline, check-in cadence from the goal's type and deadline (or the person's choice), goal-gradient wording, a Goals section in the morning plan, an evening check with one-tap amounts, milestone reminders, a Sunday review.
- Catch-up plans when a goal falls behind: the new daily amount, with *Keep going*, *+2 weeks* and *Lower the target* buttons.
- If-then plans: days and a time to work on a goal ("Mon, Wed, Fri at 07:00"); Atlas reminds at that time, even while the person is chatting.
- Smart goal setup: "set goal" in chat produces a complete draft (area, measure, target, deadline, milestones with dates, plan, check-ins) to *Create*, *Edit in form*, get *Other milestones* or cancel; the form's *Suggest milestones* uses the same planner.
- Accuracy test set for the goal agent (43 cases: logs, units, Hinglish, milestones, multi-part, future tense, sarcasm, other people, forwarded, ask-don't-guess) on a separate eval profile, and a release script that deploys, runs it on the live model and rolls back under 90%.

### Fixed
- Unit names in any spelling ("mins", "hrs", "kms") convert to the goal's unit.
- The planner's tool schema kept field names called `title` out (they were stripped as metadata), which a strict provider rejects; on the Groq fallback, smart setup returned only what was typed. A test now checks every required field is defined.
- *Suggest milestones* keeps the measure chosen in the form; money shows in whole rupees and days ahead or behind in whole days; *Other milestones* shows only for milestone goals.

## [0.4.0] - 2026-12-30

### Added
- Goals Mini App in Telegram: dashboard, goal detail, progress log, four-step setup, sent-for-approval and goal-achieved screens.
- Goal details: why, area (custom areas with their own icon), deadline, measure (number, milestones, done/not done), links, photos and videos, monthly progress and activity.
- "set goal" offers the form or a chat setup; goals from chat keep their deadline, why and milestones.
- Signed `initData` verification, signed expiring media links and a strict Content-Security-Policy for the app.

## [0.3.0] - 2026-12-30

### Added
- Optional spoken morning plan (`/voice on`), with six Orpheus voices to choose from (`/voice pick`); Aura-2 on Workers AI is the backup.
- `/name` to choose what Atlas calls each person; the shared display name stays in sync.

### Changed
- AI usage is counted account-wide through the Household, so the model fallback applies to both people together.

## [0.2.0] - 2026-12-30

### Added
- Memory with typed slots, replacement by key, Undo and `/memories` with Forget buttons.
- Guards against memory poisoning: behaviour rules are refused, and forwarded text never becomes memory.
- Household Durable Object: shared goals approved by both partners, pooled contributions, one overall % per person.
- `/delete_me` hands shared goals over to the remaining partner.

### Changed
- Re-registering the webhook no longer drops pending updates.

## [0.1.0] - 2026-12-30

### Added
- Telegram gateway with webhook secret verification, user allow-list and private-chat restriction.
- Per-user Python Durable Object with an idempotent inbox and alarm-driven processing.
- Agent with seven validated tools, code-written receipts and Undo.
- Deterministic date resolution, including Hinglish expressions and ambiguous hours.
- Reminders, 7:30 am plan, 10:40 pm day close, postpone counter.
- Voice notes via Whisper.
- Quota-aware model fallback: GPT-OSS 120B, Gemma 4, Groq, then commands only.
- `/export`, weekly backup and `/delete_me`.
- Architecture lab with five experiments, and CI on every push.
