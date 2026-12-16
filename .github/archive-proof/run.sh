#!/bin/bash
set +x
set -euo pipefail
umask 077
[[ $EUID == 0 && $(uname -m) == x86_64 && $(stat -f -c %T /dev/shm) == tmpfs ]]
unset DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_AUTH_CONFIG DOCKER_CERT_PATH DOCKER_TLS
D=(docker --host unix:///var/run/docker.sock)
image=$1
weed=chrislusf/seaweedfs@sha256:f26673b1a6c7545d8b68f70513ebe07b71d2c5d1173357039e5b679bcb5ea168
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]]
w=$(mktemp -d /dev/shm/fleet-trial.XXXXXXXXXXXX)
export DOCKER_CONFIG="$w/docker"
tag="fleet.disposable=${w##*/}"
cleanup() {
  rc=$?
  trap - EXIT
  ids=$("${D[@]}" ps -aq --no-trunc --filter "label=$tag") || rc=1
  for id in $ids; do
    [[ $id =~ ^[0-9a-f]{64}$ ]] && "${D[@]}" rm -fv "$id" >/dev/null || rc=1
  done
  [[ $w =~ ^/dev/shm/fleet-trial\.[a-zA-Z0-9]{12}$ ]] && rm -rf -- "$w" || rc=1
  [[ ! -e $w && -z $("${D[@]}" ps -aq --filter "label=$tag") ]] || rc=1
  echo "Trial exit $rc" >&2
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
mkdir "$DOCKER_CONFIG" "$w/data" "$w/lab"
[[ $("${D[@]}" image inspect -f '{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}}' "$image") == "$image linux/amd64 1000:1000" ]]
[[ $("${D[@]}" image inspect -f '{{.Os}}/{{.Architecture}}' "$weed") == linux/amd64 ]]
chown 1000:1000 "$w/data" "$w/lab"
cat > "$w/lab.py" <<'PY'
__PY__
PY
cat > "$w/fixture" <<'EOF'
__FIXTURE__
EOF
chmod 0444 "$w/lab.py" "$w/fixture"
common=(--pull=never --label "$tag" --user 1000:1000 --read-only --security-opt no-new-privileges --cap-drop ALL --log-driver none --pids-limit 160 --tmpfs "/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m")
worker=(--rm -i "${common[@]}" --tmpfs "/run/fleet-credentials:rw,noexec,nodev,nosuid,size=64k,uid=1000,gid=1000,mode=0700")
net=none
trial() {
  mode=$1; shift
  echo "Checking $mode" >&2
  "${D[@]}" run "${worker[@]}" --network "$net" -v "$w/lab.py:/test.py:ro" "$@" --entrypoint python "$image" -IB /test.py "$mode"
}
"${D[@]}" run "${worker[@]}" --network none "$image" selftest </dev/null
trial init -v "$w/lab:/lab" </dev/null
# Expand the private settings only inside the disposable store.
# shellcheck disable=SC2016
cid=$("${D[@]}" run -d "${common[@]}" --network none --workdir /data -v "$w/data:/data" -v "$w/lab/server:/settings:ro" --entrypoint /bin/sh "$weed" -ec '
export WEED_S3_SSE_KEK="$(cat /settings/kek)" HOME=/data
exec weed mini -dir=/data -ip=127.0.0.1 -ip.bind=127.0.0.1 -master.telemetry=false -admin.ui=false -admin.port.legacy=0 -webdav=false -mq.broker=false -vector=false -s3.port.iceberg=0 -s3.port.lance=0 -s3.region=us-east-1 -s3.config=/settings/s3.json -grpc.localSocketDir=/tmp -s3.port=8333')
[[ $cid =~ ^[0-9a-f]{64}$ ]]
net=container:$cid
trial setup <"$w/lab/owner"
trial stage -v "$w/fixture:/fixture:ro" <"$w/lab/worker" >"$w/receipt"
chmod 0444 "$w/receipt"
"${D[@]}" restart -t 30 "$cid" >/dev/null
trial ready <"$w/lab/owner"
trial restore -v "$w/receipt:/receipt:ro" <"$w/lab/recovery"
trial corrupt -v "$w/receipt:/receipt:ro" <"$w/lab/owner"
trial reject -v "$w/receipt:/receipt:ro" <"$w/lab/recovery"
