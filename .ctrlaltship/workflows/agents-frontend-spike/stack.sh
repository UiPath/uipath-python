#!/bin/sh
# Usage: sh stack.sh start --work <Agents checkout> [--robot] [--runtime <dir>] [--agents <dir>] | sh stack.sh evidence
HERE=$(cd "$(dirname "$0")" && pwd)
ROBOT=$HERE/robot
strip() { sed 's/\x1b\[[0-9;]*m//g'; }
log() { echo "stack: $*"; }
mode=${1:-}
shift
if [ "$mode" = evidence ]; then
  if [ -f "$HERE/robot.log" ]; then
    echo "== robot log"
    strip < "$HERE/robot.log" | grep -E "Loaded dependency|Connected|Service started|licensed|Listening|Job |Downloading|Overridden|Environment ready|Starting process|exit code|completed|Unauthorized|failed|Failed|SignalR" | tail -40
  fi
  echo "== job environments"
  for cfg in $(find "$ROBOT/.uipath" -maxdepth 5 -name pyvenv.cfg 2>/dev/null); do
    d=$(dirname "$cfg")
    echo "$d"
    "$d/bin/python" -c "import uipath.runtime as r; print('uipath.runtime.__file__ =', r.__file__)" 2>&1 | tail -1
    "$d/bin/python" -c "import importlib.metadata as m; print(*(f'{p}={next((x.version for x in m.distributions(name=p)), \"missing\")}' for p in ('uipath', 'uipath-agents', 'uipath-runtime', 'pysignalr', 'websockets', 'aiohttp')))" 2>&1 | tail -1
    PYTHONPATH=/tmp/robot-shim "$d/bin/python" -c "import aiohttp; print(f'shim applied={hasattr(aiohttp.ClientSession.__init__, \"__wrapped__\")}')" 2>&1 | tail -1
    cat "$d"/lib/python*/site-packages/uipath_runtime-*.dist-info/direct_url.json 2>/dev/null
    echo
    cat "$d"/lib/python*/site-packages/uipath_agents-*.dist-info/direct_url.json 2>/dev/null
    echo
  done
  echo "== stack"
  grep "^stack: " "$HERE/stack.log" | grep -v "robot toml"
  echo "== dev server"
  strip < "$HERE/dev.log" | grep -iE "ready|built in|error" | head -5
  NET=$HERE/browser-network.log
  echo "== browser: requests to the dev server $(grep -c " http://127.0.0.1:5101/" "$NET"), failed $(grep -c "Z failed " "$NET")"
  grep "Z response .* http://127.0.0.1:5101/" "$NET" | grep -v "/remoteEntry.js" | head -8
  grep "Z failed " "$NET" | head -5
  grep "Z response .* http://127.0.0.1:5101/remoteEntry.js" "$NET" | head -3
  grep -E "Z console .*MFE overrides" "$NET" | head -3
  grep "Z override " "$NET"
  echo "== debug session"
  grep -E "Z (websocket|request .*signalr/robotdebug|response .*signalr/robotdebug|begin-session|job poll|trace response|console .*\[(Agent Hub Debug|OrchestratorService)\])" "$NET" | head -30
  if [ -f "$ROBOT/.env" ]; then
    echo "robot env names: $(sed -n 's/^\([A-Z_]*\)=.*/\1/p' "$ROBOT/.env" | sort | tr '\n' ' ')"
    sed -n 's/^UIPATH_URL=/robot UIPATH_URL=/p' "$ROBOT/.env"
  fi
  [ -f "$HERE/robot.log" ] && strip < "$HERE/robot.log" | grep -E "Missing env vars|Attempt [0-9]+ failed with status code|Failed to establish WebSocket|Execution started|Execution completed|Sent command|Closing the SignalR connection|trace" | tail -30
  echo "== memory"
  echo "max=$(cat /sys/fs/cgroup/memory.max 2>/dev/null) peak=$(cat /sys/fs/cgroup/memory.peak 2>/dev/null) cpus=$(cat /sys/fs/cgroup/cpu.max 2>/dev/null)"
  grep -E "^oom" /sys/fs/cgroup/memory.events 2>/dev/null
  grep -ciE "crash|out of memory" "$HERE/browser.log" 2>/dev/null | sed "s/^/browser log crash lines: /"
  exit 0
fi
[ "$mode" = start ] || { echo "stack: unknown mode"; exit 2; }
WORK=; RUNTIME=; AGENTS=; ROBOT_ON=
while [ $# -gt 0 ]; do
  case $1 in
    --work) WORK=$2; shift ;;
    --runtime) RUNTIME=$2; shift ;;
    --agents) AGENTS=$2; shift ;;
    --robot) ROBOT_ON=1 ;;
  esac
  shift
done
export NODE_USE_ENV_PROXY=1 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
if [ -f "$HERE/npm-token" ]; then
  GH_NPM_REGISTRY_TOKEN=$(cat "$HERE/npm-token")
  export GH_NPM_REGISTRY_TOKEN
