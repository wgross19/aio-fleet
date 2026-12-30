
test -s plans.sha && grep -qx PASS-matrix matrix.private || exit 50
sha256sum -c plans.sha >/dev/null
candidate=$img
legacy=0
provider=fixture.mjs
old=362
ref=dub19/gbrain-aio@sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8
actual=$(docker image inspect "$ref" -f '{{.Os}} {{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.opencontainers.image.version"}}')
test "$actual" = 'linux amd64 5bf4bd8f871b8d6c10261d6536b251b1e26eb505 v0.60.890.0-aio.1'
layers=$(docker image inspect "$ref" --format '{{range .RootFS.Layers}}{{println .}}{{end}}'|sed '/^$/d'|sha256sum|cut -d' ' -f1)
test "$layers" = 61a79ccb34f9af7266f4fb84669212bd20310aab3f4f4ed6880f1ca89bf66c47
image=$(docker image inspect "$ref" -f '{{.Id}}')
prior=$image
modern=$prior
ref=dub19/gbrain-aio@sha256:0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843

test "$(docker image inspect -f '{{.Os}} {{.Architecture}} {{len .RootFS.Layers}}' "$ref")" = 'linux amd64 8'
prior=$(docker image inspect -f '{{.Id}}' "$ref")
case "$prior" in
 sha256:4d8f80010e8a749211095f690cae8daad562feb9f82a59e30ca20cd865c49e6a|sha256:0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843) :;;
 *) exit 73;;
esac
echo OBS manual

historical=$prior
quiet(){
 n=0;ok=0
 while test "$ok" -lt 2;do
  guard;n=$((n+1));test "$n" -le 35
  row=$(docker exec -i "$cid" gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain <quiet.sql)
  test "$(echo "$row"|head -1)" = "$schema"
  if test "$(echo "$row"|tail -1)" = '0|0|0|0|0|0';then ok=$((ok+1));else ok=0;fi
  sleep 1
 done
}
boot(){
 idle
 mode=$1
 echo OBS start "$key" "$mode" "$(date +%s)"
 img=$candidate;schema=364
 file=state/$key.args
 if test "$mode" = write;then
  img=$prior;schema=$old
  file=state/$key.seed
 fi
 test -s "$file"
 cid=$(xargs -0 docker create --pull never --cpus 1 --memory 4g --memory-swap 4g --label "$FIELD_LABEL" --stop-timeout 90 <"$file")
 owned
 test "$(docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{len .HostConfig.PortBindings}} {{.HostConfig.Privileged}}' "$cid")" = '4294967296 4294967296 1000000000 0 false'
 echo "$cid" >"$key-$mode.id"
 start=$(date +%s)
 docker start "$cid" >/dev/null
 docker exec -d -u 99:100 "$cid" bun --no-install -e "$(cat "$provider")"

 i=0
 until docker exec "$cid" sh -ec 'test -s "$1" && curl -q -fsS --max-time 3 --cacert "$1" https://127.0.0.1:3132/health >/dev/null && { test "$2" = 1 || test -e /run/gbrain-aio/verified; }' lab "$ca" "$legacy" 2>/dev/null;do
  guard
  i=$((i+1))
  if docker exec "$cid" test -f /run/gbrain-aio/verified 2>/dev/null && ! docker exec "$cid" test -s "$ca";then
   echo OBS storage-mismatch "$key";exit 76
  fi
  if test "$i" -ge 65 || test "$(docker inspect -f '{{.State.Running}}' "$cid")" != true;then
   docker logs "$cid" >"$key-$mode.raw" 2>&1
   exit 72
  fi
  sleep 2
 done
 echo OBS ready "$key" "$schema" "$(($(date +%s)-start))"
 docker exec "$cid" sh -ec 'test -f "$1"/PG_VERSION && test -s "$2"/.gbrain/config.json' lab "$pg" "$home"
 if test "$legacy" = 1; then
  . ./legacy.sh
 else
 quiet
 docker exec -i "$cid" gosu gbrain bash -c 'set -ae; . /run/gbrain-aio-cli.env; export HOME="$GBRAIN_HOME" PYTHONPATH=/usr/local/lib; exec python3 -uB - "$@"' lab "$mode" "$ca" <probe.py
 fi
 quiet
 docker exec "$cid" sh -ec 'test ! -e /run/gbrain-aio/awaiting-import && test ! -e /run/gbrain-aio/scheduled'
 docker exec "$cid" sha256sum "$ca" >"$key-$mode.ca"
 docker exec "$cid" gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain -c "select system_identifier from pg_control_system();select b.source_id,b.source_incarnation,b.worktree_id,b.relative_path,w.owner_host_id,w.owner_epoch,w.state,s.local_path from persistence_source_bindings b join persistence_worktrees w on w.id=b.worktree_id join sources s on s.id=b.source_id order by 1;select client_id,client_secret_hash,scope,source_id,federated_read from oauth_clients order by client_id" |sha256sum >>"$key-$mode.ca"
 if test "$mode" = edit || test "$mode" = verify;then cmp "$key-$first.ca" "$key-$mode.ca";fi
 echo OBS peak "$key" "$(docker exec "$cid" cat /sys/fs/cgroup/memory.peak)"
 stopping=$(date +%s)
 docker stop -t 90 "$cid" >/dev/null
 test "$(docker inspect -f '{{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}' "$cid")" = '0 false 0'
 docker logs "$cid" >"$key-$mode.raw" 2>&1
 grep -q 'database system is shut down' "$key-$mode.raw"
 dispose
 echo OBS latency "$key" "$(($(date +%s)-stopping))"
 echo OBS stopped "$key" "$mode" "$(date +%s)"
}
for key in 00 01 02 03 04 05 06 07 08 09 10 11 12;do
 case "$key" in
  01|02|03|04) prior=$historical;old=343;legacy=1;provider=legacy-fixture.mjs;;
  *) prior=$modern;old=362;legacy=0;provider=fixture.mjs;;
 esac
 ca=/data/aio/caddy/certs/ca.pem
 case "$key" in 01|02|03) ca=/config/caddy/certs/ca.pem;;esac
 case "$key" in
  01|02|03) pg=/data/postgres;home=/var/lib/gbrain;;
  *) pg=/data/aio/data/postgres;home=/data/aio/gbrain-home;;
 esac
 first=write
 if test "$key" = 00;then first=fresh;fi
 {
 boot "$first"
 if test "$first" = write;then boot edit;fi
 boot verify
 test "$(cat "case$key/sessions/witness")" = synthetic
 test "$(sort -u "$key"-*.id|wc -l)" -eq "$(ls "$key"-*.id|wc -l)"
 test -s "case$key/app/data/postgres/PG_VERSION" || { test "$pg" = /data/postgres && test -s "case$key/pg/PG_VERSION"; } || exit 88
 echo OBS lifecycle "$key"
 echo PASS-cycle
 } >"$key.private" 2>&1
 awk -v keys="$key" -v phase=cycle -v legacy="$legacy" -f observe.awk "$key.private" >"$key.rows"
done
