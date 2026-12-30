import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { promisify } from "node:util";
import worker from "../gateway/src/index.ts";
import { ACTIONS, TOOLS } from "../gateway/src/prompt.ts";
import { aiTurns, cases } from "../lab/cases.mjs";
import { readDecision, routingCutoff, scoreModel } from "../lab/score.mjs";
import { jsonSplitter } from "../lab/tail.mjs";

const exec = promisify(execFile);
const callMsg = (name, args) => ({ content: null, tool_calls: [{ id: "c1", type: "function", function: { name, arguments: JSON.stringify(args) } }] });

// Perfect answers for each case, so the whole lab can run without Cloudflare.
const ideal = {
  "add buy milk to my list": ["add_task", { title: "Buy milk" }],
  "ping me in 45 minutes to check the oven": ["set_reminder", { text: "Check the oven", in_minutes: 45 }],
};
/** Pretend the quota has reset (the next day after 5:30 am IST). */
const nextDay = (dir) => {
  const p = join(dir, "state.json"), s = JSON.parse(readFileSync(p, "utf8"));
  writeFileSync(p, JSON.stringify({ ...s, spent: {} }));
};
const done = (rows, n = 3) => Object.values(rows ?? {}).filter((r) => r.runs.length >= n).length;

function fakeEnv({ quotaAfter = Infinity, brokenCore = false } = {}) {
  let ai = 0;
  const seen = new Set();
  let alarm = null;
  return {
    LAB_KEY: "k",
    AI: {
      async run(model, input) {
        if (++ai > quotaAfter) throw new Error("4006: you have used up your daily free allocation of 10,000 neurons");
        if (model.includes("aura")) return new Response(input.container === "ogg" ? "OggS fake opus" : "ID3 fake mp3");
        if (model.includes("whisper")) return { text: "what first tonight", transcription_info: { duration: 4 } };
        if (model.includes("clef")) {
          const c = cases.find((x) => x.text === input.state);
          return { answers: { action: { type: "choice", choice: c.ok[0], probabilities: {}, confidence: 0.9 } }, usage: { prompt_tokens: 800 } };
        }
        const text = input.messages.find((m) => m.role === "user").content;
        const last = input.messages.at(-1);
        const known = ideal[text];
        const message = known && last.role !== "tool" ? callMsg(...known) : { content: "Rent first, Boss." };
        return { choices: [{ message, finish_reason: "stop" }], usage: { prompt_tokens: 1800, completion_tokens: 200 } };
      },
    },
    PERSON: {
      idFromName: (n) => n,
      get: () => ({
        async message(raw) {
          if (brokenCore) throw new Error("Worker exceeded resource limits");
          const e = JSON.parse(raw), duplicate = seen.has(e.id);
          seen.add(e.id);
          return JSON.stringify({ id: e.id, duplicate, context_chars: duplicate ? 0 : 9000, receipt: duplicate ? "" : "Added: x" });
        },
        async agent_turn(raw) {
          const { text } = JSON.parse(raw);
          return JSON.stringify({ verdict: ideal[text] ? "allow" : "chat", tool: ideal[text]?.[0] ?? null, receipt: "", at: null, ai_ms: 300, total_ms: 320, usage: { in: 1800, out: 200 } });
        },
        async set_test_alarm(ms) { alarm = Date.now() + ms; return JSON.stringify({ due_ms: alarm }); },
        async alarm_result() { return JSON.stringify([{ due_ms: alarm, fired_ms: alarm + 40 }]); },
        async wipe() { return "ok"; },
      }),
    },
  };
}

