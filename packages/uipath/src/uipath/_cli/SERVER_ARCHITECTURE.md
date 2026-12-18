# Architecture of `uipath server`

## 1. Choosing a server mode

A job executor sends one `RunJob` call per attempt. Choose the mode at startup.

| Mode | Transports | What happens when jobs overlap |
| --- | --- | --- |
| Inline (default) | HTTP, IPC or both | Jobs share one interpreter and wait for an execution lock. |
| Supervised (`--supervisor`) | IPC | Each active job has a worker process. Once all slots are occupied, the supervisor returns `busy` immediately. |

The supervisor always exposes `IPythonRuntimeServer` over IPC and requires `--ipc-pipe`.
Inline mode exposes that interface only with `--ipc-pipe`. Without it, inline mode serves
HTTP only.

The supervisor keeps job code out of the process that accepts requests. Workers can start
before demand arrives, so a ready worker can run a job without waiting for interpreter
startup and preload. A burst can still exhaust the ready workers.

### Integrating a job executor

For example, start a supervisor with four job slots and two ready workers.

```sh
uipath server --supervisor --ipc-pipe example-runtime --max-jobs 4 --spares 2
```

1. Call `GetServerInfo` before routing work. Check `healthy` and the capabilities you need
   (section 4). A capacity snapshot does not reserve a slot. In this example, jobs three and
   four can wait for workers to start. A fifth simultaneous submission gets `busy`.
2. Send a stable `jobKey` and the matching `resumeVersion` on both start and stop. For a
   tenant-bound pool, send `job.organizationId` and `job.tenantId` on every attempt. On resume,
   include the original `job.runtimeVersion`.
3. If `RunJob` returns `busy`, back off or route the attempt elsewhere. A lost RPC response
   leaves the outcome unknown. Check the attempt before resubmitting to avoid running it twice.
4. Check the final `RunJob` result even after `StopJob` succeeds. Associate `usage` with the
   attempt. The supervisor PID is shared by every concurrent job.
5. Before removing the attempt directory, read the configured job result file. A `completed`
   call can leave a job suspended. Persist its resume triggers and collect any output arguments
   referenced by `SetResult` while the files are available (section 5).

Sections 3–6 cover the wire contract and job lifecycle. See section 7 for preload, section 8
for memory accounting and section 9 for configuration.

## 2. Processes

The inline server runs jobs on a worker thread under a lock. The supervised server owns the
client pipe, the table of active attempts and a pool of workers. Each worker serves the IPC
contract on a private pipe. Two worker models are available.

- **Spawn.** The supervisor starts `uipath server --worker`. Each worker loads its own modules
  and waits for the supervisor to attach. This works on every platform.
- **Fork.** On Linux a template process (`--fork-template`) preloads modules once. The supervisor
  asks it to fork workers. Imports and changes made in a worker stay in that worker. The template
  does not learn from completed jobs.

`UIPATH_SERVER_WORKER_MODEL=auto` selects fork on Linux and spawn elsewhere. Section 7 covers
fallback to spawn. Both models default to one job per worker. The pool replenishes the configured
spares as workers are assigned. The diagram shows the two creation paths.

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

The output socket and fork template exist only on Linux. Section 6 defines which child processes
the supervisor can end with each worker.

**Job scope.** Register a job scope provider (`register_job_scope_provider` in `_server_core.py`)
in the process that runs the job. A registration confined to the supervisor never runs in its
workers. Use `UIPATH_SERVER_WORKER_ENV_<NAME>` for settings that belong in workers (section 9).
The `job-scope` capability reports provider registration. If the provider fails on entry, the
worker logs a warning and continues the job without that scope.

**Governance.** The SDK checks governance separately. After applying the job environment,
`cli_run.py` and `cli_debug.py` call `resolve_governance()`. The feature flag
`EnablePythonGovernanceChecker` controls the check. If policy retrieval, policy compilation
or evaluator setup fails, the worker logs a warning and runs the command without the governance
wrapper. Enabling the flag alone does not guarantee policy enforcement.

## 3. Transports

**IPC.** The client connects using the name supplied to `--ipc-pipe`. The server uses
`NamedPipeServerTransport` from `uipath-ipc`, which creates a named pipe on Windows and a Unix
domain socket elsewhere. The message limit is 30 MiB (`_MAX_MESSAGE_BYTES` in `_job_api.py`).
A job call has no server-side execution deadline.

