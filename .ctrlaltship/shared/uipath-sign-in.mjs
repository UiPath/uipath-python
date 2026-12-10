#!/usr/bin/env node
// Usage: node uipath-sign-in.mjs [--directory <project folder>] [--tenant <tenant>], with UIPATH_SIGN_IN_EMAIL, _PASSWORD and _ORG set.
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PLAYWRIGHT_CORE = "playwright-core@1.64.1";
const TIMEOUT_MS = 180_000;
const REQUIRED_ENV = ["UIPATH_ACCESS_TOKEN", "UIPATH_URL"];

const fail = (message) => {
  console.error(`uipath-sign-in: ${message}`);
  process.exit(1);
};

const option = (name) => {
  const index = process.argv.indexOf(name);
  return index > 0 ? process.argv[index + 1] : undefined;
};

if (process.argv[2] === "--open") await open(process.argv[3]);
else await signIn();

async function signIn() {
  for (const name of ["UIPATH_SIGN_IN_EMAIL", "UIPATH_SIGN_IN_PASSWORD", "UIPATH_SIGN_IN_ORG"]) if (!process.env[name]) fail(`${name} is not set`);
  const directory = resolve(option("--directory") ?? ".");
  const tenant = option("--tenant");
  const playwright = installPlaywright();
  const self = fileURLToPath(import.meta.url);
  const args = ["run", "--directory", directory, "uipath", "auth", "--alpha", "--force", ...(tenant ? ["--tenant", tenant] : [])];
  const env = { ...process.env, BROWSER: `"${process.execPath}" "${self}" --open %s &`, UIPATH_SIGN_IN_PLAYWRIGHT: playwright };
  const code = await new Promise((done) => {
    const child = spawn("uv", args, { env, stdio: ["ignore", "inherit", "inherit"] });
    const timer = setTimeout(() => child.kill("SIGTERM"), TIMEOUT_MS);
    child.on("exit", (exit) => {
      clearTimeout(timer);
      done(exit ?? 1);
    });
  });
  if (code !== 0) fail(`uipath auth ended with ${code}`);
  const envFile = join(directory, ".env");
  if (!existsSync(envFile) || !existsSync(join(directory, ".uipath", ".auth.json"))) fail("uipath auth wrote no .env or .uipath/.auth.json");
  const names = new Set(readFileSync(envFile, "utf8").split("\n").map((line) => line.split("=")[0].trim()));
  const missing = REQUIRED_ENV.filter((name) => !names.has(name));
  if (missing.length) fail(`.env lacks ${missing.join(", ")}`);
  console.log(`uipath-sign-in: signed in, ${envFile}`);
}

function installPlaywright() {
  const folder = join(tmpdir(), "uipath-sign-in-playwright");
  if (existsSync(join(folder, "node_modules", "playwright-core", "package.json"))) return folder;
  mkdirSync(folder, { recursive: true });
  const install = spawnSync("npm", ["install", "--no-audit", "--no-fund", "--prefix", folder, PLAYWRIGHT_CORE], { stdio: "inherit" });
  if (install.status !== 0) fail(`npm install ${PLAYWRIGHT_CORE} failed`);
  return folder;
}

function chromiumPath() {
  const root = process.env.PLAYWRIGHT_BROWSERS_PATH || "/ms-playwright";
  if (!existsSync(root)) return undefined;
  for (const build of readdirSync(root).filter((name) => name.startsWith("chromium-")).sort().reverse())
    for (const platform of readdirSync(join(root, build)).filter((name) => name.startsWith("chrome-"))) {
      const executable = join(root, build, platform, "chrome");
      if (existsSync(executable)) return executable;
    }
  return undefined;
}

function proxySettings() {
  const value = process.env.HTTPS_PROXY || process.env.https_proxy;
  if (!value) return undefined;
  const url = new URL(value);
  return {
    server: `${url.protocol}//${url.host}`,
    bypass: "localhost,127.0.0.1",
    ...(url.username ? { username: decodeURIComponent(url.username), password: decodeURIComponent(url.password) } : {}),
  };
}

async function open(url) {
  const { UIPATH_SIGN_IN_EMAIL: email, UIPATH_SIGN_IN_PASSWORD: password, UIPATH_SIGN_IN_ORG: org, UIPATH_SIGN_IN_PLAYWRIGHT: playwright } = process.env;
  if (!url || !playwright) fail("open: missing input");
  const { chromium } = createRequire(`${playwright}/`)("playwright-core");
  const killTimer = setTimeout(() => fail("open: timed out"), TIMEOUT_MS - 10_000);
  const proxy = proxySettings();
  const browser = await chromium.launch({ headless: true, executablePath: chromiumPath(), args: ["--no-sandbox", "--disable-dev-shm-usage"], ...(proxy ? { proxy } : {}) });
  try {
    const page = await (await browser.newContext({ ignoreHTTPSErrors: true })).newPage();
    const reached = new Promise((done) => {
      page.on("response", (response) => {
        const address = new URL(response.url());
        if (address.hostname === "localhost" && address.pathname === "/set_token" && response.status() === 200) done();
      });
    });
    await page.goto(url, { waitUntil: "domcontentloaded" });
    await page.locator("#unified-email").fill(email, { timeout: 60_000 });
    await page.locator("#unified-password").fill(password);
    await page.locator("button[type=submit]", { hasText: /^\s*Sign in\s*$/ }).click();
    const consent = page.getByRole("button", { name: /^(allow|accept|authorize|continue)$/i });
    const watcher = setInterval(() => {
      if (page.url().includes("/organization-select")) page.getByText(`alpha.uipath.com/${org}`, { exact: true }).click({ timeout: 1000 }).catch(() => {});
      else consent.first().click({ timeout: 1000 }).catch(() => {});
    }, 2000);
    await reached;
    clearInterval(watcher);
  } catch (error) {
    fail(`open: ${String(error?.message ?? error).split("\n")[0]}`);
  } finally {
    await Promise.race([browser.close(), new Promise((done) => setTimeout(done, 10_000))]);
    clearTimeout(killTimer);
  }
  process.exit(0);
}
