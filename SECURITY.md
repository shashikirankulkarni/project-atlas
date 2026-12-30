# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's **Report a vulnerability** (Security → Advisories). Don't open a public issue. You can expect an acknowledgement within 7 days.

## Scope

- Webhook authentication and the user allow-list in the gateway
- Cross-user data access between Durable Objects
- Prompt injection that leads to an unintended state change
- Leakage of message content into logs
- Personal data sent to outside services (Groq, Tavily, Google): redaction before each call
- Server-side request forgery through `read_link` (local, private and credentialed addresses are refused)
- Instructions hidden in web pages, email or forwarded text (treated as information; no data changes after web text)

## Handling of secrets

Bot tokens, API keys (Groq, Gemini, Tavily) and webhook secrets are stored only as Cloudflare Worker secrets, sent only to their own service in request headers, and in a local, git-ignored configuration file. If a credential is exposed, follow the rotation steps in `app/RUNBOOK.md`.

Phone links (iPhone Shortcuts) act for the person they belong to and are treated as credentials. They are delivered only to that person's own Telegram chat, never logged in full, and can all be replaced at once by raising `PHONE_LINK_VERSION`.
