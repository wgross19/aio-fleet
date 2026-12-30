
php=php@sha256:6e5bd1f1a3e53becac3e2ed3c268dcfa58d2b490d31385d9bab463872ede46ef
test "$(docker image inspect --format '{{.Architecture}}' "$php")" = amd64
echo OBS php
mkdir bundle state
cp native.php NOTICE bundle/
cp roundtrip.php matrix.json check.py ??.xml bundle/
chmod 755 bundle
chmod 444 bundle/*
idle
docker run -i --rm --network none --pull never --label "$FIELD_LABEL" --cpus 1 --memory 4g --memory-swap 4g --cap-drop ALL --security-opt no-new-privileges --read-only --user 65534:65534 --tmpfs /tmp:size=16m --mount type=bind,src="$PWD/bundle",dst=/bundle,readonly --entrypoint php "$php" -d display_errors=stderr -d allow_url_fopen=0 -d disable_functions=exec,system,passthru,shell_exec,popen,proc_open /bundle/roundtrip.php >state/rendered
echo OBS rendered
# Run the oracle in the trusted DinD controller, never in the candidate.
oracle(){ idle; python3 -IB check.py "$1"; }
oracle prepare
echo OBS argv
for key in 00 01 02 03 04 05 06 07 08 09 10 11 12;do
 idle
 d="$PWD/case$key"
 mkdir "$d" "$d/app" "$d/pg" "$d/home" "$d/ca" "$d/backup" "$d/docs" "$d/sessions"
 chmod 711 "$d/app"
 chown 99:100 "$d/docs" "$d/sessions" "$d/backup"
 echo "synthetic" >"$d/sessions/witness"
 test -s "state/$key.args"
 cid=$(xargs -0 docker create --pull never --cpus 1 --memory 4g --memory-swap 4g --label "$FIELD_LABEL" --stop-timeout 90 <"state/$key.args")
 owned
 docker inspect "$cid" >"state/$key.inspect"
 dispose
done
oracle inspect
sha256sum state/*.args state/*.seed state/rendered state/*.inspect state/*.trace >plans.sha
echo PASS-matrix
