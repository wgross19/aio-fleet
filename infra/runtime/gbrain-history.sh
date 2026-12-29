#!/usr/bin/env bash
# Disposable native runners only. Never touch a host install or real credentials.
set -euo pipefail
[[ "$RUNNER_ENVIRONMENT" == github-hosted && -z "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]] || exit 1
candidate="$(docker image inspect -f '{{.Id}}' gbrain-replay:local)"
arch="$(docker image inspect -f '{{.Architecture}}' "$candidate")"
case "$(uname -m):$arch" in
  x86_64:amd64|aarch64:arm64) ;;
  *) exit 1 ;;
esac
echo "Candidate $arch $candidate"
preflight="$(docker run --rm --network none --entrypoint sha256sum "$candidate" /usr/local/lib/gbrain_setup.py)"
original="7b392f1ced1819dfc25a938dad811c317ba8d5257efd869fd09d545e9896d743  /usr/local/lib/gbrain_setup.py"
archive_verified=false
# The standalone diagnostic PR already ran the native checks. Archive jobs
# must exercise them here on the exact config verified by Fleet.
if [[ -n "${APP:-}" || -e candidate.json || "${GITHUB_WORKFLOW_REF:-}" != */.github/workflows/gbrain-history.yml@* ]]; then
  test "${APP:-}" = gbrain-aio
  python3 infra/runtime/gbrain_config.py "$candidate"
  archive_verified=true
