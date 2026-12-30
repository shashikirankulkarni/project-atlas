import { spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { root, run, stop, works } from "./shell.mjs";

if (!works("uv", ["--version"])) stop("Install uv first: https://docs.astral.sh/uv/getting-started/installation/ then run this again.");

console.log("\n1/4 Signing in to Cloudflare (your browser may open)");
const signedIn = spawnSync("npx", ["wrangler", "whoami", "--json"], { cwd: root, shell: process.platform === "win32", encoding: "utf8" });
if (!/"loggedIn":\s*true/.test(signedIn.stdout ?? "") && !run("npx", ["wrangler", "login"]))
  stop("Sign-in did not finish. Run npm run setup again.");

console.log("\n2/4 Deploying the Python core");
if (!run("uv", ["run", "pywrangler", "deploy"], { cwd: join(root, "core") }))
  stop("The Python core did not deploy. Send the message above to Claude: it may already answer experiment 1.");

console.log("\n3/4 Deploying the gateway");
const out = join(root, ".deploy.ndjson");
rmSync(out, { force: true });
if (!run("npx", ["wrangler", "deploy", "-c", "gateway/wrangler.jsonc"], { env: { WRANGLER_OUTPUT_FILE_PATH: out } }))
  stop("The gateway did not deploy. The reason is above.");
const lines = existsSync(out) ? readFileSync(out, "utf8").trim().split("\n").map((l) => JSON.parse(l)) : [];
rmSync(out, { force: true });
const target = lines.flatMap((l) => l.targets ?? []).find((t) => String(t).includes("workers.dev"));
if (!target) stop("Could not find the gateway's workers.dev address in the deploy output.");
const url = String(target).startsWith("http") ? target : `https://${target}`;

console.log("\n4/4 Locking the gateway with a random key");
const key = randomBytes(32).toString("hex");
if (!run("npx", ["wrangler", "secret", "put", "LAB_KEY", "-c", "gateway/wrangler.jsonc"], { input: key }))
  stop("The key was not saved. The gateway stays locked. Run npm run setup again.");
writeFileSync(join(root, ".lab.json"), JSON.stringify({ url, key }), { mode: 0o600 });

console.log("\nReady. Now run: npm run lab");
