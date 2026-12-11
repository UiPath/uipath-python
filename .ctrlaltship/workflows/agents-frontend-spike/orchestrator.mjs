#!/usr/bin/env node
// Usage: node orchestrator.mjs jobs|projects|cleanup [--directory <login folder>] [--since-file <file> | --since <ISO time>] [--list <file>]. Reads UIPATH_URL, UIPATH_ACCESS_TOKEN and UIPATH_TENANT_ID from <folder>/.env. jobs waits until the jobs end. projects writes the Studio Web solutions and standalone projects to the list file. cleanup deletes those that are not in the list file.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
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
    lines.push(`job ${job.Key} state=${detail.State} runtime=${detail.RuntimeType} host=${detail.HostMachineName} type=${detail.Type} start=${detail.StartTime} end=${detail.EndTime} trace=${detail.TraceId} folder=${detail.OrganizationUnitId} ${detail.OrganizationUnitFullyQualifiedName} odata=http ${single.status} input=${detail.InputArguments} output=${detail.OutputArguments}`);
  }
  for (const line of lines) console.log(line);
}

const studio = `${base.slice(0, base.lastIndexOf("/"))}/studio_/backend/api`;
const studioHeaders = env.UIPATH_TENANT_ID ? { "x-uipath-tenantid": env.UIPATH_TENANT_ID } : {};
const PAGE = 50;

async function studioProjects() {
  const solutions = [];
  const standalone = [];
  for (let skip = 0; skip < 2000; skip += PAGE) {
    const page = await call("GET", `${studio}/Solution/SearchSolutionsAndProjects?pagingOptions.skip=${skip}&pagingOptions.limit=${PAGE}`, { headers: studioHeaders });
    if (page.status !== 200 || !page.json) fail(`project search: http ${page.status} ${page.text.slice(0, 200)}`);
    const solutionPage = page.json.solutions ?? page.json.Solutions ?? [];
    const projectPage = page.json.standaloneProjects ?? page.json.StandaloneProjects ?? [];
    solutions.push(...solutionPage.map((item) => ({ id: item.id ?? item.Id, name: item.name ?? item.Name, created: item.creationTime ?? item.CreationTime })));
    standalone.push(...projectPage.map((item) => ({ id: item.id ?? item.Id, name: item.name ?? item.Name, modified: item.lastModifiedTime ?? item.LastModifiedTime })));
    if (solutionPage.length + projectPage.length < PAGE) break;
  }
  return { solutions, standalone };
}

async function projects() {
  const file = option("--list");
  if (!file) fail("projects needs --list");
  const found = await studioProjects();
  writeFileSync(file, JSON.stringify(found));
  console.log(`studio web: ${found.solutions.length} solutions, ${found.standalone.length} standalone projects: ${[...found.solutions, ...found.standalone].map((item) => item.name).join(", ")}`);
}

async function cleanup() {
  const file = option("--list");
  if (!file || !existsSync(file)) fail("no project list from before the run: nothing deleted");
  const before = JSON.parse(readFileSync(file, "utf8"));
  const known = new Set([...before.solutions, ...before.standalone].map((item) => item.id));
  const now = await studioProjects();
  const added = [...now.solutions.map((item) => ({ ...item, kind: "Solution" })), ...now.standalone.map((item) => ({ ...item, kind: "Project" }))].filter((item) => item.id && !known.has(item.id));
  console.log(`studio web: ${added.length} new since the list: ${added.map((item) => `${item.kind} ${item.name}`).join(", ")}`);
  for (const item of added) {
    const removal = await call("DELETE", `${studio}/${item.kind}/${item.id}`, { headers: studioHeaders });
    console.log(`delete ${item.kind} ${item.id} "${item.name}": http ${removal.status}`);
  }
  const after = await studioProjects();
  const left = [...after.solutions, ...after.standalone].filter((item) => !known.has(item.id));
  console.log(`studio web after cleanup: ${after.solutions.length} solutions, ${after.standalone.length} standalone projects, new left ${left.length}${left.map((item) => ` ${item.name}`).join("")}`);
}

const command = process.argv[2];
if (command === "jobs") await jobs();
else if (command === "projects") await projects();
else if (command === "cleanup") await cleanup();
else fail("use jobs, projects or cleanup");
