#!/bin/sh
# Run only in the existing nested lab. Never point these files at a live library.
set -eu
set -E
trap 'echo "fixture line $LINENO" >&2' ERR
umask 077
test -f /.dockerenv
test "$PWD" = /home/@SESSION@ && test "$(pwd -P)" = "$PWD" || exit 62
test "$FIELD_ID" = @SESSION@
test "$FIELD_LABEL" = org.wg.gbrain.field=@SESSION@
export DOCKER_HOST=unix:///var/run/docker.sock
unset DOCKER_CONTEXT
test -n "$DIND_ID" && test "$(docker info --format '{{.ID}}')" = "$DIND_ID" || exit 63
case $(stat -f -c %T .) in tmpfs|ramfs) exit 64;; esac
image=sha256:76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279
test "$(docker image inspect -f '{{.Id}} {{.Architecture}}' "$image")" = "$image amd64"
D=$PWD/case-$1
cid=
guard() {
    if test -e ABORT || test -e PAUSE; then echo HOLD; exit 66;fi
}
idle() {
    active=$(docker ps -q)
    test -z "$active"
    guard
}
stop() {
    if test -n "$cid";then
        test "$(docker inspect -f '{{.Image}} {{index .Config.Labels "org.wg.gbrain.field"}}' "$cid")" = "$image $FIELD_ID" || exit 67
        docker cp "$cid:/tmp/field-ollama.log" "$D/$op-ollama.private" || :
        docker stop -t 90 "$cid" >/dev/null || exit 68
        docker inspect -f 'stop={{.State.ExitCode}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}' "$cid"
        end=$(docker inspect -f '{{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}' "$cid")
docker logs "$cid" >"$D/$op.raw" 2>&1 || :
        docker rm -v "$cid" >/dev/null
        cid=
        test "$end" = '0 false 0' || exit 69
    fi
}
trap stop EXIT
trap 'exit 81' INT HUP TERM
dx() { guard; docker exec "$cid" "$@"; }
init() {
    idle
    mkdir "$D"
    mkdir "$D"/private "$D"/original "$D"/original/app "$D"/original/docs "$D"/backups "$D"/stage
chmod 711 "$D/original/app"
    chown 99:100 "$D"/original/docs
    for key in POSTGRES_PASSWORD GBRAIN_ADMIN_BOOTSTRAP_TOKEN;do
        val=$(od -An -N24 -tx1 /dev/urandom|tr -d ' \n')
        test "${#val}" = 48
        echo "$key=$val"
    done >"$D"/env
    echo "$image $FIELD_ID" >"$D"/scope
}
scope() {
    test "$(realpath "$D")" = "$D"
    test "$(cat "$D"/scope)" = "$candidate $FIELD_ID"
    for d in private "$root"/app "$root"/docs backups stage env;do
        test "$(realpath "$D/$d")" = "$D/$d"
    done
}
boot() {
    scope
    idle
    mkdir -p "$D/$op-model/blobs"
    cp -a "$CACHE/weights/manifests" "$D/$op-model/"
    chown 99:100 "$D/$op-model"
    boot_at=$(date +%s)
    cid=$(docker run -d --pull never --name "$FIELD_ID-$op" --network none --label "$FIELD_LABEL" --cpus 1 --memory 4g --memory-swap 4g -e AIO_BACKUP_ENABLED=false -e GBRAIN_SWEEP=0 -e GBRAIN_NOTIFIER=0 -e GBRAIN_SELF_UPGRADE_MODE=off --env-file "$D/env" -e GB_FIELD="$FIELD_ID" -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e AIO_APPDATA=/data/aio -e GBRAIN_LAN_BIND=127.0.0.1 -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 -e AIO_BACKGROUND_TASKS=false -e OLLAMA_BASE_URL=http://127.0.0.1:11434/v1 -e EMBEDDING_MODEL=ollama:embeddinggemma-2:740m -e EMBEDDING_DIMENSIONS=768 --mount type=bind,src="$CPU",dst=/opt/field-ollama,readonly --mount type=bind,src="$D/$op-model",dst=/models --mount type=bind,src="$CACHE/weights/blobs",dst=/models/blobs,readonly --mount type=bind,src="$D/$root/app",dst=/data/aio --mount type=bind,src="$D/$root/docs",dst=/source/brain --mount type=bind,src="$D/private",dst=/field "$@" "$image")
    test "$(docker inspect -f '{{.Image}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{.HostConfig.NetworkMode}}' "$cid")" = "$image 4294967296 4294967296 1000000000 none"
    if test "$op" != delayed;then start_ai;fi
    wait_ready
}
wait_ready(){
    guard
    if test "$image" = "$candidate";then docker exec -i "$cid" sha256sum -c - <wrappers;fi
    test "$(docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{println .Destination}}{{end}}{{end}}' "$cid" | sed '/^$/d' | sort | xargs)" = "$mounts"
    i=0
    until dx sh -ec 'test -s /data/aio/caddy/certs/ca.pem && curl -q -fsS --max-time 3 --cacert /data/aio/caddy/certs/ca.pem https://127.0.0.1:3132/health >/dev/null' 2>/dev/null; do
        guard
        test "$(docker inspect -f '{{.State.Running}}' "$cid")" = true
        i=$((i+1))
        test "$i" -lt 125 || exit 71
        sleep 2
    done
    echo "ready $op $(date +%s) elapsed=$(($(date +%s)-boot_at))"
}
quiet(){
 n=0;ok=0
 while test "$ok" -lt 2;do
  guard;n=$((n+1));test "$n" -le 50
  row=$(docker exec -i "$cid" gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain <quiet.sql)
  test "$(echo "$row"|head -1)" = "$schema"
  if test "$(echo "$row"|tail -1)" = '0|0|0|0|0|0';then ok=$((ok+1));else ok=0;fi
  sleep 2
 done
}
admit(){
 guard;idle
 test ! -e END
 test -s telemetry
 age=$(($(date +%s)-$(cat hb)))
 test "$age" -ge 0 && test "$age" -lt 5
}
measure(){
 guard
 dx sh -ec 'cd /sys/fs/cgroup; test "$(cat memory.max)" = 4294967296;echo "visible swap table lines $(wc -l </proc/swaps)"; test "$(cat memory.swap.max)" = 0;test "$(cat memory.swap.current)" = 0;if test -f memory.swap.peak;then test "$(cat memory.swap.peak)" = 0;fi;awk '\''$1~/^(oom|oom_kill|max|high)$/{n++;if($2!=0)exit 1}END{if(n!=4)exit 1}'\'' memory.events;echo CHECK metrics $(cat memory.current memory.peak) $(awk '\''$1=="usage_usec"{print $2}'\'' cpu.stat)'
 du -sk "$D/original/app" "$D/original/docs"|awk '{print "CHECK KiB",$1}'
}

CACHE=/public
CPU=/public/cpu
start_ai(){
 guard
 dx sh -ec 'test ! -e /dev/dri && test ! -e /dev/kfd && test ! -e /dev/nvidiactl && test ! -e /dev/nvidia0'
 docker exec -d -u 99:100 -e CUDA_VISIBLE_DEVICES=-1 -e ROCR_VISIBLE_DEVICES=-1 -e OLLAMA_VULKAN=false -e HOME=/tmp -e OLLAMA_MODELS=/models -e OLLAMA_HOST=127.0.0.1:11434 -e OLLAMA_NO_CLOUD=1 -e OLLAMA_NOPRUNE=true -e OLLAMA_CONTEXT_LENGTH=2048 -e OLLAMA_KEEP_ALIVE=15m -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OMP_NUM_THREADS=1 -e GOMAXPROCS=1 "$cid" sh -c 'exec /opt/field-ollama/bin/ollama serve >/tmp/field-ollama.log 2>&1'
 for i in $(seq 1 25);do
  if dx curl -q -fsS --max-time 2 http://127.0.0.1:11434/api/version >/dev/null 2>&1;then echo CHECK-ollama;return;fi
  sleep 1
 done
 dx sh -c 'grep -ioE "error|permission|denied|failed|readonly|read-only|file exists|cannot|directory|missing|model|key|mkdir|not found" /tmp/field-ollama.log|tail -18' || :
 exit 73
}
run(){
 guard
 echo "enter $1"
 docker exec -i "$cid" "$@"
}
candidate=$image
root=original
mounts='/data/aio /field /models /models/blobs /opt/field-ollama /source/brain'
admit
init
chown 99:100 "$D/private"
ref=dub19/gbrain-aio@sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8
actual=$(docker image inspect "$ref" -f '{{.Os}} {{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.opencontainers.image.version"}}')
test "$actual" = 'linux amd64 5bf4bd8f871b8d6c10261d6536b251b1e26eb505 v0.60.890.0-aio.1'
layers=$(docker image inspect "$ref" --format '{{range .RootFS.Layers}}{{println .}}{{end}}'|sed '/^$/d'|sha256sum|cut -d' ' -f1)
test "$layers" = 61a79ccb34f9af7266f4fb84669212bd20310aab3f4f4ed6880f1ca89bf66c47
image=$(docker image inspect "$ref" -f '{{.Id}}')
schema=362
echo OBS git-seed
docker run --rm -i --network none --pull never --cpus 1 --memory 4g --memory-swap 4g --label "$FIELD_LABEL" --entrypoint sh -u 99:100 --mount type=bind,src="$D/original/docs",dst=/source/brain "$image" -ec 'cd /source/brain;git init -q -b main;git config user.name Lab;git config user.email lab@example.invalid;printf "%s\n" "---" "title: Orchard" "type: note" "---" "" "# Orchard" "" "Trees flower in early spring." >orchard.md;git add orchard.md;git commit -qm orchard'
trial(){
 op=$1
 admit
 echo OBS boot "$op"
 boot
 quiet
 measure
}
endcase(){
 quiet
 measure
 stop
 grep -q 'database system is shut down' "$D/$op.raw"
 echo OBS stopped "$op"
}
graph(){
 echo OBS graph "$1"
 run gosu gbrain bash -c 'set -ae; . /run/gbrain-aio-cli.env; export HOME="$GBRAIN_HOME" PYTHONPATH=/usr/local/lib; exec python3 -uB - "$@"' lab "$1" <graph.py
}
h=$D/original/app/gbrain-home/.gbrain
blocked(){
 dx sh -ec 'test ! -e /run/gbrain-aio-clients-ready && test -e /run/gbrain-aio/awaiting-import && test "$(curl -q -sS --max-time 6 --cacert /data/aio/caddy/certs/ca.pem -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" -d "{}" https://127.0.0.1:3132/mcp)" = 503'
 echo OBS blocked-503
}
trial review
blocked
dx /usr/local/bin/gbrain-first-boot --review-import >"$D/one.review"
echo OBS review-read
sha=$(dx python3 -IB -c 'import json,sys,re
r=json.loads(sys.argv[1]);assert r["kind"]=="git" and r["files"]>1 and re.fullmatch("[a-f0-9]{64}",r["sha256"]);print(r["sha256"])' "$(cat "$D/one.review")")
dx /usr/local/bin/gbrain-first-boot --accept-import "$sha" >"$D/accepted.private"
echo OBS approved
endcase
trial seed
i=0
until dx test -f /run/gbrain-aio/verified;do
 i=$((i+1));test "$i" -lt 76 || exit 74
 sleep 2
done
echo OBS verified
run python3 -IB - embed <live.py
graph seed
quiet
graph seed_git
graph before
graph proof
endcase
admit
echo OBS backup
test -s "$h/aio-setup.json" && test -f "$h/first-doctor.done" && test -f "$h/graph-backfill.done" || exit 87
for f in need-first-sync need-first-doctor need-graph-backfill aio-migration.json aio-unverified-write.json;do test ! -e "$h/$f";done
mkdir "$D/cold"
cp -a "$D/original" "$D/private" "$D/env" "$D/cold/"
(cd "$D";find original private env -type f -exec sha256sum {} + >baseline.sha)
(cd "$D/cold";sha256sum -c ../baseline.sha >../cold.checked)
echo OBS cold-checked
mkdir "$D/fresh"
for f in aio-setup.json graph-backfill.done first-sync.job first-sync.enqueued;do
 if test -e "$h/$f";then mv "$h/$f" "$D/fresh/";fi
done
test ! -s "$h/first-doctor.done"
(set -C;: >"$h/need-graph-backfill";: >"$h/first-sync.enqueued";printf '}\n' >"$h/first-sync.job")
chmod 700 "$h"
for f in need-graph-backfill first-sync.enqueued first-sync.job first-doctor.done;do
 chown 99:100 "$h/$f";chmod 600 "$h/$f";sha256sum "$h/$f"
done >"$D/markers.sha"
trial legacy
blocked
grep -q legacy_import_pending "$h/aio-status.json"
graph held
endcase
sha256sum -c "$D/markers.sha" >/dev/null
mkdir "$D/legacy"
cp -a "$D/original" "$D/private" "$D/env" "$D/legacy/"
(cd "$D";find original private env -type f -exec sha256sum {} + >legacy.sha)
(cd "$D/legacy";sha256sum -c ../legacy.sha >/dev/null)
image=$candidate
schema=364
scoped(){
 dx python3 -IB -c 'import json,pathlib
p=pathlib.Path("/run/gbrain-aio")
s=json.loads(pathlib.Path("/data/aio/gbrain-home/.gbrain/aio-status.json").read_text())
assert s["state"]=="existing_configuration" and s["scoped_access"] is True and s["graph_pending"] is True
assert not any((p/v).exists() for v in ("verified","scheduled","awaiting-import"))'
 sha256sum -c "$D/markers.sha" >/dev/null
 echo OBS scoped-graph-held
}
trial upgrade
scoped
graph after
graph proof
graph read
graph edit
quiet
graph search
graph final
endcase
trial recreate
scoped
graph again
graph verify
graph search
endcase
(cd "$D/cold";sha256sum -c ../baseline.sha >/dev/null)
sha256sum -c "$D/markers.sha" >/dev/null
# Additional disposable negative control after successful migration and recreation.
stamp="$h/field/labone/.gbrain-owner.json"
test -f "$stamp" && test ! -L "$stamp" || exit 90
sum=$(sha256sum "$stamp")
mv "$stamp" "$D/withheld-stamp"
restore_stamp(){
 test ! -e "$stamp" && test ! -L "$stamp" || exit 91
 mv "$D/withheld-stamp" "$stamp"
 echo "$sum"|sha256sum -c - >/dev/null
}
trap 'stop;restore_stamp' EXIT
trial negative
blocked
grep -q legacy_import_pending "$h/aio-status.json"
endcase
restore_stamp
trap stop EXIT
echo OBS secondary-restored
trial restored
scoped
graph again
graph verify
endcase
echo PASS-history
# Complete a second migration from an independent physical restore of the stopped seed.
admit
mv "$D/original" "$D/migrated"
mv "$D/private" "$D/earlier"
cp -a "$D/cold/original" "$D/cold/private" "$D/"
(cd "$D";sha256sum -c baseline.sha >/dev/null)
test -f "$h/aio-setup.json"
trial modern
grep -q recovery_required "$h/aio-status.json"
test "$(docker exec "$cid" sh -ec 'test ! -e /run/gbrain-aio/verified && test ! -e /run/gbrain-aio/scheduled && curl -q -sS --max-time 6 --cacert /data/aio/caddy/certs/ca.pem -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" -d "{}" https://127.0.0.1:3132/mcp')" = 401
graph preview
endcase
echo OBS modern-fenced
mv "$D/original" "$D/modern"
mv "$D/private" "$D/modern-private"
cp -a "$D/legacy/original" "$D/legacy/private" "$D/"
(cd "$D";sha256sum -c legacy.sha >/dev/null)
test ! -e "$h/aio-setup.json"
sha256sum -c "$D/markers.sha" >/dev/null
trial relocated
grep -q recovery_required "$h/aio-status.json"
dx sh -ec 'test "$(curl -q -sS --max-time 6 --cacert /data/aio/caddy/certs/ca.pem -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" -d "{}" https://127.0.0.1:3132/mcp)" = 503'
graph preview
graph repair
endcase
trial cold
scoped
graph compare
graph read
graph edit
quiet
graph search
graph cold_final
endcase
trial cold_again
scoped
graph cold_repeat
graph verify
graph search
endcase
(cd "$D/cold";sha256sum -c ../baseline.sha >/dev/null)
(cd "$D/legacy";sha256sum -c ../legacy.sha >/dev/null)
echo PASS-cold-restoration
