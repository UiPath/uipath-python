"""Finds the file inputs of an agent, which an LLM can only make up."""

from typing import Any

# Deeper than any real schema; stops one that refers to itself.
_MAX_DEPTH = 50
_DEFINITIONS = ("$defs", "definitions")
_UNIONS = ("anyOf", "oneOf")


def is_file_schema(schema: dict[str, Any]) -> bool:
    """Whether this schema is itself a file, not something with a file in it."""
    ref = schema.get("$ref")
    return (
        schema.get("type") == "file"
        or schema.get("x-uipath-resource-kind") == "JobAttachment"
        or (isinstance(ref, str) and "job-attachment" in ref.lower())
    )


class FileInputs:
    """The fields of an input schema that only a file can fill, at any depth."""

    def __init__(self, root: dict[str, Any]) -> None:
        self._root = root
        # Each definition is looked at once: definitions that refer to each other would multiply the work.
        self._definitions: dict[str, bool] = {}

    def needs_file(self, schema: Any, depth: int = 0) -> bool:
        """Whether every value of this schema has a file in it: a file, or an object or list that cannot do without one."""
        if not isinstance(schema, dict) or depth > _MAX_DEPTH:
            return False
        if is_file_schema(schema):
            return True
        ref = schema.get("$ref")
        if isinstance(ref, str):
            if ref not in self._definitions:
                # For a definition that refers to itself.
                self._definitions[ref] = False
                found = self.needs_file(self._definition(ref), depth + 1)
                self._definitions[ref] = found
            return self._definitions[ref]
        for key in _UNIONS:
            named = [b for b in _listed(schema, key) if b.get("type") != "null"]
            if named and all(self.needs_file(b, depth + 1) for b in named):
                return True
        return (
            self.needs_file(schema.get("items"), depth + 1)
            or bool(self.required(schema, depth))
            or any(self.needs_file(b, depth + 1) for b in _listed(schema, "allOf"))
        )

    def required(self, schema: dict[str, Any], depth: int = 0) -> list[str]:
        """The names of the required fields that need a file."""
        properties, required = schema.get("properties"), schema.get("required")
        if not isinstance(properties, dict) or not isinstance(required, list):
            return []
        return [
            k
            for k in required
            if isinstance(k, str) and self.needs_file(properties.get(k), depth + 1)
        ]

    def left_out(self) -> dict[str, Any]:
        """The schema without these fields."""
        schema = self._pruned(self._root)
        for bucket in _DEFINITIONS:
            if isinstance(self._root.get(bucket), dict):
                schema[bucket] = {
                    k: self._pruned(d) for k, d in self._root[bucket].items()
                }
        return schema

    def _pruned(self, schema: Any, depth: int = 0) -> Any:
        if not isinstance(schema, dict) or depth > _MAX_DEPTH:
            return schema
        result = dict(schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            files = [k for k, sub in properties.items() if self.needs_file(sub)]
            result["properties"] = {
                k: self._pruned(sub, depth + 1)
                for k, sub in properties.items()
                if k not in files
            }
            if isinstance(schema.get("required"), list):
                result["required"] = [k for k in schema["required"] if k not in files]
        if "additionalProperties" in schema:
            extra = schema["additionalProperties"]
            result["additionalProperties"] = (
                False if self.needs_file(extra) else self._pruned(extra, depth + 1)
            )
        if "items" in schema:
            result["items"] = self._pruned(schema["items"], depth + 1)
        for key in (*_UNIONS, "allOf"):
            if isinstance(schema.get(key), list):
                result[key] = [
                    self._pruned(b, depth + 1)
                    for b in schema[key]
                    if not self.needs_file(b)
                ]
        return result

    def _definition(self, ref: str) -> Any:
        for bucket in _DEFINITIONS:
            definitions, prefix = self._root.get(bucket), f"#/{bucket}/"
            if ref.startswith(prefix) and isinstance(definitions, dict):
                return definitions.get(ref.removeprefix(prefix))
        return None


def _listed(schema: dict[str, Any], key: str) -> list[dict[str, Any]]:
    branches = schema.get(key)
    return (
        [b for b in branches if isinstance(b, dict)]
        if isinstance(branches, list)
        else []
    )
