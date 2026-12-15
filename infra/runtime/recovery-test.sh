#!/usr/bin/env bash
# Only used in the disposable test container, with no network or host volumes.
set -euo pipefail
backup() { python3 -I /usr/local/lib/aio-backup.py "$@"; }
pg() { gosu postgres "$@"; }
query() { pg psql -XAtq -v ON_ERROR_STOP=1 -c "$1"; }
mkdir -p /var/lib/honcho /var/lib/gbrain /config/caddy
echo attachment >/var/lib/honcho/blob
echo document >/source/brain/test.txt
install -d -o postgres -g postgres -m 2775 /run/postgresql
pg initdb --auth-local=peer -D /tmp/live >/dev/null
pg pg_ctl -D /tmp/live -l /tmp/live.log -w start
query 'CREATE TABLE proof (n integer); INSERT INTO proof VALUES (42)'
redis-server --daemonize yes --dir /tmp --save ''
redis-cli set sample retained
app="${APP:?}"
id="$(backup "$app" create)"
backup "$app" verify "$id"
test "$(backup "$app" list)" = "$id"
query 'INSERT INTO proof VALUES (99)'
target="$(backup "$app" restore "$id")"
if backup "$app" restore "$id" >/dev/null 2>&1; then
    echo 'A populated destination was accepted' >&2
    exit 1
fi
test "$(query 'SELECT sum(n) FROM proof')" = 141
pg pg_ctl -D /tmp/live -w stop
if [[ "$app" == honcho-aio ]]; then
    test "$(cat "$target/state/blob")" = attachment
    redis-cli shutdown nosave
    redis-server --daemonize yes --dir "$target/redis" --save ''
    test "$(redis-cli get sample)" = retained
else
    test "$(cat "$target/brain/test.txt")" = document
fi
# Simulate mapping the restored directory as PGDATA in a fresh installation.
mv "$target/postgres" /tmp/recovered
chown -R postgres:postgres /tmp/recovered
pg pg_ctl -D /tmp/recovered -l /tmp/recovered.log -w start
test "$(query 'SELECT sum(n) FROM proof')" = 42
query 'INSERT INTO proof VALUES (1)'
pg pg_ctl -D /tmp/recovered -l /tmp/recovered.log -w restart
test "$(query 'SELECT sum(n) FROM proof')" = 43
pg pg_ctl -D /tmp/recovered -w stop
echo "Verified $app recovery, isolation, new writes and restart"
