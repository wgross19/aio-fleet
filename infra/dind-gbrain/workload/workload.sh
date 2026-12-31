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
case "$#" in
    1) library=workload ;;
    3)
        [[ "$2" =~ ^sha256:[a-f0-9]{64}$ && "$3" =~ ^sha256:[a-f0-9]{64}$ ]]
        image=$2
        library=$3
        ;;
    *) exit 62 ;;
esac
schema=364
wrapper_file=wrappers
# The restored predecessor can use different wrapper bytes at the same
# schema. Only a protected file for its exact platform manifest may override
# the candidate pins. A missing override still requires a byte-for-byte match.
if [[ "$image" != sha256:@CONFIG@ ]]; then
    [[ "$image" == "$(docker image inspect -f '{{.Id}}' "dub19/gbrain-aio@$library")" ]] || exit 62
    prior="wrappers-${library#sha256:}"
    if [[ "$library" == sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8 ]]; then
        schema=362
        wrapper_file=wrappers-362
    elif [[ -e "$prior" || -L "$prior" ]]; then
        [[ -f "$prior" && ! -L "$prior" ]] || exit 62
        wrapper_file=$prior
    fi
fi
test "$(docker image inspect -f '{{.Id}} {{.Architecture}}' "$image")" = "$image amd64"
D=$PWD/library-$library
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
    echo "$library $FIELD_ID" >"$D"/scope
}
scope() {
    test "$(realpath "$D")" = "$D"
    test "$(cat "$D"/scope)" = "$library $FIELD_ID"
    for d in private "$root"/app "$root"/docs backups stage env;do
        test "$(realpath "$D/$d")" = "$D/$d"
    done
}
boot() {
    scope
    idle
    boot_at=$(date +%s)
    cid=$(docker run -d --pull never --name "$FIELD_ID-$op" --network none --label "$FIELD_LABEL" --cpus 1 --memory 4g --memory-swap 4g -e AIO_BACKUP_ENABLED=false -e GBRAIN_SWEEP=0 -e GBRAIN_NOTIFIER=0 -e GBRAIN_SELF_UPGRADE_MODE=off --env-file "$D/env" -e GB_FIELD="$FIELD_ID" -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e AIO_APPDATA=/data/aio -e GBRAIN_LAN_BIND=127.0.0.1 -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 -e AIO_BACKGROUND_TASKS=false -e OLLAMA_BASE_URL=http://127.0.0.1:11434/v1 -e EMBEDDING_MODEL=ollama:embeddinggemma -e EMBEDDING_DIMENSIONS=768 --mount type=bind,src="$D/$root/app",dst=/data/aio --mount type=bind,src="$D/$root/docs",dst=/source/brain --mount type=bind,src="$D/private",dst=/field "$@" "$image")
    test "$(docker inspect -f '{{.Image}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{.HostConfig.NetworkMode}}' "$cid")" = "$image 4294967296 4294967296 1000000000 none"
    docker exec -d --user 99:100 "$cid" bun --no-install -e "$(cat fixture.js)"
    wait_ready
}
wait_ready(){
    guard
    docker exec -i "$cid" sha256sum -c - <"$wrapper_file"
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
op=$1
root=original
mounts='/data/aio /field /source/brain'
if test "$op" = workload;then init;else test "$op" = verify;test -s "$D/private/workload.json";fi
boot
quiet
measure
docker exec -i "$cid" python3 -IB - "$op" "$schema" <workload.py
quiet
measure
sha256sum "$D/private/workload.json"
stop
grep -Fq 'database system is shut down' "$D/$op.raw"
