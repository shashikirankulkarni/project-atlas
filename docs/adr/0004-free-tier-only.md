# ADR 0004: Operate within free tiers, with no payment method

- Status: accepted
- Date: 2026-12-30

## Decision

Cloudflare Workers Free, Groq Free, Tavily's free plan (search) and the Gemini API free tier (link reading) only. There is no payment method on any account, so limits fail closed with errors instead of incurring charges.

## Consequences

- A hard ceiling of 10,000 neurons a day on Workers AI. This is handled by metering, a cheaper model at 80% and a Groq fallback at 95%, and model-free reminders and commands.
- Models that need a paid billing method on Workers AI are out of scope.
- Google search is out of scope (Gemini grounding is paid-only for new keys; the Custom Search JSON API is closed to new customers). Tavily provides search instead.
- On free tiers some providers may use requests to improve their products, so only redacted search words or a link and question are sent, never memories, tasks or chat history.
