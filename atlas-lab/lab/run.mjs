import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { aiTurns, cases, turns, voiceNotes } from "./cases.mjs";
import { markdown, mark, names, summarise } from "./report.mjs";
import { chatNeurons, hearingNeurons, routeNeurons, scoreModel, speechNeurons } from "./score.mjs";
import { root, start, stop } from "./shell.mjs";
import { jsonSplitter } from "./tail.mjs";

const { values: flags, positionals } = parseArgs({ allowPositionals: true, options: { fresh: { type: "boolean" }, quick: { type: "boolean" }, repeats: { type: "string" } } });
// Each case runs several times, because the same model can answer the same message differently.
const REPEATS = Math.max(1, Number(flags.repeats ?? 3));
const all = ["host", "models", "routing", "cost", "voice"];
const chosen = positionals.length ? positionals : all;
for (const c of chosen) if (!all.includes(c)) stop(`Unknown experiment "${c}". Choose from: ${all.join(", ")}`);

const configPath = process.env.ATLAS_LAB_CONFIG ?? join(root, ".lab.json");
if (!existsSync(configPath)) stop("Run npm run setup first.");
const { url, key } = JSON.parse(readFileSync(configPath, "utf8"));
const dir = process.env.ATLAS_LAB_RESULTS ?? join(root, "results");
mkdirSync(dir, { recursive: true });
const statePath = join(dir, "state.json");
const state = !flags.fresh && existsSync(statePath) ? JSON.parse(readFileSync(statePath, "utf8")) : { spent: {} };
state.repeats = REPEATS;
if (flags.fresh && existsSync(statePath)) {
  const old = JSON.parse(readFileSync(statePath, "utf8"));
  state.spent = old.spent; // starting over does not give today's neurons back
}

const DAILY = 9000; // of Cloudflare's free 10,000
const today = () => new Date().toISOString().slice(0, 10);
const sleep = (ms) => new Promise((r) => setTimeout(r, flags.quick ? Math.min(ms, 50) : ms));

