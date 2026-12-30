set -eu
set -o pipefail
umask 077
FIELD_ID=@SESSION@
FIELD_LABEL=org.wg.gbrain.field=@SESSION@
test "$FIELD_ID" = @SESSION@ && test "$PWD" = /home/@SESSION@ && test "$(pwd -P)" = "$PWD" || exit 61
test -f /.dockerenv && test "$FIELD_LABEL" = org.wg.gbrain.field=@SESSION@ || exit 62
# Refuse a remote context, host socket or daemon outside this PID namespace.
# Resolve the listener, including DinD images using an init process as PID 1.
pid=$(cat /var/run/docker.pid)
case "$pid" in *[!0-9]*|"") exit 62;; esac
test "$(cat "/proc/$pid/comm")" = dockerd
test "$(readlink "/proc/$pid/ns/pid")" = "$(readlink /proc/self/ns/pid)"
test -S /var/run/docker.sock
test -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-}"
test "$(awk '$5 ~ /^\/(var\/)?run(\/docker.sock)?$/ || $5 ~ /^\/home(\/|$)/ {n++}END{print n+0}' /proc/self/mountinfo)" = 0
inode=$(awk '$4=="00010000" && ($8=="/var/run/docker.sock" || $8=="/run/docker.sock"){print $7}' /proc/net/unix)
test -n "$inode"
ls -l "/proc/$pid/fd" | grep -F "socket:[$inode]" >/dev/null
export DOCKER_HOST=unix:///var/run/docker.sock
unset DOCKER_CONTEXT
test "$(docker info --format '{{.ID}}')" = @DAEMON@
img=@IMAGE@
guard(){
 test "$(docker info --format '{{.ID}}')" = @DAEMON@ || exit 62
 test ! -e PAUSE && test ! -e ABORT && test ! -e END || exit 63
 age=$(($(date +%s)-$(cat hb)))
 test "$age" -ge 0 && test "$age" -le 5 || exit 64
}
idle(){ guard;active=$(docker ps -aq);test -z "$active"; }
owned(){
 test "$(docker inspect -f '{{.Image}} {{index .Config.Labels "org.wg.gbrain.field"}} {{.Name}} {{.HostConfig.NetworkMode}}' "$cid")" = "$img $FIELD_ID /$FIELD_ID-x$key none"
}
dispose(){
 if test -n "$cid";then
  owned || exit 69
  if test "$(docker inspect -f '{{.State.Running}}' "$cid")" = true;then
   docker stop -t 90 "$cid" >/dev/null
  fi
  docker rm -v "$cid" >/dev/null
  cid=
 fi
}
cid=
trap dispose EXIT
trap 'exit 73' HUP INT TERM
idle
