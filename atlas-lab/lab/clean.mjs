import { rmSync } from "node:fs";
import { join } from "node:path";
import { root, run } from "./shell.mjs";

// Deletes only the two test Workers this project created, and the core's test data with them.
const gateway = run("npx", ["wrangler", "delete", "-c", "gateway/wrangler.jsonc"]);
const core = run("npx", ["wrangler", "delete", "-c", "core/wrangler.jsonc"]);
if (gateway && core) rmSync(join(root, ".lab.json"), { force: true });
console.log(gateway && core ? "\nBoth test Workers are gone. Your results folder is kept." : "\nSomething was not deleted. Check the messages above.");
