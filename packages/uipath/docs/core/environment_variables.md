# Environment Variables

Environment variables are configuration values stored at the operating system level that can be accessed by applications and scripts. They provide a flexible way to configure application behavior without hardcoding values in your source code.

Environment variables are loaded in the following order (highest to lowest priority):

1. `.env` file in the current directory
2. System environment variables
3. Default values in code

Example:
```bash
# .env file
UIPATH_FOLDER_PATH=/default/path

# System environment
export UIPATH_FOLDER_PATH=/system/path
```
/// warning
When deploying your project to production, ensure that all required environment variables (such as API keys and custom configurations) are properly configured in your process settings. This step is crucial for the successful operation of your published package.
///

## Design

Create a `.env` file in your project's root directory to manage environment variables locally. When using the `uipath auth` or `uipath new` commands, this file is automatically created.

The `uipath auth` command automatically populates this file with essential variables:

- `UIPATH_URL`: Your UiPath Orchestrator instance URL
- `UIPATH_ACCESS_TOKEN`: Authentication token for API access

### Folder Configuration
Most UiPath services operate within a specific folder context. Configure your folder context using either:

- `UIPATH_FOLDER_PATH`: The full path to your target folder
- `UIPATH_FOLDER_KEY`: The unique identifier for your target folder

To obtain the folder path, right-click on the folder in UiPath Orchestrator and select "Copy folder path" from the context menu.

<picture data-light="../assets/copy_path_light.png" data-dark="../assets/copy_path_dark.png">
  <source
    media="(prefers-color-scheme: dark)"
    srcset="
      ../assets/copy_path_dark.png
    "
  />
  <img
    src="../assets/copy_path_light.png"
  />
</picture>

### Skill Bundles
Coded agents that load [skill bundles](./skills.md) choose where the bundles come from with these variables. None is required: without them an agent fetches bundles from Orchestrator.

| Variable | Values | Default | Description |
|----------|--------|---------|-------------|
| `UIPATH_SKILLS_SOURCE` | `orchestrator`, `local` | `orchestrator` | `orchestrator` downloads bundles from Orchestrator; `local` copies them from a folder. An unknown value falls back to `orchestrator` with a warning. |
| `UIPATH_SKILLS_LOCAL_ROOT` | path | `<cwd>/skills` | The folder the `local` source reads, laid out as `<bundle>/<skill>/SKILL.md` with an optional `<bundle>/bundle.json`. |

A `SkillBundleRef` without a `folder_path` is looked up in the job's folder, which `UIPATH_FOLDER_PATH` or `UIPATH_FOLDER_KEY` supplies (see [Folder Configuration](#folder-configuration)).

### Telemetry
To help us improve the developer experience, the CLI collects basic usage data about command invocations. For more details about UiPath's privacy practices, please review the [privacy statement](https://www.uipath.com/legal/privacy-policy).

Telemetry is enabled by default. You can opt out by setting the `UIPATH_TELEMETRY_ENABLED` environment variable to `false` in your `.env` file:

```bash
UIPATH_TELEMETRY_ENABLED=false
```

Setting `UIPATH_TELEMETRY_DISABLED=true` has the same effect and takes precedence over `UIPATH_TELEMETRY_ENABLED`.

## Runtime

When executing processes or starting jobs, you can configure environment variables through the UiPath Orchestrator interface. For sensitive information like API keys and secrets, we strongly recommend using secret assets instead of environment variables. Secret assets provide enhanced security and better management capabilities.

### Secret Assets
To use a secret asset in your environment variables, reference it using the following format:

```bash
NAME=%ASSETS/your-secret-asset-name%
```

<picture data-light="../assets/cloud_env_var_light.gif" data-dark="../assets/cloud_env_var_dark.gif">
  <source
    media="(prefers-color-scheme: dark)"
    srcset="
      ../assets/cloud_env_var_dark.gif
    "
  />
  <img
    src="../assets/cloud_env_var_light.gif"
  />
</picture>

### Sensitive Variables
If you must use environment variables for sensitive information (not recommended), variables containing `API_KEY` or `SECRET` in their names will have their values masked as `****` in the interface for security purposes.

<picture data-light="../assets/cloud_env_var_secret_light.png" data-dark="../assets/cloud_env_var_secret_dark.png">
  <source
    media="(prefers-color-scheme: dark)"
    srcset="
      ../assets/cloud_env_var_secret_dark.png
    "
  />
  <img
    src="../assets/cloud_env_var_secret_light.png"
  />
</picture>

### Log Level
The `LOG_LEVEL` environment variable controls the verbosity of logging in the Orchestrator UI's Log tab during runtime execution. This setting determines which log messages are displayed in the interface.

| Level | Description |
|-------|-------------|
| TRACE | Most detailed logging level, shows all possible information |
| DEBUG | Detailed information for debugging purposes |
| INFORMATION | General operational information |
| WARNING | Warning messages for potentially harmful situations |
| ERROR | Error events that might still allow the application to continue |
| CRITICAL | Critical events that may lead to application failure |
| NONE | No logging |

The default value is `INFORMATION`

### Builtin Variables
The runtime environment automatically includes certain variables (such as `UIPATH_FOLDER_KEY`, `UIPATH_ROBOT_KEY`), eliminating the need for manual configuration.

### Access Token
`UNATTENDED_USER_ACCESS_TOKEN` / `UIPATH_ACCESS_TOKEN` hold the token the job started with for the whole job, and a process the job starts inherits that same token. When your code needs a token, call `get_access_token()` right before the call that uses it:

```python
from uipath.platform.common import get_access_token

token = get_access_token()
```

Async code calls `await get_access_token_async()`. Pass `scopes` as one space-separated string to get a token with those scopes; without it, the token carries the job's default scopes.

Everything in the SDK that sends the job's token gets it this way right before it sends: `UiPath()` clients configured from the environment, the trace exporter, the CLI commands, and the conversational, voice and debugging connections each time they connect or reconnect. When the call fails, they send the token they had and log a warning. A token your code reads from the environment and keeps, and a client created with an explicit `secret=`, keep the token they started with until it expires.

#### How `get_access_token()` decides
In a job connected to its host, each call asks the host for a token with `scopes`, or with the job's default scopes, and returns the host's answer. Outside a job connected to its host, and on a host that does not issue tokens, it returns the token in the environment and ignores `scopes`.

`get_access_token()` raises:

- `SecretMissingError` when there is no host to ask and no token in the environment.
- `TypeError` when `scopes` is not a string.
- `TimeoutError` when the host did not answer within 30 seconds, `RuntimeError` when it answered with no token, or the error the host reported.
