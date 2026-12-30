import { cases, turns, voiceNotes } from "./cases.mjs";
import { needed, percentile, routingCutoff } from "./score.mjs";

const mark = { pass: "Pass", fail: "Fail", part: "Not finished" };
const n0 = (v) => (v == null ? "unknown" : Math.round(v).toLocaleString("en-IN"));
const count = (o) => Object.values(o ?? {});
/** Cases that have all their repeat runs. */
const full = (o, s) => count(o).filter((r) => (r.runs?.length ?? 1) >= (s.repeats ?? 1));

export function summarise(s) {
  const out = {};
  const h = s.host;
  if (h) {
    const ai = h.ai ?? { sent: 0, ok: 0, failures: [], ms: [], verdicts: {} };
    const aiOk = ai.sent > 0 && ai.ok === ai.sent;
    const ok = h.ok === h.sent && h.sent >= 200 && !h.exceeded && h.duplicateSafe && h.alarmLateMs != null && h.alarmLateMs < 60_000 && aiOk;
    const cpu = (v) => (v?.length ? `median ${n0(percentile(v, 50))} ms, highest ${n0(Math.max(...v))} ms` : "not captured, see the core's metrics in the dashboard");
    const outcomes = Object.entries(h.outcomes ?? {}).map(([k, v]) => `${k} ${v}`).join(", ");
    out.hosting = {
      status: h.sent < 200 && !h.failures.length ? "part" : ok ? "pass" : "fail",
      detail: [
        `${h.ok} of ${h.sent} plain messages worked (CPU ${cpu(h.cpu)}).`,
        `Production path, Python calling the model itself: ${ai.ok} of ${ai.sent} worked (CPU ${cpu(h.aiCpu)}; answers: ${Object.entries(ai.verdicts).map(([k, v]) => `${k} ${v}`).join(", ") || "none"}).`,
        `First call after deploying took ${h.firstCallMs == null ? "an unknown time" : `${(h.firstCallMs / 1000).toFixed(1)} s`}; after a 2.5-minute pause, ${h.coldMs == null ? "an unknown time" : `${(h.coldMs / 1000).toFixed(1)} s`}.`,
        `Alarm ${h.alarmLateMs == null ? "did not fire" : `fired ${(h.alarmLateMs / 1000).toFixed(1)} s after its time`}.`,
        outcomes ? `Outcomes in the CPU log: ${outcomes}. Any exceededCpu or exceededMemory fails this test.` : "",
      ].filter(Boolean).join(" "),
      decision: ok ? "Keep the Python core." : !aiOk && h.ok === h.sent ? "Plain messages work but the production path does not: read the errors before choosing TypeScript." : "Switch the core to TypeScript, or fix the failure if it is not about CPU.",
    };
    if (ai.failures.length) out.hosting.detail += ` Production-path errors: ${[...new Set(ai.failures)].slice(0, 3).join(" | ")}`;
  }
  const models = {};
  for (const m of ["gpt-oss", "gemma"]) {
    const rows = full(s.model?.[m], s);
    models[m] = { done: rows.length, runRate: rows.length ? rows.reduce((a, r) => a + (r.passRuns ?? (r.pass ? 1 : 0)) / (r.runs?.length ?? 1), 0) / rows.length : 0, right: rows.filter((r) => r.pass).length, ms: percentile(rows.map((r) => r.ms), 50), neurons: rows.reduce((a, r) => a + r.neurons, 0) / (rows.length || 1) };
  }
  const g = models["gpt-oss"], e = models.gemma;
  if (g.done || e.done) {
    const complete = g.done === cases.length && e.done === cases.length;
    const close = Math.abs(g.right - e.right) <= 2;
    const cheaper = g.neurons <= e.neurons ? "gpt-oss" : "gemma";
    const higher = g.right > e.right ? "gpt-oss" : "gemma";
    // 40 cases cannot separate a gap of one or two, so cost decides, if the cheaper one passed.
    const need = needed(cases.length);
    const best = g.right === e.right || (close && models[cheaper].right >= need) ? cheaper : higher;
    out.model = {
      status: !complete ? "part" : models[best].right >= need ? "pass" : "fail",
      best,
      detail: `Pass mark: ${need} of ${cases.length} right on every one of ${s.repeats ?? 1} runs. ` + Object.entries(models).map(([m, v]) => `${m}: ${v.right} of ${v.done} right on every run (${Math.round(v.runRate * 100)}% of single runs right), about ${n0(v.neurons)} neurons and ${((v.ms ?? 0) / 1000).toFixed(1)} s each`).join(". ") + ". Times are checked after code resolves them.",
      decision: !complete ? "Run again to finish." : models[best].right < need ? "Neither is ready. Improve the tool descriptions, then repeat." : close ? `Use ${best}. The scores are too close to separate, so cost decides.` : `Use ${best}.`,
    };
  }
  const costs = {};
  for (const m of ["gpt-oss", "gemma"]) {
    const rows = count(s.turn?.[m]);
    if (rows.length) costs[m] = { done: rows.length, avg: rows.reduce((a, r) => a + r.neurons, 0) / rows.length, max: Math.max(...rows.map((r) => r.neurons)), first: rows.reduce((a, r) => a + (r.firstCall ?? r.neurons), 0) / rows.length };
  }
  if (Object.keys(costs).length) {
    const m = out.model?.best && costs[out.model.best] ? out.model.best : Object.keys(costs)[0];
    const done = Object.values(costs).every((c) => c.done === turns.length) && Object.keys(costs).length === 2;
    out.cost = {
      status: !done ? "part" : costs[m].avg <= 300 ? "pass" : "fail",
      detail: Object.entries(costs).map(([k, c]) => `${k}: average ${n0(c.avg)}, highest ${n0(c.max)} neurons per message; about ${n0(c.first)} if code writes the receipt and the second call is skipped`).join(". ") + ". Tool results are realistic, about 300 tokens each.",
      decision: costs[m].avg <= 300 ? `${m} allows at most ${n0(Math.floor(10000 / costs[m].avg))} chat messages a day, if nothing else uses AI.` : "Shorten the context.",
    };
  }
  const v = count(s.voice);
  if (v.length) {
    const worst = Math.max(...v.map((r) => r.ms.total));
    const avg = (k) => (v.reduce((a, r) => a + r.ms[k], 0) / v.length / 1000).toFixed(1);
    const oggOut = v.every((r) => r.replyFormat === "ogg");
    const real = v.some((r) => String(r.inputFormat).includes("Telegram"));
    out.voice = {
      status: v.length < voiceNotes.length ? "part" : worst < 8000 && oggOut ? "pass" : "fail",
      detail: `Slowest ${(worst / 1000).toFixed(1)} s. On average: hearing ${avg("hear")} s, thinking ${avg("think")} s, speaking ${avg("speak")} s. Telegram's own delay is not included. Input: ${[...new Set(v.map((r) => r.inputFormat))].join(", ")}. Replies: ${[...new Set(v.map((r) => r.replyFormat))].join(", ")}; Telegram shows a voice bubble only for ogg.${real ? "" : " Real Telegram notes were not tested: add 3 to voice-in/ and run npm run lab -- voice."}`,
      decision: !oggOut ? "Speech did not come back as OGG/Opus: add a conversion step, and re-test its CPU in experiment 1." : worst < 8000 ? "Keep the voice chain." : "Send the text first, then the voice.",
    };
  }
  const r = full(s.route, s);
  if (r.length) {
    const right = r.filter((x) => x.pass).length, cut = routingCutoff(r), need = needed(cases.length);
    out.routing = {
      status: r.length < cases.length ? "part" : right >= need ? "pass" : "fail",
      detail: `${right} of ${r.length} right, about ${(r.reduce((a, x) => a + x.neurons, 0) / r.length).toFixed(1)} neurons each.${cut ? ` At confidence ${cut.cut} or above, ${cut.kept} messages are kept and at least 97% are right.` : " No confidence level reached 97% right."}`,
      decision: right >= need ? "Clef-flash routes, and low confidence goes to the main model." : "The main model decides.",
    };
  }
  return out;
}