fi
trial() (
  set -euo pipefail
  source_image="dub19/gbrain-aio@sha256:$2"
  echo "Starting $1 $source_image"
  docker pull -q "$source_image"
  test "$(docker image inspect -f '{{.Architecture}}' "$source_image")" = "$arch"
  old_config="$(docker image inspect -f '{{.Id}}' "$source_image")"
  options=()
  if [[ "$1" == v0.60.881.0-aio.1 ]]; then
    test "$old_config" = sha256:a441ee882e1bfc62f9e749c4150cfa97ec6fb7dfd1baab367f6b984a05319c8b
    options=(-e EMBEDDING_MODEL=none -e AIO_BACKGROUND_TASKS=false)
  elif [[ "$1" == v0.60.890.0-aio.1 ]]; then
    test "$old_config" = sha256:7c20b6b0b8477a16c44f868dd83026053351cf3698a4e625a10630b4bb7b62c1
    options=(-e EMBEDDING_MODEL=none -e AIO_BACKGROUND_TASKS=false)
  fi
  name="history-$(openssl rand -hex 10)"
  data="$(docker volume create)"
  brain="$(docker volume create)"
  owned=("$data" "$brain")
  # shellcheck disable=SC2329 # cleanup is called by the subshell's EXIT trap.
  cleanup() {
    docker rm -fv "$name" >/dev/null 2>&1 || true
    docker volume rm "${owned[@]}" >/dev/null
  }
  trap cleanup EXIT
  export POSTGRES_PASSWORD GBRAIN_ADMIN_BOOTSTRAP_TOKEN
  POSTGRES_PASSWORD="$(openssl rand -hex 24)"
  GBRAIN_ADMIN_BOOTSTRAP_TOKEN="$(openssl rand -hex 24)"
  start() {
    local began="$SECONDS" attempts=90
    if [[ "$1" == "$candidate" ]]; then attempts=180; fi
    docker run -d --name "$name" --network none --cpus 2 --memory 3g --memory-swap 3g \
      -v "$data:/data/aio" -v "$brain:/source/brain" -e AIO_APPDATA=/data/aio \
      -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e POSTGRES_PASSWORD \
      -e GBRAIN_ADMIN_BOOTSTRAP_TOKEN -e GBRAIN_LAN_BIND=127.0.0.1 \
      -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 ${options[@]+"${options[@]}"} "$1"
    # This exact historical image cannot serve HTTPS on native ARM64.
    # Prove the defect and seed the database it actually started. Require
    # HTTPS on both replacement boots and never report the old image healthy.
    if [[ "$1" == "$source_image" && "$arch" == arm64 &&
          "${2:-}" == v0.60.607.0-aio.1 ]]; then
      machine="$(docker exec "$name" od -An -tu2 -j18 -N2 /usr/bin/caddy | tr -d '[:space:]')"
      echo "Old Caddy ELF machine $machine"
      test "$machine" = 62
      # PostgreSQL can accept connections before first-boot has even run.
      # Wait for the shipped image's loopback health check, native schema
      # and persisted home. The broken proxy alone proves none of these.
      for _ in {1..60}; do
        if [[ "$(sql 'SHOW data_directory' 2>/dev/null || true)" == /data/aio/data/postgres ]] &&
           docker exec "$name" curl -fsS --max-time 3 http://127.0.0.1:3131/health >/dev/null 2>&1 &&
           [[ "$(schema 2>/dev/null || true)" == 294 ]] &&
           docker exec "$name" gosu gbrain test -s /data/aio/gbrain-home/.gbrain/config.json &&
           docker logs "$name" 2>&1 | grep -i 'exec format error' >/dev/null; then
          echo "::warning::Historical arm64 HTTPS is broken. Testing recovery of its populated storage only."
          return 0
        fi
        sleep 2
      done
      echo "No initialized .607 library with the known ARM64 Caddy failure" >&2
      return 1
    fi
    if [[ "${2:-}" == relocated ]]; then
      for ((attempt = 0; attempt < attempts; attempt++)); do
        if [[ "$(docker inspect -f '{{.State.Health.Status}}' "$name")" == healthy ]]; then
          return 0
        fi
        sleep 2
      done
      return 1
    fi
    for ((attempt = 0; attempt < attempts; attempt++)); do
      if docker exec "$name" curl -kfsS --max-time 3 https://127.0.0.1:3132/health >/dev/null 2>&1; then
        echo "HTTPS startup took $((SECONDS - began)) seconds"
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
  sql() { docker exec "$name" gosu postgres psql -AtqX -d gbrain -v ON_ERROR_STOP=1 -c "$1"; }
  schema() { sql "SELECT value FROM public.config WHERE key='version'"; }
  verify_vector() {
    PYTHONPATH=infra/runtime python3 -c '
import sys
from stateful import require, vector_identity
installed = vector_identity(sys.argv[1], seed=sys.argv[2] == "seed")
require(installed == sys.argv[3], "Installed pgvector changed")
' "$name" "$1" "$initial_vector"
  }
  verify_schema() {
    local current
    current="$(schema)"
    [[ "$current" =~ ^[1-9][0-9]*$ ]]
    test "$current" -ge "$initial_schema"
    # Compare the actual upgraded database with the bundled native target.
    # A healthy HTTP endpoint on a partial migration cannot pass this gate.
    docker exec "$name" gosu gbrain gbrain apply-migrations --list --json --require-db |
      jq -e --argjson actual "$current" '
        .database | .status == "connected" and .schemaVer == $actual and .latest == $actual
      ' >/dev/null
    docker exec "$name" sh -ec '
      hold=/data/aio/gbrain-home/.gbrain/aio-migration.json
      test ! -e "$hold" && test ! -L "$hold"'
    if [[ "$preflight" != "$original" ]]; then
      PYTHONPATH=infra/runtime python3 -c '
import sys
from gbrain_config import verify_runtime
verify_runtime(sys.argv[1])
' "$name"
    fi
    if [[ "$current" == 364 ]]; then
      PYTHONPATH=infra/runtime python3 -c '
import sys
from schema_replay import verify_lookup_indexes
verify_lookup_indexes(sys.argv[1])
' "$name"
    fi
    echo "Verified schema $initial_schema to $current"
  }
  stop() {
    docker exec "$name" cat /sys/fs/cgroup/memory.peak
    docker exec "$name" du -sk /data/aio /source/brain
    docker stop -t 90 "$name"
    docker rm -v "$name"
  }
  identity() {
    # Hash inside the disposable test. Never emit configuration or source data.
    docker exec "$name" gosu gbrain sha256sum /data/aio/gbrain-home/.gbrain/config.json || return 1
    docker exec "$name" sha256sum /data/aio/caddy/certs/cert.pem || return 1
    sql "SELECT client_id,client_secret_hash,scope,source_id,federated_read,grant_types,
         token_endpoint_auth_method,bound_tools,bound_source_id,bound_slug_prefixes,deleted_at
         FROM oauth_clients WHERE client_name='history-reader'" | sha256sum || return 1
    docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -d gbrain \
      -c "SELECT id, local_path, config->>'federated', archived FROM sources ORDER BY id; SELECT key,value FROM config WHERE key = 'sources.default'" | sha256sum
  }
  verify_grant() {
    # The pre-upgrade credential travels only via a private pipe. Reuse it
    # after each replacement, without registering the unbound document mount.
    printf '%s' "$grant" | PYTHONPATH=infra/runtime python3 -c '
import json, sys
from gbrain_config import connect
connect(sys.argv[1], json.load(sys.stdin), read_only=True)
' "$name"
    test "$(sql "SELECT count(*) FROM oauth_clients WHERE client_name='history-reader'
      AND source_id='default' AND scope='read' AND client_secret_hash IS NOT NULL
      AND deleted_at IS NULL")" = 1
  }
  verify_identity() {
    local current
    verify_schema
    if [[ -n "$old_identity" ]]; then
      current="$(identity)"
      test "$current" = "$old_identity"
      verify_grant
      verify_vector check
      if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
        test "$(schema)" = "$writer_target"
        test "$(writer direct)" = "$baseline"
      fi
      if [[ "$mounted" == 0 ]]; then
        docker exec "$name" gosu gbrain sh -ec '
          test ! -e /run/gbrain-aio/source && test ! -e /run/gbrain-aio/ready &&
          test ! -e /run/gbrain-aio/scheduled &&
          grep -q "unregistered_mount" /data/aio/gbrain-home/.gbrain/aio-status.json'
      fi
      echo "Verified saved config and original source selection, registered mount count $mounted"
    fi
  }
  # The registered default writer must own every note before a cold transfer.
  # A raw file in that root would be untracked by the native manifest.
  note() {
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      printf '%s\n' '---' "title: History $2" 'type: note' '---' '' "History proof $1." |
        docker exec -i "$name" gosu gbrain gbrain put "$2" --source-id default \
          --content-origin tool_output --request-id "$(cat /proc/sys/kernel/random/uuid)" >/dev/null
      original_file "$1" "$2"
    else
      docker exec "$name" gosu gbrain sh -ec 'echo "$1" >"/source/brain/$2.md"' _ "$1" "$2"
    fi
  }
  original_file() {
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      docker exec "$name" grep -Fxq "History proof $1." "/source/brain/$2.md"
      test "$(sql "SELECT count(*) FROM pages WHERE source_id='default' AND slug='$2' AND deleted_at IS NULL AND compiled_truth LIKE '%History proof $1.%'")" = 1
      return
    fi
    docker exec "$name" sh -ec 'printf "%s\n" "$1" | cmp - "/source/brain/$2.md"' _ "$1" "$2"
  }
  writer() {
    PYTHONPATH=infra/runtime python3 -c '
import sys
from gbrain_graph import check_writer
check_writer(*sys.argv[1:])
' "$name" "$1" "$old_config" "$candidate"
  }
  archive() {
    PYTHONPATH=infra/runtime python3 -c '
import sys
from schema_replay import archive_history
archive_history(*sys.argv[1:])
' "$1" "$old_config" "$candidate" "$2" "$original_data" "$original_brain" "${@:3}"
  }
  fresh_copy() {
    data="$(docker volume create)"
    brain="$(docker volume create)"
    owned+=("$data" "$brain")
    if [[ "$1" == prepare-arm607 ]]; then
      PYTHONPATH=infra/runtime python3 -c '
import sys
from schema_replay import prepare_arm607
prepare_arm607(*sys.argv[1:])
' "$old_config" "$candidate" "$initial_schema" "$original_data" "$original_brain" "$data" "$brain"
    else
      archive "$1" "$initial_schema" "$data" "$brain"
    fi
  }
  verify_recovered() {
    test "$(schema)" = "$initial_schema"
    test "$(identity)" = "$old_identity"
    verify_grant
    verify_vector check
    test "$(sql 'SELECT sum(proof) FROM history_probe')" = "$1"
    original_file original history
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      test "$(writer restored)" = "$recovered"
    fi
    docker exec "$name" test ! -e /source/brain/after.md
  }
  start "$source_image" "$1"
  case "$1" in
    v0.60.881.0-aio.1) initial_schema=358 ;;
    v0.60.890.0-aio.1) initial_schema=362 ;;
    v0.60.607.0-aio.1) initial_schema=294 ;;
    v0.60.764.0-aio.1) initial_schema=331 ;;
    sha-17b447a07dae69a60b79d58376404eccccb03086) initial_schema=343 ;;
    *) exit 1 ;;
  esac
  old_identity=""
  if [[ "$1" != v0.60.607.0-aio.1 || "$arch" != arm64 ]]; then
    test "$(schema)" = "$initial_schema"
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      # HTTPS starts before a registered source finishes indexing and its first doctor run.
      # Require the empty-root receipt before writing any fixture data.
      PYTHONPATH=infra/runtime python3 -c '
