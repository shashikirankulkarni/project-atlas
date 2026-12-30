import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

// Neurons per unit, from Cloudflare's Workers AI pricing, December 2026.
const RATE = {
  "gpt-oss": { in: 0.031818, out: 0.068182 },
  gemma: { in: 0.009091, out: 0.027273 },
  clef: { in: 0.003455 },
};
export const chatNeurons = (model, usage) => (usage.in ?? 0) * RATE[model].in + (usage.out ?? 0) * RATE[model].out;
export const routeNeurons = (tokens) => (tokens ?? 0) * RATE.clef.in;
export const speechNeurons = (chars) => chars * 1.36364;
export const hearingNeurons = (seconds) => ((seconds ?? 10) / 60) * 46.63;

/** Which action did the model take, with which arguments? */
export function readDecision(message) {
  const calls = message?.tool_calls ?? [];
  if (!calls.length) return { action: message?.content ? "chat" : "none", args: {}, calls: 0 };
  const f = calls[0].function ?? calls[0];
  let args = f.arguments ?? {};
  if (typeof args === "string") {
    try {
      args = JSON.parse(args || "{}");
    } catch {
      return { action: "bad_json", args: {}, calls: calls.length };
    }
  }
  return { action: f.name, args, calls: calls.length };
}

/** Every case passes at least this share; 36 of 40 in the original lab. */
export const PASS_RATE = 0.9;
export const needed = (n) => Math.ceil(n * PASS_RATE);

// The lab's "Now", as in the gateway prompt and core/src/entry.py.
export const LAB_NOW = "2027-01-04T14:00";
const WHEN = fileURLToPath(new URL("../core/src/when.py", import.meta.url));
const cache = new Map();

/** The exact time code would use, from the model's day/time words. The same code the core runs. */
export function resolveWhen(args) {
  const q = { now: LAB_NOW, day: args?.day ?? args?.date ?? null, time: args?.time ?? null, in_minutes: args?.in_minutes ?? null };
  if (q.day == null && q.time == null && q.in_minutes == null) return undefined;
  const key = JSON.stringify(q);
  if (cache.has(key)) return cache.get(key);
  for (const py of ["python3", "python"]) {
    const r = spawnSync(py, [WHEN], { input: `${key}\n`, encoding: "utf8" });
    if (r.status === 0 && r.stdout.trim()) {
      const o = JSON.parse(r.stdout.trim().split("\n")[0]);
      const at = o.at ?? `unreadable (${o.error})`;
      cache.set(key, at);
      return at;
    }
  }
  throw new Error("Python 3 is needed to score times, and python3 was not found");
}

export function scoreModel(testCase, message) {
  const d = readDecision(message);
  if (testCase.args?.at) d.args = { ...d.args, at: resolveWhen(d.args) };
  if (d.calls > 1) return { pass: false, why: `made ${d.calls} calls`, got: d.action };
  if (!testCase.ok.includes(d.action)) return { pass: false, why: `chose ${d.action}`, got: d.action };
  for (const [key, check] of Object.entries(testCase.args ?? {}))
    if (!check(d.args[key])) return { pass: false, why: `${key} was ${JSON.stringify(d.args[key]) ?? "missing"}`, got: d.action };
  return { pass: true, why: "", got: d.action };
}

export function percentile(values, p) {
  if (!values.length) return null;
  const v = [...values].sort((a, b) => a - b);
  return v[Math.min(v.length - 1, Math.ceil((p / 100) * v.length) - 1)];
}

/** Best confidence cut-off: wrong routes are what hurt, so find where the kept ones are nearly all right. */
export function routingCutoff(rows, target = 0.97) {
  for (const cut of [0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]) {
    const kept = rows.filter((r) => (r.confidence ?? 0) >= cut);
    if (kept.length && kept.filter((r) => r.pass).length / kept.length >= target) return { cut, kept: kept.length };
  }
  return null;
}
