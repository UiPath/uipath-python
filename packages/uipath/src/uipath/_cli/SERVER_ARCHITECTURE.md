# Architecture of `uipath server`

## 1. What the server is

`uipath server` is a long-lived process that keeps the Python runtime loaded and runs jobs for a
job executor, a separate program that connects to it over IPC and sends one request per job. A job
therefore starts without paying interpreter start and module imports again. The server runs in one
of two modes. The **inline server** runs every job inside its own process, one at a time. The
**supervised server** (`--supervisor`) is a supervisor process that runs no job code and gives
every job a worker process of its own.

Both modes implement the same contract, `IPythonRuntimeServer`, described in section 4. The
supervised mode is opt-in; without `--supervisor` the command behaves as the inline server.

A developer of a job executor needs sections 3 to 6, 8 and 9: what to connect to, the contract,
and how the server behaves. Sections 2, 7 and 10 to 12 describe how the server is built.

## 2. Processes

In the inline server one process holds the runtime and runs jobs on a worker thread, serialized by
a lock: while one job runs, others wait. It serves IPC, HTTP or both (section 3).

In the supervised server the **supervisor** owns the client's pipe and a table of running jobs. It
never imports or runs job code. Each job runs in a **worker**, a process that serves the same
contract on a private pipe and runs the job in itself. A worker comes to exist in one of two ways:

- **Spare process.** The supervisor starts `uipath server --worker` ahead of time. The worker
  preloads modules, serves its private pipe and waits to be attached. This works on every platform.
- **Fork.** On Linux the supervisor starts one **template** process (`--fork-template`). The
  template preloads modules once and then forks a worker whenever the supervisor asks.

The environment variable `UIPATH_SERVER_WORKER_MODEL` chooses the model (section 9). With the
default `auto`, Linux uses forks and every other platform uses spare processes. The supervisor
keeps `spares` idle workers ready and tops the number up whenever a worker is handed out.

```mermaid
flowchart LR
    Client[Job executor]
    Sup[Supervisor]
    Tpl[Fork template]
    WF[Forked worker]
    WS[Spare worker]
    CF[Job child processes]
    CS[Job child processes]
    Client -->|client pipe| Sup
    Sup -->|control socket| Tpl
    Tpl -->|fork| WF
    Sup -->|spawn| WS
    Sup -->|private pipe| WF
    Sup -->|private pipe| WS
    WF -->|output socket| Sup
    WS -->|stdout and stderr| Sup
    WF --> CF
    WS --> CS
```

The job's own child processes belong to the worker's process tree (section 6). Everything the
supervisor starts is placed in a tree it can end as a whole. The template and the output socket
exist on Linux only.

**What runs in which process.** A job scope provider (`register_job_scope_provider`,
`_server_core.py`) is an async context manager that is entered around each job, in the process that
runs the job: the inline server, or a worker. A supervisor never runs a job, so a provider
registered in the supervisor process is never entered; a provider has to be registered in the
workers. Settings meant for the workers only are given as `UIPATH_SERVER_WORKER_ENV_<NAME>`
(section 9). The capability `job-scope` (section 4) reports that a provider is registered in every
worker that can take a job. It does not promise that a scope is entered for every job: a provider
that fails on entry is logged as a warning and that job runs without its scope.

The SDK's own policy check, governance, is a separate matter. It is resolved inside the job, by
`resolve_governance()` in `cli_run.py` and `cli_debug.py`, after the job's environment is applied,
and the feature flag `EnablePythonGovernanceChecker` switches it. It needs nothing from the server.

## 3. Transports

**IPC.** The client connects to a pipe whose name it passes with `--ipc-pipe`. The server creates
it with `NamedPipeServerTransport` of `uipath-ipc`: a named pipe on Windows and, as `uipath-ipc`
provides it, a Unix domain socket elsewhere. Calls have no server-side timeout and messages may be
up to 30 MiB (`_MAX_MESSAGE_BYTES` in `_job_api.py`).

The supervisor also holds one private pipe per worker, named
`uipath-worker-<supervisor pid>-<worker id>`, which the worker serves and only the supervisor
connects to. The first call on a worker's pipe attaches the worker, and nothing identifies the
caller. What protects the pipe is the operating system's permission on it (on Unix `uipath-ipc`
makes the socket file owner-only); code that runs as the same user is inside that boundary. For
these pipes the supervisor removes the stale socket file a killed process leaves
behind (`remove_stale_pipe`); it asks `uipath-ipc` where the file of a pipe name is.

**HTTP.** The inline server can also serve an `aiohttp` application (`_server_http.py`):

| Route | Meaning |
|-------|---------|
| `GET /health` | Answers `OK` with status 200. |
| `POST /jobs/{job_key}/start` | Runs `command`, `args`, `environmentVariables`, `workingDirectory` and optionally `resumeVersion`. |
| `POST /jobs/{job_key}/stop` | Takes optional `resumeVersion` and `forceStop`; answers `stopped`. |

Field names are accepted in camelCase and PascalCase. The `Host` header is lower-cased, and its port
and a trailing dot are removed, before it is compared with `127.0.0.1`, `localhost` and `[::1]`; a
request whose host is none of them gets status 403. HTTP knows only `run`, `debug` and `eval`; it
has no typed job, no admission checks and no `GetServerInfo`. A start answers status 200 with
`success` set from the exit code, 400 for a malformed request or a bad working directory, and 500
for an unexpected error, such as `args` text that cannot be split (see section 4).

