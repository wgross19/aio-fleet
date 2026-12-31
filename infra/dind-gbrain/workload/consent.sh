#!/bin/bash
set -euo pipefail
source ./case.sh consent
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