async function lab(env, args = [], dir = mkdtempSync(join(tmpdir(), "lab-"))) {
  const server = createServer(async (req, res) => {
    let body = "";
    for await (const c of req) body += c;
    const r = await worker.fetch(new Request(`http://x${req.url}`, { method: req.method, headers: { "x-lab-key": req.headers["x-lab-key"] ?? "" }, body }), env);
    res.writeHead(r.status).end(Buffer.from(await r.arrayBuffer()));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const config = join(dir, "c.json");
  writeFileSync(config, JSON.stringify({ url: `http://127.0.0.1:${server.address().port}`, key: "k" }));
  const run = await exec(process.execPath, ["lab/run.mjs", "--quick", ...args], { env: { ...process.env, ATLAS_LAB_CONFIG: config, ATLAS_LAB_RESULTS: dir, ATLAS_LAB_NO_TAIL: "1" } }).catch((e) => e);
  server.close();
  return { out: run.stdout, code: run.code ?? 0, dir, state: JSON.parse(readFileSync(join(dir, "state.json"), "utf8")), report: readFileSync(join(dir, "report.md"), "utf8") };
}

test("the gateway refuses requests without the key, and when no key is set", async () => {
  const ask = (headers, env) => worker.fetch(new Request("http://x/host", { method: "POST", headers, body: "{}" }), env);
  assert.equal((await ask({}, fakeEnv())).status, 404);
  assert.equal((await ask({ "x-lab-key": "wrong" }, fakeEnv())).status, 404);
  assert.equal((await ask({ "x-lab-key": "" }, { ...fakeEnv(), LAB_KEY: undefined })).status, 404);
});

test("there are 48 cases and every expected action exists", () => {
  assert.equal(cases.length, 48);
  assert.equal(aiTurns.length, 20);
  for (const c of cases) for (const a of c.ok) assert.ok(ACTIONS[a], a);
  assert.deepEqual([...TOOLS.map((t) => t.function.name), "chat"].sort(), Object.keys(ACTIONS).sort());
  for (const c of cases) {
    const props = TOOLS.find((t) => t.function.name === c.ok[0])?.function.parameters.properties ?? {};
    for (const k of Object.keys(c.args ?? {})) {
      // "at" is checked after code resolves the model's words, so the tool must take day/time words
      if (k === "at") assert.ok(props.day || props.time, `${c.text}: no day or time field`);
      else assert.ok(props[k], `${c.text}: ${k}`);
    }
  }
});

test("the gateway and the Python core offer the same tools with the same fields", async () => {
  const py = await exec("python3", ["-c", "import json,sys; sys.path.insert(0,'core/src'); import atlas_core as a; print(json.dumps({s['function']['name']: sorted(s['function']['parameters']['properties']) for s in a.TOOL_SPECS}))"]);
  const ts = Object.fromEntries(TOOLS.map((t) => [t.function.name, Object.keys(t.function.parameters.properties).sort()]));
  assert.deepEqual(JSON.parse(py.stdout), ts);
});

test("scoring checks the action, the details and extra calls", () => {
  const oven = cases.find((c) => c.text.includes("oven"));
  assert.ok(scoreModel(oven, callMsg("set_reminder", { text: "Check oven", in_minutes: 45 })).pass);
  assert.match(scoreModel(oven, callMsg("set_reminder", { text: "Check oven", in_minutes: 105 })).why, /at was/);
  // The model's words are resolved by code: "tomorrow evening" is 18:00 the next day
  const amma = cases.find((c) => c.text.startsWith("call amma tomorrow evening"));
  assert.ok(scoreModel(amma, callMsg("add_task", { title: "Call amma", day: "tomorrow", time: "evening" })).pass);
  assert.match(scoreModel(amma, callMsg("add_task", { title: "Call amma", day: "today", time: "evening" })).why, /at was/);
  assert.match(scoreModel(amma, callMsg("add_task", { title: "Call amma", day: "someday" })).why, /at was/);
  assert.match(scoreModel(oven, { content: "Sure!" }).why, /chose chat/);
  const twice = { tool_calls: [...callMsg("set_reminder", {}).tool_calls, ...callMsg("add_task", {}).tool_calls] };
  assert.match(scoreModel(oven, twice).why, /2 calls/);
  assert.equal(readDecision({ tool_calls: [{ function: { name: "x", arguments: "{oops" } }] }).action, "bad_json");
});

test("the routing cut-off ignores confident mistakes only when they are rare", () => {
  const rows = [...Array(30).fill({ pass: true, confidence: 0.9 }), { pass: false, confidence: 0.4 }, { pass: false, confidence: 0.45 }];
  assert.deepEqual(routingCutoff(rows), { cut: 0.5, kept: 30 });
  assert.equal(routingCutoff([{ pass: false, confidence: 0.99 }]), null);
});

test("CPU log events survive odd chunks and braces in text", () => {
  const got = [];
  const push = jsonSplitter((e) => got.push(e));
  for (const ch of 'hi {"cpuTime": 9,\n "m": "a } \\" {"}{"cpuTime":4}') push(ch);
  assert.deepEqual(got.map((e) => e.cpuTime), [9, 4]);
});

test("a full run takes two days of free quota, then finishes all five experiments", async () => {
  let r = await lab(fakeEnv());
  assert.match(r.out, /before your free AI quota runs out/); // 3 runs of 48 cases do not fit in one day
  for (let day = 0; day < 3 && /Not finished|Not run/.test(r.out); day++) {
    nextDay(r.dir);
    r = await lab(fakeEnv(), [], r.dir);
  }
  assert.equal(r.code, 0, r.out);
  assert.doesNotMatch(r.out, /Not finished|Not run/);
  assert.equal(r.state.host.ok, 200);
  assert.equal(r.state.host.ai.ok, 20);
  assert.equal(done(r.state.model["gpt-oss"]), 48);
  assert.ok(Object.values(r.state.model["gpt-oss"]).every((x) => x.runs.length === 3));
  assert.match(r.report, /1\. Hosting \| Pass/);
  assert.match(r.report, /Production path/);
  assert.match(r.report, /Replies: ogg/);
  assert.match(r.report, /2\. Main model \| Fail/); // the fake model knows only two answers
  assert.match(r.report, /4\. Voice \| Pass/);
  assert.match(r.report, /5\. Routing \| Pass/);
});

test("when the quota runs out it stops cleanly and continues later", async () => {
  const first = await lab(fakeEnv({ quotaAfter: 60 }));
  assert.equal(first.code, 0, first.out);
  assert.match(first.out, /quota is used up/);
  assert.equal(done(first.state.model["gpt-oss"]), 20); // 60 calls = 20 cases x 3 runs
  nextDay(first.dir);
  const second = await lab(fakeEnv(), [], first.dir);
  assert.equal(done(second.state.model["gpt-oss"]), 48);
  assert.ok(Object.values(second.state.model["gpt-oss"]).every((x) => x.runs.length === 3), "no case ran more than 3 times");
  assert.doesNotMatch(second.out, /Hosting\n {3}/);
});

test("it stops before going over the daily limit", async () => {
  const dir = mkdtempSync(join(tmpdir(), "lab-"));
  writeFileSync(join(dir, "state.json"), JSON.stringify({ spent: { [new Date().toISOString().slice(0, 10)]: 8900 } }));
  const r = await lab(fakeEnv(), ["models"], dir);
  assert.match(r.out, /before your free AI quota runs out/);
  assert.equal(done(r.state.model["gpt-oss"], 1), 0);
});

test("a broken Python core fails experiment 1 and says why", async () => {
  const r = await lab(fakeEnv({ brokenCore: true }));
  assert.equal(r.code, 1);
  assert.match(r.report, /1\. Hosting \| Fail/);
  assert.match(r.report, /exceeded resource limits/);
});
