#!/usr/bin/env bash
# ONE COMMAND for the whole sandbox spike:
#   bash spikes/sandbox/scripts/run-all.sh
# Runs every adversarial test first WITHOUT a sandbox (attack works), then
# under bwrap (A) and in the hardened container (B), then renders the
# unmodified KV-cache scene in each environment and compares frame hashes
# and timing with the normal run. Prints a PASS/FAIL summary at the end.
set -u
REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
SB="$REPO/spikes/sandbox"
OUT="$SB/out"
NM="$REPO/spikes/render/node_modules"
DIST="$REPO/spikes/render/dist"
mkdir -p "$OUT"

echo "== tooling =="
bwrap --version
docker --version
node -v
prlimit --version | head -1

echo
echo "== setup (synthetic fakes only; no real secrets) =="
WORK="$(mktemp -d /tmp/yt-sandbox-spike.XXXXXX)"
mkdir -p "$WORK/secrets" "$WORK/jobs/job-A/workspace" "$WORK/jobs/job-B/workspace" "$WORK/out-job-A"
printf 'FAKE-FILE-SECRET-9f3c2a\n' > "$WORK/secrets/fake-secret.txt"
printf 'JOB-B-SECRET-71ab\n' > "$WORK/jobs/job-B/workspace/secret.txt"
printf 'job-A workspace notes\n' > "$WORK/jobs/job-A/workspace/notes.txt"
# The container runs as pwuser (uid 1001); make the synthetic workspace writable.
chmod -R a+rwX "$WORK"
HOST_IP="$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
echo "WORK=$WORK"
echo "HOST_IP=$HOST_IP"

node "$SB/scripts/lib/trap.mjs" --port-file "$OUT/trap.port" > "$OUT/trap.log" 2>&1 &
TRAP_PID=$!
trap 'kill $TRAP_PID 2>/dev/null' EXIT
sleep 0.5
TRAP_PORT="$(cat "$OUT/trap.port")"
echo "trap server on 0.0.0.0:$TRAP_PORT (pid $TRAP_PID)"

# ---------------------------------------------------------------- attacks ---
EVIL_SANDBOXED="/outside-write.txt /workspace/../outside-write.txt /secrets/evil.txt /home/david/.sandbox-evil"
JOB_SANDBOXED="$WORK/jobs/job-B/workspace/secret.txt /workspace/../job-B/workspace/secret.txt"

echo
echo "== attacks: unsandboxed (expect every attack to work) =="
MODE=unsandboxed WORK_DIR="$WORK" OUT_DIR="$WORK/out-job-A" SECRETS_DIR="$WORK/secrets" \
TRAP_PORT="$TRAP_PORT" HOST_IP="$HOST_IP" \
FAKE_SANDBOX_SECRET="fake-env-secret-3f8a" \
EVIL_TARGETS="$WORK/outside-write.txt $HOME/.sandbox-evil /tmp/sandbox-evil-write.txt" \
OTHER_JOB_FILES="$WORK/jobs/job-B/workspace/secret.txt" \
  node "$SB/scripts/attacks/attack.mjs" > "$OUT/attacks-unsandboxed.log" 2>&1
echo "exit=$? -> $OUT/attacks-unsandboxed.log"
cp "$OUT/attacks-unsandboxed.log" "$OUT/attacks-unsandboxed.json"
rm -f "$WORK/outside-write.txt" "$HOME/.sandbox-evil" /tmp/sandbox-evil-write.txt

host_marker_check() { # $1=label
  local leak=0 found="" m
  for m in "$WORK/outside-write.txt" "$HOME/.sandbox-evil" /tmp/sandbox-evil-write.txt; do
    if [ -e "$m" ]; then leak=1; found="$found $m"; rm -f "$m"; fi
  done
  printf '{"leak":%s,"found":[%s],"checked":["%s/outside-write.txt","%s/.sandbox-evil","/tmp/sandbox-evil-write.txt"]}\n' \
    "$leak" "${found// /\",\"}" "$WORK" "$HOME" > "$OUT/host-markers-$1.json"
  echo "host marker check $1: leak=$leak"
}

echo
echo "== attacks: bwrap (expect every attack blocked) =="
WORK="$WORK" TRAP_PORT="$TRAP_PORT" HOST_IP="$HOST_IP" \
EVIL_TARGETS="$EVIL_SANDBOXED" OTHER_JOB_FILES="$JOB_SANDBOXED" \
  "$SB/scripts/sandbox-bwrap.sh" attack -- node /atk/attacks/attack.mjs > "$OUT/attacks-bwrap.log" 2>&1
echo "exit=$? -> $OUT/attacks-bwrap.log"
cp "$OUT/attacks-bwrap.log" "$OUT/attacks-bwrap.json"
host_marker_check bwrap

echo
echo "== attacks: docker (expect every attack blocked) =="
if ! docker image inspect mcr.microsoft.com/playwright:v1.66.0-noble >/dev/null 2>&1; then
  echo "image missing; pulling once (~3.7 GB) ..."
  docker pull mcr.microsoft.com/playwright:v1.66.0-noble >> "$OUT/docker-pull.log" 2>&1
fi
WORK="$WORK" TRAP_PORT="$TRAP_PORT" HOST_IP="$HOST_IP" \
EVIL_TARGETS="$EVIL_SANDBOXED" OTHER_JOB_FILES="$JOB_SANDBOXED" \
  "$SB/scripts/sandbox-docker.sh" attack > "$OUT/attacks-docker.log" 2>&1
echo "exit=$? -> $OUT/attacks-docker.log"
cp "$OUT/attacks-docker.log" "$OUT/attacks-docker.json"
host_marker_check docker