A worker serves `uipath-worker-<supervisor pid>-<worker id>`. The first call attaches the
worker. On Linux the worker accepts only its supervisor (see [Who may connect](#who-may-connect)).
Other platforms rely on OS permissions. On Unix, `uipath-ipc` makes the socket file owner-only.
`remove_stale_pipe` asks `uipath-ipc` for the socket path to clean up after worker exit.
The separate Linux output socket has its own peer check (section 7).

**HTTP.** The inline server can serve an `aiohttp` application (`_server_http.py`).

| Route | Meaning |
|-------|---------|
| `GET /health` | Answers `OK` with status 200. |
| `POST /jobs/{job_key}/start` | Runs `command`, `args`, `environmentVariables`, `workingDirectory` and optionally `resumeVersion`. |
| `POST /jobs/{job_key}/stop` | Takes optional `resumeVersion` and `forceStop` and returns `stopped`. |

HTTP accepts camelCase and PascalCase fields for `run`, `debug` and `eval`. It has no typed
job, tenant or runtime admission, or `GetServerInfo`. The middleware normalizes `Host` by
lowercasing it and removing a port and trailing dot. It accepts `127.0.0.1`, `localhost` and
`[::1]`. Other hosts and POST requests with an `Origin` header get 403. A POST with a body
requires `Content-Type: application/json` or receives 415. An empty stop body is allowed.

A completed HTTP start returns 200 even for a nonzero job exit code. Check `success` and
`exitCode`. Invalid commands, invalid resume versions and bad working directories get 400.
Unexpected failures and a string of `args` with unmatched quotes can produce 500.

On Unix, the default listener lives in a private temporary directory and the socket file has
mode `0600`. The server applies that mode to an explicit `--server-socket` path too. After
listening it posts `{"status": "ready", "socket": "<path>"}` to `/api/python/ack` on the client
socket. It chooses the client path from `--client-socket`, then `UIPATH_SERVER_SOCKET`, then
`/tmp/uipath-server.sock`. On Windows or with `--tcp` the listener uses `127.0.0.1:<port>`
(default 8765) and sends no acknowledgement.

The launch options determine which listeners start.

| Mode | Transports |
|------|------------|
| Inline, no `--ipc-pipe` | HTTP only. |
| Inline, `--ipc-pipe` alone | IPC only. No HTTP listener or acknowledgement. |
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
| `StopJob` | `PythonServerStopJobRequest` | `bool` | Acknowledges a stop for one attempt. See section 6 for confirmation rules. |
| `GetServerInfo` | none | `PythonServerInfo` | Describes the server and its capacity. |

### Run and stop requests

| Member | Meaning |
|--------|---------|
| `jobKey` | Names the job. Must be a GUID, other than all zeros, when output is streamed. |
| `resumeVersion` | Integer for a resumed attempt. Omit it or use null on the first attempt. |
| `command` | `run`, `debug` or `eval`. |
| `args` | A single string, split with shell rules, or a list. |
| `workingDirectory` | Directory the job runs in. |
| `environmentVariables` | Variables added to the job's environment. |
| `streamOutputOverIpc` | Enables log and result callbacks through `IPythonJobApi`. A suspended run skips `SetResult` (section 5). |
| `job` | `PythonJobSettings`, the typed description of the job. |
| `userVariables` | Job variables applied after most typed settings, subject to the identity and governance rules in section 5. |

Both IPC services validate the attempt before lookup. `jobKey` must be a string or null. A JSON
boolean is invalid as a resume version. A malformed attempt returns `failed` on start and false
on stop. The stop request (`PythonServerStopJobRequest`) carries the same `jobKey` and
`resumeVersion` plus a boolean `forceStop`, which defaults to false.

- The pair (`jobKey`, `resumeVersion`) identifies one attempt. Equivalent GUID spellings compare
  equal across IPC and HTTP. Other keys are case-sensitive. A stop for the initial attempt does
  not match a resume. The supervisor can run different resume versions concurrently.
- An unstreamed run can omit the key or send null or an empty string. The supervisor assigns a
  unique internal key, skips duplicate and early-stop matching, and cannot target that run by
  `StopJob`. A stop with an empty key can return true while the anonymous run continues.
- Prefer an argument list. For a string, `shlex.split` can reject unmatched quotes. In that case
  HTTP returns 500, an inline IPC call fails, and the supervisor ends the worker and returns
  `failed` with exit code 1.

### Example of a resumed attempt

Suppose `GetServerInfo` reports `runtimeVersion` of `2.16.13` and advertises `typed-job`,
`memory-limit`, `usage` and `file-confinement`. For a job that started on that runtime, the executor can send
this `RunJob` payload with a 512 MiB limit after preparing the attempt directory.

```json
{
  "jobKey": "a3559a11-7221-4bf3-80bd-d92793484543",
  "resumeVersion": 2,
  "command": "run",
  "args": ["--resume"],
  "workingDirectory": "/jobs/example/resume-2",
  "job": {
    "confineFileAccess": true,
    "organizationId": "example-org",
    "tenantId": "example-tenant",
    "runtimeVersion": "2.16.13",
    "memoryLimitMb": 512
  }
}
```

This example assumes one resumable entry point with its previous state available.
The `--resume` flag instructs the runtime to restore that state. The `resumeVersion`
field identifies the attempt for admission, callbacks and stops. To request a graceful
stop for that attempt, send the same pair in `StopJob`.

```json
{
  "jobKey": "a3559a11-7221-4bf3-80bd-d92793484543",
  "resumeVersion": 2,
  "forceStop": false
}
```

Omitting `resumeVersion` would address the initial attempt. The executor should continue
awaiting the resumed attempt's `RunJob` response.

### Results and server information

`PythonServerRunJobResult` carries `exitCode`, `error`, `reason` and `usage`. When present,
`usage` is a `PythonJobUsage` with `durationSeconds` and `peakMemoryMb`. Clients must accept
missing or null `usage` and `peakMemoryMb` (section 8).

`GetServerInfo` returns a `PythonServerInfo` snapshot.

| Member | Meaning |
|--------|---------|
| `protocolVersion` | `PROTOCOL_VERSION`. |
| `runtimeVersion` | The version of this server. |
| `workerModel` | `inline`, `fork` or `spawn`. |
| `maxConcurrentJobs` | 1 inline or `--max-jobs` supervised. |
| `runningJobs` | 1 while the inline execution lock is held, otherwise 0. The supervisor counts all attempts in the table, including those awaiting workers or exit confirmation. |
| `readyWorkers` | Inline reports `1 - runningJobs`. The supervisor caps live idle workers at the remaining capacity and reports zero when unhealthy. |
| `healthy` | Defaults to true. False during supervisor shutdown or while any worker exit is unconfirmed. |
| `capabilities` | The strings below. |

### Typed settings

All fields in `PythonJobSettings` are optional. The worker maps them to job environment variables
except for `memoryLimitMb` and `runtimeVersion`, which the server consumes directly.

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
| `memoryLimitMb` | Positive integer limit in MiB for a supervised job (section 8). |
| `runtimeVersion` | Runtime label to check on resume (section 5). |
| `confineFileAccess`, `readablePaths`, `writablePaths` | File confinement and additional path grants (section 4). |

With a typed job, the request's `jobKey` also sets `UIPATH_JOB_KEY`. Missing and empty strings
set nothing. Governance booleans are written as `true` or `false`.

### Capabilities

| Capability | Announces |
|------------|-----------|
| `completion-reason` | Results carry `reason`. |
| `concurrent-jobs` | The server runs several jobs at once and answers `busy` beyond `maxConcurrentJobs`. |
| `force-stop` | The supervisor can terminate a worker and request confirmation of exit (section 6). |
| `typed-job` | The server understands `job` and `userVariables`. |
| `memory-limit` | The supervisor can apply a sampled private-memory limit (section 8). |
| `usage` | Worker results include duration and a nullable peak memory measurement. |
| `job-scope` | Workers report a registered job scope provider. Entry can still fail (section 2). |
| `file-confinement` | Workers can confine a job to the requested file access rules. |

Inline advertises `completion-reason` and `typed-job`, plus `job-scope` when a provider is
registered. A supervisor always advertises `completion-reason`, `concurrent-jobs`, `force-stop`,
`typed-job` and `usage`. It adds `memory-limit` when the memory probe is available.

The supervisor learns worker capabilities through `GetServerInfo` at attachment. It advertises
`job-scope` or `file-confinement` when the newest worker and every live ready worker report
the corresponding capability. Before the first worker attaches, the pool reports no worker
capabilities.

### Reasons and exit codes

| Reason | Exit code | Set by |
|--------|-----------|--------|
| `completed` | 0 | The command exited successfully. The job can still be suspended (section 5). |
| `failed` | Job's nonzero code or 1 | The job or server failed, including malformed requests and duplicate attempts. |
| `stopped` | 143 (`EXIT_CODE_STOPPED`) | A stop prevented dispatch or the worker cooperated with cancellation. |
| `killed` | 143 | The supervisor terminated the worker on request or after a failed graceful stop. |
| `crashed` | Worker's exit code or 1 | The worker connection broke before a result arrived. |
| `busy` | 75 (`EXIT_CODE_BUSY`) | Capacity is full or admission is paused pending worker exit. |
| `runtime_mismatch` | 78 (`EXIT_CODE_REFUSED`) | The runtime label requested on resume differs from the server’s label. |
| `tenant_mismatch` | 78 | Tenant, organization or identity-variable checks failed. |
| `memory_limit` | 137 (`EXIT_CODE_MEMORY_LIMIT`) | A live job exceeded its sampled memory limit. |
| `confinement_unavailable` | 78 | The supervisor or worker could not provide the requested file confinement. |

Use `reason` when available. A job that exits with 143 on its own reports `failed`. The same
code can accompany `stopped` or `killed`, and a crash can share code 137 with `memory_limit`.
Inline returns `completed`, `failed`, `stopped`, the two mismatch reasons and
`confinement_unavailable` for a request that needs confinement. If a worker omits
`reason`, `reason_for_exit_code` maps 0 to `completed`, 143 to `stopped` and other codes to `failed`.

### Compatibility rules

Treat new wire fields as optional and ignore unknown capability strings. An older client can
still send a request, but it must handle `busy` when moving from inline queuing to supervised
execution. If a result lacks a reason, fall back to `exitCode`.

A server that lacks `GetServerInfo` supports no discoverable capabilities. Use one job at a
time and plain `environmentVariables` for legacy operation. Distinguish an unsupported method
from a lost connection. A server without `typed-job` can ignore `job` and `userVariables`
silently. If a caller requires a capability, use a server that advertises it.

### File confinement

For shared execution, the executor should give each attempt its own directory. Keep other
attempts' directories outside every path the worker can read, including the server's import
search path. The executor supplies the trusted paths. A grant on a directory includes its
subdirectories.

1. Check for `file-confinement` in `GetServerInfo` before sending a job that needs it. Older
   runtimes can ignore unknown fields. If the capability is missing, choose a suitable server
   or a dedicated execution environment.
2. Set `job.confineFileAccess` to true and supply an absolute `workingDirectory`, as in the
   resumed attempt above. Use `job.readablePaths` and `job.writablePaths` for any additional
   absolute paths. Grant only what this attempt needs.
3. Handle `confinement_unavailable` (exit code 78) even after a successful capability check.
   Worker availability can change between calls. The supervisor refuses before acquiring a
   worker if the pool lacks the capability. A worker can also refuse during setup. In either
   case the job code has not run. Keep the confinement requirement on any retry.

The worker probes the host kernel at runtime. It needs Linux [Landlock ABI 3 or later](https://docs.kernel.org/userspace-api/landlock.html#truncating-files)
to restrict both writes and file truncation. An older or unavailable ABI leaves ordinary jobs
available. Only a single-threaded, single-use forked worker can advertise this capability.
Spawned workers, including the fallback in section 7, cannot offer it even with a reuse limit of one.
If the pool switches to spawn while a job is waiting, the supervisor checks the acquired
worker before dispatch. Refusing an incompatible worker leaves the tenant unbound.

Landlock applies to the worker and the threads and child processes it creates. It cannot be
undone. The worker consumes an early stop before it changes the process. Before applying the
rules, it removes its own listening socket file while retaining the supervisor's open connection.
It creates the default temporary directory only after the rules take effect.
A confined worker cannot take another assignment. The supervisor retires it even on failure.

- **Writable paths** include `workingDirectory`, `job.jobWorkingDirectory`, `job.writablePaths`
  and `/dev/null`. The job can also read these paths.
- **Readable paths** include the interpreter directories, executable and absolute `sys.path`
  entries, the certificate store, system paths such as `/usr`, `/lib` and `/bin`,
  `job.packageDirectory`, `job.governanceDirectory`, `job.sslCertFile`, `job.sslCertDir`,
  an absolute `job.configPath` and `job.readablePaths`. The runtime builds these rules before
  applying job variables. A variable cannot add a grant.
- **System configuration.** The default rules grant individual files for the loader, name
  resolution, time zone, MIME types, OS version and TLS. They omit the `/etc` directory.
  Certificate roots still come from the interpreter and the host. A directory grant covers
  its entire subtree, so check the interpreter search path and explicit directory grants
  as well. If a package needs another configuration file, grant that file in
  `job.readablePaths`.
- **Temporary files** default to `<jobWorkingDirectory>/__uipath/tmp` when the executor
  supplies a job directory. A relative directory is resolved from `workingDirectory` and
  adds no grant. Otherwise the worker uses `<workingDirectory>/__uipath/tmp`. A supplied
  `TMPDIR` takes precedence and still needs write access.
  Using a shared cache as `workingDirectory` grants it write access even if it is also
  listed as the package directory. The executor must supply private writable paths.
  If the worker cannot create the default directory, it returns `failed` (exit code 1).
  Check the attempt directory and permissions before retrying.
  Clients opening named IPC pipes by name use their own temporary directory to locate them.
- **Grant boundaries.** The server rejects the filesystem root and rechecks the opened
  descriptor when constructing the ruleset. The executor must control the grant paths.
  Landlock does not cover every [file metadata operation](https://docs.kernel.org/userspace-api/landlock.html),
  including permission changes. Use OS ownership and separate mounts when these matter.
- **Shared memory** in `/dev/shm` is outside the default grants. Python `multiprocessing`
  locks, queues and process pools that use it can raise `PermissionError`. Adding `/dev/shm`
  to `job.writablePaths` shares that directory with other jobs that have the same access.
- **Path validation** rejects malformed grants with `failed`. Both read and write
  grants exclude `/proc` and paths below it, including resolved symlink targets.
  Missing paths get no rule. The server does not create a missing working directory.

This capability limits filesystem access. Network access, filesystem socket connections
and already open descriptors need separate controls. On ABI 5 and later the worker withholds
the device-control right on all path grants. ABI 6 and later also restrict signals
and abstract Unix socket connections outside the worker's Landlock domain.

### Who may connect

**Linux supervisor startup requires child subreaper mode.** The supervisor asks the
kernel to [adopt orphaned descendants](https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html)
before it creates a worker pool or opens the client pipe. If the kernel refuses, the
command reports an error and exits. The executor should treat this as a startup failure.
Inline operation and other platforms do not require this setting.

Start the supervisor as a child of the executor. Give both processes the same PID
namespace and mount `/proc` for it. Before starting the pool, the supervisor checks
that [`NStgid`](https://man7.org/linux/man-pages/man5/proc_pid_status.5.html) in
`/proc/self/status` contains exactly its own PID. A list of IDs means the mount
belongs to an ancestor namespace. Missing or inconsistent data stops startup so
the supervisor never uses a socket PID to read an unrelated process. A supervisor
running as PID 1 is the ancestor of other processes it starts in that namespace.
File confinement alone does not determine who may connect to a Unix socket.

- **Client pipe.** Linux records the [peer credentials](https://man7.org/linux/man-pages/man7/unix.7.html)
  when a connection is established. The supervisor accepts itself and clients it can
  trace outside its process tree. It follows parent PIDs in `/proc`, retrying an
  incomplete walk up to three times in total. The limit is 64 steps per walk. It closes
  connections from descendants, peers without a usable PID and peers whose ancestry
  cannot be determined. The client receives no RPC result on such a connection.
- **Connection lifetime.** On Linux with `SO_PEERPIDFD` support, the checked pipes
  ask the socket for a handle to the original connector after the PID check. They
  [poll the handle](https://man7.org/linux/man-pages/man2/pidfd_open.2.html) without
  waiting and close it before dispatch. If the connector has exited or the check
  fails, the connection is refused. Older systems keep the PID checks, which cannot
  establish that a PID was never recycled. This check runs at admission only.
- **Worker pipe.** Each supervised worker accepts only its supervisor's PID. A spawned
  worker receives that PID through `--parent-pid`. A forked worker receives it from
  the template. The check needs no `/proc` access in a confined worker.
- **Output socket.** The output hub checks the forked worker's PID against the expected
  worker ID before attaching its output (section 7). The three channels use the same
  Linux peer credential reader.

The supervisor scans for exited children every five seconds off the event loop. On the
event loop it checks ownership immediately before collecting each exit status. It leaves
the fork template and spawned workers to their normal asyncio waiters. For a known
forked worker adopted after template loss, it checks ownership and start time, then
ends the original group before collecting its leader. While the template owns a worker,
the supervisor targets the worker with a PID file descriptor or asks the template
to stop the matching child. The template cleans up the group before reaping. Processes
that leave the group and the loss of all cleanup owners require host supervision.

The log limits
refusals to one entry per reason per second and reports the suppressed count on the next
entry for that reason.

These checks distinguish processes by their relationship to the supervisor. They do
not authenticate a particular external executor or replace OS permissions. A numeric PID
can be reused between connection and lookup. Keep unrelated processes outside the
server's OS account and namespace. Windows and macOS continue to use OS permissions.

## 5. A job from start to end in the supervised server

### Admission and dispatch

`SupervisorService.RunJob` checks a request in the following order.

1. **Validate the attempt and typed settings.** Reject invalid attempt fields, a malformed `job`
   or typed settings with the wrong field types as `failed`. For a typed request, each variable
   map must contain string keys and values. A null map counts as empty.
2. **Check admission.** For a resume, a nonempty `job.runtimeVersion` must match the runtime
   label exactly. Both IPC services use the label captured at startup for admission and
   `GetServerInfo`. The label comes from `--runtime-version`, then `UIPATH_SERVER_RUNTIME_VERSION`,
   then the installed `uipath` version, with `unknown` as the fallback. The supervisor passes
   its resolved label to the template and workers. A worker-only override cannot change it.
   Check identity overrides and the tenant reservation described below. An untyped request bypasses these checks.
3. **Check command and server state.** An invalid command or a closing server returns `failed`.
   An unconfirmed worker exit pauses admission and returns `busy`. Otherwise, consume a matching
   early stop, reject a duplicate active attempt as `failed`, then check capacity. When full,
   return `busy` without starting the job.
4. **Reserve a slot and acquire a worker.** The attempt enters the table before waiting for a
   worker. The pool gives it a live idle worker or creates one. If a creation fails and there
   are fewer creations in progress than waiting callers, the oldest waiter gets a failure.
   A stop can cancel the wait.
5. **Dispatch.** A worker eligible for reuse needs an initial process list. Recheck stops after
   that read. Start measuring duration and memory when scheduling the worker's `RunJob` call.
   The worker changes directory in its own process before starting the command.

### Tenant binding

`Admission` compares nonempty tenant IDs without regard to case. If both sides specify an
organization, those IDs must also agree. Each active attempt reserves its identity until it
leaves the job table. Once a tenant is reserved or bound, a typed request must name that
tenant. A missing, empty or different tenant ID returns `tenant_mismatch`.

If acquisition fails, a stop prevents dispatch or the worker confirms a failure before the
command starts, the supervisor releases only that attempt's reservation. Failure to apply
the requested rules returns `confinement_unavailable`. Failure to prepare the temporary
directory or enter the working directory returns `failed`. In both cases the supervisor
retires the worker. A command that started and returned the same exit code binds the tenant.

The supervisor also releases the reservation when a worker confirms that argument parsing
failed or a cooperative stop took effect before the execution lock was acquired. The client
receives `failed` or `stopped`, respectively. A stop after execution starts keeps the binding.

On every other dispatched outcome, the supervisor binds the tenant for the server's lifetime
before removing the reservation. This includes command errors, forced termination and lost
replies. A later job from the same tenant can supply an organization missing from the binding.

Inline IPC reserves the identity while the request waits for the execution lock. It commits
the binding after successfully entering the working directory. A queued stop or a failed
directory change releases the reservation. A job without a typed tenant ID cannot bind the server.
Legacy IPC and HTTP callers can omit identity metadata, so the executor must still route
requests to the right server.

### Per-job files

Give each concurrent attempt a private writable working directory. Keep a shared package cache
read-only and make its entry points and project files available to the job. The Functions
runtime looks up the project in the working directory. A separate `job.configPath` with its
own `runtime.dir` keeps results, logs and state apart, but code can still write relative files.
The supervisor does not reject duplicate directories. Supply a private `TMPDIR` in the
job's environment at dispatch. On POSIX, keep the launch-time `TMPDIR` shared so both
ends of each IPC connection can locate the socket (section 9).

### Environment precedence

The worker applies these layers over its initial environment. Later layers win. Without a
typed `job`, only the first layer applies.

1. `environmentVariables` supplied by the executor.
2. Typed fields from section 4, including `UIPATH_JOB_KEY`, except for the fields in step 4.
3. `userVariables`, subject to the checks below.
4. Nonempty `job.projectId` and the supplied typed governance settings. A user variable can
   supply `UIPATH_PROJECT_ID` when the typed project ID is empty.

A typed request that sets `UIPATH_TENANT_ID`, `UIPATH_ORGANIZATION_ID`, `UIPATH_URL`,
`UIPATH_ACCESS_TOKEN` or `UNATTENDED_USER_ACCESS_TOKEN` through `userVariables` must include
both nonblank typed IDs. The effective ID overrides must match the typed values ignoring case.
A mismatch or missing ID returns `tenant_mismatch` before dispatch. URL and token overrides keep
their precedence. Admission does not authenticate the credentials used for later API calls.

The worker filters `UIPATH_GOVERNANCE_ENABLED`, `UIPATH_GOVERNANCE_DIR`,
`UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces`,
`UIPATH_FEATURE_EnablePythonGovernanceChecker` and every `UIPATH_SERVICE_URL_*` name
from `userVariables` regardless of case. Only the host can supply these settings, even
when the request includes both IDs. For local development, set a per-service route in
the host environment or the executor's `environmentVariables`. The separate `UIPATH_URL`
override still follows the ID checks above.

On Windows all environment names are case-insensitive and the last spelling wins.
After the job, the worker restores its environment and working directory.

### Output and completion

The supervisor relays `IPythonJobApi` callbacks to the current client. With
`streamOutputOverIpc` enabled, a valid nonzero GUID is required before dispatch. Token renewal
can also use the relay when streaming is off. A detached relay drops `SendLog`, returns false
for `SetResult` and raises `RuntimeError` for `GetUserAccessToken`.

Keep the following files accessible to the executor until it has collected the result.

- **Job result.** For a run with a job ID, the runtime writes its status to the configured
  result file (by default `__uipath/output.json`). A suspended run can return exit code 0
  and `completed` from `RunJob` without calling `SetResult`. Check the file for
  `"status": "suspended"` and persist `resume` or `resumeTriggers` before cleanup.
  A missing callback alone cannot establish suspension because delivery can also fail.
- **Output arguments.** For a streamed result, `SetResult` supplies `outputArgumentsFilePath`.
  Read or copy the JSON at that path before removing the directory. The callback leaves
  `outputArguments` unset. This separate file contains the output arguments only.

Worker stdout and stderr go to the supervisor console. `OutputHub` labels lines by job, worker
or template and preserves the label of a partial line across job changes. The queue holds at
most 10,000 lines and 16,777,216 characters. The hub drops excess output and reports the count
when space permits. At shutdown it waits up to five seconds for readers and up to five more
for the queue to drain.

The supervisor limits the displayed job key to 128 characters and replaces brackets and
nonprinting characters. The original key identifies the attempt. The worker captures UTF-8
output and restores the job's `PYTHONIOENCODING` setting before loading the CLI. A forked
worker flushes its own log handlers on normal exit. At retirement the pool allows up to one
second for output to drain before closing the stream, even if a helper still has it open.

The supervisor uses the worker's exit code, error and reason and adds usage (section 8).
If the worker connection breaks, the supervisor waits up to five seconds for the exit code,
terminates the worker if needed and reports `crashed`. A confirmed memory-limit kill keeps
its own reason even if a late success arrives. Before returning the result, the supervisor
removes the attempt from the table and releases the worker to the pool. Retirement runs
asynchronously. Section 6 covers the additional wait after a forced stop.

### Worker reuse

Forked workers always run one job. Spawned workers also default to one job. Set
`UIPATH_SERVER_WORKER_REUSE_LIMIT` above 1 to allow a spawned interpreter to serve successive
jobs. Its imported modules and other interpreter state can persist.

The pool skips both process checks on a worker's last assignment. Otherwise
reuse requires a live worker, a `completed` or `failed` worker result, no kill and no new
processes in the final, refreshed list. A missing, empty or failed process list, or a read
taking over two seconds, prevents reuse. This also applies on systems such as macOS where
the POSIX implementation cannot enumerate the group through `/proc`.

The pool retires idle workers above `--spares` after 60 seconds. Retirement closes the worker
pipe, waits up to ten seconds for exit, then kills the tree if necessary.

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Supervisor
    participant P as Pool
    participant W as Worker
    C->>S: RunJob
S->>S: Validate request and check capacity
    alt refused or at capacity
        S-->>C: Result without dispatch
    else slot available
        S->>P: Reserve attempt and acquire worker
        P-->>S: Attached worker
        S->>S: Check pending stops
        S->>W: Dispatch RunJob
        W->>S: Job callbacks
        S->>C: Forward callbacks
        W-->>S: Worker result
        S->>S: Settle the tenant reservation
        S->>P: Release after cleanup checks
        P->>P: Reuse or retire and refill spares
        S-->>C: Result with reason and usage
    end
```

## 6. Stopping

`StopJob` acknowledges a request for one attempt. A true reply can mean that the stop arrived
before the start, that the job cooperated, or that it finished during the stop. Read the
`RunJob` result to learn how it ended. Both services remember a stop for an unknown attempt
for 60 seconds (`EARLY_STOP_TTL_SECONDS`). A matching keyed start consumes it and returns
`stopped` without running.

### Inline and worker cancellation

`stop_execution` cancels a queued attempt before it takes the execution lock. For a running
job it cancels the root task, waits `STOP_GRACE_SECONDS` (30 seconds), then cancels every
task on the job's event loop and waits `STOP_ESCALATION_SECONDS` (10 seconds). Inline
`forceStop` shortens each wait to five seconds. If the job still runs, the call returns false.
An uninterruptible call can require process termination. The core retains the execution lock
until the job thread exits, even when the caller disconnects.

### Supervised cancellation

| State | Action |
| --- | --- |
| Waiting for a worker | Cancel acquisition. The attempt ends as `stopped` without dispatch. |
| Reading the initial process list | Recheck stop flags before dispatch. A graceful stop can return `stopped`. A forced kill requires exit confirmation. |
| Running, graceful request | Forward `StopJob` to the worker. Wait up to `UIPATH_SERVER_STOP_TIMEOUT_SECONDS` (42 seconds by default). Preserve a result that wins the race. Escalate if the worker refuses, fails or times out while the job remains active. |
| Forced stop or escalation | Detach the callback relay, signal the worker tree and cancel the outstanding worker call. Wait up to `KILL_CONFIRM_SECONDS` (10 seconds) for confirmation and cleanup. |
| Exit unconfirmed | Return false to a further stop. Keep the attempt and its capacity slot until exit is confirmed. |

A fork template normally reports worker exits to the supervisor. After a kill, the supervisor
allows two seconds for that report. If the template stays connected and silent, the
supervisor retires it, confirms the exit independently and creates a new template on demand.
Unrelated workers run in their own process groups and can finish.

**An unconfirmed exit pauses admission.** A failed kill or an overdue exit sets `healthy`
to false and `readyWorkers` to zero. Other running jobs continue. New submissions that pass
validation and admission checks receive `busy`. The supervisor retries termination and exit
checks at roughly one-second intervals. Once all outstanding exits are confirmed, admission
resumes unless the server is closing. This also covers a force stop during the final process
scan and a worker terminated for exceeding its memory limit.

**Client disconnect.** Once accepted, a graceful stop continues even if its `StopJob` caller
disconnects. The worker's acknowledgement and job-scope teardown share one deadline.
If the server's `RunJob` task is cancelled, the supervisor abandons any pending acquisition.
For an assigned worker it detaches the relay and starts or joins the graceful stop when
applicable. It then kills the worker, waits for exit and retires it. The attempt stays in
the table during cleanup. Closing a client-side wait alone does not establish that the server
received a cancellation.

### Process lifetime

- **Linux.** Spawned workers start a new session and forked workers call `os.setsid()`.
  The supervisor checks a spawned worker's process file descriptor (pidfd) for exit. Without
  a pidfd it checks the start time, or uses `waitid` without reaping if that time is unreadable.
  Termination signals the process group with `SIGKILL`. The template kills the group before
  reaping a forked worker, while the group ID still belongs to that worker. A process that
  leaves the group can outlive the worker. The same group boundary applies on other POSIX
  systems, even where enumeration is unavailable.
- **Windows.** The supervisor starts the process suspended, assigns it to a Job Object and
  resumes it. Termination ends the Job Object with exit code 137. Kill-on-close ends remaining
  members when the supervisor's handle closes.
- **Orderly shutdown.** On Ctrl-C or a handled SIGTERM (POSIX), the supervisor closes the pipe,
  closes admission, kills active workers without a graceful stop, retires the pool and drains
  the output hub. Only shutdown can hand an unconfirmed worker to the pool for final retirement.
  A run whose kill remains unconfirmed at shutdown reports `failed`.
- **Lost supervisor.** An unattached worker exits after `ATTACH_TIMEOUT_SECONDS` (300 seconds).
  On POSIX it also checks its parent every 0.5 seconds until the first call. After attachment,
  workers monitor the pipe connection. On disconnect they begin shutdown and arm a 30-second
  exit timer for a stuck job. On Linux a spawned worker requests a parent-death signal during
  preload and restores the previous setting before serving. A spawned POSIX worker whose
  parent is gone ends its own process group on detach. The fork template exits on control socket closure. A forked worker that
  loses its template ends its own group as it exits.

## 7. Preloading and fork safety

### What gets imported

`preload_modules` in `cli_server.py` loads `DEFAULT_PRELOAD_MODULES` (`pysignalr.client`,
`socketio`, `httpx`, `pydantic`, `pydantic_function_models`, `click` and `rich`) plus names
from callables registered under `uipath.preload`. Inline and spawned workers do this before
serving. Already loaded and absent modules are skipped. A provider exception or an import
raising `ImportError` generates a warning. A different exception during import can abort
startup in that process.

The Linux template initializes the runtime factories, collects exclusions, runs the filtered
preload, then imports `WORKER_MODULES` from `_worker.py`. These include `uipath_ipc`, `_job_api`,
`_server_core`, `cli_server_ipc` and `_supervisor._output`. It calls `gc.collect()` and
`gc.freeze()` to reduce copy-on-write costs before reporting readiness.

Packages can supply exclusion names through `uipath.preload.not_fork_safe`. The supervisor
deployment can add comma-separated names through `UIPATH_SERVER_NOT_FORK_SAFE_MODULES`.
Filtering skips the named modules and their submodules during direct preload. It cannot
prevent indirect imports or undo imports during factory initialization. A failing exclusion
provider produces a warning and startup continues. Package CI should exercise the installed
preload set, check that `workerModel` is `fork` and run jobs in separate forked workers.
A job completing after fallback to spawn would otherwise hide a fork regression.

### Template readiness and worker attachment

1. The supervisor waits up to 300 seconds for the template's readiness report. It requires
   one native thread, zero sockets other than the control socket and no explicitly excluded
   name already present in `sys.modules`. The template must retain the default `SIGCHLD`
   handling to collect child exits. A violation raises `TemplateNotForkSafe`.
2. On a fork request, the child closes its copy of the control socket, starts a new session,
   connects stdout and stderr to the output socket, reseeds NumPy if loaded and serves its
   own IPC pipe. The child clears inherited `atexit` callbacks before startup. On normal exit
   it runs its own exit hooks and flushes streams before `os._exit`.
3. `OutputHub` accepts one stream for the expected worker ID. It checks the kernel's
   `SO_PEERCRED` PID against the PID reported by the template. An early connection waits for
   that reply. A missing, mismatched or duplicate peer cannot claim the label. The request,
   reply and output verification share the 30-second `FORK_TIMEOUT_SECONDS` budget.
   If verification fails the supervisor discards that worker. A lost template during
   verification uses the same one-restart budget as a lost fork request.
4. Both models attach through the private worker pipe. The supervisor calls `Register` and
   `GetServerInfo` with retries within a separate `WORKER_START_TIMEOUT_SECONDS` budget
   (300 seconds). If a forked worker fails to attach because its template disappeared,
   creation uses the same one-restart budget. Only an attached worker can enter the ready pool.

### Fallback

If a fork request times out waiting for the template, the supervisor terminates the template
and fails that creation. The next creation can start a new template. A lost template gets
one restart attempt per creation. If startup fails, the template is unsafe or recovery fails,
`_ForkOrSpawnFactory` switches to spawn for the rest of the supervisor's lifetime.
`GetServerInfo.workerModel` then reports `spawn`. Existing forked workers remain single-use.
Loss of the template alone does not stop jobs already running.

### Checking the preload

Run `uipath server --check-preload --json` on Linux in the same environment as the
deployed server, with the consumer packages installed. Use it in package or image CI
alongside a test that starts a supervisor and runs jobs on forked workers. The check
itself starts no server. It can only see the packages and settings present at check time.

- **Exit 0** on Linux means the template passed its readiness checks and the trial
  fork succeeded. Other platforms skip the check and return 0 with `supported: false`
  and `fork_safe: null`. A CI job that requires fork support should also verify
  `supported` and `fork_safe`.
- **Exit 1** means the template cannot fork safely. Read `problems` for the failed
  conditions. If a module creates a persistent thread or socket at import time, defer
  that work or register the module in `uipath.preload.not_fork_safe`.
- **Exit 2** means the check could not produce a verdict. Read stderr before parsing
  stdout. A provider in `uipath.preload` or `uipath.preload.not_fork_safe` that fails
  to load, raises an exception or returns malformed names prevents a verdict. Each
  provider must yield nonempty module names without surrounding whitespace. A single
  string is invalid. During normal startup the runtime logs provider exceptions and
  continues with the remaining providers.

Omit `--json` for a text report. With `--json`, stdout contains one JSON object when
a report is available. The check cannot be combined with server modes, IPC or HTTP
options, `--max-jobs`, `--spares` or internal worker and template options.

The check starts a child interpreter with the template environment, including worker-only
settings, and the same Python interpreter options. A changed `SIGCHLD` handler blocks
the trial fork just as it blocks the template. The check initializes the runtime
factories, reads both provider groups and imports
the eligible preload modules in server order, followed by `(worker modules)`.
A missing optional module or a module that raises `ImportError` gets `imported: false`
and an explanation in `error`. Other import exceptions end the check with exit 2.

The first three entries in `modules` cover `(runtime factories)`, `(fork exclusion providers)`
and `(preload providers)`. Check their `sources` for work that began during discovery,
before the first named module was imported. For each stage and module, the report
records elapsed time and increases in native thread count,
open sockets, child processes and resident memory. When Python emits an audit event,
the report includes the source location. A thread started in compiled code may only
show up in the count. The check reports child processes without waiting for them. The
probe writes its report to a separate inherited file descriptor, flushes diagnostics
and exits directly. A non-daemon thread or multiprocessing helper cannot hold up normal
interpreter shutdown and hide the verdict.

The probe uses the template's UTF-8 output setup and worker environment. Standard input
is the null device. The parent drains a pipe, keeps the first 1 MiB plus a truncation
indicator and forwards it to stderr even on the 300-second timeout. The caller's streams
do not affect the socket count. If a helper still owns a writer when the report completes,
a separate reader discards late output until the last writer closes or ten seconds elapse.
Long-lived helpers should redirect their output. The CLI does not wait for this reader.

The supervisor and the check use the same `fork_blockers` rule. The template must have
one native thread, zero open sockets and no loaded module marked as excluded. If any
condition fails, the check skips the trial fork and reports `fork_ok: null`. Otherwise
a forked child collects garbage, logs a message, starts and joins a thread, writes a
completion marker and must exit successfully within 30 seconds. A callback that exits
before the marker fails the trial even with exit code zero. The probe kills and reaps a
stalled trial child and reports `fork_ok: false` (exit 1). The parent's watchdog allows
two more seconds for that cleanup. If a callback blocks the probe itself, the parent
ends its process group and reports a timeout without a verdict (exit 2). The overall
check timeout continues to apply.

## 8. Memory limit and usage

A positive integer `job.memoryLimitMb` requests a **sampled limit on private memory**.
Absent, zero or negative values leave the limit disabled. The supervisor still collects usage.
Check `typed-job` and `memory-limit` before relying on enforcement and `usage` before relying
on reported measurements. Inline mode does not enforce a limit or report usage.

| Platform | Processes and measurement |
| --- | --- |
| Linux | Worker and members of its process group. Sum `Private_Clean`, `Private_Dirty` and `Private_Hugetlb` from `/proc/<pid>/smaps_rollup`, falling back to the same fields in `smaps`. |
| Windows | Processes in the worker's Job Object. Sum `PrivateUsage` from the process memory counters. |
| Other | Duration only. The supervisor omits `memory-limit` and leaves `peakMemoryMb` null. |

**Sampling.** Start a read at dispatch. Target one read every 0.5 seconds
(`MEMORY_POLL_SECONDS`), measured from the beginning of each read. A slow read can delay the
next one. Reads run off the event loop. Linux shares a process scan for 250 ms after it
completes. Concurrent readers wait at most 250 ms for an in-progress scan before starting
their own. A forced refresh skips that wait. A superseded scan cannot replace the cache.
The sampler rechecks a cached child's start time before charging it to the job.

**Enforcement.** Sum readable processes in bytes. When that total exceeds the limit of a
running job, kill its worker tree and report `memory_limit` with exit code 137. A job can cross
the limit during a graceful stop. A reading that arrives after the call finishes cannot trigger
a kill. If the platform ends the worker first, the supervisor can instead report `crashed`.

**Accuracy.** Private pages include the worker's own baseline. Linux excludes pages shared
with the template. Using `RssAnon` as a fallback would charge those pages to each forked worker.
Exited processes count as zero. Unreadable processes are skipped, and an exception in the
probe logs one warning per job and sampling retries. If no reading is available, the sample
contributes no peak. A persistently unreadable process can exceed its limit. A process read has
a two-second deadline. Sampling can retry while the original OS read is still blocked.
Each worker can have at most two outstanding reads, so one stalled job cannot consume its
neighbours' readers. The supervisor also limits total reads to twice the configured job count.
Each read holds both slots until it returns, including after a timeout. When either limit is
reached the sampler skips that poll. Reader threads do not hold up interpreter exit.

Sampling can also miss short peaks, Linux descendants outside the group and memory shared
only among members of the same job. A deployment requiring a hard per-job bound needs
OS-level enforcement for each job. A container-wide limit can affect all jobs in the container.

**Usage.** `durationSeconds` measures the worker call, excluding acquisition, final sampling
and exit confirmation. The supervisor allows up to one more sampling interval for an in-flight
read. `peakMemoryMb` is the highest sampled total rounded up to whole MiB, or null if no
measurement was available. Dispatched calls can report usage even after a failure or kill.
Refusals, `busy` and stops before dispatch have null `usage`.

## 9. Configuration

Options of `uipath server`. A command-line value wins over its environment variable.

| Option | Environment variable | Default | Meaning |
|--------|----------------------|---------|---------|
| `--client-socket` | `UIPATH_SERVER_SOCKET` | `/tmp/uipath-server.sock` | Unix socket the HTTP ready ack goes to. |
| `--server-socket` | | `<private temp dir>/s` | Unix socket the HTTP server listens on. |
| `--ipc-pipe` | | none | Pipe name of the IPC channel. |
| `--port` | | 8765 | TCP port of the HTTP server (Windows or `--tcp`). |
| `--tcp` | | off | HTTP over TCP also on Unix. |
| `--supervisor` | `UIPATH_SERVER_SUPERVISOR` | off | Supervised IPC mode. Requires `--ipc-pipe`. |
| `--max-jobs` | `UIPATH_SERVER_MAX_JOBS` | 8 | Concurrent slots. Minimum 1. |
| `--spares` | `UIPATH_SERVER_SPARES` | 1 | Idle workers to keep ready. The value is nonnegative and capped at `--max-jobs`. |
| `--check-preload` | | off | Check fork compatibility and exit. |
| `--json` | | off | Print the preload report as JSON. Requires `--check-preload`. |
| `--runtime-version` | `UIPATH_SERVER_RUNTIME_VERSION` | installed `uipath` version, else `unknown` | Version the server reports and a resumed job must have started on. |

The remaining settings use environment variables only.

| Variable | Default | Meaning |
|----------|---------|---------|
| `UIPATH_SERVER_WORKER_MODEL` | `auto` | `auto`, `fork` or `spawn`. `fork` on a platform other than Linux warns and uses spare workers. |
| `UIPATH_SERVER_WORKER_REUSE_LIMIT` | 1 | Maximum assignments per spawned worker. Minimum 1. Forked workers always get one. |
| `UIPATH_SERVER_STOP_TIMEOUT_SECONDS` | 42 | Graceful stop deadline in seconds. Must be finite and positive. |
| `UIPATH_SERVER_NOT_FORK_SAFE_MODULES` | none | Comma-separated exclusions for direct template preload. |
| `UIPATH_SERVER_WORKER_ENV_<NAME>` | none | Pass the value as `<NAME>` in spawned workers and the fork template. On POSIX, `TMPDIR` must match the supervisor's directory. |

Invalid supervisor settings produce a usage error. An explicit `--supervisor` without an
IPC pipe or with HTTP options also produces a usage error. If only the environment enables
supervision in this configuration, the server warns and uses inline mode. Inline mode warns
and ignores `--max-jobs` and `--spares`.

The supervisor uses the internal options `--worker`, `--fork-template`, `--control-fd`,
`--output-socket` and `--parent-pid` to launch its processes. Child processes use the same
interpreter, with options that reproduce its flags, warning settings and `-X` options.
The template defaults `OPENBLAS_NUM_THREADS` to 1 unless already set.

At startup the supervisor CLI loads the launch directory's `.env` with overrides enabled.
It then collects worker-only settings, removes the prefixed names from its environment
and logs names only. It ignores an empty suffix. Spawned workers and the fork template
inherit the resolved environment with the unprefixed settings applied over it. They skip
the second `.env` load. The supervisor passes its runtime label through `--runtime-version`,
which takes precedence over worker settings. Forked workers inherit the template environment.
Setting a prefixed name in a job cannot change the launch environment.

On POSIX, set the shared IPC directory through `TMPDIR` on the supervisor.
A different `UIPATH_SERVER_WORKER_ENV_TMPDIR` is a startup error. The supervisor uses its
own spelling for equivalent paths. Section 5 covers temporary files created by the job.

The pool starts at least one worker to discover capabilities, even with `--spares 0`.
If the template reports that the first warmup fork failed, the supervisor retries it once.
The pool replaces a worker lost between readiness checks. A creation failure, a failure to
attach or a worker that fails its first liveness check can abort startup before the public
pipe opens. Once the initial workers are ready the supervisor starts serving and prints
`Supervisor listening on pipe '<name>' (<model> workers, up to <n> jobs at once)`.

## 10. Module map

All files are in `packages/uipath/src/uipath/_cli/` unless stated.

| File | Responsible for | Must not import |
|------|-----------------|-----------------|
| `cli_server.py` | Options, mode selection and `preload_modules`. | Job-running code and `aiohttp` at load time. |
| `_server_contract.py` | Wire types, capabilities, reasons, exit codes and timing constants. | Job-running code. |
| `cli_server_ipc.py` | `PythonRuntimeService` and `start_ipc_server` for inline IPC. | |
| `_server_core.py` | Job environment and directory, serialization, stops and early stops. | |
| `_server_http.py` | HTTP listener, acknowledgement and request checks. | |
| `_server_admission.py` | Runtime and tenant checks (`Admission`). | |
| `_server_job_settings.py` | `job_environment`, `malformed_job` and `identity_variable_error`. | |
| `_server_confinement.py` | Landlock confinement: `confine`, `confinement_paths`, `landlock_abi`, `thread_count`. | Anything from the job-running code. |
| `_supervisor/_config.py` | `SupervisorConfig`, defaults, environment variable names. | |
| `_supervisor/_app.py` | Supervisor entry point, SIGTERM handling, worker factory selection and fallback. | Job-running code. |
| `_supervisor/_service.py` | `SupervisorService` manages attempts, stopping, results and sampling. | Job-running code. |
| `_supervisor/_pool.py` | `WorkerPool`, `Worker`, `JobApiRelay`, attaching and retiring. | Job-running code. |
| `_supervisor/_spawn.py` | `SpawnFactory`, spare workers. | |
| `_supervisor/_fork.py` | `ForkFactory`, `ForkedTree`, the control protocol to the template. | |
| `_supervisor/_template.py` | Preload, readiness reporting, forking and reaping. | |
| `_supervisor/_worker.py` | Worker IPC service, attachment and shutdown. | |
| `_supervisor/_preload_check.py` | Fork check, per-module measurements and report. | Imported only by `--check-preload`. |
| `_supervisor/_process_tree.py` | Starting a process and ending its tree (process group, job object). | |
| `_supervisor/_peers.py` | Ancestry, child adoption, reaping and checked transports. | Job-running code. |
| `_supervisor/_linux_proc.py` | Reading a process's state and start time from `/proc` (Linux). | Anything from this package. |
| `_supervisor/_resources.py` | Reading private memory. | |
| `_supervisor/_peer_credentials.py` | Linux peer PID for the supervisor, workers and output socket. | |
| `_supervisor/_output.py` | `OutputHub` labels console output and verifies output connections. | |

Startup tests guard against importing `aiohttp`, `_server_core`, `cli_server_ipc`, `_telemetry`,
`cli_run`, `cli_debug`, `cli_eval`, `_job_token`, `uipath.agent`, `uipath.eval`, `uipath.runtime`
and `uipath.tracing` while loading the command or running the supervisor.

## 11. Design decisions

| Decision | Benefit | Cost or limitation |
| --- | --- | --- |
| Give each concurrent job a process | A forced stop can target one worker. Jobs can change working directory and environment independently. | Each worker needs memory, a pipe and a connection. |
| Default to one assignment | The next job starts without interpreter state left by a previous job. | Spawn must start a replacement process. Opting into reuse retains module globals. |
| Keep idle workers | A ready worker reduces startup latency. | Spares consume memory. A burst can still wait for creation and imports. |
| Fork from a preloaded Linux template | Share preloaded pages across workers. | Package changes can make the template unsafe. Test the actual package set and expect fallback to spawn. |
| Bind typed tenant identities and check resumes | Detect routing mistakes before dispatch. | The client must supply identity and version metadata. Untyped requests bypass these checks. |
| Keep job modules out of the supervisor | A failing import in a worker need not bring down active peers. | Worker setup and the wire contract must stay separate. |
| Negotiate capabilities over IPC | Clients and servers can ship independently. | Clients must handle capacity refusals and older peers explicitly. |

## 12. Tests

From `packages/uipath` with the test dependencies installed, run the server and supervisor
suites. In a POSIX shell use the following command.

```sh
python -m pytest -o addopts= --no-cov -q -W error --tb=short tests/cli/test_server*.py tests/cli/test_supervisor*.py
```

In PowerShell, expand the same patterns with `Get-ChildItem`.

```powershell
$tests = Get-ChildItem 'tests/cli/test_server*.py', 'tests/cli/test_supervisor*.py' | ForEach-Object { $_.FullName }
python -m pytest -o addopts= --no-cov -q -W error --tb=short @tests
```

| Files | Layer |
|-------|-------|
| `test_server_contract.py`, `test_server_admission.py`, `test_server_job_settings.py` | Contract, admission, job settings. |
| `test_server_confinement.py` | File confinement with Landlock. |
| `test_server_job_core.py`, `test_server_cancellation.py` | The job core and stopping. |
| `test_server.py`, `test_server_http.py`, `test_server_ipc.py`, `test_server_transport.py` | HTTP, IPC, composition of channels. |
| `test_server_startup_weight.py` | Loading the command imports nothing heavy. |
| `test_supervisor_cli.py`, `test_supervisor_service.py` | Options, mode selection and supervisor lifecycle with fake workers. |
| `test_supervisor_pool.py`, `test_supervisor_spawn.py`, `test_supervisor_fork.py`, `test_supervisor_template.py`, `test_supervisor_worker.py` | Pool, process models and worker startup. |
| `test_supervisor_preload_check.py` | Preload check, verdict and CLI reports. |
| `test_supervisor_peers.py` | Linux peer identity, process ancestry, child adoption and transport checks. |
| `test_supervisor_process_tree.py`, `test_supervisor_resources.py` | Process trees, memory reading. |
| `test_supervisor_e2e.py` | A real supervisor with real workers, for each worker model. |

All test files are under `tests/cli/`. The helpers in `tests/cli/utils/supervisor.py`
provide fake process trees, real supervisor and template processes, and a recording client.
Platform-specific tests skip when their prerequisites are unavailable.