import sys
from migration_replay import wait_for_saved_source
wait_for_saved_source(sys.argv[1], {"/data/aio"})
' "$name"
      echo "Verified $1 first boot before seeding"
    fi
    initial_vector="$(sql "SELECT installed_version FROM pg_available_extensions WHERE name='vector'")"
    verify_vector seed
    grant="$(PYTHONPATH=infra/runtime python3 -c '
import json, sys
from gbrain_config import client
print(json.dumps(client(sys.argv[1], read_only=True)))
' "$name")"
    verify_grant
    old_identity="$(identity)"
    mounted="$(docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -d gbrain \
      -c "SELECT count(*) FROM sources WHERE local_path='/source/brain'")"
    [[ "$mounted" == 0 || "$mounted" == 1 ]]
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      test "$mounted" = 1
      baseline="$(writer seed)"
      test -n "$baseline"
    fi
  fi
  arm607=false
  if [[ "$arch" == arm64 && "$initial_schema" == 294 && "$preflight" != "$original" ]]; then
    # Broken Caddy means the old OAuth exercise cannot provide a settling
    # interval. Let the original loopback jobs finish without clearing markers.
    arm607=true
    if ! docker exec "$name" timeout 180 sh -ec '
      cd /data/aio/gbrain-home/.gbrain
      for marker in need-first-sync need-first-doctor need-graph-backfill; do
        while test -e "$marker" || test -L "$marker"; do sleep 2; done
      done'; then
      echo "ARM64 .607 first work did not settle. Preserve the original storage." >&2
      exit 1
    fi
  fi
  sql 'CREATE TABLE history_probe AS SELECT 301 AS proof'
  if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
    note original history
  else
    docker exec "$name" gosu gbrain sh -ec 'echo original >/source/brain/history.md'
  fi
  if [[ "$arch" == amd64 && "$preflight" != "$original" ]] || "$arm607"; then
    PYTHONPATH=infra/runtime python3 -c '
