#!/bin/bash
# No Docker credentials. This process lives entirely inside disposable DinD.
set -euo pipefail
umask 077
cd "/home/$1"
[[ "$(pwd -P)" == "$PWD" && "$1" =~ ^dm[0-9a-f]{16}$ ]]
id=$2
stop(){
    : >ABORT
    exit 1
}
trap stop ERR TERM INT
last=0
for ((i=0;i<2600;i++));do
    now=$(date +%s)
    (( last==0 || now-last<=5 )) || stop
    last=$now
    [[ "$(timeout 2 docker info -f '{{.ID}}')" == "$id" ]] || stop
    [[ "$(ls /sys/class/net)" == lo ]] || stop
    [[ -f /sys/fs/cgroup/memory.events ]] || stop
    awk '$1=="oom" || $1=="oom_kill" || $1=="max" {n++;if ($2!=0)exit 1}END{if(n!=3)exit 1}' /sys/fs/cgroup/memory.events
    free=$(df -Pk /home /var/lib/docker|awk 'NR>1 {if(!min||$4<min)min=$4} END{print min+0}')
    (( free > 2097152 )) || stop
    available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
    (( available > 1572864 )) || stop
    children=$(timeout 2 docker ps -a --format '{{.Label "org.wg.gbrain.field"}} {{.Networks}} {{.Status}}')
    if [[ -n "$children" ]];then
        [[ "$children" != *$'\n'* && ( "$children" == "$1 none "* || "$children" == "$1  "* ) && "$children" != *Restarting* ]] || stop
    fi
    printf '%s %s %s %s\n' "$now" "$free" "$available" "$(cat /sys/fs/cgroup/memory.current)" >>telemetry
    echo "$now" >hb.next
    mv hb.next hb
    if [[ -f END ]]; then
        test -z "$children"
        exit 0
    fi
    sleep 1
done
stop
