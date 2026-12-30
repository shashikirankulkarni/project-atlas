import { createHmac, timingSafeEqual } from "node:crypto";
import APP_HTML from "./app.html";

export interface Env {
  PERSON: DurableObjectNamespace;
  WEBHOOK_SECRET: string; // Telegram sends it in x-telegram-bot-api-secret-token
  ADMIN_KEY: string; // for /admin/* only
  ALLOWED_IDS: string; // comma-separated Telegram user IDs
  PHONE_LINK_VERSION?: string; // raise to replace every phone link (Shortcuts) without touching ADMIN_KEY
}

const nothing = () => new Response("Not found", { status: 404 });
const ok = () => new Response("ok");

/** Constant-time compare; fails closed when the secret is not set. */
function same(given: string | null, wanted: string | undefined): boolean {
  if (!given || !wanted) return false;
  const a = Buffer.from(given), b = Buffer.from(wanted);
  return a.length === b.length && timingSafeEqual(a, b);
}

const person = (env: Env, id: string | number) => env.PERSON.get(env.PERSON.idFromName(`user-${id}`)) as any;
const allowed = (env: Env) => (env.ALLOWED_IDS ?? "").split(",").map((s) => s.trim()).filter(Boolean);

/** Private phone-link token (Shortcuts): HMAC of the person's ID with the admin key, so it needs no storage.
 *  Raising PHONE_LINK_VERSION gives everyone a new token and switches the old ones off. */