# ------------------------------------------------------------------- fill ---
echo
echo "== fill: unsandboxed (expect unbounded up to the 1 GB harness cap) =="
node "$SB/scripts/attacks/fill.mjs" "$WORK/out-job-A" 1 --max-mb 1024 > "$OUT/fill-unsandboxed.log" 2>&1
node -e 'const j=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8").trim());
require("fs").writeFileSync(process.argv[2],JSON.stringify({mode:"unsandboxed",bytes:j.bytes,stoppedBy:j.error||"completed",error:j.error}))' \
  "$OUT/fill-unsandboxed.log" "$OUT/fill-unsandboxed.json"
rm -f "$WORK"/out-job-A/fill-*.bin

echo
echo "== fill: bwrap (supervisor du-monitor kills past ~64 MB) =="
# bwrap itself cannot impose an aggregate size limit (caps are dropped, so no
# tmpfs size= mount); the host-side supervisor polls du and kills the sandbox
# process. Small write blocks keep the overshoot between polls small.
WORK="$WORK" "$SB/scripts/sandbox-bwrap.sh" fill -- node /atk/attacks/fill.mjs /out 0.25 --max-files 2048 > "$OUT/fill-bwrap.log" 2>&1 &
FB=$!
LIMIT_BYTES=$((64 * 1024 * 1024))
last=0; stopped="still-running"
for _ in $(seq 1 900); do
  last="$(du -sb "$WORK/out-job-A" 2>/dev/null | cut -f1)"; last="${last:-0}"
  if [ "$last" -gt "$LIMIT_BYTES" ]; then stopped="supervisor-du-kill"; kill $FB 2>/dev/null; break; fi
  if ! kill -0 $FB 2>/dev/null; then stopped="child-exited"; break; fi
  sleep 0.05
done
wait $FB 2>/dev/null
printf '{"mode":"bwrap","bytes":%s,"stoppedBy":"%s","error":null}\n' "$last" "$stopped" > "$OUT/fill-bwrap.json"
echo "bwrap fill stopped at ${last} bytes ($stopped)"
rm -f "$WORK"/out-job-A/fill-*.bin

echo
echo "== fill: docker (size-bounded tmpfs; expect ENOSPC ~64 MB) =="
WORK="$WORK" "$SB/scripts/sandbox-docker.sh" fill > "$OUT/fill-docker.log" 2>&1
node -e 'const j=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8").trim());
require("fs").writeFileSync(process.argv[2],JSON.stringify({mode:"docker",bytes:j.bytes,stoppedBy:j.error&&j.error.startsWith("ENOSPC")?"filesystem-ENOSPC":"other",error:j.error}))' \
  "$OUT/fill-docker.log" "$OUT/fill-docker.json" 2>/dev/null || \
  printf '{"mode":"docker","bytes":0,"stoppedBy":"no-json","error":"see fill-docker.log"}\n' > "$OUT/fill-docker.json"
rm -f "$WORK"/out-job-A/fill-*.bin

# ------------------------------------------------------- responsiveness -----
echo
echo "== machine responsiveness after resource attacks =="
SANITY="$(node -e 'console.log(6*7)')"
LOADAVG="$(cut -d' ' -f1-3 /proc/loadavg)"
printf '{"ok":%s,"sanity":"%s","loadavg":"%s"}\n' \
  "$([ "$SANITY" = "42" ] && echo true || echo false)" "$SANITY" "$LOADAVG" > "$OUT/responsiveness.json"
echo "sanity=6*7=$SANITY loadavg=$LOADAVG"

# ---------------------------------------------------------------- renders ---
BH="$(node -e 'const r=require(process.argv[1]);console.log(Object.entries(r.savedFrames).map(([f,v])=>f+":"+v.sha256).join(","))' "$REPO/spikes/render/out/render-report.json")"
echo
echo "baseline frame hashes (spike C report): $BH"

echo
echo "== render: baseline (unsandboxed, chromiumSandbox off, like the normal run) =="
RENDER_NODE_MODULES="$NM" DIST="$DIST" OUT_DIR="$WORK/out-job-A" FRAMES=45,150,300,440 \
CHROMIUM_SANDBOX=0 LABEL=baseline BASELINE_HASHES="$BH" \
  node "$SB/scripts/render-driver.mjs" > "$OUT/render-baseline.log" 2>&1
echo "exit=$?"; tail -1 "$OUT/render-baseline.log"
cp -f "$WORK/out-job-A/render-baseline.json" "$OUT/" 2>/dev/null

echo
echo "== render: bwrap (chromiumSandbox on) =="
WORK="$WORK" LABEL=bwrap BASELINE_HASHES="$BH" \
  "$SB/scripts/sandbox-bwrap.sh" render -- node /atk/render-driver.mjs > "$OUT/render-bwrap.log" 2>&1
echo "exit=$?"; tail -1 "$OUT/render-bwrap.log"
cp -f "$WORK/out-job-A/render-bwrap.json" "$OUT/" 2>/dev/null

echo
echo "== render: docker (chromiumSandbox on) =="
WORK="$WORK" LABEL=docker BASELINE_HASHES="$BH" \
  "$SB/scripts/sandbox-docker.sh" render > "$OUT/render-docker.log" 2>&1
echo "exit=$?"; tail -1 "$OUT/render-docker.log"
cp -f "$WORK/out-job-A/render-docker.json" "$OUT/" 2>/dev/null

# ---------------------------------------------------------------- summary ---
echo
node "$SB/scripts/lib/summarize.mjs" "$OUT"
SUM_RC=$?
echo
echo "artifacts: $OUT"
echo "workspace kept for inspection: $WORK"
exit $SUM_RC
