#!/bin/bash
# In the staging DinD worker before any application containers exist.
set -euo pipefail
test -f /.dockerenv && test -z "$(docker ps -aq)"
cd /public
umask 022
mkdir -p weights/blobs weights/manifests/registry.ollama.ai/library/{d1-omni,embeddinggemma-2} cpu
fetch() {
 local url=$1 target=$2 size=$3 hash=$4
 curl --fail --silent --show-error --proto '=https' --proto-redir '=https' -L --max-time 450 --retry 3 -o "$target" "$url"
 [[ $(stat -c '%s' "$target") = "$size" ]]
 echo "$hash  $target" |sha256sum -c - >/dev/null
}
fetch https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-linux-amd64.tar.zst release.zst 1757318934 af4d3fd9162092b20626fcf1c28903d45fffe4b32a58a10343121467122a802d
zstd -dc release.zst|tar -tf - >members
grep -E '^(\./)?(bin/ollama|lib/ollama/llama-server|lib/ollama/[^/]+\.so(\.[0-9]+)*)$' members|grep -ivE 'cuda|vulkan|rocm' >cpu-files
zstd -dc release.zst|tar -xf - -C cpu -T cpu-files
test -x cpu/bin/ollama && test -x cpu/lib/ollama/llama-server
find cpu -type d -exec chmod 755 '{}' ';'
find cpu -type f -exec chmod a+r '{}' ';'
rm release.zst
echo 'CPU runtime verified'
load() {
 local name=$1 file=$2 tag=$3 hash=$4
 echo "$hash  /tests/$file.json" |sha256sum -c -
 while read -r h size; do
  [[ $h =~ ^[a-f0-9]{64}$ ]]
  fetch "https://registry.ollama.ai/v2/library/$name/blobs/sha256:$h" "weights/blobs/sha256-$h" "$size" "$h"
 done <"/tests/$file.list"
 cp "/tests/$file.json" "weights/manifests/registry.ollama.ai/library/$name/$tag"
 chmod 644 "weights/manifests/registry.ollama.ai/library/$name/$tag"
}
load d1-omni d1 latest 1ba59f63e8363dbec439b18fd03eec16aadfecee48c445f1283dabd00c612ca3
load embeddinggemma-2 gem 740m f4981a15b99858ad1f2e0729416e526be7b4f428291b40082b9e4f7b27b5f62f
find cpu weights -type f |sort|xargs sha256sum >public.sha
test "$(find weights -type f|wc -l)" = 10
test -z "$(find weights -type l)"
test -z "$(docker ps -aq)"
echo 'Public model files verified'
