#!/usr/bin/env node
// Usage: node uipath-account-file.mjs [--directory <folder>], with UIPATH_SIGN_IN_EMAIL, _PASSWORD and _ORG set. Writes <folder>/.uipath/account.env and copies studio-web-browser.mjs next to it.
import { copyFileSync, existsSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const NAMES = ["UIPATH_SIGN_IN_EMAIL", "UIPATH_SIGN_IN_PASSWORD", "UIPATH_SIGN_IN_ORG"];
const missing = NAMES.filter((name) => !process.env[name]);
if (missing.length) {
  console.error(`uipath-account-file: ${missing.join(", ")} not set`);
  process.exit(1);
}
const index = process.argv.indexOf("--directory");
const directory = resolve(index > 0 ? process.argv[index + 1] : ".");
const folder = join(directory, ".uipath");
mkdirSync(folder, { recursive: true });
const file = join(folder, "account.env");
writeFileSync(file, NAMES.map((name) => `${name}=${process.env[name]}\n`).join(""), { mode: 0o600 });
const browser = join(dirname(fileURLToPath(import.meta.url)), "studio-web-browser.mjs");
if (existsSync(browser)) copyFileSync(browser, join(folder, "studio-web-browser.mjs"));
console.log(`uipath-account-file: wrote ${file}`);