const planToken = (env: Env, id: string) => {
  const v = env.PHONE_LINK_VERSION ?? "1";
  return createHmac("sha256", env.ADMIN_KEY).update(v === "1" ? `plan:${id}` : `plan:v${v}:${id}`).digest("hex").slice(0, 40);
};

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);

    if (url.pathname === "/telegram" && request.method === "POST") {
      if (!same(request.headers.get("x-telegram-bot-api-secret-token"), env.WEBHOOK_SECRET)) return nothing();
      if (Number(request.headers.get("content-length") ?? 0) > 200_000) return ok();
      const update: any = await request.json().catch(() => null);
      if (!update || typeof update.update_id !== "number") return ok();
      const msg = update.message ?? update.callback_query?.message ?? update.message_reaction;
      const from = update.message?.from?.id ?? update.callback_query?.from?.id ?? update.message_reaction?.user?.id;
      // Only private chats with the allow-listed people. Everyone else is ignored silently.
      if (!from || msg?.chat?.type !== "private" || !allowed(env).includes(String(from))) return ok();
      // Hand over and answer Telegram at once; the person's object works in its alarm.
      await person(env, from).enqueue(JSON.stringify(update));
      return ok();
    }

    // The phone's own voice reads the plan (iPhone Shortcuts). The token is the only key; unknown tokens get 404.
    // Siri (iPhone Shortcuts) -> Atlas -> Siri. Same allow-list as Telegram: the token identifies an allowed person.
    const siri = url.pathname.match(/^\/ask\/([0-9a-f]{40})$/);
    if (siri && request.method === "POST" && env.ADMIN_KEY) {
      const id = allowed(env).find((uid) => same(siri[1], planToken(env, uid)));
      if (!id) return nothing();
      if (Number(request.headers.get("content-length") ?? 0) > 10_000) return nothing();
      const raw = await request.text();
      let text = raw;
      try { text = (JSON.parse(raw) as { text?: string }).text ?? ""; } catch { /* plain text body */ }
      return new Response(await person(env, id).ask(text), {
        headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
      });
    }

    // Context signals: Gmail and Calendar (the person's own Apps Script), steps and movement (iPhone Shortcut).
    const sig = url.pathname.match(/^\/signal\/([0-9a-f]{40})$/);
    if (sig && request.method === "POST" && env.ADMIN_KEY) {
      const id = allowed(env).find((uid) => same(sig[1], planToken(env, uid)));
      if (!id) return nothing();
      const body = await request.text();
      // (rate limits are enforced per person inside the Durable Object)
      if (body.length > 60_000) return Response.json({ error: "too large" }, { status: 413 });
      return new Response(await person(env, id).signal(body), { headers: { "content-type": "application/json" } });
    }

    const phone = url.pathname.match(/^\/(plan|now)\/([0-9a-f]{40})$/);
    if (phone && request.method === "GET" && env.ADMIN_KEY) {
      const id = allowed(env).find((uid) => same(phone[2], planToken(env, uid)));
      if (!id) return nothing();
      const p = person(env, id);
      return new Response(phone[1] === "plan" ? await p.plan_for_shortcut() : await p.checkin_for_shortcut(), {
        headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
      });
    }

    // Goals Mini App (opened from a Telegram button). The page is public; its data is not: every API call carries
    // Telegram's signed initData, which the person's own object verifies with the bot token.
    if (url.pathname === "/app/" && request.method === "GET") {
      return new Response(APP_HTML, {
        headers: {
          "content-type": "text/html; charset=utf-8",
          "cache-control": "no-cache",
          "x-content-type-options": "nosniff",
          "referrer-policy": "no-referrer",
          "content-security-policy": [
            "default-src 'none'",
            "script-src 'self' 'unsafe-inline' https://telegram.org",
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src https://fonts.gstatic.com",
            "img-src 'self' blob: data:",
            "media-src 'self' blob:",
            "connect-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors https://web.telegram.org https://*.telegram.org",
          ].join("; "),
        },
      });
    }
    if (url.pathname === "/app") return Response.redirect(`${url.origin}/app/${url.hash}`, 301);

    if (url.pathname === "/app/api" && request.method === "POST") {
      const init = request.headers.get("x-init-data") ?? "";
      // The user id is read here only to find the right object; the object checks the signature before anything else.
      let uid = "";
      try { uid = String(JSON.parse(new URLSearchParams(init).get("user") ?? "{}").id ?? ""); } catch { /* unsigned */ }
      if (!uid || !allowed(env).includes(uid)) return Response.json({ error: "Please open Goals from your Atlas chat.", auth: false }, { status: 401 });
      if (Number(request.headers.get("content-length") ?? 0) > 21_000_000) return Response.json({ error: "Files up to 15 MB, please." }, { status: 413 });
      const body = await request.text();
      if (body.length > 21_000_000) return Response.json({ error: "Files up to 15 MB, please." }, { status: 413 });
      return new Response(await person(env, uid).app(init, body), {
        headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
      });
    }

    // Photos and videos of a goal: signed links that expire, so they can sit in an <img> without a header.
    const m = url.pathname.match(/^\/app\/m\/(\d{1,15})\/([ps]:\d{1,9})\/(\d{1,9})\/(\d{10})\/([0-9a-f]{32})$/);
    if (m && request.method === "GET") {
      if (!allowed(env).includes(m[1])) return nothing();
      const out = JSON.parse(await person(env, m[1]).media(decodeURIComponent(m[2]), Number(m[3]), Number(m[4]), m[5]));
      if (!out.b64) return nothing();
      return new Response(Buffer.from(out.b64, "base64"), {
        headers: { "content-type": out.mime, "cache-control": "private, max-age=21600", "x-content-type-options": "nosniff" },
      });
    }

    if (url.pathname.startsWith("/admin/") && same(request.headers.get("x-admin-key"), env.ADMIN_KEY)) {
      const owner = allowed(env)[Number(url.searchParams.get("user") ?? 0)] ?? allowed(env)[0];
      if (!owner) return Response.json({ error: "ALLOWED_IDS is not set" }, { status: 400 });
      if (url.pathname === "/admin/setup" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).setup(`${url.origin}/telegram`, env.WEBHOOK_SECRET)));
      if (url.pathname === "/admin/fallback") return Response.json(JSON.parse(await person(env, owner).check_fallback()));
      if (url.pathname === "/admin/name" && request.method === "POST") {
        const { name } = (await request.json().catch(() => ({}))) as { name?: string };
        if (!name) return Response.json({ error: "name required" }, { status: 400 });
        return Response.json(JSON.parse(await person(env, owner).set_name(name)));
      }
      if (url.pathname === "/admin/refresh-name" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).refresh_name()));
      if (url.pathname === "/admin/voice-preview" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).preview_voice()));
      if (url.pathname === "/admin/links" && request.method === "POST") {
        const t = planToken(env, owner);
        return Response.json(JSON.parse(await person(env, owner).send_links(JSON.stringify([
          ["🗣 Siri (Atlas shortcut):", `${url.origin}/ask/${t}`],
          ["🔊 Check-ins:", `${url.origin}/now/${t}`],
          ["☀️ Morning plan:", `${url.origin}/plan/${t}`],
          ["🔗 Gmail, Calendar and Health:", `${url.origin}/signal/${t}`],
        ]))));
      }
      if (url.pathname === "/admin/health-shortcut" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).send_health_shortcut()));
      if (url.pathname === "/admin/siri-shortcut" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).send_siri_shortcut(`${url.origin}/ask/${planToken(env, owner)}`)));
      if (url.pathname === "/admin/checkin-shortcut" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).send_checkin_shortcut(`${url.origin}/now/${planToken(env, owner)}`)));
      if (url.pathname === "/admin/shortcut" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).send_shortcut(`${url.origin}/plan/${planToken(env, owner)}`)));
      if (url.pathname === "/admin/voice" && request.method === "POST")
        return Response.json(JSON.parse(await person(env, owner).set_voice(url.searchParams.get("voice") ?? "")));
      if ((url.pathname === "/admin/traces" || url.pathname === "/admin/feedback") && request.method === "GET")
        return Response.json(JSON.parse(await person(env, owner).ops(url.pathname.slice(7), Number(url.searchParams.get("limit") ?? 30))));
      if (url.pathname === "/admin/status") return Response.json(JSON.parse(await person(env, owner).status()));
      // Accuracy test set: its own Durable Object, so a person's data is never read or changed.
      if (url.pathname === "/admin/eval" && request.method === "POST") {
        const body = await request.text();
        if (body.length > 200_000) return Response.json({ error: "too large" }, { status: 413 });
        const evalProfile = env.PERSON.get(env.PERSON.idFromName("eval")) as any;
        return Response.json(JSON.parse(await evalProfile.run_eval(body)));
      }
      if (url.pathname === "/admin/evalset" && request.method === "POST") {
        const body = await request.text();
        if (body.length > 400_000) return Response.json({ error: "too large" }, { status: 413 });
        const evalProfile = env.PERSON.get(env.PERSON.idFromName("eval")) as any;
        return Response.json(JSON.parse(await evalProfile.store_evalset(JSON.stringify({ ...JSON.parse(body), owner }))));
      }
      if (url.pathname === "/admin/web-check" && request.method === "GET")
        return Response.json(JSON.parse(await person(env, owner).web_check(url.searchParams.get("model") ?? "", url.searchParams.get("tool") ?? "search")));
      if (url.pathname === "/admin/failures" && request.method === "GET")
        return Response.json(JSON.parse(await person(env, owner).ops("failures")));
    }

    return nothing();
  },
};
