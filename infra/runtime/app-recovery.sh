#!/usr/bin/env bash
# Rehearse only against private volumes on the ephemeral GitHub runner.
set -euo pipefail
name="recovery-$RANDOM-$RANDOM"
cleanup() {
  docker rm -fv "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT
ready() {
  for _ in {1..100}; do
    if docker exec "$name" curl -kfsS --max-time 4 https://127.0.0.1:3132/health >/dev/null 2>&1; then
      return
    fi
    sleep 3
  done
  echo "GBrain HTTPS readiness timeout" >&2
  return 1
}
docker run -d --name "$name" --network none --tmpfs /backups --tmpfs /restore \
  -v /source/brain -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain \
  -e POSTGRES_PASSWORD= -e AIO_GENERATE_SECRETS=true \
  -e GBRAIN_ADMIN_BOOTSTRAP_TOKEN="$(openssl rand -hex 20)" \
  -e GBRAIN_LAN_BIND=127.0.0.1 -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 \
  recovery:app
ready
docker exec "$name" sh -ec 'echo knowledge >/source/brain/fixture.md'
docker exec "$name" gosu postgres psql -v ON_ERROR_STOP=1 -c "CREATE TABLE proof AS SELECT 421 AS marker"
docker restart "$name"
ready
docker exec "$name" aio doctor --json
docker exec "$name" sh -ec 'find /var/lib/gbrain /config/caddy /source/brain ! -type d ! -type f -printf "%y\n" | sort | uniq -c'
point="$(docker exec "$name" aio backup create)"
[[ "$point" =~ ^[0-9]{8}T[0-9]{6}Z-manual$ ]]
docker exec "$name" aio backup verify "$point"
docker exec "$name" aio backup restore "$point"
root="/restore/$point"
docker exec "$name" cmp /source/brain/fixture.md "$root/brain/fixture.md"
docker exec "$name" cmp /var/lib/gbrain/.aio-postgres "$root/state/.aio-postgres"
docker exec "$name" sh -ec '
  target="$1/postgres"
  chmod 711 "$1"
  chown -R postgres:postgres "$target"
  chmod 700 "$target"
  gosu postgres pg_ctl -D "$target" -o "-p 5544 -k /run/postgresql" -l /tmp/proof.log -w start
  test "$(gosu postgres psql -p 5544 -Atc "SELECT marker FROM proof")" = 421
  gosu postgres psql -p 5544 -v ON_ERROR_STOP=1 -c "INSERT INTO proof VALUES (422)"
  gosu postgres pg_ctl -D "$target" -w restart -l /tmp/proof.log
  test "$(gosu postgres psql -p 5544 -Atc "SELECT count(*) FROM proof")" = 2
  test "$(gosu postgres psql -p 5432 -Atc "SELECT count(*) FROM proof")" = 1
  gosu postgres pg_ctl -D "$target" -w stop
' sh "$root"

# Existing populated /data/aio plus /my-brain with no AIO_APPDATA field.
# Seed explicitly so the legacy boot has to find the right cluster. Drop
# every anonymous Docker volume between instances. Preserve just two mounts.
cleanup
appdata="$(docker volume create)"
brain="$(docker volume create)"
cleanup_legacy() {
  cleanup
  docker volume rm "$appdata" "$brain" >/dev/null
}
trap cleanup_legacy EXIT
export POSTGRES_PASSWORD GBRAIN_ADMIN_BOOTSTRAP_TOKEN
POSTGRES_PASSWORD="$(openssl rand -hex 24)"
GBRAIN_ADMIN_BOOTSTRAP_TOKEN="$(openssl rand -hex 20)"
common=(--network none --name "$name" -v "$appdata:/data/aio"
  -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e POSTGRES_PASSWORD
  -e GBRAIN_ADMIN_BOOTSTRAP_TOKEN -e GBRAIN_LAN_BIND=127.0.0.1
  -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132)
query() { docker exec "$name" gosu postgres psql -AtqX -v ON_ERROR_STOP=1 -c "$1"; }
docker run -d "${common[@]}" -v "$brain:/source/brain" -e AIO_APPDATA=/data/aio recovery:app
ready
query 'CREATE TABLE persisted AS SELECT 301 AS proof'
docker exec "$name" gosu gbrain sh -ec 'echo old-document >/source/brain/retained.md'
docker stop "$name"
docker rm -v "$name"

for pass in 1 2; do
  docker run -d "${common[@]}" -v "$brain:/my-brain" recovery:app
  ready
  test "$(query 'SHOW data_directory')" = /data/aio/data/postgres
  docker exec "$name" sh -ec 'test ! -f /data/postgres/PG_VERSION'
  test "$(docker exec "$name" gosu gbrain cat /source/brain/retained.md)" = old-document
  if [[ "$pass" = 1 ]]; then
    test "$(query 'SELECT sum(proof) FROM persisted')" = 301
    query 'INSERT INTO persisted VALUES (302)'
    docker exec "$name" gosu gbrain sh -ec 'echo new-document >/source/brain/added.md'
  else
    test "$(query 'SELECT sum(proof) FROM persisted')" = 603
    test "$(docker exec "$name" gosu gbrain cat /my-brain/added.md)" = new-document
  fi
  docker stop "$name"
  docker rm -v "$name"
done
echo "Verified retained database and brain files after two legacy recreations"
