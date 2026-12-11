#!/usr/bin/env node
// Usage: node studio-web-browser.mjs [--account <file>] [--port <port>] [--mfe-override <json>]. With --mfe-override, Studio Web loads the named remotes from the given addresses and the browser may reach loopback. Signs in to Studio Web and keeps the browser open until killed.
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const PLAYWRIGHT_CORE = "playwright-core@1.64.1";
const TIMEOUT_MS = 150_000;

export function parseAccountEnv(text) {
  const values = {};
  for (const line of text.split("\n")) {
    const at = line.indexOf("=");
    if (at > 0) values[line.slice(0, at).trim()] = line.slice(at + 1).replace(/\r$/, "");
  }
  return values;
}

const fail = (message) => {
  console.error(`studio-web-browser: ${message}`);
  process.exit(1);
};

const option = (name) => {
  const index = process.argv.indexOf(name);
  return index > 0 ? process.argv[index + 1] : undefined;
};

function installPlaywright() {
  const folder = join(tmpdir(), "uipath-sign-in-playwright");
  if (existsSync(join(folder, "node_modules", "playwright-core", "package.json"))) return folder;
  mkdirSync(folder, { recursive: true });
  const install = spawnSync("npm", ["install", "--no-audit", "--no-fund", "--loglevel=error", "--prefix", folder, PLAYWRIGHT_CORE], { stdio: ["ignore", "ignore", "inherit"], env: { ...process.env, NPM_CONFIG_UPDATE_NOTIFIER: "false" } });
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

async function main() {
  const accountFile = resolve(option("--account") ?? ".uipath/account.env");
  if (!existsSync(accountFile)) fail("account file not found");
  const { UIPATH_SIGN_IN_EMAIL: email, UIPATH_SIGN_IN_PASSWORD: password, UIPATH_SIGN_IN_ORG: org } = parseAccountEnv(readFileSync(accountFile, "utf8"));
  if (!email || !password || !org) fail("account file lacks email, password or organization");
  const port = Number(option("--port") ?? 9222);
  const playwright = installPlaywright();
  const { chromium } = createRequire(`${playwright}/`)("playwright-core");
  const proxy = proxySettings();
  const mfeOverride = option("--mfe-override");
  if (mfeOverride) JSON.parse(mfeOverride);
  const context = await chromium.launchPersistentContext(mkdtempSync(join(tmpdir(), "studio-web-profile-")), {
    headless: true,
    executablePath: chromiumPath(),
    args: ["--no-sandbox", "--disable-dev-shm-usage", `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1", ...(mfeOverride ? ["--disable-features=LocalNetworkAccessChecks"] : [])],
    ...(proxy ? { proxy } : {}),
  });
  if (mfeOverride)
    await context.addInitScript(
      ({ value }) => {
        if (location.origin === "https://alpha.uipath.com") localStorage.setItem("SW_MFE_OVERRIDES", value);
      },
      { value: mfeOverride },
    );
  const timer = setTimeout(() => fail("timed out before the projects page"), TIMEOUT_MS);
  try {
    const page = context.pages()[0] ?? (await context.newPage());
    await page.goto(`https://alpha.uipath.com/${org}/studio_/`, { waitUntil: "domcontentloaded" });
    const emailInput = page.locator("#unified-email, [data-testid=login-email-input]").first();
    const passwordInput = page.locator("#unified-password, [data-testid=login-password-input]").first();
    const withEmail = page.getByTestId("authorize-with-email");
    await emailInput.or(withEmail).first().waitFor({ timeout: 60_000 });
    if (!(await emailInput.isVisible())) await withEmail.click();
    await emailInput.fill(email);
    await passwordInput.fill(password);
    await page.locator("button[type=submit], [data-testid=login-button]").filter({ hasText: /^\s*Sign in\s*$/ }).first().click();
    const consent = page.getByRole("button", { name: /^(allow|accept|authorize|continue)$/i });
    const watcher = setInterval(() => {
      if (page.url().includes("/organization-select")) page.getByText(`alpha.uipath.com/${org}`, { exact: true }).click({ timeout: 1000 }).catch(() => {});
      else if (!page.url().includes("/studio_/")) consent.first().click({ timeout: 1000 }).catch(() => {});
    }, 2000);
    await page.waitForURL(/\/studio_\/projects/, { timeout: TIMEOUT_MS });
    clearInterval(watcher);
  } catch (error) {
    await context.close().catch(() => {});
    fail(String(error?.message ?? error).split("\n")[0].replaceAll(password, "***").replaceAll(email, "***"));
  }
  clearTimeout(timer);
  console.log(`studio-web-browser: ready cdp=http://127.0.0.1:${port} playwright=${playwright}`);
  context.on("close", () => process.exit(1));
  setInterval(() => {}, 1 << 30);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) await main();