On Unix the HTTP server listens on a Unix socket (`--server-socket`, default
`<tmp dir>/uipath-server-<pid>.sock`) and, once it listens, posts `{"status": "ready", "socket":
<path>}` to `/api/python/ack` on the client's socket (`--client-socket`, else
`UIPATH_SERVER_SOCKET`, else `/tmp/uipath-server.sock`). On Windows, or with `--tcp`, it listens on
TCP `127.0.0.1:<port>` (default 8765) and sends no ack.

Which transport serves which mode:

| Mode | Transports |
|------|------------|
| Inline, no `--ipc-pipe` | HTTP only. |
| Inline, `--ipc-pipe` alone | IPC only: no HTTP listener and no ack. |
| Inline, `--ipc-pipe` and any of `--client-socket`, `--server-socket`, `--port`, `--tcp` | IPC and HTTP. |
| Supervised | IPC only, on the client pipe. HTTP options are rejected. |

## 4. The contract

The contract lives in `_server_contract.py` and is implemented by `PythonRuntimeService` (inline,
`cli_server_ipc.py`) and `SupervisorService` (supervised, `_supervisor/_service.py`). Member names
are camelCase on the wire. `PROTOCOL_VERSION` is 2.

### Calls

| Call | Request | Result | Meaning |
|------|---------|--------|---------|
| `Register` | none | `bool`, always true | Proves the connection is up. |
| `RunJob` | `PythonServerRunRequest` | `PythonServerRunJobResult` | Runs one job and returns when it ends. |
| `StopJob` | `PythonServerStopJobRequest` | `bool` | True once the job no longer runs or is known to be stopping. |
| `GetServerInfo` | none | `PythonServerInfo` | Describes the server and its capacity. |

`PythonServerRunRequest`:

| Member | Meaning |
|--------|---------|
| `jobKey` | Names the job. Must be a GUID, other than all zeros, when output is streamed. |
| `resumeVersion` | Number of the resume attempt; absent on the first attempt. |
| `command` | `run`, `debug` or `eval`. |
| `args` | A single string, split with shell rules, or a list. |
| `workingDirectory` | Directory the job runs in. |
| `environmentVariables` | Variables added to the job's environment. |
| `streamOutputOverIpc` | Sends the job's logs and result to the client over its `IPythonJobApi` callback. |
| `job` | `PythonJobSettings`, the typed description of the job. |
| `userVariables` | Variables from the user; they override those derived from `job`. |

Text in `args` that cannot be split (an unmatched quote) is not answered as a bad request. The HTTP
server answers 500 and the inline server's IPC call fails; the supervised server answers `failed`
with exit code 1 and ends the worker that tried to run it.

The pair `jobKey` and `resumeVersion` identifies one attempt; the server names it `jobKey` or
`jobKey-resumeVersion`. A stop for the first attempt never reaches a resumed attempt. The supervised
server compares job keys that are GUIDs as GUIDs, whatever their spelling (case, braces, dashes),
and other keys as given. A request without a job key is run; it is not checked against the running
jobs and cannot be addressed by `StopJob`: a stop for an empty key is recorded and answers True
while the run goes on.

`PythonServerRunJobResult`: `exitCode`, `error`, `reason` (one of the values below) and `usage`
(`PythonJobUsage`: `peakMemoryMb`, `durationSeconds`). `usage` and `peakMemoryMb` are nullable, and
a client accepts the member missing or null. `usage` is null unless the job ran on a worker of the
supervised server; `peakMemoryMb` is null where memory is not measured.

`PythonServerStopJobRequest`: `jobKey`, `resumeVersion`, `forceStop`.

`PythonServerInfo`:

| Member | Meaning |
|--------|---------|
| `protocolVersion` | `PROTOCOL_VERSION`. |
| `runtimeVersion` | The version of this server. |
| `workerModel` | `inline`, `fork` or `spawn`. |
| `maxConcurrentJobs` | 1 inline; `--max-jobs` supervised. |
| `runningJobs` | Jobs in the job table (supervised) or 1 while the lock is held (inline). |
| `readyWorkers` | Idle workers, capped by the capacity left (supervised); `1 - runningJobs` (inline). |
| `capabilities` | The strings below. |

`PythonJobSettings` (all optional) is turned into environment variables of the job (section 5).
`memoryLimitMb` and `runtimeVersion` are the exceptions: they are read by the server, not passed on.

