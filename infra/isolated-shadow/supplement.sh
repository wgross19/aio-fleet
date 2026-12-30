#!/bin/bash
# Only a disposable GitHub-hosted VM. No host paths or Docker socket shared.
set -euo pipefail
umask 077
[[ "$GITHUB_REPOSITORY" == wgross19/aio-fleet && "$GITHUB_REF" == refs/heads/test/gbrain-52814223612-supplement-q1 ]]
[[ "$SHADOW_HOST" == github-hosted && "$RUNNER_ARCH" == X64 && "$RUNNER_OS" == Linux ]]
[[ "$(git rev-parse HEAD:infra/dind-compat/v1)" == 4e8c8195b6078a09cda474da4ffb0d186bb92759 ]]
[[ "$GITHUB_RUN_ATTEMPT" == 1 && "$GITHUB_RUN_ID" -gt 52814223612 ]]
[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]
[[ "$(git rev-parse HEAD:infra/dind-compat/v1)" == "$(git rev-parse 44e208c85212837956df460391702c0d2f0c9abf:infra/dind-compat/v1)" ]]
export DOCKER_CONFIG="$RUNNER_TEMP/empty-config"
mkdir "$DOCKER_CONFIG"
kit=$PWD/infra/dind-compat/v1
tools=$PWD/infra/isolated-shadow
cd "$RUNNER_TEMP/shadow"
session="dm$(openssl rand -hex 8)"
cfg=sha256:76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279
outer=""
vol=""
monitor=""
cleanup(){
    set +e
    if [[ -n "$outer" ]];then docker rm -fv "$outer" >/dev/null; fi
    if [[ -n "$vol" ]];then docker volume rm "$vol" >/dev/null; fi
}
trap cleanup EXIT
trap 'exit 3' TERM INT
echo "Preparing private supplement worker"
printf '{"controller":"44e208c85212837956df460391702c0d2f0c9abf","build":"sha256:69c35daf418b30ee6756d8995c2977d18c333348e9bf4ed47f5dcb02ae4867c2","run":%s,"attempt":%s}' "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" > supplement.json
df -Pk . | awk 'NR==2 && $4<13500000 {exit 1}'
docker build -q -t "worker:$session" - <<'DOCKER'
FROM docker.io/library/docker@sha256:9a06753d2401cd049b34cd27dbbc3e0db717d4c1db7bc7f2efad1c187e00bf5a
RUN apk add --no-cache python3 bash coreutils findutils gawk procps acl iproute2
DOCKER
vol=$(docker volume create --label "shadow=$session")
worker(){
    outer=$(docker run -d --privileged --cgroupns private --network "$1" --memory 9g --memory-swap 9g \
      -v "$vol:/var/lib/docker" --entrypoint /usr/local/bin/dind "worker:$session" docker-init -- dockerd \
      --host=unix:///var/run/docker.sock --userland-proxy=true --ip-forward=false --ip-masq=false \
      --iptables=false --ip6tables=false --storage-driver=overlay2 --pidfile=/var/run/docker.pid)
    for i in {1..50}; do
        if docker exec "$outer" docker info >/dev/null 2>&1;then break;fi
        sleep 1
    done
    docker exec "$outer" docker info -f '{{.ServerVersion}} {{.Architecture}}'
    test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
test -z "$(docker exec "$outer" docker ps -aq)"
    test -z "$(docker inspect -f '{{range .Mounts}}{{if ne .Type "volume"}}unexpected{{end}}{{end}}' "$outer")"
}
# Staging daemon downloads only public, immutable images. It never starts children.
worker bridge
docker exec "$outer" docker pull -q --platform linux/amd64 php@sha256:6e5bd1f1a3e53becac3e2ed3c268dcfa58d2b490d31385d9bab463872ede46ef
test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
test -z "$(docker exec "$outer" docker ps -aq)"
docker stop -t 90 "$outer" >/dev/null
docker rm -v "$outer" >/dev/null
outer=""
worker none
[[ "$(docker inspect -f '{{.HostConfig.NetworkMode}} {{.RestartCount}}' "$outer")" == 'none 0' ]]
[[ "$(docker exec "$outer" ls /sys/class/net | sort | xargs)" == "docker0 lo" ]]
[[ -z "$(docker exec "$outer" ip route show default)" && -z "$(docker port "$outer")" ]]
id=$(docker exec "$outer" docker info --format '{{.ID}}')
[[ "$id" =~ ^[0-9a-f-]{36}$ ]]
echo "Verifying original candidate and streaming offline"
python3 -IB "$tools/image.py" candidate.zip | docker exec -i "$outer" docker load -q
[[ "$(docker exec "$outer" docker image inspect -f '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.opencontainers.image.version"}}' factory/candidate:shadow893)" == "$cfg 27d08e73d61d0d0bde47d0bdf574b16db7cc68bf v0.60.893.0-aio.1" ]]
docker exec "$outer" docker image inspect -f '{{range .RootFS.Layers}}{{println .}}{{end}}' "$cfg" |sed '/^$/d'|sha256sum|grep -q '^203c62596eb947c3a626855ba5b0848962d90bb2b4714a420fe423c3a0eb322b '
docker cp inputs "$outer:/inputs"
docker cp "$kit" "$outer:/kit"
docker cp "$tools/supplement.py" "$outer:/supplement.py"
docker cp "$tools/watch.sh" "$outer:/monitor.sh"
docker exec "$outer" python3 -IB /kit/prepare.py /inputs "/home/$session" "$cfg" "$id"
python3 -IB "$kit/prepare.py" inputs "$PWD/$session" "$cfg" "$id"
dir="/home/$session"
docker exec "$outer" cat "$dir/kit.sha" | cmp - "$session/kit.sha"
docker exec "$outer" bash /monitor.sh "$session" "$id" >watch.private 2>&1 &
monitor=$!
for i in {1..60};do
    kill -0 "$monitor"
    if docker exec "$outer" test -s "$dir/hb"; then break;fi
    sleep 1
