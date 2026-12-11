#!/usr/bin/env node
// Usage: node stage.mjs [--directory <folder>], with GH_NPM_REGISTRY_TOKEN set. Writes the stack files into <folder>/.uipath.
import { chmodSync, copyFileSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const index = process.argv.indexOf("--directory");
const folder = join(resolve(index > 0 ? process.argv[index + 1] : "."), ".uipath");
const robot = join(folder, "robot");
mkdirSync(robot, { recursive: true });
const here = dirname(fileURLToPath(import.meta.url));
copyFileSync(join(here, "stack.sh"), join(folder, "stack.sh"));
writeFileSync(join(robot, "pyproject.toml"), '[project]\nname = "robot-login"\nversion = "0"\nrequires-python = ">=3.11"\ndependencies = ["uipath"]\n');
writeFileSync(join(folder, "started-at"), `${new Date().toISOString()}\n`);
if (process.env.GH_NPM_REGISTRY_TOKEN) {
  const file = join(folder, "npm-token");
  writeFileSync(file, process.env.GH_NPM_REGISTRY_TOKEN, { mode: 0o600 });
  chmodSync(file, 0o600);
}
console.log(`stage: wrote ${folder}`);
