import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const root = fileURLToPath(new URL("..", import.meta.url));
const windows = process.platform === "win32"; // npx and uv are .cmd files there

export function run(cmd, args, { cwd = root, env = {}, input } = {}) {
  const r = spawnSync(cmd, args, {
    cwd,
    env: { ...process.env, ...env },
    input,
    shell: windows,
    stdio: [input === undefined ? "inherit" : "pipe", "inherit", "inherit"],
  });
  return r.status === 0;
}
export const works = (cmd, args) => spawnSync(cmd, args, { shell: windows, stdio: "ignore" }).status === 0;
export const start = (cmd, args, options) => spawn(cmd, args, { cwd: root, shell: windows, ...options });
export function stop(message) {
  console.error(`\n${message}`);
  process.exit(1);
}