| Members | Environment variables |
|---------|-----------------------|
| `organizationId`, `tenantId`, `tenantName` | `UIPATH_ORGANIZATION_ID`, `UIPATH_TENANT_ID`, `UIPATH_TENANT_NAME` |
| `projectKey`, `folderKey`, `url`, `robotKey` | `PROJECT_KEY`, `UIPATH_FOLDER_KEY`, `UIPATH_URL`, `UIPATH_ROBOT_KEY` |
| `traceId`, `parentSpanId`, `rootSpanId` | `UIPATH_TRACE_ID`, `UIPATH_PARENT_SPAN_ID`, `UIPATH_ROOT_SPAN_ID` |
| `userAccessToken` | `UIPATH_ACCESS_TOKEN` and `UNATTENDED_USER_ACCESS_TOKEN` |
| `packageId`, `packageVersion`, `processKey` | `UIPATH_PROCESS_KEY`, `UIPATH_PROCESS_VERSION`, `UIPATH_PROCESS_UUID` |
| `configPath`, `conversationId`, `sslCertFile`, `sslCertDir` | `UIPATH_CONFIG_PATH`, `UIPATH_CONVERSATION_ID`, `SSL_CERT_FILE`, `SSL_CERT_DIR` |
| `persistenceId`, `jobWorkingDirectory`, `packageDirectory` | `JOB_PERSISTENCE_ID`, `JOB_WORKING_DIRECTORY`, `JOB_PACKAGE_DIRECTORY` |
| `isDebug` | `UIPATH_IS_DEBUG`, as `True` or `False` |
| `projectId`, `governanceEnabled`, `governanceDirectory` | `UIPATH_PROJECT_ID`, `UIPATH_GOVERNANCE_ENABLED`, `UIPATH_GOVERNANCE_DIR` |
| `governanceCondensedTraces` | `UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces` |
| `memoryLimitMb` | Not an environment variable: the memory limit in MiB (section 8). |
| `runtimeVersion` | Not an environment variable: the runtime a resumed job needs (section 5). |

`jobKey` of the request is also set as `UIPATH_JOB_KEY`. A member that is absent, or an empty
text, sets nothing. Booleans of the governance settings are written as `true` or `false`.

### Capabilities

| Capability | Announces |
|------------|-----------|
| `completion-reason` | Results carry `reason`. |
| `concurrent-jobs` | The server runs several jobs at once and answers `busy` beyond `maxConcurrentJobs`. |
| `force-stop` | `forceStop` ends the job's whole process tree at once. |
| `typed-job` | The server understands `job` and `userVariables`. |
| `memory-limit` | The server enforces `job.memoryLimitMb`. |
| `usage` | Results carry `usage`. |
| `job-scope` | A job scope provider is registered in the processes that run jobs; a provider that fails on entry leaves that job unscoped (section 2). |

The inline server announces `completion-reason` and `typed-job`, and `job-scope` when a job scope
provider is registered in its process. The supervised server always announces `completion-reason`,
`concurrent-jobs`, `force-stop`, `typed-job` and `usage`. It announces `memory-limit` only on a
platform where memory is measured (section 8), and `job-scope` only when every worker that can take
a job lists it: the pool reports a worker capability when the worker created last and every ready
worker list it, which the supervisor learns from each worker's own `GetServerInfo` when it attaches
the worker. With no worker yet, no worker capability is announced.

A server without `typed-job` ignores `job` and `userVariables` without any error and runs the
request with `environmentVariables` alone, so a client must check the capability before it sends
them.

### Reasons and exit codes

| Reason | Exit code | Set by |
|--------|-----------|--------|
| `completed` | 0 | The job ended with code 0. |
| `failed` | The job's own non-zero code; 1 for errors of the server | Job, or server for a malformed request, an unknown command or a failure on the server. |
| `stopped` | 143 (`EXIT_CODE_STOPPED`) | The job ended after a stop request. |
| `killed` | 143 | The supervisor ended the worker's tree on request (`forceStop`, or a graceful stop that did not work). |
| `crashed` | The worker's exit code, or 1 | The supervisor, when the worker's process ended without a result. |
| `busy` | 75 (`EXIT_CODE_BUSY`) | The supervisor at capacity. |
| `runtime_mismatch` | 78 (`EXIT_CODE_REFUSED`) | Admission. |
| `tenant_mismatch` | 78 | Admission. |
| `memory_limit` | 137 (`EXIT_CODE_MEMORY_LIMIT`) | The supervisor, when a job passes its limit. |

A result says `stopped` only when a stop was asked for that job. A job that ends with code 143 by
itself, with no stop asked, keeps its own reason: `failed` with exit code 143. The inline server and
the workers set `completed` for the code 0, `stopped` for a job that was stopped and `failed` for
anything else. The supervisor passes on the reason a worker reports and applies
`reason_for_exit_code` (0 is `completed`, 143 is `stopped`, anything else is `failed`) only when the
worker reports none. The inline server uses only `completed`, `failed`, `stopped` and the two
refusals.

### Compatibility rules

Changes on the wire are additive. The server ignores request members it does not know, and a
result without `reason` decodes with the reason absent; a client that gets none should decide by
`exitCode`. A client written for an earlier contract keeps working against the supervised server,
except that one that overlaps more `RunJob` calls than `--max-jobs` gets `busy` (exit code 75) at
once for the extra ones, where the one-job server queued them.

A server older than this contract has no `GetServerInfo`, and the call fails there. A client
should then treat the server as one that announces no capabilities and runs one job at a time,
and send plain `environmentVariables`. A client should check a capability before it relies on the
behavior it announces, and should ignore capability strings it does not know.

## 5. A job from start to end in the supervised server

`SupervisorService.RunJob` takes these steps in order.

