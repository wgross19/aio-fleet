#!/usr/bin/env bash
# Disposable native runners only. Never touch a host install or real credentials.
set -euo pipefail
[[ "$RUNNER_ENVIRONMENT" == github-hosted && -z "${DOCKER_HOST:-}" ]]
candidate="$(docker image inspect -f '{{.Id}}' gbrain-replay:local)"
arch="$(docker image inspect -f '{{.Architecture}}' "$candidate")"
case "$(uname -m):$arch" in
  x86_64:amd64|aarch64:arm64) ;;
  *) exit 1 ;;
esac
echo "Candidate $arch $candidate"
python3 infra/runtime/gbrain_config.py
trial() (
  set -euo pipefail
  source_image="dub19/gbrain-aio@sha256:$2"
  echo "Starting $1 $source_image"
  docker pull -q "$source_image"
  test "$(docker image inspect -f '{{.Architecture}}' "$source_image")" = "$arch"
  name="history-$(openssl rand -hex 10)"
  data="$(docker volume create)"
  brain="$(docker volume create)"
  # shellcheck disable=SC2329 # cleanup is called by the subshell's EXIT trap.
  cleanup() {
    docker rm -fv "$name" >/dev/null 2>&1 || true
    docker volume rm "$data" "$brain" >/dev/null
  }
  trap cleanup EXIT
  export POSTGRES_PASSWORD GBRAIN_ADMIN_BOOTSTRAP_TOKEN
  POSTGRES_PASSWORD="$(openssl rand -hex 24)"
  GBRAIN_ADMIN_BOOTSTRAP_TOKEN="$(openssl rand -hex 24)"
  start() {
    docker run -d --name "$name" --network none --cpus 2 --memory 3g --memory-swap 3g \
      -v "$data:/data/aio" -v "$brain:/source/brain" -e AIO_APPDATA=/data/aio \
      -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e POSTGRES_PASSWORD \
      -e GBRAIN_ADMIN_BOOTSTRAP_TOKEN -e GBRAIN_LAN_BIND=127.0.0.1 \
      -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 "$1"
    # This exact historical image cannot serve HTTPS on native ARM64.
    # Prove the defect and seed the database it actually started. Require
    # HTTPS on both replacement boots and never report the old image healthy.
    if [[ "$1" == "$source_image" && "$arch" == arm64 &&
          "${2:-}" == v0.60.607.0-aio.1 ]]; then
      machine="$(docker exec "$name" od -An -tu2 -j18 -N2 /usr/bin/caddy | tr -d '[:space:]')"
      echo "Old Caddy ELF machine $machine"
      test "$machine" = 62
      for _ in {1..60}; do
        if [[ "$(sql 'SHOW data_directory' 2>/dev/null || true)" == /data/aio/data/postgres ]] &&
           docker logs "$name" 2>&1 | grep -i 'exec format error' >/dev/null; then
          echo "::warning::Historical arm64 HTTPS is broken. Testing recovery of its populated storage only."
          return 0
        fi
        sleep 2
      done
      echo "No reproducible legacy cluster and architecture failure" >&2
      return 1
    fi
    for _ in {1..90}; do
      if docker exec "$name" curl -kfsS --max-time 3 https://127.0.0.1:3132/health >/dev/null 2>&1; then
        return 0
      fi
      [[ "$(docker inspect -f '{{.State.Running}}' "$name")" == true ]] || break
      sleep 2
    done
    docker inspect -f 'Running={{.State.Running}} OOM={{.State.OOMKilled}}' "$name"
    docker logs --tail 300 "$name" 2>&1 | grep -Eio 'exec format error|permission denied|migration|authentication failed|database system is ready|invalid|failed|error|missing|timeout|postgres|caddy|Existing database without config|Existing config requires|Expected source mount|Unregistered mount|GBrain setup stopped|Check the existing configuration|GBrain writer recovery required|configuration and storage|Invalid or inaccessible state|recovery_required|initialization changed|inactive|archived|read-only source|conflict|pg_tables|already exists|unable to open|psql failed|gbrain sources failed|not a repository|failed to connect|schema version' | sort | uniq -c || true
    # A failed legacy boot may have served HTTP with a partial setup.
    # Emit only counts and state categories, never the configuration or URLs.
    docker exec "$name" gosu postgres psql -AtqX -d gbrain -c "SELECT 'public tables=' || count(*) FROM pg_tables WHERE schemaname='public'" 2>/dev/null || true
    docker exec "$name" gosu postgres psql -AtqX -d gbrain -c "SELECT 'sources=' || count(*), 'mounted=' || count(*) FILTER (WHERE local_path='/source/brain'), 'internal=' || count(*) FILTER (WHERE local_path LIKE '%/.gbrain/content/%'), 'unbound=' || count(*) FILTER (WHERE local_path IS NULL) FROM sources" 2>/dev/null || true
    docker exec "$name" gosu gbrain python3 -I -c '
import json
from pathlib import Path
home=Path("/data/aio/gbrain-home/.gbrain")
cfg=home/"config.json"
print("home config",cfg.is_file(),"journal",(home/"aio-setup.json").is_file())
if cfg.is_file():
    print("postgres config",json.loads(cfg.read_bytes()).get("engine")=="postgres")
' 2>/dev/null || true
    return 1
  }
  sql() { docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -c "$1"; }
  stop() {
    docker exec "$name" cat /sys/fs/cgroup/memory.peak
    docker exec "$name" du -sk /data/aio /source/brain
    docker stop "$name"
    docker rm -v "$name"
  }
  identity() {
    # Hash inside the disposable test. Never emit configuration or source data.
    docker exec "$name" gosu gbrain sha256sum /data/aio/gbrain-home/.gbrain/config.json || return 1
    docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -d gbrain \
      -c "SELECT id, local_path, config->>'federated', archived FROM sources ORDER BY id; SELECT key,value FROM config WHERE key = 'sources.default'" | sha256sum
  }
  verify_identity() {
    local current
    if [[ -n "$old_identity" ]]; then
      current="$(identity)"
      test "$current" = "$old_identity"
      if [[ "$mounted" == 0 ]]; then
        docker exec "$name" gosu gbrain sh -ec '
          test ! -e /run/gbrain-aio/source && test ! -e /run/gbrain-aio/ready &&
          test ! -e /run/gbrain-aio/scheduled &&
          grep -q "unregistered_mount" /data/aio/gbrain-home/.gbrain/aio-status.json'
      fi
      echo "Verified saved config and original source selection, registered mount count $mounted"
    fi
  }
  original_file() {
    docker exec "$name" sh -ec 'printf "%s\n" "$1" | cmp - "/source/brain/$2.md"' _ "$1" "$2"
  }
  start "$source_image" "$1"
  old_identity=""
  if [[ "$1" != v0.60.607.0-aio.1 ]]; then
    old_identity="$(identity)"
    mounted="$(docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -d gbrain \
      -c "SELECT count(*) FROM sources WHERE local_path='/source/brain'")"
    [[ "$mounted" == 0 || "$mounted" == 1 ]]
  fi
  sql 'CREATE TABLE history_probe AS SELECT 301 AS proof'
  docker exec "$name" gosu gbrain sh -ec 'echo original >/source/brain/history.md'
  stop
  start "$candidate"
  verify_identity
  test "$(sql 'SELECT sum(proof) FROM history_probe')" = 301
  original_file original history
  sql 'INSERT INTO history_probe VALUES (302)'
  docker exec "$name" gosu gbrain sh -ec 'echo retained >/source/brain/after.md'
  stop
  start "$candidate"
  verify_identity
  test "$(sql 'SELECT sum(proof) FROM history_probe')" = 603
  original_file original history
  original_file retained after
  docker exec "$name" aio doctor --json
  stop
  if [[ "$1" == v0.60.607.0-aio.1 && "$arch" == arm64 ]]; then
    echo "Recovered $1 arm64 storage after failed HTTPS startup and verified recreation"
  else
    echo "Verified $1 $arch including recreation"
  fi
)
failed=0
while read -r version amd64 arm64; do
  # Run outside an if/|| chain so errexit remains active inside the trial.
  set +e
  digest="$amd64"
  if [[ "$arch" == arm64 ]]; then digest="$arm64"; fi
  trial "$version" "$digest"
  result=$?
  set -e
  if [[ "$result" != 0 ]]; then
    echo "::error::Unverified upgrade from $version on $arch"
    failed=1
  fi
done <<'PINS'
sha-17b447a07dae69a60b79d58376404eccccb03086 0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843 b2ee4b25ad067985eb0fde15d4e1eb06f2b38a59302c3d16832bbad565e9c17a
v0.60.764.0-aio.1 5b7c66558dbae87cc74940aaf04c08aab6fe0603eacb9355f3bd1d2e67c619b3 eabfa5493c82140704377b41f3afcc91cb9795796a71cf51d932771955906912
v0.60.607.0-aio.1 5e0cd5de45f4dfeb5a97ac8c571f619400712a92545164282b733be82177adc8 57d8a96b0debb48c5d05a6186006134b1f825dc2643217763ca7ac1fb12682f5
PINS
exit "$failed"
