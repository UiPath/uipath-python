#!/usr/bin/env node
// Usage: node orchestrator.mjs jobs|cleanup [--directory <login folder>] [--since-file <file>]. Reads UIPATH_URL and UIPATH_ACCESS_TOKEN from <folder>/.env.
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

const option = (name) => {
  const index = process.argv.indexOf(name);
  return index > 0 ? process.argv[index + 1] : undefined;
};
const fail = (message) => {
  console.error(`orchestrator: ${message}`);
  process.exit(1);
};

const env = {};
const envFile = join(resolve(option("--directory") ?? "."), ".env");
if (!existsSync(envFile)) fail("no .env");
for (const line of readFileSync(envFile, "utf8").split("\n")) {
  const at = line.indexOf("=");
  if (at > 0) env[line.slice(0, at).trim()] = line.slice(at + 1).trim().replace(/^["']|["']$/g, "");
}
if (!env.UIPATH_URL || !env.UIPATH_ACCESS_TOKEN) fail(".env lacks UIPATH_URL or UIPATH_ACCESS_TOKEN");
const base = env.UIPATH_URL.replace(/\/$/, "");
const since = option("--since-file") && existsSync(option("--since-file")) ? new Date(readFileSync(option("--since-file"), "utf8").trim()) : new Date(Date.now() - 3 * 3600_000);

async function call(method, url, { headers = {}, body } = {}) {
  const response = await fetch(url, {
    method,
    headers: { authorization: `Bearer ${env.UIPATH_ACCESS_TOKEN}`, accept: "application/json", ...(body ? { "content-type": "application/json" } : {}), ...headers },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const text = await response.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {}
  return { status: response.status, json, text };
}

async function jobs() {
  const filter = encodeURIComponent(`CreationTime gt ${since.toISOString()}`);
  const query = `${base}/orchestrator_/odata/Jobs?$filter=${filter}&$orderby=CreationTime desc&$top=10`.replaceAll(" ", "%20");
  const found = new Map();
  const add = (label, result) => {
    console.log(`jobs ${label}: http ${result.status}`);
    for (const job of result.json?.value ?? []) found.set(job.Key, job);
  };
  add("no folder", await call("GET", query));
  const folders = await call("GET", `${base}/orchestrator_/odata/Folders?$top=100`);
  console.log(`folders: http ${folders.status}, ${folders.json?.value?.length ?? 0}`);
  for (const folder of folders.json?.value ?? []) add(`folder ${folder.FullyQualifiedName ?? folder.DisplayName}`, await call("GET", query, { headers: { "X-UIPATH-OrganizationUnitId": String(folder.Id) } }));
  for (const job of found.values())
    console.log(JSON.stringify({ key: job.Key, state: job.State, runtimeType: job.RuntimeType, release: job.ReleaseName, host: job.HostMachineName, created: job.CreationTime, started: job.StartTime, ended: job.EndTime, info: String(job.Info ?? "").slice(0, 200) }));
  console.log(`jobs found: ${found.size}`);
}

async function cleanup() {
  const api = `${base}/automationsolutions_/api`;
  const search = await call("POST", `${api}/v3/search/deployments`, { body: { orderByColumn: "startTime", orderByDirection: "Descending", take: 50, skip: 0, packageName: null } });
  console.log(`deployment search: http ${search.status}`);
  const created = (item) => [item.deploymentCreationTime, item.startTime].filter(Boolean).map((value) => Date.parse(value)).find(Number.isFinite);
  const mine = (search.json?.values ?? []).filter((item) => item.key && created(item) >= since.getTime());
  console.log(`deployments since ${since.toISOString()}: ${mine.length}`);
  for (const item of mine) {
    console.log(JSON.stringify({ key: item.key, name: item.name, packageName: item.packageName, started: item.startTime }));
    const detail = await call("GET", `${api}/Deployments/${item.key}`);
    const instanceId = detail.json?.instanceId;
    if (instanceId) {
      const uninstall = await call("POST", `${api}/Deployments/${item.key}/uninstall?instanceId=${encodeURIComponent(instanceId)}`, { headers: { "content-length": "0" } });
      console.log(`uninstall ${item.key}: http ${uninstall.status}`);
      for (let attempt = 0; attempt < 36; attempt++) {
        const current = await call("GET", `${api}/Deployments/${item.key}`);
        if (current.json?.operation === "Uninstall" && /^successful$/i.test(current.json?.operationStatus ?? "")) break;
        if (/^failed$/i.test(current.json?.operationStatus ?? "")) break;
        await new Promise((done) => setTimeout(done, 5000));
      }
    }
    const removal = await call("DELETE", `${api}/Deployments/${item.key}`);
    console.log(`delete ${item.key}: http ${removal.status}`);
  }
}

const command = process.argv[2];
if (command === "jobs") await jobs();
else if (command === "cleanup") await cleanup();
else fail("use jobs or cleanup");