1. **Malformed job.** A `job` that is not a description fails the request (`failed`, exit code
   1). So does a description with a member that is not of its declared type and, when `job` is
   present, an `environmentVariables` or `userVariables` that is not a map of strings to strings. A
   map that is null counts as empty. The `error` names the member and, when the member itself is of
   the wrong type, the type that arrived; it never carries a value.
2. **Admission** (`Admission`, `_server_admission.py`). A request without `job` is never refused. A
   resumed attempt whose `job.runtimeVersion` differs from the server's runtime version is refused
   as `runtime_mismatch`. The server's runtime version is `--runtime-version`, else
   `UIPATH_SERVER_RUNTIME_VERSION`, else the installed `uipath` version. The inline server reads it
   once, when its service is created, and reports and admits by that value even when the variable
   changes later; the supervised server creates its admission with the value read at start, and its
   `GetServerInfo` reads the supervisor's own environment, which no job touches. A request with
   `job.tenantId` is refused as `tenant_mismatch` when the server is pinned to another tenant, or
   when the pin and the request both name an organization and the two differ (compared
   case-insensitively). The first such request that passes step 3 pins the server, so a request that
   is refused or answered `busy` pins nothing. A pin taken without an organization takes the one a
   later job of the same tenant names. The rule reads `job.tenantId` and `job.organizationId`, not
   the variables in the maps. A refusal has exit code 78 and an `error` that names both sides.
3. **Shutdown, early stop, duplicates, capacity.** A server that is closing answers `failed`. A stop
   that arrived before the start (kept for `EARLY_STOP_TTL_SECONDS`, 60 s) ends the request as
   `stopped` without running it. An attempt that is already in the job table answers `failed`
   ("already running"). When `max_jobs` jobs are in the table the answer is `busy`, at once: the
   supervisor keeps no queue of jobs that wait for room. Staying within the limit is the client's
   part; `GetServerInfo` reports `maxConcurrentJobs` and `runningJobs`, and a job answered `busy`
   was not started.
4. **Getting a worker.** A request that names a tenant has pinned the server to it (step 2),
   whether or not a worker is then obtained. The job enters the job table and takes a worker from
   the `WorkerPool`: an idle one, or the next one that becomes ready. If no worker can be created
   the answer is `failed`: a creation that fails fails the job that has waited longest, unless as
   many creations are still under way as jobs are waiting. A stop that arrives during this wait
   cancels it and ends the job as `stopped`.
5. **Environment.** The worker receives the request unchanged and builds the job's environment
   (`job_environment`, `_server_job_settings.py`) on top of the environment the worker started with.
   Later sources override earlier ones: `environmentVariables`; then the settings of `job` (the
   table in section 4, except `projectId` and the governance settings); then `userVariables`; then
   `projectId` and the governance settings, when they are set. A set `projectId` wins over a user
   variable `UIPATH_PROJECT_ID`; when `projectId` is empty, that user variable reaches the job. A
   user variable cannot override a governance setting: `UIPATH_GOVERNANCE_ENABLED`,
   `UIPATH_GOVERNANCE_DIR`, `UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces` and the feature
   flag of the SDK's policy check, `UIPATH_FEATURE_EnablePythonGovernanceChecker`, are never taken
   from `userVariables` (names compared without regard to case), also when `job` leaves them unset.
   Every other user variable is applied: it overrides the settings of `job`, those that identify the
   job's tenant and user included (`UIPATH_URL`, `UIPATH_ACCESS_TOKEN`, `UIPATH_TENANT_ID`). On
   Windows variable names are merged without regard to case: a later source replaces an earlier
   entry whose name differs only in case. Without `job`, only `environmentVariables` is applied. The
   worker then changes to `workingDirectory` and, after the job, restores its environment and
   directory.
6. **Output.** The worker's standard output and error are not sent to the client: the supervisor
   prints them line by line, each prefixed `[job <name>]`, `[worker <id>]` or `[fork template]`
   (`OutputHub`). Printing is best effort: the hub queues at most 10,000 lines and 16 MiB of
   characters, drops what does not fit, and prints how many lines were dropped once there is room
   again; at close it waits up to 5 s for the outputs to end and up to 5 s more for the queue to
   drain. A line whose end has not arrived yet is printed under the job it arrived under, even when
   the worker has since moved to another job. The job's logs, its result and its access-token
   renewals travel over `IPythonJobApi`: while the job runs, the worker's calls go to a relay in the
   supervisor (`JobApiRelay`) that forwards them to the client's callback. While the worker has no
   job, or no client is attached, the relay drops `SendLog`, answers False to `SetResult` and fails
   `GetUserAccessToken` with a `RuntimeError`. A client that sets `streamOutputOverIpc` needs a GUID
   `jobKey`, or the job fails.
7. **Running and sampling.** The supervisor forwards `RunJob` to the worker. While it runs, a
   sampler reads the worker tree's memory (section 8).
8. **Result.** The supervisor builds the result from the worker's exit code, error and reason,
   derives `reason` from the code when the worker reports none, and adds `usage` (section 8). If
   the connection to the worker breaks, the supervisor waits up to `CRASH_EXIT_WAIT_SECONDS`
   (5 s) for the process to exit and answers `crashed` with its exit code, or ends it. Any other
   failure on the worker answers `failed` and ends the worker.
