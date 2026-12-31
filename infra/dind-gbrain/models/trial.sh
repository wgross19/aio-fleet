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
image=sha256:@CONFIG@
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
    test "$(cat "$D"/scope)" = "$image $FIELD_ID"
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
    docker exec -i "$cid" sha256sum -c - <wrappers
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
  test "$(echo "$row"|head -1)" = 364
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
op=$1
root=original
mounts='/data/aio /field /models /models/blobs /opt/field-ollama /source/brain'
admit
init
if test "$1" = semantic;then op=delayed;fi
boot
quiet
measure
if test "$op" = delayed;then
 dx sh -c '! curl -q -fsS --max-time 2 http://127.0.0.1:11434/api/version >/dev/null 2>&1'
 echo CHECK-delayed-ready
 start_ai
fi
case "$1" in
 decision) run python3 -IB - d1 <live.py;run bun --no-install - <decision.mjs;;
 provider) run python3 -IB - embed <live.py;run bun --no-install - <provider.mjs;;
 options) run python3 -IB - embed <live.py;run python3 -IB - seed <probe.py;run bun --no-install - <optional.mjs;;
 semantic) run python3 -IB - embed <live.py;run python3 -IB - seed <probe.py;;
 *) exit 80;;
esac
quiet
measure
stop
grep -q 'database system is shut down' "$D/$op.raw"
if test "$1" = semantic;then
 op=again
 admit
 boot
 quiet
 run python3 -IB - embed <live.py
 run python3 -IB - again <probe.py
 quiet
 measure
 stop
 grep -q 'database system is shut down' "$D/$op.raw"
fi
echo PASS-"$1"