function save() {
  writeFileSync(`${statePath}.tmp`, JSON.stringify(state, null, 1));
  renameSync(`${statePath}.tmp`, statePath);
  writeFileSync(join(dir, "report.md"), markdown(state));
}
function spend(n) {
  state.spent[today()] = (state.spent[today()] ?? 0) + n;
}
class Pause extends Error {}
function room(n) {
  if ((state.spent[today()] ?? 0) + n > DAILY)
    throw new Pause("Stopped before your free AI quota runs out. Run npm run lab again after 5:30 am India time. Finished work is kept.");
}
async function call(path, body = {}) {
  let res;
  try {
    res = await fetch(url + path, { method: "POST", headers: { "x-lab-key": key, "content-type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(120_000) });
  } catch (e) {
    throw new Error(`No answer from the gateway (${e.cause?.code ?? e.name})`);
  }
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { /* an error page */ }
  if (res.ok && data) return data;
  throw new Error(data?.error ?? `Status ${res.status}: ${text.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").slice(0, 160)}`);
}
/** One retry, then give up on that item. Three lost items in a row means something is broken. */
let lostInARow = 0;
async function attempt(label, fn) {
  let last;
  for (let i = 0; i < 2; i++) {
    try {
      const r = await fn();
      lostInARow = 0;
      return r;
    } catch (e) {
      last = e;
      if (/neuron|4006|daily free/i.test(e.message)) throw new Pause("Cloudflare says today's free AI quota is used up. Run npm run lab again after 5:30 am India time.");
      await sleep(3000);
    }
  }
  console.log(`   skipped ${label}: ${last.message}`);
  if (++lostInARow >= 3) throw new Error(`Three failures in a row. Last one: ${last.message}`);
  return null;
}

async function host() {
  const h = { sent: 0, ok: 0, failures: [], cpu: [], aiCpu: [], exceeded: 0, outcomes: {}, wall: [], firstCallMs: null, coldMs: null, duplicateSafe: false, alarmLateMs: null, ai: { sent: 0, ok: 0, failures: [], ms: [], verdicts: {} } };
  let phase = "plain";
  const tail = process.env.ATLAS_LAB_NO_TAIL ? null : start("npx", ["wrangler", "tail", "atlas-lab-core", "--format", "json"], { stdio: ["ignore", "pipe", "ignore"] });
  tail?.stdout.on("data", jsonSplitter((e) => {
    if (typeof e.cpuTime === "number") (phase === "ai" ? h.aiCpu : h.cpu).push(e.cpuTime);
    if (e.outcome) h.outcomes[e.outcome] = (h.outcomes[e.outcome] ?? 0) + 1;
    if (e.outcome === "exceededCpu" || e.outcome === "exceededMemory") h.exceeded++;
  }));
  tail?.on("error", () => {});
  try {
    await sleep(8000); // let the CPU log connect
    const runId = Date.now().toString(36);
    const send = async (i, person = "main") => {
      const t = Date.now();
      const r = await call("/host", { person, event: { id: `${runId}-${i}`, person: "boss", text: `Test message ${i}: buy vegetables` } });
      return { ...r, ms: Date.now() - t };
    };
    try {
      // The first call after a deploy is the closest thing to a true cold start.
      h.firstCallMs = (await send("check")).ms;
    } catch (e) {
      h.sent = 1;
      h.failures.push(e.message);
      state.host = h;
      save();
      throw new Error(`The Python core did not answer: ${e.message}\n   Send results/report.md to Claude before running the rest.`);
    }
    await call("/alarm/set", { delayMs: 5000 });
    for (let i = 0; i < 200; i++) {
      h.sent++;
      try {
        const r = await send(i);
        if (r.receipt?.startsWith("Added:") && r.context_chars > 5000) h.ok++;
        else h.failures.push(`Unexpected answer: ${JSON.stringify(r).slice(0, 120)}`);
        h.wall.push(r.ms);
      } catch (e) {
        h.failures.push(e.message);
      }
      if ((i + 1) % 50 === 0) console.log(`   ${i + 1} of 200 messages, ${h.failures.length} failed`);
    }
    h.duplicateSafe = (await send(0)).duplicate === true;

    // The production path: Python calls Workers AI and validates the answer itself.
    // Gemma is used because this measures our CPU, not the model's quality, and it is cheapest.
    await sleep(5000);
    phase = "ai";
    for (const text of aiTurns) {
      room(60);
      h.ai.sent++;
      try {
        const r = await call("/host/ai", { model: "gemma", text });
        spend(chatNeurons("gemma", r.usage ?? {}));
        h.ai.ok++;
        h.ai.ms.push(r.total_ms);
        h.ai.verdicts[r.verdict] = (h.ai.verdicts[r.verdict] ?? 0) + 1;
      } catch (e) {
        if (e instanceof Pause) throw e;
        h.ai.failures.push(e.message);
      }
    }
    console.log(`   Python agent path: ${h.ai.ok} of ${h.ai.sent} worked`);
    await sleep(5000);
    phase = "plain";
    const [alarm] = await call("/alarm/get");
    if (alarm?.fired_ms) h.alarmLateMs = alarm.fired_ms - alarm.due_ms;
    console.log("   waiting 2.5 minutes to test waking from sleep");
    await sleep(150_000);
    h.coldMs = (await send("after-pause")).ms;
    await sleep(5000); // last CPU logs
    for (const p of ["main", "alarm", "ai"]) await call("/wipe", { person: p }).catch(() => {});
  } finally {
    tail?.kill();
  }
  state.host = h;
  save();
}

async function models() {
  state.model ??= {};
  for (const m of ["gpt-oss", "gemma"]) {
    const rows = (state.model[m] ??= {});
    for (const [i, c] of cases.entries()) {
      const row = (rows[i] ??= { runs: [] });
      while (row.runs.length < REPEATS) {
        room(150);
        const r = await attempt(`"${c.text.slice(0, 60)}"`, () => call("/model", { model: m, text: c.text }));
        if (!r) break;
        const neurons = chatNeurons(m, r.usage);
        spend(neurons);
        row.runs.push({ ...scoreModel(c, r.message), ms: r.ms, neurons, finish: r.finish });
        Object.assign(row, rollUp(row.runs));
        save();
      }
    }
    const v = Object.values(rows).filter((r) => r.runs.length >= REPEATS);
    console.log(`   ${m}: ${v.filter((r) => r.pass).length} of ${v.length} right on all ${REPEATS} runs`);
  }
}

async function routing() {
  const rows = (state.route ??= {});
  for (const [i, c] of cases.entries()) {
    const row = (rows[i] ??= { runs: [] });
    while (row.runs.length < REPEATS) {
      room(10);
      const r = await attempt(`"${c.text.slice(0, 60)}"`, async () => {
        const x = await call("/route", { text: c.text });
        if (!x.choice) throw new Error("Clef-flash gave no choice");
        return x;
      });
      if (!r) break;
      const neurons = routeNeurons(r.usage?.prompt_tokens ?? r.usage?.input_tokens ?? 900);
      spend(neurons);
      const pass = c.ok.includes(r.choice);
      row.runs.push({ pass, why: pass ? "" : `chose ${r.choice} at confidence ${r.confidence}`, confidence: r.confidence, ms: r.ms, neurons });
      Object.assign(row, rollUp(row.runs), { confidence: Math.min(...row.runs.map((x) => x.confidence ?? 0)) });
      save();
    }
  }
  const v = Object.values(rows).filter((r) => r.runs.length >= REPEATS);
  console.log(`   Clef-flash: ${v.filter((r) => r.pass).length} of ${v.length} right on all ${REPEATS} runs`);
}

async function cost() {
  state.turn ??= {};
  for (const m of ["gpt-oss", "gemma"]) {
    const rows = (state.turn[m] ??= {});
    for (const [i, text] of turns.entries()) {
      if (rows[i]) continue;
      room(500);
      const r = await attempt(`"${text}"`, () => call("/turn", { model: m, text }));
      if (!r) continue;
      const neurons = r.steps.reduce((a, s) => a + chatNeurons(m, s.usage), 0);
      spend(neurons);
      // firstCall: the cost if code writes the receipt itself and skips the second model call
      rows[i] = { neurons, firstCall: chatNeurons(m, r.steps[0].usage), calls: r.steps.length, usage: r.steps.map((s) => s.usage) };
      save();
    }
    const v = Object.values(rows);
    if (v.length) console.log(`   ${m}: about ${Math.round(v.reduce((a, r) => a + r.neurons, 0) / v.length)} neurons per message`);
  }
}

/** Real Telegram voice notes (.oga/.ogg) in atlas-lab/voice-in/ are used first; see the README. */
function realNotes() {
  const folder = join(root, "voice-in");
  if (!existsSync(folder)) return [];
  return readdirSync(folder).filter((f) => /\.(oga|ogg|opus)$/i.test(f)).sort().slice(0, 3).map((f) => ({ name: f, audio: readFileSync(join(folder, f)).toString("base64") }));
}

async function voice() {
  const model = summarise(state).model?.best ?? "gpt-oss";
  const rows = (state.voice ??= {});
  const real = realNotes();
  const items = real.length ? real.map((n) => ({ label: n.name, real: n })) : voiceNotes.map((text) => ({ label: text, text }));
  for (const [i, item] of items.entries()) {
    if (rows[i]) continue;
    room(600);
    let audio = item.real?.audio, inputFormat = item.real ? "ogg (recorded in Telegram)" : null;
    if (!audio) {
      // A generated note in Telegram's own format, OGG/Opus
      const note = await attempt("voice note", () => call("/voice/note", { text: item.text, format: "ogg" }));
      if (!note) continue;
      spend(speechNeurons(item.text.length));
      audio = note.audio;
      inputFormat = `${note.format} (generated)`;
    }
    const r = await attempt(`"${item.label}"`, () => call("/voice/reply", { model, audio, format: "ogg" }));
    if (!r) continue;
    spend(chatNeurons(model, r.usage) + speechNeurons(r.text.length) + hearingNeurons(r.audioSeconds));
    writeFileSync(join(dir, `voice-reply-${i + 1}.${r.replyFormat === "mp3" ? "mp3" : "ogg"}`), Buffer.from(r.audio, "base64"));
    rows[i] = { model, asked: item.text ?? item.label, heard: r.heard, reply: r.text, ms: r.ms, inputFormat, replyFormat: r.replyFormat };
    console.log(`   reply ${i + 1} in ${(r.ms.total / 1000).toFixed(1)} s`);
    save();
  }
}

function rollUp(runs) {
  const failed = runs.find((x) => !x.pass);
  const mean = (k) => runs.reduce((a, x) => a + (x[k] ?? 0), 0) / runs.length;
  return { pass: !failed, passRuns: runs.filter((x) => x.pass).length, why: failed?.why ?? "", ms: mean("ms"), neurons: mean("neurons") };
}

const steps = { host: ["Hosting", host], models: ["Main model", models], routing: ["Routing", routing], cost: ["Cost", cost], voice: ["Voice", voice] };
let failed = false;
try {
  for (const c of all.filter((x) => chosen.includes(x))) {
    if (c === "host" && state.host?.sent >= 200 && !positionals.length) continue; // done on an earlier run
    console.log(`\n${steps[c][0]}`);
    await steps[c][1]();
  }
} catch (e) {
  failed = !(e instanceof Pause);
  console.log(`\n${e.message}`);
}
save();
console.log("\nResults so far");
const sum = summarise(state);
for (const [k, label] of Object.entries(names)) console.log(`  ${label.padEnd(15)} ${sum[k] ? `${mark[sum[k].status]}. ${sum[k].decision}` : "Not run"}`);
console.log(`\nFull report: ${join(dir, "report.md")}`);
process.exitCode = failed ? 1 : 0;
