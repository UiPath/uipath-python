#!/usr/bin/env node
// Usage: node stage.mjs [--directory <folder>] [--dep "<package> <repository> <commit> <folder> <subfolder> <editable>"]... Writes the stack files, the robot's source list and its first uipath.robot.toml into <folder>/.uipath.
import { spawnSync } from "node:child_process";
import { appendFileSync, copyFileSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, posix, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEPS = "/tmp/robot-deps";
const index = process.argv.indexOf("--directory");
const work = resolve(index > 0 ? process.argv[index + 1] : ".");
const deps = process.argv.flatMap((arg, at) => (arg === "--dep" ? [process.argv[at + 1].split(" ")] : []));
if (deps.some((dep) => dep.length !== 6 || dep.some((part) => !/^[\w./-]+$/.test(part)) || !["true", "false"].includes(dep[5]))) {
  console.error("stage: a --dep needs six plain parts");
  process.exit(1);
}
const folder = join(work, ".uipath");
const exclude = spawnSync("git", ["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], { cwd: work, encoding: "utf8" }).stdout.trim();
if (!exclude) {
  console.error("stage: no Git folder");
  process.exit(1);
}
mkdirSync(dirname(exclude), { recursive: true });
appendFileSync(exclude, "/.pnpm-store/\n/.uipath/\n/.agents-frontend/\n");
const robot = join(folder, "robot");
mkdirSync(robot, { recursive: true });
const here = dirname(fileURLToPath(import.meta.url));
copyFileSync(join(here, "stack.sh"), join(folder, "stack.sh"));
copyFileSync(join(here, "orchestrator.mjs"), join(folder, "orchestrator.mjs"));
writeFileSync(join(robot, "pyproject.toml"), '[project]\nname = "robot-login"\nversion = "0"\nrequires-python = ">=3.11"\ndependencies = ["uipath"]\n');
writeFileSync(join(folder, "robot-deps"), deps.map((dep) => `${dep.join(" ")}\n`).join(""));
const toml = deps.map(([name, repo, commit, , subpath, editable]) => `${name} = { path = "${posix.join(DEPS, `${repo}-${commit.slice(0, 12)}`, subpath)}", editable = ${editable} }\n`);
writeFileSync(join(robot, "uipath.robot.toml"), `[dependencies]\n${toml.join("")}`);
writeFileSync(join(folder, "started-at"), `${new Date().toISOString()}\n`);
console.log(`stage: wrote ${folder}`);
console.log(`[dependencies]\n${toml.join("")}`);
