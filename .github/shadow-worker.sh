#!/bin/bash
# Outer worker only. All application execution happens in a second, offline daemon.
set -euo pipefail
umask 077
[[ "$GITHUB_REPOSITORY" == wgross19/aio-fleet && "$GITHUB_REF" == refs/heads/rehearsal/gbrain-896-lab ]]
[[ "$GITHUB_ACTOR" == wgross19 && "$GITHUB_EVENT_NAME" == push ]]
[[ "$SHADOW_HOST" == github-hosted && "$RUNNER_ARCH" == X64 && "$RUNNER_OS" == Linux ]]
[[ "$GITHUB_RUN_ATTEMPT" == 1 && "$GITHUB_RUN_ID" -gt "$BUILD_RUN" ]]
[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]
[[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}${DOCKER_HOST:-}${DOCKER_CONTEXT:-}" ]]
export DOCKER_CONFIG="$RUNNER_TEMP/empty-config"
mkdir "$DOCKER_CONFIG"
cd "$RUNNER_TEMP/lab"
read -r cfg source version ordered < expected
session="dm$(openssl rand -hex 8)"
dir="/home/$session"
outer=""
vol=""
assets=""
cleanup(){
    set +e
    if [[ -n "$outer" ]];then docker rm -fv "$outer" >/dev/null; fi
    if [[ -n "$assets" ]];then docker volume rm "$assets" >/dev/null; fi
    if [[ -n "$vol" ]];then docker volume rm "$vol" >/dev/null; fi
    docker image rm "worker:$session" >/dev/null
}
trap cleanup EXIT
trap 'exit 3' TERM INT
bridge=--bridge=none
mount=()
monitor=monitor.sh
php=php@sha256:6e5bd1f1a3e53becac3e2ed3c268dcfa58d2b490d31385d9bab463872ede46ef
prior=dub19/gbrain-aio@sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8
case "$PHASE" in
    matrix) refs=("$php" dub19/gbrain-aio@sha256:0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843 "$prior") ;;
    supplement) refs=("$php"); bridge=--userland-proxy=true; monitor=watch.sh ;;
    history|models)
        refs=()
        if [[ "$PHASE" == history ]]; then refs=("$prior"); fi
        assets=$(docker volume create --label "models=$session")
        mount=(-v "$assets:/public")
        ;;
    continuity)
        refs=()
        while read -r tag manifest; do
            [[ "$manifest" =~ ^sha256:[0-9a-f]{64}$ ]]
            refs+=("dub19/gbrain-aio@$manifest")
        done <tools/predecessors
        (( ${#refs[@]} > 0 ))
        ;;
    workload) refs=() ;;
    *) exit 2 ;;
esac
df -Pk . | awk 'NR==2 && $4<13500000 {exit 1}'
docker build -q -t "worker:$session" - <<'DOCKER'
FROM docker.io/library/docker@sha256:9a06753d2401cd049b34cd27dbbc3e0db717d4c1db7bc7f2efad1c187e00bf5a
RUN apk add --no-cache python3 bash coreutils findutils gawk procps acl iproute2 curl zstd tar
DOCKER
vol=$(docker volume create --label "shadow=$session")
worker(){
    outer=$(docker run -d --privileged --cgroupns private --network "$1" --memory 9g --memory-swap 9g \
      -v "$vol:/var/lib/docker" "${mount[@]}" --entrypoint /usr/local/bin/dind "worker:$session" docker-init -- dockerd \
      --host=unix:///var/run/docker.sock "$bridge" --ip-forward=false --ip-masq=false \
      --iptables=false --ip6tables=false --storage-driver=overlay2 --pidfile=/var/run/docker.pid)
    for i in {1..50}; do
        if docker exec "$outer" docker info >/dev/null 2>&1;then break;fi
        sleep 1
    done
    test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
    test -z "$(docker exec "$outer" docker ps -aq)"
    test -z "$(docker inspect -f '{{range .Mounts}}{{if ne .Type "volume"}}unexpected{{end}}{{end}}' "$outer")"
}
stop_worker(){
    test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
    test -z "$(docker exec "$outer" docker ps -aq)"
    test -z "$(docker exec "$outer" docker volume ls -q)"
    docker stop -t 90 "$outer" >/dev/null
    docker rm -v "$outer" >/dev/null
    outer=""
}
worker bridge
if [[ -n "$assets" ]];then
    docker cp tools "$outer:/tests"
    docker exec "$outer" bash /tests/cache.sh
fi
for ref in "${refs[@]}";do
    docker exec "$outer" docker pull -q --platform linux/amd64 "$ref"
done
stop_worker
worker none
[[ "$(docker inspect -f '{{.HostConfig.NetworkMode}} {{.RestartCount}}' "$outer")" == 'none 0' ]]
if [[ "$PHASE" == supplement ]];then
    [[ "$(docker exec "$outer" ls /sys/class/net | sort | xargs)" == "docker0 lo" ]]
    [[ -z "$(docker exec "$outer" ip route show default)" && -z "$(docker port "$outer")" ]]
else
    [[ "$(docker exec "$outer" ls /sys/class/net)" == lo ]]
fi
if [[ -n "$assets" ]];then
    docker exec -w /public "$outer" sh -ec 'sha256sum -c public.sha >/dev/null'
fi
id=$(docker exec "$outer" docker info --format '{{.ID}}')
[[ "$id" =~ ^[0-9a-f-]{36}$ ]]
echo "Verifying original candidate and streaming offline"
python3 -IB tools/image.py candidate.zip | docker exec -i "$outer" docker load -q
[[ "$(docker exec "$outer" docker image inspect -f '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.opencontainers.image.version"}}' factory/candidate:offline)" == "$cfg $source $version" ]]
actual=$(docker exec "$outer" docker image inspect -f '{{range .RootFS.Layers}}{{println .}}{{end}}' "$cfg" | sed '/^$/d' | sha256sum)
[[ "${actual%% *}" == "$ordered" ]]
if [[ "$PHASE" == matrix || "$PHASE" == supplement ]];then
    docker cp inputs "$outer:/inputs"
    docker cp kit "$outer:/kit"
    docker exec "$outer" python3 -IB /kit/prepare.py /inputs "$dir" "$cfg" "$id"
    python3 -IB kit/prepare.py inputs "$PWD/$session" "$cfg" "$id"
    docker exec "$outer" cat "$dir/kit.sha" | cmp - "$session/kit.sha"
else
    docker cp tools "$outer:$dir"
    docker exec -w "$dir" "$outer" bash -ec 'shopt -s nullglob; sed -i "s/@SESSION@/$1/g" *.sh *.py *.js *.mjs' lab "$session"
fi
docker cp "tools/$monitor" "$outer:/monitor.sh"
docker exec "$outer" bash /monitor.sh "$session" "$id" >watch.private 2>&1 &
watch=$!
for i in {1..60};do
    kill -0 "$watch"
    if docker exec "$outer" test -s "$dir/hb"; then break;fi
    sleep 1
done
docker exec "$outer" test -s "$dir/hb"
if [[ "$PHASE" == matrix || "$PHASE" == supplement ]];then
    docker exec "$outer" docker run --rm --pull never --network none --label "org.wg.gbrain.field=$session" \
      --cpus 1 --memory 4g --memory-swap 4g --cap-drop ALL --security-opt no-new-privileges --read-only \
      --user 65534:65534 --tmpfs /tmp:size=16m --entrypoint php "$php" \
      -r 'exit(class_exists("SimpleXMLElement") && class_exists("DOMDocument") ? 0 : 1);'
    test -z "$(docker exec "$outer" docker ps -aq)"
fi
echo "Running isolated $PHASE"
case "$PHASE" in
    matrix)
        results=(observations.json)
        docker exec -w "$dir" "$outer" timeout 2400 bash run.sh >run.private 2>&1 & ;;
    supplement)
        results=(bridge.json transaction.json custom_owner.json)
        docker cp tools/supplement.py "$outer:/supplement.py"
        docker exec -w "$dir" "$outer" timeout 1200 python3 -IB /supplement.py "$session" "$id" "$GITHUB_RUN_ID" & ;;
    *)
        results=(outcome.json)
        docker exec -w "$dir" -e DIND_ID="$id" -e FIELD_ID="$session" -e FIELD_LABEL="org.wg.gbrain.field=$session" "$outer" timeout 2400 bash test.sh & ;;
esac
runner=$!
while kill -0 "$runner" 2>/dev/null;do
    kill -0 "$watch" || { echo "Monitor failed";exit 1; }
    [[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}} {{.State.OOMKilled}} {{.HostConfig.NetworkMode}}' "$outer")" == 'true 0 false none' ]]
    docker exec -w "$dir" "$outer" sh -ec 'test ! -e ABORT; test $(($(date +%s)-$(cat hb))) -le 5'
    sleep 1
done
wait "$runner"
docker exec -w "$dir" "$outer" touch END
wait "$watch"
for file in telemetry "${results[@]}";do
    docker exec "$outer" cat "$dir/$file" >"$file"
done
stop_worker
docker volume rm "$vol" >/dev/null
vol=""
if [[ -n "$assets" ]];then docker volume rm "$assets" >/dev/null; assets=""; fi
case "$PHASE" in
    matrix) python3 -IB tools/verify.py observations.json telemetry ;;
    supplement) python3 -IB tools/review.py ;;
    *) python3 -IB tools/sanitize.py ;;
esac
mkdir public
mv identity.json telemetry "${results[@]}" public/
