#!/bin/sh
# Usage: sh stack.sh start --agents-checkout <Agents checkout> | preflight | robot | jobs | evidence. robot-deps names the robot's sources, one per line: <package> <repository> <commit> <folder> <subfolder> <editable>.
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(dirname "$HERE")
ROBOT=$HERE/robot
DEPS=/tmp/robot-deps
FRONTEND=$WORK/.agents-frontend
PREFLIGHT=$ROBOT/.uipath/preflight
ROBOT_PACKAGE=uipath-robot==0.0.20
PACKAGES="uipath uipath-platform uipath-core uipath-agents uipath-runtime uipath-langchain"
PREPARE='import sys
from pathlib import Path
from uipath.robot import Robot
from uipath.robot.infra import get_logger, load_dependency_overrides
robot = object.__new__(Robot)
robot.logger = get_logger()
robot._dependency_overrides = load_dependency_overrides()
robot.prepare_python_project(Path(sys.argv[1]))'
strip() { sed 's/\x1b\[[0-9;]*m//g'; }
log() { echo "stack: $*"; }
export NODE_USE_ENV_PROXY=1 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
mode=${1:-}
[ $# -gt 0 ] && shift

copy_sources() {
  mkdir -p "$DEPS"
  while read -r package repo sha dir subpath editable; do
    target=$DEPS/$repo-$(echo "$sha" | cut -c1-12)
    if [ "$dir" = "$WORK" ] || [ ! -d "$target" ]; then
      rm -rf "$target"
      mkdir -p "$target"
      tar -C "$dir" --exclude=.git --exclude=.venv --exclude=node_modules --exclude=.uipath --exclude=.pnpm-store --exclude=.agents-frontend --exclude=.env -cf - . | tar -C "$target" -xmf - || return 1
    fi
    log "source $package: $repo $sha version $(sed -n 's/^version *= *"\(.*\)"/\1/p' "$target/$subpath/pyproject.toml" | head -1)"
  done < "$HERE/robot-deps"
}

preflight() {
  copy_sources || { log "preflight failed: copy"; return 1; }
  rm -rf "$PREFLIGHT"
  mkdir -p "$PREFLIGHT"
  {
    (cd "$ROBOT" && uvx --from "$ROBOT_PACKAGE" python -c "$PREPARE" "$PREFLIGHT") && echo "== pyproject.toml" && cat "$PREFLIGHT/pyproject.toml" && echo "== uv lock" && (cd "$PREFLIGHT" && uv lock)
  } > "$HERE/preflight.log" 2>&1
  code=$?
  if [ "$code" = 0 ]; then
    awk -v want=" $PACKAGES " '/^\[\[package\]\]/ { n = "" } /^name = / { n = $3; gsub(/"/, "", n) } /^version = / { v = $3; gsub(/"/, "", v) } /^source = / { if (index(want, " " n " ")) print "stack: locked " n " " v " " substr($0, 10) }' "$PREFLIGHT/uv.lock" >> "$HERE/preflight.log"
    echo "stack: preflight passed" >> "$HERE/preflight.log"
  else
    echo "stack: preflight failed exit=$code" >> "$HERE/preflight.log"
  fi
  strip < "$HERE/preflight.log" | tail -60
  return "$code"
}

robot() {
  for name in UIPATH_URL UIPATH_ACCESS_TOKEN UIPATH_TENANT_ID UIPATH_ORGANIZATION_ID; do
    grep -q "^$name=" "$ROBOT/.env" || log "WARNING: $name is not in the robot .env"
  done
  preflight || { log "robot not started"; return 1; }
  rm -rf "$ROBOT/.uipath/projects"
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
  (cd "$ROBOT" && PYTHONPATH=/tmp/robot-shim PYTHONUNBUFFERED=1 nohup uvx --from "$ROBOT_PACKAGE" uipath-robot --verbose > "$HERE/robot.log" 2>&1 &)
  log "robot started"
  for i in $(seq 1 36); do
    strip < "$HERE/robot.log" | grep -qE "Listening for jobs|Initialization failed|Missing env vars" && break
    sleep 5
  done
  strip < "$HERE/robot.log" | grep -E "Loaded dependency|Connected|Service started|licensed|Listening|Unauthorized|Initialization failed|Missing" | tail -8 | sed 's/^/stack: robot: /'
}

start() {
  CHECKOUT=
  while [ $# -gt 0 ]; do
    case $1 in
      --agents-checkout) CHECKOUT=$2; shift ;;
    esac
    shift
  done
  [ -n "$CHECKOUT" ] || { log "start needs --agents-checkout"; exit 2; }
  rm -rf "$FRONTEND"
  mkdir -p "$FRONTEND"
  tar -C "$CHECKOUT" --exclude=.git --exclude=node_modules -cf - frontend-sw packages/agents-storage-schemas packages/agents-packager packages/coded-agent-graph | tar -C "$FRONTEND" -xf -
  log "frontend copy exit=$? files=$(find "$FRONTEND" -type f | wc -l)"
  npm install --prefix /tmp/pnpm-bin pnpm@10.34.1 --silent > "$HERE/pnpm-install.log" 2>&1
  export PATH=/tmp/pnpm-bin/node_modules/.bin:$PATH
  printf '%s\n' '//npm.pkg.github.com/:_authToken=${GH_NPM_REGISTRY_TOKEN}' > "$HOME/.npmrc"
  export CI=1 npm_config_store_dir="$WORK/.pnpm-store"
  cd "$FRONTEND/frontend-sw" || exit 1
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
  (cd "$WORK" && git status --porcelain | head -5 | sed "s/^/stack: untracked: /"; du -sk .pnpm-store 2>/dev/null | sed "s/^/stack: store kb: /")
  log ready
  sleep 2147483647
}

evidence() {
  echo "== memory"
  echo "max=$(cat /sys/fs/cgroup/memory.max 2>/dev/null) peak=$(cat /sys/fs/cgroup/memory.peak 2>/dev/null) cpus=$(cat /sys/fs/cgroup/cpu.max 2>/dev/null)"
  grep -E "^oom" /sys/fs/cgroup/memory.events 2>/dev/null
  grep -ciE "crash|out of memory" "$HERE/browser.log" 2>/dev/null | sed "s/^/browser log crash lines: /"
  NET=$HERE/browser-network.log
  if [ -f "$HERE/dev.log" ]; then
    echo "== frontend"
    grep "^stack: " "$HERE/stack.log"
    strip < "$HERE/dev.log" | grep -iE "ready|built in|error" | head -5
    echo "browser: requests to the dev server $(grep -c " http://127.0.0.1:5101/" "$NET"), failed $(grep -c "Z failed " "$NET")"
    grep "Z failed " "$NET" | head -5
    grep "Z response .* http://127.0.0.1:5101/remoteEntry.js" "$NET" | head -3
    grep -E "Z console .*MFE overrides" "$NET" | head -3
    grep "Z override " "$NET"
  fi
  echo "== debug session"
  grep -E "Z (websocket|request .*signalr/robotdebug|response .*signalr/robotdebug|begin-session|job poll|trace response|console .*\[(Agent Hub Debug|OrchestratorService)\])" "$NET" 2>/dev/null | head -20
  if [ -f "$HERE/robot.log" ]; then
    echo "== robot log"
    strip < "$HERE/robot.log" | grep -E "Loaded dependency|Connected|Service started|Listening|Job |Overridden|Environment|Starting process|exit code|Execution started|Execution completed|Unauthorized|Missing env vars|Failed to establish WebSocket|failed|Failed" | tail -30
  fi
  echo "== preflight"
  strip < "$HERE/preflight.log" 2>/dev/null | grep -iE "^stack: |error|cause|because|hint|conflicting" | tail -25
  echo "== uipath.robot.toml"
  cat "$ROBOT/uipath.robot.toml"
  base=$(awk '$1 == "uipath-agents" { print $3 }' "$HERE/robot-deps")
  echo "== working copy changes since $base"
  git -C "$WORK" diff --stat "$base" 2>&1 | tail -10
  git -C "$WORK" diff "$base" -- pyproject.toml 2>&1 | head -60
  echo "== job environments"
  for cfg in $(find "$ROBOT/.uipath/projects" -maxdepth 3 -name pyvenv.cfg 2>/dev/null); do
    d=$(dirname "$cfg")
    echo "$d"
    for package in $PACKAGES; do
      meta=$(ls -d "$d"/lib/python*/site-packages/"$(echo "$package" | tr - _)"-*.dist-info 2>/dev/null | head -1)
      echo "$package=$(sed -n 's/^Version: //p' "$meta/METADATA" 2>/dev/null | head -1) $(sed -n 's/.*"url": *"\([^"]*\)".*/\1/p' "$meta/direct_url.json" 2>/dev/null)"
    done
  done
  echo "== sources"
  while read -r package repo sha dir subpath editable; do
    echo "$package $repo $sha $DEPS/$repo-$(echo "$sha" | cut -c1-12) $subpath editable=$editable"
  done < "$HERE/robot-deps"
}

case $mode in
  start) start "$@" ;;
  preflight) preflight ;;
  robot) robot ;;
  jobs) node "$HERE/orchestrator.mjs" jobs --directory "$ROBOT" --since-file "$HERE/started-at" ;;
  evidence) evidence; exit 0 ;;
  *) log "use start, preflight, robot, jobs or evidence"; exit 2 ;;
esac
