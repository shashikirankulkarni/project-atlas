import { timingSafeEqual } from "node:crypto";
import { ACTIONS, SYSTEM, TOOLS, fullContext, toolResult } from "./prompt.ts";

export interface Env {
  AI: { run(model: string, input: unknown, options?: unknown): Promise<any> };
  PERSON: DurableObjectNamespace;
  LAB_KEY: string;
}

const CHAT = {
  "gpt-oss": { id: "@cf/openai/gpt-oss-120b", extra: { reasoning_effort: "medium" } },
  gemma: { id: "@cf/google/gemma-4-26b-a4b-it", extra: { chat_template_kwargs: { enable_thinking: true } } },
} as const;
type ChatName = keyof typeof CHAT;

function authorised(request: Request, key: string | undefined): boolean {
  if (!key) return false; // fail closed until the secret is set
  const given = Buffer.from(request.headers.get("x-lab-key") ?? "");
  const wanted = Buffer.from(key);
  return given.length === wanted.length && timingSafeEqual(given, wanted);
}

async function chat(env: Env, name: ChatName, messages: unknown[], tools = true) {
  const { id, extra } = CHAT[name];
  const started = Date.now();
  const out = await env.AI.run(id, {
    messages,
    max_completion_tokens: 1500,
    ...(tools ? { tools: TOOLS, tool_choice: "auto" } : {}),
    ...extra,
  });
  const choice = out?.choices?.[0];
  return {
    ms: Date.now() - started,
    message: choice?.message ?? null,
    finish: choice?.finish_reason ?? null,
    usage: { in: out?.usage?.prompt_tokens ?? null, out: out?.usage?.completion_tokens ?? null },
  };
}

// Telegram voice notes are OGG/Opus both ways: they arrive as .oga, and sendVoice needs
// OGG/Opus to show a voice bubble (an MP3 arrives as a music file instead).
const FORMATS = {
  ogg: { encoding: "opus", container: "ogg" },
  mp3: { encoding: "mp3" },
} as const;
type Format = keyof typeof FORMATS;

async function speak(env: Env, text: string, format: Format = "ogg"): Promise<ArrayBuffer> {
  const res: Response = await env.AI.run("@cf/deepgram/aura-1", { text, ...FORMATS[format] }, { returnRawResponse: true });
  if (!res.ok) throw new Error(`Speech (${format}) failed with status ${res.status}: ${(await res.text()).slice(0, 200)}`);
  return res.arrayBuffer();
}

/** OGG files start with "OggS"; MP3 with an ID3 tag or a frame sync. */
function sniff(buf: ArrayBuffer): string {
  const b = new Uint8Array(buf.slice(0, 4));
  if (String.fromCharCode(...b) === "OggS") return "ogg";
  if (String.fromCharCode(...b.slice(0, 3)) === "ID3" || (b[0] === 0xff && (b[1] & 0xe0) === 0xe0)) return "mp3";
  return "unknown";
}

const person = (env: Env, name: string) => env.PERSON.get(env.PERSON.idFromName(`lab-${name}`)) as any;

const routes: Record<string, (env: Env, body: any) => Promise<unknown>> = {
  // 1. Hosting
  "/host": async (env, b) => JSON.parse(await person(env, b.person).message(JSON.stringify(b.event))),
  "/alarm/set": async (env, b) => JSON.parse(await person(env, "alarm").set_test_alarm(b.delayMs)),
  "/alarm/get": async (env) => JSON.parse(await person(env, "alarm").alarm_result()),
  "/wipe": async (env, b) => ({ done: await person(env, b.person).wipe() }),
  // 1b. The production path: the Python object calls Workers AI itself and handles the answer
  "/host/ai": async (env, b) =>
    JSON.parse(await person(env, "ai").agent_turn(JSON.stringify({ text: b.text, model: CHAT[b.model as ChatName].id, extra: CHAT[b.model as ChatName].extra }))),

  // 2. Main model: one message, one decision
  "/model": async (env, b) =>
    chat(env, b.model, [
      { role: "system", content: SYSTEM },
      { role: "user", content: b.text },
    ]),

  // 3. Cost: a full agent turn, with full context and a tool result
  "/turn": async (env, b) => {
    const messages: any[] = [
      { role: "system", content: `${SYSTEM}\n\n${fullContext()}` },
      { role: "user", content: b.text },
    ];
    const steps = [await chat(env, b.model, messages)];
    const calls = steps[0].message?.tool_calls ?? [];
    if (calls.length) {
      messages.push({ role: "assistant", content: steps[0].message.content ?? "", tool_calls: calls });
      for (const c of calls) messages.push({ role: "tool", tool_call_id: c.id, content: toolResult(c.function?.name ?? c.name) });
      steps.push(await chat(env, b.model, messages));
    }
    return { steps };
  },

  // 4. Voice: make a voice note once, then time hearing, thinking and speaking
  "/voice/note": async (env, b) => {
    const audio = await speak(env, b.text, b.format ?? "ogg");
    return { audio: Buffer.from(audio).toString("base64"), format: sniff(audio) };
  },
  "/voice/reply": async (env, b) => {
    const t0 = Date.now();
    const heard = await env.AI.run("@cf/openai/whisper-large-v3-turbo", { audio: b.audio, language: "en" });
    const t1 = Date.now();
    const answer = await chat(
      env,
      b.model,
      [
        { role: "system", content: `${SYSTEM}\n\n${fullContext()}\n\nThis is a spoken reply: at most 30 words, no lists.` },
        { role: "user", content: String(heard.text ?? "") },
      ],
      false,
    );
    const text = String(answer.message?.content ?? "").slice(0, 200);
    if (!text) throw new Error("The model returned no text to speak");
    const t2 = Date.now();
    const audio = await speak(env, text, b.format ?? "ogg");
    const t3 = Date.now();
    return {
      heard: heard.text,
      text,
      replyFormat: sniff(audio),
      usage: answer.usage,
      audioSeconds: heard.transcription_info?.duration ?? null,
      ms: { hear: t1 - t0, think: t2 - t1, speak: t3 - t2, total: t3 - t0 },
      audio: Buffer.from(audio).toString("base64"),
    };
  },

  // 5. Routing
  "/route": async (env, b) => {
    const started = Date.now();
    const out = await env.AI.run("@cf/cloudflare/clef-flash", {
      model: "clef-flash",
      state: b.text,
      questions: {
        action: {
          type: "choice",
          instructions: "The user sent this message to a personal assistant. Which single action should the assistant take?",
          criteria: ACTIONS,
        },
      },
    });
    const a = out?.answers?.action;
    return { ms: Date.now() - started, choice: a?.choice ?? null, confidence: a?.confidence ?? null, usage: out?.usage ?? null };
  },
};

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    if (!authorised(request, env.LAB_KEY)) return new Response("Not found", { status: 404 });
    const route = routes[new URL(request.url).pathname];
    if (request.method !== "POST" || !route) return new Response("Not found", { status: 404 });
    try {
      return Response.json(await route(env, await request.json()));
    } catch (e) {
      return Response.json({ error: e instanceof Error ? e.message : String(e) }, { status: 502 });
    }
  },
};
