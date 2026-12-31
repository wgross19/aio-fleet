#!/bin/bash
# Called in a disconnected worker, once per exact predecessor. Never downgrade
# migrated data. Only the independently restored seed returns to its old image.
set -euo pipefail
test -f /.dockerenv
[[ "$PWD" == "/home/$FIELD_ID" && "$FIELD_ID" == @SESSION@ ]]
[[ "$(ls /sys/class/net)" == lo && "$(docker info -f '{{.ID}}')" == "$DIND_ID" ]]
while read -r tag manifest; do
    [[ "$manifest" =~ ^sha256:[0-9a-f]{64}$ ]]
    ref="dub19/gbrain-aio@$manifest"
    previous=$(docker image inspect -f '{{.Id}}' "$ref")
    [[ "$previous" =~ ^sha256:[0-9a-f]{64}$ && "$previous" != sha256:@CONFIG@ ]]
    [[ "$(docker image inspect -f '{{.Os}} {{.Architecture}} {{index .Config.Labels "org.opencontainers.image.version"}}' "$ref")" == "linux amd64 $tag" ]]
    run_case(){
        local result="$phase.private"
        bash -e -o pipefail workload.sh "$1" "$2" "$manifest" >"$result" 2>&1
        grep -Fxq "PASS-$1" "$result"
        test ! -e ABORT && test -z "$(docker ps -aq)" && test -z "$(docker volume ls -q)"
    }
    phase=seed
    run_case workload "$previous"
    d="library-$manifest"
    test ! -e "$d/original/app/data/postgres/postmaster.pid"
    (cd "$d"; find original private env -type f -exec sha256sum {} + >baseline.sha)
    mkdir "$d/cold"
    cp -a "$d/original" "$d/private" "$d/env" "$d/cold/"
    (cd "$d/cold"; sha256sum -c ../baseline.sha >/dev/null)
    for phase in upgrade recreate; do
        run_case verify sha256:@CONFIG@
        cmp "$d/private/workload.json" "$d/cold/private/workload.json"
        cmp "$d/private/client" "$d/cold/private/client"
        cmp "$d/env" "$d/cold/env"
    done
    mv "$d/original" "$d/migrated"
    mv "$d/private" "$d/migrated-private"
    cp -a "$d/cold/original" "$d/cold/private" "$d/"
    (cd "$d"; sha256sum -c baseline.sha >/dev/null)
    phase=restore
    run_case verify "$previous"
    (cd "$d/cold"; sha256sum -c ../baseline.sha >/dev/null)
    echo "$tag $manifest" >>verified
done <predecessors
cmp predecessors verified
echo PASS-continuity