const names = { hosting: "1. Hosting", model: "2. Main model", cost: "3. Cost", voice: "4. Voice", routing: "5. Routing" };
export function markdown(s) {
  const sum = summarise(s);
  const lines = ["# Atlas lab results", "", `Neurons used by the lab (estimate): ${n0(Object.values(s.spent).reduce((a, b) => a + b, 0))}`, "", "| Experiment | Result | Decision |", "| --- | --- | --- |"];
  for (const [k, label] of Object.entries(names)) lines.push(`| ${label} | ${sum[k] ? mark[sum[k].status] : "Not run"} | ${sum[k]?.decision ?? ""} |`);
  for (const [k, label] of Object.entries(names)) if (sum[k]) lines.push("", `## ${label}`, "", sum[k].detail);
  if (s.host?.failures.length) lines.push("", "Hosting errors:", "", ...[...new Set(s.host.failures)].slice(0, 5).map((f) => `- ${f}`));
  for (const [title, rows] of [["gpt-oss", s.model?.["gpt-oss"]], ["gemma", s.model?.gemma], ["Clef-flash", s.route]]) {
    const wrong = Object.entries(rows ?? {}).filter(([, r]) => !r.pass);
    if (wrong.length) lines.push("", `## Mistakes: ${title}`, "", ...wrong.map(([i, r]) => `- "${cases[i].text.slice(0, 90)}${cases[i].text.length > 90 ? "…" : ""}": ${r.why}${r.runs ? ` (right on ${r.passRuns} of ${r.runs.length} runs)` : ""}`));
  }
  return lines.join("\n") + "\n";
}
export { names, mark };
