#!/bin/bash
# Inside one verified synthetic child only. Requires the external admission guard.
set -euo pipefail
umask 077
[[ -f /.dockerenv && $EUID == 0 && $2 =~ ^0[1-4]$ ]] || exit 71
[[ $(hostname) == @SESSION@-x"$2" ]] || exit 71
[[ $(cat /sys/fs/cgroup/memory.max) == 4294967296 ]] || exit 71
[[ ! -e /var/run/docker.sock && $(id -u gbrain) == 99 && $(id -g gbrain) == 100 ]] || exit 71
d=/my-brain
if [[ $2 == 04 ]];then h=/data/aio/gbrain-home; mounts="/my-brain /data/aio"
else h=/var/lib/gbrain; mounts="/my-brain /var/lib/gbrain /data/postgres /config/caddy";fi
for m in $mounts;do
 [[ $(realpath -e "$m") == "$m" && $(awk -v m="$m" '$5==m{n++}END{print n+0}' /proc/self/mountinfo) == 1 ]] || exit 71
done
[[ -f "$h/runtime.env" && $(realpath -e "$h") == "$h" ]] || exit 71
export HOME="$h" GBRAIN_HOME="$h"
p="$h/.gbrain/persistence"
s="$p/source-parent-reservation.json"
r=/.gbrain-owner-b64317026f1cf2b01100f7270037b32f19bfeefeeb187d226e03556e0da93b0c.json
o="$d/.gbrain-owner.json"
q(){ gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain -c "$1"; }
app(){ gosu gbrain env HOME="$h" GBRAIN_HOME="$h" "$@"; }
schema=$(q "select value from public.config where key='version'")
case $1 in
seed)
 # Fresh manual predecessor only. Never pass a previously used child.
 [[ $schema == 343 && ! -e /source/brain && ! -L /source/brain ]] || exit 71
 [[ $(stat -c '%u:%g' "$d") == 99:100 && -z $(ls -A "$d") ]] || exit 71
 [[ $(q "select count(*) from sources where id='my-brain' or local_path in ('/my-brain','/source/brain')") == 0 ]] || exit 71
 for i in "$s" "$o" "$r";do [[ ! -e "$i" && ! -L "$i" ]] || exit 72; done
 app gbrain sources writer status --json >/dev/null
 [[ $(realpath -e "$p") == "$p" && -s "$p/host.json" ]] || exit 71
 app mkdir -p "$p/locks"
 [[ $(realpath -e "$p/locks") == "$p/locks" && -z $(find "$p/locks" -uid 0 -print -quit) ]] || exit 71
 app bash -ec 'cd /my-brain;git init -q -b main;echo "Synthetic historical registration" > origin.md;git add origin.md;git -c user.name=fixture -c user.email=fixture@invalid.local commit -qm origin'
 [[ -z $(find "$p" -xdev -type f -uid 0 -print -quit) ]] || exit 76
 # Only the operator in this disposable child can issue a native reservation in /.
 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/my-brain gbrain sources add my-brain --path /my-brain --no-federated >/dev/null
 for i in "$r" "$o";do [[ ! -L "$i" && -f "$i" && $(stat -c '%u:%a:%h' "$i") == 0:600:1 ]] || exit 72; done
 lock=$(bun -e 'const x=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8"));if(!/^[0-9a-f-]{36}$/.test(x.worktreeId)||x.coordinationPath!==process.env.HOME+"/.gbrain/persistence/locks/"+x.worktreeId+".lock")process.exit(1);console.log(x.coordinationPath)' "$r")
 [[ ! -L "$lock" ]] || exit 71
 if [[ -f "$lock" ]];then [[ $(stat -c '%u:%h' "$lock") == 0:1 ]] || exit 73;chown --no-dereference 99:100 "$lock";fi
 chown --no-dereference 99:100 "$r" "$o"
 while IFS= read -r -d '' f;do
  [[ ! -L "$f" && $(stat -c '%u:%h' "$f") == 0:1 && "$f" == "$p/"* ]] || exit 77
  chown --no-dereference 99:100 "$f"
 done < <(find "$p" -xdev -type f -uid 0 -print0)
 app sh -ec 'umask 077; set -C; cat "$1" > "$2"' sh "$r" "$s"
 ;;
old) [[ $schema == 343 ]] || exit 74;;
new) [[ $schema == 364 && /source/brain -ef /my-brain ]] || exit 74
 app python3 -Es -c 'import json,sys
with open(sys.argv[1]) as f: data=json.load(f)
if data != {"native":"0.60.893.0","schema":364} or type(data["schema"]) is not int: sys.exit(74)' "$h/.gbrain/aio-runtime.json"
 ;;
*) exit 73;;
esac
for i in "$o" "$r" "$s" "$p/host.json";do
 [[ -s "$i" && $(realpath -e "$i") == "$i" && $(stat -c '%u:%a:%h' "$i") == 99:600:1 ]] || exit 71
done
cmp "$r" "$s"
app gbrain sources writer status my-brain --json | app bun -e '
const fs=require("fs"), read=p=>JSON.parse(fs.readFileSync(p,"utf8")), x=read(0), a=read(process.argv[1]), b=read(process.argv[2]), bs=x.bindings.filter(q=>q.source_id==="my-brain"), t=bs[0], z=fs.statSync("/my-brain",{bigint:true});
if(!x.enabled||x.admin_lock.locked||bs.length!==1||t.state!=="active"||t.local_path!=="/my-brain"||t.owner_host_id!==x.local_host_id||a.hostId!==x.local_host_id||a.worktreeId!==t.worktree_id||a.root!==t.local_path||a.brainId!==x.brain_id||b.inode!==String(z.ino)||b.device!==String(z.dev)||!["token","version","brainId","worktreeId","root"].every(k=>a[k]&&a[k]===b[k])||!x.onboarding.sources.some(q=>q.source_id==="my-brain"&&q.state==="ready"))process.exit(1)' "$r" "$o"
app git -C "$d" log --format=%H -- origin.md
sha256sum "$r" "$s" "$o" "$p/host.json" "$d/origin.md"
echo "matching-path XML $2 $1 schema $schema"