9. **Afterwards.** Before the result is returned to the client, the job leaves the job table and
   the worker goes back to the pool. See "worker reuse" below. A worker whose job
   ended as anything but `completed` or `failed`, or was killed, is retired. The pool then creates
   as many workers as are missing to have `spares` ready plus one for each caller still waiting.

Worker reuse depends on the worker model. A forked worker is single-use: it is retired after its
job. A spare worker is reused for the next job when the job ended as `completed` or `failed`, the
worker is alive, it has run fewer than `reuse_limit` jobs (`UIPATH_SERVER_WORKER_REUSE_LIMIT`,
default 50) and the job left no new processes in the worker's tree; the supervisor compares the
tree's processes before and after the job. On macOS there is no `/proc`, so the processes of a tree
cannot be listed beyond its leader and this check sees none left behind; a reuse limit of 1
(`UIPATH_SERVER_WORKER_REUSE_LIMIT=1`) gives one job per worker there. Idle workers beyond `spares`
are retired after `IDLE_WORKER_SECONDS` (60 s). Retiring a worker closes its pipe, which makes it
exit, waits `RETIRE_GRACE_SECONDS` (10 s) and then ends its tree.

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Supervisor
    participant P as Pool
    participant W as Worker
    C->>S: RunJob
    S->>S: malformed, admission, capacity checks
    alt refused or at capacity
        S-->>C: result with reason and exit code
    else admitted
        S->>P: acquire
        P-->>S: attached worker
        S->>W: RunJob
        W->>S: SendLog and SetResult through relay
        S->>C: forwarded to client callback
        W-->>S: exit code and error
        S->>S: reason, usage
        S->>P: release
        P->>P: reuse or retire, refill spares
        S-->>C: result
    end
