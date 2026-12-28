# Evaluation core prototype

Build with `uv build --wheel`. Pass only a completed, authorized, caller-resolved
CSV for one evaluation item to `retrieval_attributes`. Supply explicit column
names. Consecutive equal queries form a group, so split independent calls
before conversion. Only use this layout for one document per row. The caller
must preserve the original trace metadata and enforce attachment size limits.

This adapter does not infer retrieval evidence from a job status, run a model,
or score CSV answer columns. The existing SDK still owns judge implementations.
Keep the SDK and worker pins unchanged until the adapter is validated against
service captures and an approved package is published.
