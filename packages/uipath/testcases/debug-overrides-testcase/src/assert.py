"""Check what each scenario of scenarios.py ran with."""

import json
from typing import Any

from scenarios import NEW_MEMORY, OTHER_MODEL, RESULTS, ROOT, SCENARIOS

results: dict[str, Any] = json.loads(RESULTS.read_text())
assert results.keys() == SCENARIOS.keys()

agent = json.loads((ROOT / "low_code" / "agent.json").read_text())
own_model = agent["settings"]["model"]
own_temperature = agent["settings"]["temperature"]
own_memory = agent["agentMemory"]

# The model that answered comes from the LLM Gateway's response.
expected_runs = {
    "no_overrides": (own_model, own_temperature, own_memory),
    "empty_object": (own_model, own_temperature, own_memory),
    "model": (OTHER_MODEL, own_temperature, own_memory),
    "temperature": (own_model, 0.7, own_memory),
    "temperature_zero": (own_model, 0, own_memory),
    "same_as_agent": (own_model, own_temperature, own_memory),
    "memory_off": (own_model, own_temperature, {"enabled": False}),
    "memory_partial": (own_model, own_temperature, {**own_memory, "resultCount": 5}),
    "everything_with_simulation": (OTHER_MODEL, 0.7, NEW_MEMORY),
}
for name, (model, temperature, memory) in expected_runs.items():
    scenario = results[name]
    assert scenario["exitCode"] == 0, f"{name} failed:\n{scenario['log']}"
    assert scenario["result"]["status"] == "successful", f"{name}: {scenario}"
    output = scenario["result"]["output"]
    assert output["answer"], f"{name}: the model gave no answer"
    actual = (output["answeredBy"], output["temperature"], output["agentMemory"])
    assert actual == (model, temperature, memory), f"{name}: ran with {actual}"
    print(f"✓ {name}: {actual}")

# The override reaches the gateway, so a model it doesn't have fails the run.
missing_model = results["model_the_gateway_does_not_have"]
assert missing_model["exitCode"] != 0, missing_model["log"]
assert missing_model["result"]["status"] == "faulted", missing_model
print("✓ model_the_gateway_does_not_have: the run failed")

# Refused before anything runs, so there is no result.
refusals = {
    "invalid_json": "Invalid --overrides",
    "empty_value": "Invalid --overrides",
    "unknown_key": "Invalid --overrides",
    "memory_without_enabled": "Invalid --overrides",
    "memory_not_a_number": "Invalid --overrides",
}
for name, message in refusals.items():
    scenario = results[name]
    assert scenario["exitCode"] == 1, f"{name}:\n{scenario['log']}"
    assert message in scenario["log"], f"{name}:\n{scenario['log']}"
    assert scenario["result"] is None, f"{name}: {scenario['result']}"
    print(f"✓ {name}: refused")

for name in ("coded_model", "coded_temperature", "coded_memory_on"):
    scenario = results[name]
    assert scenario["exitCode"] == 1, f"{name}:\n{scenario['log']}"
    assert "low-code agents only" in " ".join(scenario["log"].split()), scenario["log"]
    assert "echo:" not in json.dumps(scenario["result"]), f"{name}: the function ran"
    print(f"✓ {name}: refused")

for name in ("coded_no_overrides", "coded_memory_off"):
    scenario = results[name]
    assert scenario["exitCode"] == 0, f"{name}:\n{scenario['log']}"
    assert scenario["result"]["output"]["answer"].startswith("echo:"), scenario
    print(f"✓ {name}: the function ran")

print("All assertions passed.")
