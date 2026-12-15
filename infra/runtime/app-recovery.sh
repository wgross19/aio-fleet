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