```

## 6. Stopping

**Inline server.** `stop_execution` (`_server_core.py`) cancels the root task of the job's event
loop. If the job has not finished after `STOP_GRACE_SECONDS` (30 s) it cancels every task on that
loop, and after `STOP_ESCALATION_SECONDS` (10 s) more it answers False: the job is blocked in a
call that cannot be interrupted, and only ending the process stops it. With `forceStop` the two
waits are `FORCE_STOP_GRACE_SECONDS` and `FORCE_STOP_ESCALATION_SECONDS` (5 s each). A stop for a
job that is only queued ends it without running. A stop for an attempt that is not known is kept
for `EARLY_STOP_TTL_SECONDS` and makes a start of that attempt end as `stopped`. When the awaiting
task is cancelled, as when a connection drops, the execution is stopped and the lock is handed on
only after its thread has exited.

**Supervised server.** `StopJob` acts on one job only; the workers of other jobs are not touched.

- Unknown attempt: the stop is kept for 60 s and the call answers True.
- No worker yet: the wait for a worker is cancelled; the job ends as `stopped`.
- A worker obtained, the job not yet started on it: the job ends as `stopped` without running.
- Graceful (`forceStop` false): the supervisor sends `StopJob` to the worker and waits up to
  `stop_timeout` (`UIPATH_SERVER_STOP_TIMEOUT_SECONDS`, default `COOPERATIVE_STOP_TIMEOUT_SECONDS`:
  grace 30 s + escalation 10 s + 2 s = 42 s). The worker stops the job as the inline server does.
  If the worker answers True the stop was handled and `StopJob` answers True; the job's result
  carries the reason the worker reports, which is `completed` when the job finished before the stop
  took effect. If the worker answers False, fails or does not answer in time, the supervisor goes
  on to a kill.
- Forced, or after a failed graceful stop: the supervisor ends the worker's whole process tree at
  once and the job ends as `killed`. `StopJob` answers True when the job has ended within
  `KILL_CONFIRM_SECONDS` (10 s), else False.

**What is ended.** A worker's tree is the worker and every process it started. On Linux it is the
worker's process group: spare workers start with `start_new_session`, forked workers call
`os.setsid()`. The supervisor lists the group's members from `/proc`, reading each process's stat
line as bytes so that a process is listed whatever its name contains, and ends them with `SIGKILL`
of the group; a process that leaves the group is not part of the tree. For a forked worker the
template, which reaps only the workers it forked, ends the group at the moment it reaps the worker.
On Windows the tree is a job object with kill-on-close: the process starts suspended, is assigned to
the job and then resumed, so it cannot start a child outside the job. The job's members are listed
through the job object, and a kill terminates the job with exit code 137. Closing the job's handle
ends everything left in it.

**Client disconnect.** When the call of a `RunJob` is cancelled, the supervisor stops caring about
its result: it detaches the relay, sends a graceful stop (up to `stop_timeout`), kills the tree,
waits for the exit and retires the worker. The job stays in the job table until this is done, so a
resend of the same attempt is answered "already running" meanwhile.

**Supervisor shutdown.** On SIGTERM (not handled on Windows) or Ctrl-C the supervisor closes the
pipe, then `SupervisorService.aclose` refuses new jobs and kills every job's tree without a grace
period, then the pool retires its workers and the factory ends the template, then the output hub
drains. The process prints `Shutting down` and exits with code 0.

**Supervisor killed.** On Windows every worker's tree is in a job object with kill-on-close, so all
its processes end when the supervisor's handles close. A worker does not check its parent there; one
whose connection closes exits with `os._exit(143)` at the latest `STOP_GRACE_SECONDS` later, even
when a job is stuck. A worker that no call has reached within `ATTACH_TIMEOUT_SECONDS` exits on
every platform. Elsewhere a worker watches its parent until its first call arrives and the
connection to the supervisor after that. Before the first call it checks every 0.5 s that its parent
is still the process that started it, and it exits when that is not so or when
`ATTACH_TIMEOUT_SECONDS` (300 s) have passed. After the first call the parent is not checked: when
the connection closes, the worker shuts its server down, idle or not. If its parent is gone then, it
ends its own process group with `SIGKILL` (or calls `os._exit(143)` if it is not a group leader).
Otherwise a job that keeps the shutdown from finishing is ended the same way after
`STOP_GRACE_SECONDS`. A forked worker that ends while its parent is no longer the template ends its
own process group in the same way as it exits. The template ends when its control socket closes. A
process that a job moved out of the worker's process group is not ended on Linux and macOS.

## 7. Preloading and fork safety

`preload_modules` (`cli_server.py`) imports `DEFAULT_PRELOAD_MODULES` (`pysignalr.client`,
`socketio`, `httpx`, `pydantic`, `pydantic_function_models`, `click`, `rich`) and every module name
returned by the entry points of the group `uipath.preload`. Each entry point is a callable that
returns module names. A module that is not installed is skipped; one that raises `ImportError` is
reported and skipped. Any other exception raised while a module is imported ends the process that
preloads: the inline server, a spare worker, or the template, after which the supervisor uses spare
workers. The inline server preloads once, before it serves. A spare worker preloads
everything the same way, then serves.

The **template** does this, in order: it initializes the runtime factories, preloads with `skip` set
to the not-fork-safe modules, imports `WORKER_MODULES` (`_supervisor/_worker.py`: the IPC library,
`_job_api`, `_server_core`, `cli_server_ipc` and `_supervisor/_output`, so a forked worker imports
nothing before serving), runs `gc.collect()` and `gc.freeze()` so workers do not copy the preloaded
objects' pages, and then reports `ready` on the control socket with its process id, its thread
count, the number of open sockets other than the control socket and the not fork safe modules it has
loaded. The supervisor accepts the template only if it holds exactly 1 thread and 0 open sockets and
has loaded none of those modules; otherwise it raises `TemplateNotForkSafe`. The template itself
must stay a process that only imports, because a thread or a connection held there is copied,
broken, into every worker.

**Not fork safe modules.** A package declares modules the template must not import in the entry
point group `uipath.preload.not_fork_safe` (a callable returning module names). The comma-separated
variable `UIPATH_SERVER_NOT_FORK_SAFE_MODULES` adds more. The template leaves out each such name
and the submodules of it. The runtime factories are initialized before the preload, so a listed
module that they load, or that a module they load imports, is in the template anyway. The template
reports the listed names it has loaded, and the supervisor then does not fork from that template:
it uses spare workers. Otherwise the job that needs such a module imports it in the forked worker;
spare workers still preload them.

**A forked worker** first closes the control socket, starts its own session with `os.setsid()`,
connects its standard output and error to the output socket under its worker id, reseeds numpy's
random generator if numpy is loaded, and then serves its private pipe as `run_worker` does. When it
ends it runs the exit hooks and flushes the streams before `os._exit`.

**Fallback.** `_ForkOrSpawnFactory` (`_supervisor/_app.py`) uses forks and switches to spare workers
for the rest of the supervisor's life when the template is not fork safe, cannot be started or is
gone and cannot be restarted. A template that is gone is restarted once per attempt to create a
worker. A fork request has one deadline, `FORK_TIMEOUT_SECONDS` (30 s), for sending it and for the
answer; when it passes, the supervisor ends the template and fails that creation; the next creation
starts a new template. After the switch `GetServerInfo` reports `workerModel` `spawn`. Workers that
are already running keep running after the template is lost.

## 8. Memory limit and usage

Only the supervised server measures memory, on Windows and Linux (`memory_supported`). While a job
runs, a sampler reads the memory of every process in the worker's tree, waits `MEMORY_POLL_SECONDS`
(0.5 s), and reads again; it keeps the highest total as the peak. Memory means private memory:

| Platform | Source |
|----------|--------|
| Linux | `Private_Clean`, `Private_Dirty` and `Private_Hugetlb` of `/proc/<pid>/smaps_rollup`; `RssAnon` of `/proc/<pid>/status` if that cannot be read |
| Windows | `PrivateUsage` from the process memory counters |

A process that is gone or cannot be read counts as 0. On Linux the scan of `/proc` is reused for a
fraction of a poll interval so that many trees cost one scan. When `job.memoryLimitMb` is greater
than 0 and a sample is above it, the supervisor ends the worker's tree, and the job ends as
`memory_limit` with exit code 137 and an `error` that names the job, its use and the limit. A
sampler that raises logs a warning and stops sampling; the job goes on without a limit.

The limit is enforced by sampling, not by the operating system. A period is the time of one reading
plus 0.5 s. Memory that rises and falls between two readings is not seen, and a job can exceed its
limit by what it allocates within one period before it is ended. A limit the platform enforces
itself (a container's memory limit, for example) can end one of the job's processes first. When that
process is the worker, the job ends as `crashed` with the worker's exit code, not as `memory_limit`.
A deployment that needs a hard bound sets one on the platform as well.

`usage` holds `durationSeconds`, the time from the start of the call to the worker until the result
is built, and `peakMemoryMb`, the peak rounded up to whole MiB. It is attached to every result of a
job that reached a worker, including failures and kills, and is null in refusals, `busy`
answers and stops that came before the start. On a platform without memory reading (for example
macOS) the server does not announce `memory-limit`, `peakMemoryMb` is null, and a
`memoryLimitMb` is not enforced; `durationSeconds` is still reported.

## 9. Configuration

Options of `uipath server`. A command-line value wins over its environment variable.

| Option | Environment variable | Default | Meaning |
|--------|----------------------|---------|---------|
| `--client-socket` | `UIPATH_SERVER_SOCKET` | `/tmp/uipath-server.sock` | Unix socket the HTTP ready ack goes to. |
| `--server-socket` | | `<tmp dir>/uipath-server-<pid>.sock` | Unix socket the HTTP server listens on. |
| `--ipc-pipe` | | none | Pipe name of the IPC channel. |
| `--port` | | 8765 | TCP port of the HTTP server (Windows or `--tcp`). |
| `--tcp` | | off | HTTP over TCP also on Unix. |
| `--supervisor` | `UIPATH_SERVER_SUPERVISOR` | off | Supervised mode; needs `--ipc-pipe`. |
| `--max-jobs` | `UIPATH_SERVER_MAX_JOBS` | 8 | Jobs at once; at least 1. |
| `--spares` | `UIPATH_SERVER_SPARES` | 1 | Idle workers kept ready; not negative, capped at `--max-jobs`. |
| `--runtime-version` | `UIPATH_SERVER_RUNTIME_VERSION` | installed `uipath` version, else `unknown` | Version the server reports and a resumed job must have started on. |

Environment variables without an option:

| Variable | Default | Meaning |
|----------|---------|---------|
| `UIPATH_SERVER_WORKER_MODEL` | `auto` | `auto`, `fork` or `spawn`. `fork` on a platform other than Linux warns and uses spare workers. |
| `UIPATH_SERVER_WORKER_REUSE_LIMIT` | 50 | Jobs after which a reusable worker is retired; at least 1. |
| `UIPATH_SERVER_STOP_TIMEOUT_SECONDS` | 42 | Seconds a worker may take to answer a graceful stop; finite and above 0. |
| `UIPATH_SERVER_NOT_FORK_SAFE_MODULES` | none | Comma-separated modules the template does not import. |
| `UIPATH_SERVER_WORKER_ENV_<NAME>` | none | Worker-only setting: processes that run jobs get `<NAME>` with this value. |

An invalid value of a supervisor setting is a usage error. The template's environment gets
`OPENBLAS_NUM_THREADS=1` unless it is already set. The option `--supervisor` given on the command
line with HTTP options, or without `--ipc-pipe`, is a usage error; set only through the
environment variable it prints a warning and the inline server runs. `--max-jobs` and `--spares`
without `--supervisor` are ignored with a warning. The hidden options `--worker`,
`--fork-template`, `--control-fd`, `--output-socket` and `--parent-pid` are used by the supervisor
to start its own processes and exclude `--supervisor` and the HTTP options. The supervisor starts
the worker processes and the template with the same interpreter and `from uipath._cli import cli;
cli()`. They inherit its environment and get the options of its interpreter that reproduce its
flags (`sys.flags`), its warning options (`sys.warnoptions`) and every `-X` option.

A variable named `UIPATH_SERVER_WORKER_ENV_<NAME>`, with a `<NAME>` that is not empty, is a setting
for the processes that run jobs. With `--supervisor` the supervisor removes it from its own
environment when it starts, so no process it starts inherits it, and sets `<NAME>` to its value over
the inherited one in every process that runs jobs: each spare worker and the fork template, and so
every forked worker. A job sees `<NAME>`, not the prefixed variable, and a prefixed variable in a
job's own environment has no effect, because only the supervisor reads the prefix, once, at start. A
variable that is exactly the prefix is removed and ignored. The supervisor logs the names of these
settings at start, not their values.

The supervisor serves the pipe only after its spare workers are ready. It then prints
`Supervisor listening on pipe '<name>' (<model> workers, up to <n> jobs at once)`.

## 10. Module map

All files are in `packages/uipath/src/uipath/_cli/` unless stated.

| File | Responsible for | Must not import |
|------|-----------------|-----------------|
| `cli_server.py` | The command, its options, the mode switch, `preload_modules`. | Job-running code and `aiohttp` at load time; it loads HTTP and IPC lazily. |
| `_server_contract.py` | Wire types, capabilities, reasons, exit codes, timing constants. | Anything from the job-running code; a small process depends on it. |
| `cli_server_ipc.py` | `PythonRuntimeService`, the IPC service of the inline server, `start_ipc_server`. | |
| `_server_core.py` | Running one job with its own environment and directory; stop handling; early stops. | |
| `_server_http.py` | The HTTP channel, ack, host validation. | |
| `_server_admission.py` | Runtime and tenant checks (`Admission`). | |
| `_server_job_settings.py` | `job_environment` and `malformed_job`. | |
| `_supervisor/_config.py` | `SupervisorConfig`, defaults, environment variable names. | |
| `_supervisor/_app.py` | Supervisor entry point, SIGTERM handling, worker factory selection and fallback. | Job-running code. |
| `_supervisor/_service.py` | `SupervisorService`: job table, stops, kills, results, sampling. | Job-running code. |
| `_supervisor/_pool.py` | `WorkerPool`, `Worker`, `JobApiRelay`, attaching and retiring. | Job-running code. |
| `_supervisor/_spawn.py` | `SpawnFactory`, spare workers. | |
| `_supervisor/_fork.py` | `ForkFactory`, `ForkedTree`, the control protocol to the template. | |
| `_supervisor/_template.py` | The template process: preload, readiness report, forking, reaping. | |
| `_supervisor/_worker.py` | The worker process: serves one pipe, attach, exit when the supervisor is gone. | |
| `_supervisor/_process_tree.py` | Starting a process and ending its tree (process group, job object). | |
| `_supervisor/_linux_proc.py` | Reading a process's state and start time from `/proc` (Linux). | Anything from this package. |
| `_supervisor/_resources.py` | Reading private memory. | |
| `_supervisor/_output.py` | `OutputHub`: labeled worker output, output socket. | |

Loading the command and running the supervisor import none of `aiohttp`, `_server_core`,
`cli_server_ipc`, `_telemetry`, `cli_run`, `cli_debug`, `cli_eval`, `_job_token`, `uipath.agent`,
`uipath.eval`, `uipath.runtime` and `uipath.tracing`; the contract module imports none of the
job-running modules either. Tests guard this (section 12).

## 11. Design decisions

**One process per job, not threads.** A job must be stoppable by force without touching other jobs,
and Python cannot end a thread from outside. A process also keeps a job's memory, environment
variables, working directory, output and crashes to itself. Cost: a process per job, and a pipe and
a connection per worker.

**A forked worker runs one job and is discarded.** No state passes from one job to the next. A
spare worker is the exception: it is reused up to the reuse limit, only after a job that ended as
`completed` or `failed` and left no processes behind, and the worker restores its environment and
directory between jobs. Modules a job imported stay loaded. Cost: reuse trades isolation for a
cheaper start, and the limit bounds it.

**Workers exist before the job arrives.** Spares, or a preloaded template to fork from, mean a job
does not wait for imports. The pool creates one worker when it starts, whatever `--spares` is, and a
job that finds no ready worker waits for one to be created. With `--spares 0` an idle worker, the
first one included, is retired after `IDLE_WORKER_SECONDS`, and a job that arrives when none is
ready waits for a new one. Cost: idle processes and their memory, and a pool that has to be kept at
the right size.

**Forking only on Linux, from a template that stays single-threaded and holds no connections.**
Forking copies only the calling thread and the open descriptors, so a thread or a connection in the
template would be broken in every worker. The supervisor checks the thread and socket counts and the
modules that must not be loaded, and falls back to spare processes otherwise. Cost: a fallback path,
and a list of modules that cannot be preloaded.

**One server serves one tenant; a resumed job must run on the runtime version it started on.** The
server pins the first tenant it admits and refuses others, and refuses a resume whose runtime
version differs from its own. The checks act on the fields of the typed `job` only: a request
without them is not refused, and the HTTP server has no admission. Cost: a client needs one server
per tenant and must route a resume to a server of the right version.

**The supervisor imports no job-running code.** It stays small and a fault in a job's dependencies
cannot break it. Cost: everything that touches job code sits in the worker and the contract module
has to stay free of it.

**Changes on the wire are additive, and supervised mode is opt-in.** New members and capabilities
are ignored by old peers, and a client learns what a server can do from `GetServerInfo`. Server
and client can therefore be released separately. Cost: a client has to check capabilities rather
than assume them.

## 12. Tests

Run from `packages/uipath`:

```
pytest tests/cli/test_server*.py tests/cli/test_supervisor*.py
```

| Files | Layer |
|-------|-------|
| `test_server_contract.py`, `test_server_admission.py`, `test_server_job_settings.py` | Contract, admission, job settings. |
| `test_server_job_core.py`, `test_server_cancellation.py` | The job core and stopping. |
| `test_server.py`, `test_server_http.py`, `test_server_ipc.py`, `test_server_transport.py` | HTTP, IPC, composition of channels. |
| `test_server_startup_weight.py` | Loading the command imports nothing heavy. |
| `test_supervisor_cli.py`, `test_supervisor_service.py` | Options and mode switch; `SupervisorService` with fake workers. |
| `test_supervisor_pool.py`, `_spawn.py`, `_fork.py`, `_template.py`, `_worker.py` | Pool and the three kinds of process. |
| `test_supervisor_process_tree.py`, `test_supervisor_resources.py` | Process trees, memory reading. |
| `test_supervisor_e2e.py` | A real supervisor with real workers, for each worker model. |

All are in `tests/cli/`; `tests/cli/utils/supervisor.py` holds the helpers (fake trees, supervisor
and template processes, a recording client). Tests that need Linux, Windows or memory reading are
skipped elsewhere.