done
echo 'Checking cgroup delegation and isolated PHP startup'
docker exec "$outer" cat /sys/fs/cgroup/cgroup.subtree_control
docker exec "$outer" docker run --rm --pull never --network none --label "org.wg.gbrain.field=$session" \
    --cpus 1 --memory 4g --memory-swap 4g --cap-drop ALL --security-opt no-new-privileges --read-only \
    --user 65534:65534 --tmpfs /tmp:size=16m --entrypoint php \
    php@sha256:6e5bd1f1a3e53becac3e2ed3c268dcfa58d2b490d31385d9bab463872ede46ef \
    -r 'echo PHP_VERSION, PHP_EOL; exit(class_exists("SimpleXMLElement") && class_exists("DOMDocument") ? 0 : 1);'
test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
test -z "$(docker exec "$outer" docker ps -aq)"
echo 'Running isolated supplements'
docker exec -w "$dir" "$outer" timeout 1200 python3 -IB /supplement.py "$session" "$id" "$GITHUB_RUN_ID" &
runner=$!
while kill -0 "$runner" 2>/dev/null;do
    kill -0 "$monitor" || { echo "Monitor failed";exit 1; }
    [[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}} {{.State.OOMKilled}} {{.HostConfig.NetworkMode}}' "$outer")" == 'true 0 false none' ]]
    docker exec -w "$dir" "$outer" sh -ec 'test ! -e ABORT; test $(($(date +%s)-$(cat hb))) -le 5'
    sleep 1
done
wait "$runner"
docker exec -w "$dir" "$outer" touch END
wait "$monitor"
test "$(docker exec "$outer" docker info -f '{{.ServerVersion}}')" = 28.5.2
test -z "$(docker exec "$outer" docker ps -aq)"
test -z "$(docker exec "$outer" docker volume ls -q)"
for file in bridge.json custom_owner.json transaction.json telemetry;do
    docker exec "$outer" cat "$dir/$file" >"$file"
done
docker stop --time 90 "$outer" >/dev/null
docker rm -v "$outer" >/dev/null
outer=""
docker volume rm "$vol" >/dev/null
vol=""
python3 -IB "$tools/review.py"
