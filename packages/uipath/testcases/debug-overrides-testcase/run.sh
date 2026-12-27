#!/bin/bash
set -e

echo "Syncing dependencies..."
uv sync

echo "Authenticating with UiPath..."
uv run uipath auth --client-id="$CLIENT_ID" --client-secret="$CLIENT_SECRET" --base-url="$BASE_URL"
# The CLI reads .env from the project it runs in.
cp .env low_code/.env
cp .env coded/.env

echo "Running every override scenario through uipath debug..."
uv run python src/scenarios.py