fi
start_robot() {
for name in UIPATH_URL UIPATH_ACCESS_TOKEN UIPATH_TENANT_ID UIPATH_ORGANIZATION_ID; do
  grep -q "^$name=" "$ROBOT/.env" || log "WARNING: $name is not in the robot .env"
done
DEPS=/tmp/robot-deps
rm -rf "$DEPS"
mkdir -p "$DEPS"
{
  echo "[dependencies]"
  if [ -n "$RUNTIME" ]; then
    mkdir -p "$DEPS/uipath-runtime-python"
    tar -C "$RUNTIME" --exclude=.git --exclude=.venv --exclude=node_modules -cf - . | tar -C "$DEPS/uipath-runtime-python" -xf -
    echo "uipath-runtime = { path = \"$DEPS/uipath-runtime-python\", editable = false }"
  fi
  if [ -n "$AGENTS" ]; then
    mkdir -p "$DEPS/uipath-agents-python"
    tar -C "$AGENTS" --exclude=.git --exclude=.venv --exclude=node_modules -cf - . | tar -C "$DEPS/uipath-agents-python" -xf -
    echo "uipath-agents = { path = \"$DEPS/uipath-agents-python\", editable = false }"
  fi
} > "$ROBOT/uipath.robot.toml"
[ -n "$RUNTIME" ] && log "uipath-runtime checkout $(grep -m1 '^version' "$DEPS/uipath-runtime-python/pyproject.toml")"
if [ -n "$AGENTS" ]; then
  log "uipath-agents checkout $(grep -m1 '^version' "$DEPS/uipath-agents-python/pyproject.toml")"
  grep -E '^ *"uipath(-runtime)?(\[[a-z,]*\])?[<>=~!]' "$DEPS/uipath-agents-python/pyproject.toml" | sed 's/^ *//; s/,$//; s/^/stack: uipath-agents checkout needs /'
fi
log "robot toml: $(tr '\n' ' ' < "$ROBOT/uipath.robot.toml")"
mkdir -p /tmp/robot-shim
cat > /tmp/robot-shim/sitecustomize.py <<'EOF'
try:
    import functools

    import aiohttp

    _init = aiohttp.ClientSession.__init__

    @functools.wraps(_init)
    def _init_trust_env(self, *args, **kwargs):
        kwargs.setdefault("trust_env", True)
        _init(self, *args, **kwargs)

    aiohttp.ClientSession.__init__ = _init_trust_env
except ImportError:
    pass
EOF
log "robot shim: aiohttp trust_env"
(cd "$ROBOT" && PYTHONPATH=/tmp/robot-shim nohup uvx --from uipath-robot==0.0.20 uipath-robot --verbose > "$HERE/robot.log" 2>&1 &)
log "robot started"
}
[ -n "$ROBOT_ON" ] && start_robot
npm install --prefix /tmp/pnpm-bin pnpm@10.34.1 --silent > "$HERE/pnpm-install.log" 2>&1
export PATH=/tmp/pnpm-bin/node_modules/.bin:$PATH
printf '%s\n' '//npm.pkg.github.com/:_authToken=${GH_NPM_REGISTRY_TOKEN}' > "$HOME/.npmrc"
export CI=1
cd "$WORK/frontend-sw" || exit 1
s=$(date +%s)
pnpm install --frozen-lockfile --reporter=append-only > "$HERE/install.log" 2>&1
code=$?
log "install exit=$code seconds=$(( $(date +%s) - s ))"
[ "$code" = 0 ] || exit 1
s=$(date +%s)
pnpm run build:packages > "$HERE/build-packages.log" 2>&1
code=$?
log "build-packages exit=$code seconds=$(( $(date +%s) - s ))"
[ "$code" = 0 ] || exit 1
sed 's/pluginTypeCheck({/pluginTypeCheck({ enable: false,/' rsbuild.config.ts > rsbuild.spike.config.ts
log "type check off: $(grep -c 'enable: false' rsbuild.spike.config.ts)"
(nohup pnpm exec rsbuild dev --config rsbuild.spike.config.ts > "$HERE/dev.log" 2>&1 &)
s=$(date +%s)
for i in $(seq 1 120); do
  c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5101/remoteEntry.js)
  [ "$c" = 200 ] && break
  sleep 5
done
log "remoteEntry http=$c seconds=$(( $(date +%s) - s ))"
[ -n "$ROBOT_ON" ] && strip < "$HERE/robot.log" | grep -E "Loaded dependency|Connected|Service started|licensed|Listening|Unauthorized|Initialization failed|Missing" | tail -8 | sed 's/^/stack: robot: /'
rm -f "$HERE/npm-token"
(cd "$WORK" && git status --porcelain | head -5 | sed "s/^/stack: untracked: /"; du -sk .pnpm-store 2>/dev/null | sed "s/^/stack: store kb: /")
log ready
sleep 2147483647
