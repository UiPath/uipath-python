"""Each tool of the sample was simulated by the simulate-component API.

The real tools return the condition "unknown" and an empty forecast.
"""

import json

with open("__uipath/output.json", "r", encoding="utf-8") as f:
    result = json.load(f)

assert result["status"] == "successful", f"Agent failed: {result}"
output = result["output"]

current = output["current"]
assert current["condition"] != "unknown", "get_current_weather ran for real"
assert isinstance(current["temperature"], (int, float)), current
# simulation.json tells the simulator to always answer 70.
assert current["humidity"] == 70, current

assert output["forecast"], "get_forecast ran for real"
for day in output["forecast"]:
    assert set(day) == {"date", "high", "low", "condition"}, day

print("All assertions passed.")
