#!/bin/bash
set -euo pipefail
source ./case.sh backupcheck
test "$1" = backupcheck
op=backupcheck
root=original
mounts='/backups /data/aio /field /restore /source/brain'
init
chmod 711 "$D/backups" "$D/stage"
admit
boot --mount type=bind,src="$D/backups",dst=/backups --mount type=bind,src="$D/stage",dst=/restore
quiet
guard
docker exec -i "$cid" python3 -IB - seed <probe.py
quiet
sleep 12
quiet
guard
docker exec -i "$cid" python3 -IB - <backup.py >"$D/backup.result"
grep -qx PASS-backupcheck "$D/backup.result"
grep '^backupcheck ' "$D/backup.result"|sed 's/^/CHECK /'
quiet
measure
stop
grep -Fq 'database system is shut down' "$D/$op.raw"
test ! -e "$D/$root/app/data/postgres/postmaster.pid"
echo PASS-backupcheck
