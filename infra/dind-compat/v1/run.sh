#!/bin/sh
# Inside the private, single-use DinD container only. Require an external watchdog.
set -eu
umask 077
sha256sum -c kit.sha >/dev/null
. ./bounds.sh
mkdir run.lock
test "$(docker info -f '{{.OSType}} {{.Architecture}}')" = 'linux x86_64'
test "$(docker image inspect -f '{{.Id}} {{.Os}} {{.Architecture}}' "$img")" = "$img linux amd64"
docker info -f '{{.ServerVersion}}' >engine
docker image inspect -f '{{json .RootFS.Layers}}' "$img" >layers
date +%s >began
. ./matrix.sh >matrix.private 2>&1
. ./lifecycle.sh >cycles.private 2>&1
idle
sha256sum -c kit.sha >/dev/null
sha256sum -c plans.sha >/dev/null
python3 -IB collect.py