import sys
from gbrain_config import wait_for_upgrade
wait_for_upgrade(sys.argv[1])
' "$name"
  fi
  stop
  # The named diagnostic predates the new storage and migration holds.
  staged=false
  if [[ "$arch" == amd64 && "$preflight" != "$original" ]]; then
    original_data="$data"
    original_brain="$brain"
    fresh_copy prepare
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      # Preserve the independent stopped copy. Upgrade the original writer in place.
      frozen_data="$data"; frozen_brain="$brain"
      data="$original_data"; brain="$original_brain"
      original_data="$frozen_data"; original_brain="$frozen_brain"
    fi
    staged=true
  elif "$arm607"; then
    # Assisted storage recovery only. No old-image restore or split replay.
    original_data="$data"
    original_brain="$brain"
    fresh_copy prepare-arm607
  fi
  start "$candidate"
  verify_identity
  test "$(sql 'SELECT sum(proof) FROM history_probe')" = 301
  original_file original history
  sql 'INSERT INTO history_probe VALUES (302)'
  note retained after
  stop
  start "$candidate"
  verify_identity
  test "$(sql 'SELECT sum(proof) FROM history_probe')" = 603
  original_file original history
  original_file retained after
  docker exec "$name" aio doctor --json
  migrated="$(schema)"
  stop
  if "$staged"; then
    if [[ "$initial_schema" == 343 ]]; then
      archive interrupt "$migrated"
    elif [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      test "$migrated" = "$writer_target"
      archive "interrupt-$initial_schema" "$migrated"
    fi
    # Reconstitute another isolated copy with its original PG owners.
    # The historical image never sees the migrated database.
    fresh_copy restore
    if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then
      start "$old_config" relocated
      test "$(schema)" = "$initial_schema"
      test "$(identity)" = "$old_identity"
      recovered="$(writer relocate)"
      test -n "$recovered"
      test "${recovered%%:*}" = "${baseline%%:*}"
      test "${recovered%:*}" != "${baseline%:*}"
      test "${recovered##*:}" = "$(( ${baseline##*:} + 1 ))"
      stop
    fi
    start "$source_image"
    verify_recovered 301
    sql 'INSERT INTO history_probe VALUES (304)'
    note restored recovered
    stop
    start "$source_image"
    verify_recovered 605
    original_file restored recovered
    stop
    echo "Verified independent cold recovery on the matching $1 image and recreation"
    # Only the AMD64 archive run has a verified candidate.json for the
    # split /my-brain trial. Both paths must complete cold recovery above.
    if [[ "$arch" == amd64 && "$archive_verified" == true ]]; then
      WRITER_TARGET="${writer_target:-}" python3 infra/runtime/gbrain_graph.py "$old_config" "$candidate" "$initial_schema"
    fi
  fi
  if [[ "$1" == v0.60.607.0-aio.1 && "$arch" == arm64 ]]; then
    echo "Recovered $1 arm64 storage after failed HTTPS startup and verified recreation"
  elif [[ "$initial_schema" == 294 && "$staged" == true ]]; then
    echo "Verified $1 $arch by assisted offline preparation only. Direct boot blocked."
  else
    echo "Verified $1 $arch including recreation"
  fi
)
failed=0
while read -r version amd64 arm64; do
  # Run outside an if/|| chain so errexit remains active inside the trial.
  if [[ "$version" == v0.60.881.0-aio.1 || "$version" == v0.60.890.0-aio.1 ]]; then
    # Only a verified AMD64 archive may exercise a registered writer.
    [[ "$arch" == amd64 && "$archive_verified" == true ]] || continue
    label="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' "$candidate")"
    native="$(docker run --rm --network none --entrypoint cat "$candidate" /opt/gbrain/VERSION)"
    if [[ "$label" == v0.60.893.0-aio.1 || "$native" == 0.60.893.0 ]]; then
      test "$label" = v0.60.893.0-aio.1
      test "$native" = 0.60.893.0
      revision=7a75cc05bfc7e82435feeac5cd20de68948e4ca4
      writer_target=364
    elif [[ "$label" == v0.60.890.0-aio.1 || "$native" == 0.60.890.0 ]]; then
      test "$label" = v0.60.890.0-aio.1
      test "$native" = 0.60.890.0
      [[ "$version" == v0.60.881.0-aio.1 ]] || continue
      revision=dc67a8c6836fd441179ebedc775574fc519bbb01
      writer_target=362
    else
      continue
    fi
    test "$preflight" != "$original"
    test "$(docker run --rm --network none --entrypoint cat "$candidate" /opt/gbrain/.git/HEAD)" = "$revision"
  fi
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
v0.60.890.0-aio.1 5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8 -
v0.60.881.0-aio.1 c33c976c71af47b2829a8f591e830288c47ca3720270ac0ff2fbfaaff0fb8b5f -
sha-17b447a07dae69a60b79d58376404eccccb03086 0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843 b2ee4b25ad067985eb0fde15d4e1eb06f2b38a59302c3d16832bbad565e9c17a
v0.60.764.0-aio.1 5b7c66558dbae87cc74940aaf04c08aab6fe0603eacb9355f3bd1d2e67c619b3 eabfa5493c82140704377b41f3afcc91cb9795796a71cf51d932771955906912
v0.60.607.0-aio.1 5e0cd5de45f4dfeb5a97ac8c571f619400712a92545164282b733be82177adc8 57d8a96b0debb48c5d05a6186006134b1f825dc2643217763ca7ac1fb12682f5
PINS
exit "$failed"
