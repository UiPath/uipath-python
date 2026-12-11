#!/usr/bin/env node
// Usage: node orchestrator.mjs jobs|cleanup [--directory <login folder>] [--since-file <file> | --since <ISO time>]. Reads UIPATH_URL and UIPATH_ACCESS_TOKEN from <folder>/.env. jobs waits until the jobs end; cleanup uninstalls and deletes the deployments made since then, and lists the debug folders that Studio Web keeps.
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
const sinceText = option("--since") ?? (option("--since-file") && existsSync(option("--since-file")) ? readFileSync(option("--since-file"), "utf8").trim() : undefined);
const since = sinceText ? new Date(sinceText) : new Date(Date.now() - 3 * 3600_000);
if (Number.isNaN(since.getTime())) fail(`not a time: ${sinceText}`);
const RUNNING = new Set(["Pending", "Running", "Stopping", "Terminating", "Resumed", "Suspended"]);
const WAIT_MS = 8 * 60_000;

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

async function findJobs(quiet) {
  const filter = encodeURIComponent(`CreationTime gt ${since.toISOString()}`);
  const query = `${base}/orchestrator_/odata/Jobs?$filter=${filter}&$orderby=CreationTime desc&$top=10`.replaceAll(" ", "%20");
  const found = new Map();
  const add = (label, result) => {
    if (!quiet || result.json?.value?.length) console.log(`jobs ${label}: http ${result.status}, ${result.json?.value?.length ?? 0}`);
    for (const job of result.json?.value ?? []) found.set(job.Key, { ...job, folderId: label });
  };
  add("no folder", await call("GET", query));
  const folders = await call("GET", `${base}/orchestrator_/odata/Folders?$top=500`);
  if (!quiet) console.log(`folders: http ${folders.status}, ${folders.json?.value?.length ?? 0}`);
  for (const folder of folders.json?.value ?? []) add(`folder ${folder.FullyQualifiedName ?? folder.DisplayName}`, await call("GET", query, { headers: { "X-UIPATH-OrganizationUnitId": String(folder.Id) } }));
  return [...found.values()];
}

async function jobs() {
  const deadline = Date.now() + WAIT_MS;
  let found = await findJobs(false);
  while (found.some((job) => RUNNING.has(job.State)) && Date.now() < deadline) {
    console.log(`waiting: ${found.map((job) => `${job.Key.slice(0, 8)} ${job.State}`).join(", ")}`);
    await new Promise((done) => setTimeout(done, 20_000));
    found = await findJobs(true);
  }
  console.log(`jobs found: ${found.length}`);
  const lines = [];
  for (const job of found) {
    console.log(
      JSON.stringify({ key: job.Key, query: job.folderId, organizationUnitId: job.OrganizationUnitId, folder: job.OrganizationUnitFullyQualifiedName, state: job.State, runtimeType: job.RuntimeType, source: job.Source, release: job.ReleaseName, created: job.CreationTime, ended: job.EndTime, info: String(job.Info ?? "").slice(0, 300) }),
    );
    const headers = job.OrganizationUnitId ? { "X-UIPATH-OrganizationUnitId": String(job.OrganizationUnitId) } : {};
    const folder = await call("GET", `${base}/orchestrator_/odata/Folders(${job.OrganizationUnitId})`, { headers });
    console.log(`job folder: http ${folder.status} ${JSON.stringify({ name: folder.json?.DisplayName, path: folder.json?.FullyQualifiedName, type: folder.json?.FolderType, parentId: folder.json?.ParentId })}`);
    const single = await call("GET", `${base}/orchestrator_/odata/Jobs(${job.Id})`, { headers });
    const detail = single.json ?? job;
    lines.push(`job ${job.Key} state=${detail.State} odata=http ${single.status} input=${detail.InputArguments} output=${detail.OutputArguments}`);
  }
  for (const line of lines) console.log(line);
}

async function deploymentsSince(api) {
  const search = await call("POST", `${api}/v3/search/deployments`, { body: { orderByColumn: "startTime", orderByDirection: "Descending", take: 50, skip: 0, packageName: null } });
  const created = (item) => [item.deploymentCreationTime, item.startTime].filter(Boolean).map((value) => Date.parse(value)).find(Number.isFinite);
  const all = search.json?.values ?? [];
  console.log(`deployment search: http ${search.status}, ${all.length} in all, ${all.filter((item) => item.key && created(item) >= since.getTime()).length} since ${since.toISOString()}`);
  return all.filter((item) => item.key && created(item) >= since.getTime());
}

async function cleanup() {
  const api = `${base}/automationsolutions_/api`;
  const mine = await deploymentsSince(api);
  for (const item of mine) {
    console.log(JSON.stringify({ key: item.key, name: item.name, packageName: item.packageName, created: item.deploymentCreationTime, started: item.startTime }));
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
  const left = await deploymentsSince(api);
  console.log(`deployments left since ${since.toISOString()}: ${left.length} ${left.map((item) => item.key).join(" ")}`);
  const user = await call("GET", `${base}/orchestrator_/odata/Users/UiPath.Server.Configuration.OData.GetCurrentUserExtended?$expand=PersonalWorkspace`);
  const workspace = user.json?.PersonalWorkspace ?? user.json?.Result?.PersonalWorkspace;
  console.log(`personal workspace: http ${user.status}, id ${workspace?.Id}`);
  if (workspace?.Id) {
    const children = await call("GET", `${base}/orchestrator_/api/FoldersNavigation/GetFoldersPageForCurrentUser?includePersonalWorkspace=true&skip=0&take=100&expandedParentIds=${workspace.Id}`, { headers: { "X-UIPATH-OrganizationUnitId": String(workspace.Id) } });
    console.log(`personal workspace folders: http ${children.status}, ${children.json?.PageItems?.length ?? 0}`);
    for (const folder of (children.json?.PageItems ?? []).filter((item) => /^Debug_/.test(item.DisplayName ?? "")))
      console.log(`debug folder kept: ${JSON.stringify({ id: folder.Id, key: folder.Key, name: folder.DisplayName, type: folder.FolderType, parentId: folder.ParentId })}`);
  }
}

const command = process.argv[2];
if (command === "jobs") await jobs();
else if (command === "cleanup") await cleanup();
else fail("use jobs or cleanup");
