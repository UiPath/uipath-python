## ConnectionsService

Service for managing UiPath external service connections.

This service provides methods to retrieve direct connection information retrieval and secure token management.

It also runs calls through a connection: `execute_activity` for one operation on a connector object, and `execute_http` for a raw HTTP request to the vendor. Neither raises on a non-2xx response.

### execute_activity

```
execute_activity(
    connection_id,
    object_name,
    method="GET",
    *,
    body=None,
    query_params=None,
    files=None,
    body_part_name=None,
    url_input_fields=None,
    file_response=False,
    max_records=None,
    connector_version=None,
    connector_key=None,
    script_ref=None,
    headers=None,
    folder_key=None,
    folder_path=None,
    max_retries=0,
    retry_methods=None,
    timeout=None,
)
```

Run a connector activity: one operation on a connector object.

Calls `elements_/v3/element/instances/{connection_id}/{object_name}`, or the version 4 engine when `connector_version` is 4 or later, and adds what a connector activity needs: body keys given as paths, file upload and download, paging, and query parameters that take a URL.

Unlike most SDK methods, **this does not raise on a non-2xx response**. The full HTTP envelope is returned so the caller can read the connector's error body. Check `ok` and `status`.

Preview: this method is experimental and may change.

Parameters:

| Name                | Type                    | Description                                                                                                                                                                                                                                                                   | Default                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ------------------- | ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `connection_id`     | `str`                   | The connection's id.                                                                                                                                                                                                                                                          | *required*                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `object_name`       | `str`                   | Connector object name, e.g. tickets. May be a multi-segment path such as curated_get_issue/ABC-1.                                                                                                                                                                             | *required*                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `method`            | `str`                   | HTTP method: GET, POST, PUT, PATCH or DELETE.                                                                                                                                                                                                                                 | `'GET'`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `body`              | `Any`                   | Body for POST, PUT or PATCH, sent as JSON. A top-level key of a dict can be a path: {"fields.summary": "x"} is sent as {"fields": {"summary": "x"}}. A path can address an array item (items[0].name) or every item (items[\*].name). A write sent without a body carries {}. | `None`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `query_params`      | \`dict[str, str]        | None\`                                                                                                                                                                                                                                                                        | Query string parameters.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `files`             | \`Sequence[ExecuteFile] | None\`                                                                                                                                                                                                                                                                        | Files to upload. The call is sent as a multipart form with one part per file, and a non-empty body travels as a JSON part named by body_part_name.                                                                                                                                                                                                                                                                                                                                                         |
| `body_part_name`    | \`str                   | None\`                                                                                                                                                                                                                                                                        | Name of the form part that carries body when files is set. Defaults to body.                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `url_input_fields`  | \`Sequence[str]         | None\`                                                                                                                                                                                                                                                                        | Names of the query parameters the connector marks as accepting a URL. A listed parameter whose value is an http or https URL is sent Base64-encoded.                                                                                                                                                                                                                                                                                                                                                       |
| `file_response`     | `bool`                  | Read a successful response as a file: body is bytes whatever content type the connector reports. Without it a file is still detected from the response headers.                                                                                                               | `False`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `max_records`       | \`int                   | None\`                                                                                                                                                                                                                                                                        | How many records a GET list call should return in total. The call follows the connector's pages until it has this many records or the list ends. Pass -1 for every record. Without it a single page is returned, with page set on the result when more records exist. A call that stops with records left (the limit was reached, or 1000 pages were followed) also sets page: continuing from its next_page_token starts at the next page, so records cut from the last page read are not returned again. |
| `connector_version` | \`str                   | None\`                                                                                                                                                                                                                                                                        | Version of the connector behind the connection, e.g. 4.0.0. A connector of version 4 or later runs its activities on the version 4 engine (elements\_/v4/execute), and the call is sent there; without a version, or with an earlier one, the call uses the version 3 engine. The SDK does not look the version up. On the version 4 engine object_name names the activity's script, and files, body_part_name, file_response, url_input_fields and max_records are refused with a ValueError.             |
| `connector_key`     | \`str                   | None\`                                                                                                                                                                                                                                                                        | Key of the connector behind the connection, e.g. uipath-salesforce-slack. Required on the version 4 engine.                                                                                                                                                                                                                                                                                                                                                                                                |
| `script_ref`        | \`str                   | None\`                                                                                                                                                                                                                                                                        | Reference of the script the version 4 engine runs for this activity, as the activity's metadata names it. Defaults to object_name. Refused without a version 4 connector.                                                                                                                                                                                                                                                                                                                                  |
| `headers`           | \`dict[str, str]        | None\`                                                                                                                                                                                                                                                                        | Headers the activity's script reads from the call. Refused without a version 4 connector.                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `folder_key`        | \`str                   | None\`                                                                                                                                                                                                                                                                        | Key of the folder the connection is in.                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `folder_path`       | \`str                   | None\`                                                                                                                                                                                                                                                                        | Path of the folder the connection is in. Mutually exclusive with folder_key.                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `max_retries`       | `int`                   | How many times to send a failed call again. Off by default.                                                                                                                                                                                                                   | `0`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `retry_methods`     | \`Sequence[str]         | None\`                                                                                                                                                                                                                                                                        | Methods that may be retried. Defaults to the idempotent ones (GET, PUT, DELETE): a replayed POST can create the same record twice.                                                                                                                                                                                                                                                                                                                                                                         |
| `timeout`           | \`float                 | None\`                                                                                                                                                                                                                                                                        | Timeout of a single attempt, in seconds.                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

Returns:

| Name                    | Type                    | Description                                 |
| ----------------------- | ----------------------- | ------------------------------------------- |
| `ExecuteActivityResult` | `ExecuteActivityResult` | The response envelope, whatever its status. |

Raises:

| Type         | Description                           |
| ------------ | ------------------------------------- |
| `ValueError` | If an argument is missing or invalid. |

Examples:

```
>>> result = sdk.connections.execute_activity("<connection-id>", "tickets")
>>> if result.ok:
...     print(result.body)
```

```
>>> sdk.connections.execute_activity(
...     "<connection-id>", "tickets", "POST",
...     body={"subject": "New ticket", "fields.priority": "high"},
... )
```

```
>>> everything = sdk.connections.execute_activity(
...     "<connection-id>", "tickets", max_records=-1
... )
```

```
>>> # A connector of version 4 or later: pass its version and key
>>> sdk.connections.execute_activity(
...     "<connection-id>", "SendMessageToChannel", "POST",
...     connector_version="4.0.0",
...     connector_key="uipath-salesforce-slack",
...     query_params={"send_as": "bot"},
...     body={"channel": "<channel-id>", "messageToSend": "Hello"},
... )
```

### execute_activity_async

```
execute_activity_async(
    connection_id,
    object_name,
    method="GET",
    *,
    body=None,
    query_params=None,
    files=None,
    body_part_name=None,
    url_input_fields=None,
    file_response=False,
    max_records=None,
    connector_version=None,
    connector_key=None,
    script_ref=None,
    headers=None,
    folder_key=None,
    folder_path=None,
    max_retries=0,
    retry_methods=None,
    timeout=None,
)
```

Asynchronously run a connector activity.

The asynchronous form of `execute_activity`: same arguments, same result, and it does not raise on a non-2xx response either.

Preview: this method is experimental and may change.

Parameters:

| Name                | Type                    | Description                                                                              | Default                                                                                                            |
| ------------------- | ----------------------- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `connection_id`     | `str`                   | The connection's id.                                                                     | *required*                                                                                                         |
| `object_name`       | `str`                   | Connector object name, e.g. tickets.                                                     | *required*                                                                                                         |
| `method`            | `str`                   | HTTP method: GET, POST, PUT, PATCH or DELETE.                                            | `'GET'`                                                                                                            |
| `body`              | `Any`                   | Body for POST, PUT or PATCH. Top-level keys of a dict can be paths, e.g. fields.summary. | `None`                                                                                                             |
| `query_params`      | \`dict[str, str]        | None\`                                                                                   | Query string parameters.                                                                                           |
| `files`             | \`Sequence[ExecuteFile] | None\`                                                                                   | Files to upload as a multipart form.                                                                               |
| `body_part_name`    | \`str                   | None\`                                                                                   | Name of the form part that carries body when files is set. Defaults to body.                                       |
| `url_input_fields`  | \`Sequence[str]         | None\`                                                                                   | Names of the query parameters that take a URL.                                                                     |
| `file_response`     | `bool`                  | Read a successful response as bytes.                                                     | `False`                                                                                                            |
| `max_records`       | \`int                   | None\`                                                                                   | Total records a GET list call should gather across pages; -1 for every record.                                     |
| `connector_version` | \`str                   | None\`                                                                                   | Version of the connector behind the connection; 4 or later selects the version 4 engine.                           |
| `connector_key`     | \`str                   | None\`                                                                                   | Key of the connector behind the connection. Required on the version 4 engine.                                      |
| `script_ref`        | \`str                   | None\`                                                                                   | Reference of the script the version 4 engine runs. Defaults to object_name. Refused without a version 4 connector. |
| `headers`           | \`dict[str, str]        | None\`                                                                                   | Headers the activity's script reads. Refused without a version 4 connector.                                        |
| `folder_key`        | \`str                   | None\`                                                                                   | Key of the folder the connection is in.                                                                            |
| `folder_path`       | \`str                   | None\`                                                                                   | Path of the folder the connection is in.                                                                           |
| `max_retries`       | `int`                   | How many times to send a failed call again.                                              | `0`                                                                                                                |
| `retry_methods`     | \`Sequence[str]         | None\`                                                                                   | Methods that may be retried.                                                                                       |
| `timeout`           | \`float                 | None\`                                                                                   | Timeout of a single attempt, in seconds.                                                                           |

Returns:

| Name                    | Type                    | Description                                 |
| ----------------------- | ----------------------- | ------------------------------------------- |
| `ExecuteActivityResult` | `ExecuteActivityResult` | The response envelope, whatever its status. |

Raises:

| Type         | Description                           |
| ------------ | ------------------------------------- |
| `ValueError` | If an argument is missing or invalid. |

Examples:

```
>>> result = await sdk.connections.execute_activity_async(
...     "<connection-id>", "tickets"
... )
```

### execute_http

```
execute_http(
    connection_id,
    url,
    method="GET",
    *,
    headers=None,
    query_params=None,
    body=None,
    folder_key=None,
    folder_path=None,
    max_retries=0,
    retry_methods=None,
    timeout=None,
)
```

Send an HTTP request to a vendor API through a connection.

Integration Service adds the connection's authentication, so the vendor's key or token never reaches your code. Use this for a vendor endpoint the connector has no object for; for a connector object use `execute_activity`.

The result describes the vendor's response: `status`, `headers` and `body` are the vendor's. Header names are lowercase, and a header the vendor sent more than once is one value, joined with `,`. **This does not raise on a non-2xx response**: check `ok`, and `is_vendor_error` to tell a vendor error from a call that never reached the vendor.

A vendor error status, a 429 or 5xx included, is returned as the result and is not retried: `max_retries` covers only a failure of the Integration Service call that carries the request.

Preview: this method is experimental and may change.

Parameters:

| Name            | Type             | Description                                                                                                                                                                                                          | Default                                                                                                     |
| --------------- | ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `connection_id` | `str`            | The connection's id.                                                                                                                                                                                                 | *required*                                                                                                  |
| `url`           | `str`            | Vendor URL. A path such as /v2/tickets is resolved against the connection's base URL.                                                                                                                                | *required*                                                                                                  |
| `method`        | `str`            | HTTP method to send to the vendor.                                                                                                                                                                                   | `'GET'`                                                                                                     |
| `headers`       | \`dict[str, str] | None\`                                                                                                                                                                                                               | Headers to send to the vendor. The connection's authentication is added for you.                            |
| `query_params`  | \`dict[str, str] | None\`                                                                                                                                                                                                               | Query string parameters to send to the vendor.                                                              |
| `body`          | `Any`            | Body to send to the vendor. A string is sent as is, and any other value as JSON. For a body that is not JSON, pass a string and set the matching Content-Type header. Bytes and files are refused with a ValueError. | `None`                                                                                                      |
| `folder_key`    | \`str            | None\`                                                                                                                                                                                                               | Key of the folder the connection is in.                                                                     |
| `folder_path`   | \`str            | None\`                                                                                                                                                                                                               | Path of the folder the connection is in. Mutually exclusive with folder_key.                                |
| `max_retries`   | `int`            | How many times to send a failed call again. Off by default. Only a failure of the Integration Service call itself is retried; a vendor error status is returned as the result.                                       | `0`                                                                                                         |
| `retry_methods` | \`Sequence[str]  | None\`                                                                                                                                                                                                               | Vendor methods that may be retried. Defaults to the idempotent ones, so a GET is retried and a POST is not. |
| `timeout`       | \`float          | None\`                                                                                                                                                                                                               | Timeout of a single attempt, in seconds.                                                                    |

Returns:

| Name                | Type                | Description                                                                                        |
| ------------------- | ------------------- | -------------------------------------------------------------------------------------------------- |
| `ExecuteHttpResult` | `ExecuteHttpResult` | The vendor's response, or the Integration Service response when the call did not reach the vendor. |

Raises:

| Type         | Description                           |
| ------------ | ------------------------------------- |
| `ValueError` | If an argument is missing or invalid. |

Examples:

```
>>> result = sdk.connections.execute_http("<connection-id>", "/v2/tickets")
>>> if result.ok:
...     print(result.body)
... elif result.is_vendor_error:
...     print(f"Vendor returned {result.status}: {result.body}")
```

```
>>> sdk.connections.execute_http(
...     "<connection-id>", "/v2/tickets", "POST",
...     headers={"X-Request-Source": "my-app"},
...     query_params={"notify": "true"},
...     body={"subject": "New ticket", "priority": "high"},
... )
```

### execute_http_async

```
execute_http_async(
    connection_id,
    url,
    method="GET",
    *,
    headers=None,
    query_params=None,
    body=None,
    folder_key=None,
    folder_path=None,
    max_retries=0,
    retry_methods=None,
    timeout=None,
)
```

Asynchronously send an HTTP request to a vendor API through a connection.

The asynchronous form of `execute_http`: same arguments, same result, and it does not raise on a non-2xx response either.

Preview: this method is experimental and may change.

Parameters:

| Name            | Type             | Description                                                                                       | Default                                        |
| --------------- | ---------------- | ------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| `connection_id` | `str`            | The connection's id.                                                                              | *required*                                     |
| `url`           | `str`            | Vendor URL, or a path resolved against the connection's base URL.                                 | *required*                                     |
| `method`        | `str`            | HTTP method to send to the vendor.                                                                | `'GET'`                                        |
| `headers`       | \`dict[str, str] | None\`                                                                                            | Headers to send to the vendor.                 |
| `query_params`  | \`dict[str, str] | None\`                                                                                            | Query string parameters to send to the vendor. |
| `body`          | `Any`            | Body to send to the vendor: a string as is, any other value as JSON. Bytes and files are refused. | `None`                                         |
| `folder_key`    | \`str            | None\`                                                                                            | Key of the folder the connection is in.        |
| `folder_path`   | \`str            | None\`                                                                                            | Path of the folder the connection is in.       |
| `max_retries`   | `int`            | How many times to send a failed call again.                                                       | `0`                                            |
| `retry_methods` | \`Sequence[str]  | None\`                                                                                            | Vendor methods that may be retried.            |
| `timeout`       | \`float          | None\`                                                                                            | Timeout of a single attempt, in seconds.       |

Returns:

| Name                | Type                | Description                                                                                        |
| ------------------- | ------------------- | -------------------------------------------------------------------------------------------------- |
| `ExecuteHttpResult` | `ExecuteHttpResult` | The vendor's response, or the Integration Service response when the call did not reach the vendor. |

Raises:

| Type         | Description                           |
| ------------ | ------------------------------------- |
| `ValueError` | If an argument is missing or invalid. |

Examples:

```
>>> result = await sdk.connections.execute_http_async(
...     "<connection-id>", "/v2/tickets"
... )
```

### invoke_activity

```
invoke_activity(
    activity_metadata, connection_id, activity_input
)
```

Invoke an activity synchronously.

Parameters:

| Name                | Type               | Description                                | Default    |
| ------------------- | ------------------ | ------------------------------------------ | ---------- |
| `activity_metadata` | `ActivityMetadata` | Metadata describing the activity to invoke | *required* |
| `connection_id`     | `str`              | The ID of the connection                   | *required* |
| `activity_input`    | `dict[str, Any]`   | Input parameters for the activity          | *required* |

Returns:

| Type  | Description                    |
| ----- | ------------------------------ |
| `Any` | The response from the activity |

Raises:

| Type           | Description                                          |
| -------------- | ---------------------------------------------------- |
| `ValueError`   | If required parameters are missing or invalid        |
| `RuntimeError` | If the HTTP request fails or returns an error status |

### invoke_activity_async

```
invoke_activity_async(
    activity_metadata, connection_id, activity_input
)
```

Invoke an activity asynchronously.

Parameters:

| Name                | Type               | Description                                | Default    |
| ------------------- | ------------------ | ------------------------------------------ | ---------- |
| `activity_metadata` | `ActivityMetadata` | Metadata describing the activity to invoke | *required* |
| `connection_id`     | `str`              | The ID of the connection                   | *required* |
| `activity_input`    | `dict[str, Any]`   | Input parameters for the activity          | *required* |

Returns:

| Type  | Description                    |
| ----- | ------------------------------ |
| `Any` | The response from the activity |

Raises:

| Type           | Description                                          |
| -------------- | ---------------------------------------------------- |
| `ValueError`   | If required parameters are missing or invalid        |
| `RuntimeError` | If the HTTP request fails or returns an error status |

### list

```
list(
    *,
    name=None,
    folder_path=None,
    folder_key=None,
    connector_key=None,
    skip=None,
    top=None,
)
```

Lists all connections with optional filtering.

Parameters:

| Name            | Type  | Description | Default                                                        |
| --------------- | ----- | ----------- | -------------------------------------------------------------- |
| `name`          | \`str | None\`      | Optional connection name to filter (supports partial matching) |
| `folder_path`   | \`str | None\`      | Optional folder path for filtering connections                 |
| `folder_key`    | \`str | None\`      | Optional folder key (mutually exclusive with folder_path)      |
| `connector_key` | \`str | None\`      | Optional connector key to filter by specific connector type    |
| `skip`          | \`int | None\`      | Number of records to skip (for pagination)                     |
| `top`           | \`int | None\`      | Maximum number of records to return                            |

Returns:

| Type               | Description                                      |
| ------------------ | ------------------------------------------------ |
| `list[Connection]` | List\[Connection\]: List of connection instances |

Raises:

| Type         | Description                                                                                                                    |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| `ValueError` | If both folder_path and folder_key are provided together, or if folder_path is provided but cannot be resolved to a folder_key |

Examples:

```
>>> # List all connections
>>> connections = sdk.connections.list()
```

```
>>> # Find connections by name
>>> salesforce_conns = sdk.connections.list(name="Salesforce")
```

```
>>> # List all Slack connections in Finance folder
>>> connections = sdk.connections.list(
...     folder_path="Finance",
...     connector_key="uipath-slack"
... )
```

### list_async

```
list_async(
    *,
    name=None,
    folder_path=None,
    folder_key=None,
    connector_key=None,
    skip=None,
    top=None,
)
```

Asynchronously lists all connections with optional filtering.

Parameters:

| Name            | Type  | Description | Default                                                        |
| --------------- | ----- | ----------- | -------------------------------------------------------------- |
| `name`          | \`str | None\`      | Optional connection name to filter (supports partial matching) |
| `folder_path`   | \`str | None\`      | Optional folder path for filtering connections                 |
| `folder_key`    | \`str | None\`      | Optional folder key (mutually exclusive with folder_path)      |
| `connector_key` | \`str | None\`      | Optional connector key to filter by specific connector type    |
| `skip`          | \`int | None\`      | Number of records to skip (for pagination)                     |
| `top`           | \`int | None\`      | Maximum number of records to return                            |

Returns:

| Type               | Description                                      |
| ------------------ | ------------------------------------------------ |
| `list[Connection]` | List\[Connection\]: List of connection instances |

Raises:

| Type         | Description                                                                                                                    |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| `ValueError` | If both folder_path and folder_key are provided together, or if folder_path is provided but cannot be resolved to a folder_key |

Examples:

```
>>> # List all connections
>>> connections = await sdk.connections.list_async()
```

```
>>> # Find connections by name
>>> salesforce_conns = await sdk.connections.list_async(name="Salesforce")
```

```
>>> # List all Slack connections in Finance folder
>>> connections = await sdk.connections.list_async(
...     folder_path="Finance",
...     connector_key="uipath-slack"
... )
```

### metadata

```
metadata(
    element_instance_id,
    connector_key,
    tool_path,
    parameters=None,
    schema_mode=True,
    max_jit_depth=5,
)
```

Synchronously retrieve connection API metadata.

This method fetches the metadata for a connection. When parameters are provided, it automatically fetches JIT (Just-In-Time) metadata for cascading fields in a loop, following action URLs up to a maximum depth.

Parameters:

| Name                  | Type             | Description                                                           | Default                                                                                |
| --------------------- | ---------------- | --------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `element_instance_id` | `int`            | The element instance ID of the connection.                            | *required*                                                                             |
| `connector_key`       | `str`            | The connector key (e.g., 'uipath-atlassian-jira', 'uipath-slack').    | *required*                                                                             |
| `tool_path`           | `str`            | The tool path to retrieve metadata for.                               | *required*                                                                             |
| `parameters`          | \`dict[str, str] | None\`                                                                | Parameter values. When provided, triggers automatic JIT fetching for cascading fields. |
| `schema_mode`         | `bool`           | Whether or not to represent the output schema in the response fields. | `True`                                                                                 |
| `max_jit_depth`       | `int`            | The maximum depth of the JIT resolution loop.                         | `5`                                                                                    |

Returns:

| Name                 | Type                 | Description              |
| -------------------- | -------------------- | ------------------------ |
| `ConnectionMetadata` | `ConnectionMetadata` | The connection metadata. |

Examples:

```
>>> metadata = sdk.connections.metadata(
...     element_instance_id=123,
...     connector_key="uipath-atlassian-jira",
...     tool_path="Issue",
...     parameters={"projectId": "PROJ-123"}  # Optional
... )
```

### metadata_async

```
metadata_async(
    element_instance_id,
    connector_key,
    tool_path,
    parameters=None,
    schema_mode=True,
    max_jit_depth=5,
)
```

Asynchronously retrieve connection API metadata.

This method fetches the metadata for a connection. When parameters are provided, it automatically fetches JIT (Just-In-Time) metadata for cascading fields in a loop, following action URLs up to a maximum depth.

Parameters:

| Name                  | Type             | Description                                                           | Default                                                                                |
| --------------------- | ---------------- | --------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `element_instance_id` | `int`            | The element instance ID of the connection.                            | *required*                                                                             |
| `connector_key`       | `str`            | The connector key (e.g., 'uipath-atlassian-jira', 'uipath-slack').    | *required*                                                                             |
| `tool_path`           | `str`            | The tool path to retrieve metadata for.                               | *required*                                                                             |
| `parameters`          | \`dict[str, str] | None\`                                                                | Parameter values. When provided, triggers automatic JIT fetching for cascading fields. |
| `schema_mode`         | `bool`           | Whether or not to represent the output schema in the response fields. | `True`                                                                                 |
| `max_jit_depth`       | `int`            | The maximum depth of the JIT resolution loop.                         | `5`                                                                                    |

Returns:

| Name                 | Type                 | Description              |
| -------------------- | -------------------- | ------------------------ |
| `ConnectionMetadata` | `ConnectionMetadata` | The connection metadata. |

Examples:

```
>>> metadata = await sdk.connections.metadata_async(
...     element_instance_id=123,
...     connector_key="uipath-atlassian-jira",
...     tool_path="Issue",
...     parameters={"projectId": "PROJ-123"}  # Optional
... )
```

### retrieve

```
retrieve(key)
```

Retrieve connection details by its key.

This method fetches the configuration and metadata for a connection, which can be used to establish communication with an external service.

Parameters:

| Name  | Type  | Description                                          | Default    |
| ----- | ----- | ---------------------------------------------------- | ---------- |
| `key` | `str` | The unique identifier of the connection to retrieve. | *required* |

Returns:

| Name         | Type         | Description                                                                                |
| ------------ | ------------ | ------------------------------------------------------------------------------------------ |
| `Connection` | `Connection` | The connection details, including configuration parameters and authentication information. |

### retrieve_async

```
retrieve_async(key)
```

Asynchronously retrieve connection details by its key.

This method fetches the configuration and metadata for a connection, which can be used to establish communication with an external service.

Parameters:

| Name  | Type  | Description                                          | Default    |
| ----- | ----- | ---------------------------------------------------- | ---------- |
| `key` | `str` | The unique identifier of the connection to retrieve. | *required* |

Returns:

| Name         | Type         | Description                                                                                |
| ------------ | ------------ | ------------------------------------------------------------------------------------------ |
| `Connection` | `Connection` | The connection details, including configuration parameters and authentication information. |

### retrieve_event_payload

```
retrieve_event_payload(event_args)
```

Retrieve event payload from UiPath Integration Service.

Parameters:

| Name         | Type             | Description                                                       | Default    |
| ------------ | ---------------- | ----------------------------------------------------------------- | ---------- |
| `event_args` | `EventArguments` | The event arguments. Should be passed along from the job's input. | *required* |

Returns:

| Type             | Description                              |
| ---------------- | ---------------------------------------- |
| `dict[str, Any]` | Dict\[str, Any\]: The event payload data |

### retrieve_event_payload_async

```
retrieve_event_payload_async(event_args)
```

Retrieve event payload from UiPath Integration Service.

Parameters:

| Name         | Type             | Description                                                       | Default    |
| ------------ | ---------------- | ----------------------------------------------------------------- | ---------- |
| `event_args` | `EventArguments` | The event arguments. Should be passed along from the job's input. | *required* |

Returns:

| Type             | Description                              |
| ---------------- | ---------------------------------------- |
| `dict[str, Any]` | Dict\[str, Any\]: The event payload data |

### retrieve_token

```
retrieve_token(key, token_type=ConnectionTokenType.DIRECT)
```

Retrieve an authentication token for a connection.

This method obtains a fresh authentication token that can be used to communicate with the external service. This is particularly useful for services that use token-based authentication.

Parameters:

| Name         | Type                  | Description                              | Default    |
| ------------ | --------------------- | ---------------------------------------- | ---------- |
| `key`        | `str`                 | The unique identifier of the connection. | *required* |
| `token_type` | `ConnectionTokenType` | The token type to use.                   | `DIRECT`   |

Returns:

| Name              | Type              | Description                                                                              |
| ----------------- | ----------------- | ---------------------------------------------------------------------------------------- |
| `ConnectionToken` | `ConnectionToken` | The authentication token details, including the token value and any associated metadata. |

### retrieve_token_async

```
retrieve_token_async(
    key, token_type=ConnectionTokenType.DIRECT
)
```

Asynchronously retrieve an authentication token for a connection.

This method obtains a fresh authentication token that can be used to communicate with the external service. This is particularly useful for services that use token-based authentication.

Parameters:

| Name         | Type                  | Description                              | Default    |
| ------------ | --------------------- | ---------------------------------------- | ---------- |
| `key`        | `str`                 | The unique identifier of the connection. | *required* |
| `token_type` | `ConnectionTokenType` | The token type to use.                   | `DIRECT`   |

Returns:

| Name              | Type              | Description                                                                              |
| ----------------- | ----------------- | ---------------------------------------------------------------------------------------- |
| `ConnectionToken` | `ConnectionToken` | The authentication token details, including the token value and any associated metadata. |

Models for running connector activities and vendor HTTP requests.

Used by `ConnectionsService.execute_activity` and `ConnectionsService.execute_http`.

## ExecuteMethod

```
ExecuteMethod = Literal[
    "GET", "POST", "PUT", "PATCH", "DELETE"
]
```

HTTP method of an execute call.

## ExecuteActivityResult

Result of `ConnectionsService.execute_activity`.

### page

```
page = None
```

Paging state of a list response.

None when the response is not a paged list, when the connector reported its last page, or when `max_records` gathered every page. Set after a `max_records` call that stopped with records left; continuing from `next_page_token` starts at the next page, so records cut from the last page read are not returned again.

## ExecuteFile

A file sent with an `execute_activity` call.

### content

```
content
```

The file's bytes.

### content_type

```
content_type = None
```

Content type of the file. Defaults to `application/octet-stream`.

### file_name

```
file_name = None
```

File name reported to the connector.

### name

```
name
```

Name of the form part the connector reads the file from, e.g. `file`.

## ExecuteHttpResult

Result of `ConnectionsService.execute_http`.

`ok`, `status`, `status_text`, `headers` and `body` describe the vendor's response, not the Integration Service call that carried it.

Header names are lowercase. A header the vendor sent more than once is one value, joined with `,`.

### is_vendor_error

```
is_vendor_error = False
```

True when the vendor answered with a non-2xx status.

False when the call failed before reaching the vendor, in which case the fields describe the Integration Service response.

## ExecutePage

Where a paged list stands after an `execute_activity` call.

### has_more

```
has_more
```

True when the connector has more records after this page.

### next_page_token

```
next_page_token
```

Token for the next page. Pass it as the `nextPage` query parameter.

## ExecuteResult

The HTTP envelope of an execute call.

Unlike most SDK methods, an execute call does not raise on a non-2xx response: Integration Service proxies third-party calls, and the body carries the vendor's error details. Check `ok` and `status`.

### body

```
body = None
```

Parsed JSON when the response is JSON, the raw text otherwise, `bytes` for a file.

### headers

```
headers = {}
```

Response headers.

### ok

```
ok
```

True for an HTTP 2xx response.

### status

```
status
```

HTTP status code.

### status_text

```
status_text = ''
```

HTTP reason phrase.
