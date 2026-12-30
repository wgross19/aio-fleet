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
D=$PWD/library-consent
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
    boot_at=$(date +%s)
    cid=$(docker run -d --pull never --name "$FIELD_ID-$op" --network none --label "$FIELD_LABEL" --cpus 1 --memory 4g --memory-swap 4g -e AIO_BACKUP_ENABLED=true -e GBRAIN_SWEEP=0 -e GBRAIN_NOTIFIER=0 -e GBRAIN_SELF_UPGRADE_MODE=off --env-file "$D/env" -e GB_FIELD="$FIELD_ID" -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e AIO_APPDATA=/data/aio -e GBRAIN_LAN_BIND=127.0.0.1 -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 -e AIO_BACKGROUND_TASKS=true -e EMBEDDING_MODEL=none --mount type=bind,src="$D/$root/app",dst=/data/aio --mount type=bind,src="$D/$root/docs",dst=/source/brain --mount type=bind,src="$D/private",dst=/field "$@" "$image")
    test "$(docker inspect -f '{{.Image}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{.HostConfig.NetworkMode}}' "$cid")" = "$image 4294967296 4294967296 1000000000 none"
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
# Consent checks. Only the synthetic text file is deliberately changed.
test "$#" = 1 && test "$1" = consent || exit 64
test "$D" = "/home/$FIELD_ID/library-consent"
root=original
mounts='/backups /data/aio /field /source/brain'
op=review
init
chmod 711 "$D/backups"
docs=$D/original/docs
note=$docs/consent.md
printf 'Consent case one.\n' >"$note"
chown 99:100 "$note"
chmod 600 "$note"
journal=$D/original/app/gbrain-home/.gbrain/aio-setup.json
seal(){ sha256sum "$1"|cut -d' ' -f1; }
note_state(){
 test "$(ls -A "$docs")" = consent.md
 test "$(stat -c '%u:%g:%a:%h' "$note")" = '99:100:600:1'
 test "$(stat -c '%u:%g' "$docs")" = '99:100'
 test "$(seal "$note")" = "$expected"
}
held(){
 guard
 note_state
 test "$(docker ps -q --no-trunc)" = "$cid"
 test -z "$(ls -A "$D/backups")"
 dx sh -ec '
    cd /run/gbrain-aio
    test -f awaiting-import
    test ! -e /run/gbrain-aio-clients-ready
    for path in ready scheduled verified source path backup-writer.json;do
      test ! -e "$path" && test ! -L "$path" || exit 1
    done
    test ! -e /data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
    test "$(curl -q -sS --max-time 5 --cacert /data/aio/caddy/certs/ca.pem -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" -d "{}" https://127.0.0.1:3132/mcp)" = 503
 '
 counts=$(dx gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain -c "SELECT (SELECT count(*) FROM pages),count(*) FROM sources WHERE id='brain' OR local_path IN ('/source/brain','/my-brain')")
 test "$counts" = '0|0'
}
pause_check(){
 held
 rc=0
 dx gosu gbrain /usr/local/bin/gbrain-backup-ready >"$D/$op.gate" 2>&1 || rc=$?
 test "$rc" = 1
 grep -Fq 'Missing or invalid private ownership record.' "$D/$op.gate"
 echo CHECK "$op" unregistered no-pages MCP-503 scheduled-held backup-refused
}
review(){
 dx /usr/local/bin/gbrain-first-boot --review-import >"$D/$1.review"
 dx python3 -IB -c 'import json,sys,re
r=json.loads(sys.argv[1])
assert r["kind"]=="plain" and r["files"]==1 and r["bytes"]==int(sys.argv[2]) and re.fullmatch("[a-f0-9]{64}",r["sha256"])
print(r["sha256"])' "$(cat "$D/$1.review")" "$(wc -c <"$note")"
}
expected=$(seal "$note")
admit
boot --mount type=bind,src="$D/backups",dst=/backups
pause_check
one=$(review first)
held
test -s "$journal"
before=$(seal "$journal")
printf 'Second synthetic observation.\n' >>"$note"
expected=$(seal "$note")
rc=0
dx /usr/local/bin/gbrain-first-boot --accept-import "$one" >"$D/obsolete.private" 2>&1 || rc=$?
test "$rc" = 1
grep -Fq 'Missing or changed inventory. Inspect the share and run --review-import again.' "$D/obsolete.private"
test "$(seal "$journal")" = "$before"
held
two=$(review second)
test "$one" != "$two"
echo CHECK stale-digest-refused prior-journal-preserved
dx /usr/local/bin/gbrain-first-boot --accept-import "$two" >"$D/approved.private"
grep -Fq 'Accepted first import.' "$D/approved.private"
held
before=$(seal "$journal")
guard
docker exec -i "$cid" bash -ec '. /usr/local/lib/gbrain-aio-lib.sh; load_runtime; gbrain_as python3 -IB -' <<'PY'
import sys
sys.path.insert(0, "/usr/local/lib")
import gbrain_setup as s
def rejected(reason, fn, *args):
    try:
        fn(*args)
    except s.SetupError as exc:
        assert str(exc).startswith(reason)
        return
    raise AssertionError("expected setup refusal")
j=s.home()/"aio-setup.json"
cfg=s.home()/"config.json"
initial=j.read_bytes()
st=s.read(j)
assert st["phase"]=="accepted" and st["source"]=="brain" and st["import_kind"]=="plain"
assert s.read(cfg)["embedding_disabled"] is True
rows=s.sources()
assert [r["id"] for r in rows]==["default"] and s.source_at(rows,s.MOUNT) is None
rejected("Native initialization was interrupted.",s.resume,dict(st,initializing=True),j,cfg,s.MOUNT)
rejected("Native source registration incomplete.",s.resume,dict(st,phase="registering"),j,cfg,s.MOUNT)
rejected("Partial source registration.",s.unregistered,rows+[{"id":"brain"}],s.MOUNT)
assert j.read_bytes()==initial
print("CHECK setup-functions simulated-interruption missing-registration conflicting-source-refused")
PY
test "$(seal "$journal")" = "$before"
held
quiet
measure
stop
printf 'Third synthetic observation.\n' >>"$note"
expected=$(seal "$note")
op=expired
admit
boot --mount type=bind,src="$D/backups",dst=/backups
pause_check
dx python3 -IB -c 'import json
with open("/data/aio/gbrain-home/.gbrain/aio-setup.json") as f:
    s=json.load(f)
assert s["phase"]=="review" and "review" not in s and "review_content" not in s'
three=$(review third)
test "$three" != "$one"
test "$three" != "$two"
held
quiet
measure
stop
grep -Fq 'Inventory changed. Approval expired.' "$D/expired.raw"
note_state
test -z "$(ls -A "$D/backups")"
echo CHECK post-consent-change expired-on-recreation fresh-review-required
echo PASS-consent
