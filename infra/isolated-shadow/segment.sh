#!/bin/sh
# Run only in the existing nested lab. Never point these files at a live library.
set -eu
set -E
trap 'echo "fixture line $LINENO" >&2' ERR
umask 077
test -f /.dockerenv
test "$PWD" = /home/@SESSION@ && test "$(pwd -P)" = "$PWD" || exit 62
test "$FIELD_ID" = @SESSION@
test "$FIELD_LABEL" = org.wg.gbrain.field=@SESSION@
export DOCKER_HOST=unix:///var/run/docker.sock
unset DOCKER_CONTEXT
test -n "$DIND_ID" && test "$(docker info --format '{{.ID}}')" = "$DIND_ID" || exit 63
case $(stat -f -c %T .) in tmpfs|ramfs) exit 64;; esac
image=sha256:76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279
test "$(docker image inspect -f '{{.Id}} {{.Architecture}}' "$image")" = "$image amd64"
D=$PWD/library-segment
cid=
guard() {
    if test -e ABORT || test -e PAUSE; then echo HOLD; exit 66;fi
}
idle() {
    active=$(docker ps -q)
    test -z "$active"
    guard
}
stop() {
    if test -n "$cid";then
        test "$(docker inspect -f '{{.Image}} {{index .Config.Labels "org.wg.gbrain.field"}}' "$cid")" = "$image $FIELD_ID" || exit 67
        docker stop -t 90 "$cid" >/dev/null || exit 68
        docker inspect -f 'stop={{.State.ExitCode}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}' "$cid"
        end=$(docker inspect -f '{{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}' "$cid")
docker logs "$cid" >"$D/$op.raw" 2>&1 || :
        docker rm -v "$cid" >/dev/null
        cid=
        test "$end" = '0 false 0' || exit 69
    fi
}
trap stop EXIT
trap 'exit 81' INT HUP TERM
dx() { guard; docker exec "$cid" "$@"; }
init() {
    idle
    mkdir "$D"
    mkdir "$D"/private "$D"/original "$D"/original/app "$D"/original/docs "$D"/backups "$D"/stage
chmod 711 "$D/original/app"
    chown 99:100 "$D"/original/docs
    for key in POSTGRES_PASSWORD GBRAIN_ADMIN_BOOTSTRAP_TOKEN;do
        val=$(od -An -N24 -tx1 /dev/urandom|tr -d ' \n')
        test "${#val}" = 48
        echo "$key=$val"
    done >"$D"/env
    echo "$image $FIELD_ID" >"$D"/scope
}
scope() {
    test "$(realpath "$D")" = "$D"
    test "$(cat "$D"/scope)" = "$image $FIELD_ID"
    for d in private "$root"/app "$root"/docs backups stage env;do
        test "$(realpath "$D/$d")" = "$D/$d"
    done
}
boot() {
    scope
    idle
    boot_at=$(date +%s)
    cid=$(docker run -d --pull never --name "$FIELD_ID-$op" --network none --label "$FIELD_LABEL" --cpus 1 --memory 4g --memory-swap 4g -e AIO_BACKUP_ENABLED=false -e GBRAIN_SWEEP=0 -e GBRAIN_NOTIFIER=0 -e GBRAIN_SELF_UPGRADE_MODE=off --env-file "$D/env" -e GB_FIELD="$FIELD_ID" -e POSTGRES_USER=gbrain -e POSTGRES_DB=gbrain -e AIO_APPDATA=/data/aio -e GBRAIN_LAN_BIND=127.0.0.1 -e GBRAIN_PUBLIC_URL=https://127.0.0.1:3132 -e AIO_BACKGROUND_TASKS=false -e EMBEDDING_MODEL=none --mount type=bind,src="$D/$root/app",dst=/data/aio --mount type=bind,src="$D/$root/docs",dst=/source/brain --mount type=bind,src="$D/private",dst=/field "$@" "$image")
    test "$(docker inspect -f '{{.Image}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{.HostConfig.NetworkMode}}' "$cid")" = "$image 4294967296 4294967296 1000000000 none"
    wait_ready
}
wait_ready(){
    guard
    docker exec -i "$cid" sha256sum -c - <wrappers
    test "$(docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{println .Destination}}{{end}}{{end}}' "$cid" | sed '/^$/d' | sort | xargs)" = "$mounts"
    i=0
    until dx sh -ec 'test -s /data/aio/caddy/certs/ca.pem && curl -q -fsS --max-time 3 --cacert /data/aio/caddy/certs/ca.pem https://127.0.0.1:3132/health >/dev/null' 2>/dev/null; do
        guard
        test "$(docker inspect -f '{{.State.Running}}' "$cid")" = true
        i=$((i+1))
        test "$i" -lt 125 || exit 71
        sleep 2
    done
    echo "ready $op $(date +%s) elapsed=$(($(date +%s)-boot_at))"
}
quiet(){
 n=0;ok=0
 while test "$ok" -lt 2;do
  guard;n=$((n+1));test "$n" -le 50
  row=$(docker exec -i "$cid" gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain <quiet.sql)
  test "$(echo "$row"|head -1)" = 364
  if test "$(echo "$row"|tail -1)" = '0|0|0|0|0|0';then ok=$((ok+1));else ok=0;fi
  sleep 2
 done
}
admit(){
 guard;idle
 test ! -e END
 test -s telemetry
 age=$(($(date +%s)-$(cat hb)))
 test "$age" -ge 0 && test "$age" -lt 5
}
measure(){
 guard
 dx sh -ec 'cd /sys/fs/cgroup; test "$(cat memory.max)" = 4294967296;echo "visible swap table lines $(wc -l </proc/swaps)"; test "$(cat memory.swap.max)" = 0;test "$(cat memory.swap.current)" = 0;if test -f memory.swap.peak;then test "$(cat memory.swap.peak)" = 0;fi;awk '\''$1~/^(oom|oom_kill|max|high)$/{n++;if($2!=0)exit 1}END{if(n!=4)exit 1}'\'' memory.events;echo CHECK metrics $(cat memory.current memory.peak) $(awk '\''$1=="usage_usec"{print $2}'\'' cpu.stat)'
 du -sk "$D/original/app" "$D/original/docs"|awk '{print "CHECK KiB",$1}'
}
# Only in the matching independent test session under phase.sh and a live guard.
test "$FIELD_ID" = '@SESSION@'
test "$1" = segment
test "$D" = "/home/$FIELD_ID/library-segment"
op=seed
root=original
mounts='/backups /data/aio /field /restore /source/brain'
init
chmod 711 "$D/backups" "$D/stage"
admit
boot --mount type=bind,src="$D/backups",dst=/backups --mount type=bind,src="$D/stage",dst=/restore
segment(){
 guard
 test "$(docker ps -q --no-trunc)" = "$cid"
 test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$cid")" = none
 result=$D/$1.result
 test ! -e "$result"
 docker exec -i -e GBRAIN_SEGMENT_MODE="$1" -e GBRAIN_SEGMENT_EXPECT="${2:-}" "$cid" bun --no-install - <segment.js >"$result" 2>"$D/$1.private" || { echo "HOLD segment $1";exit 81; }
 test "$(wc -l <"$result")" -eq 2
 grep -Eq "^PASS-segment-$1 [0-9a-f]{64}$" "$result"
 proof=$(tail -1 "$result"|cut -d' ' -f2)
 grep -Fq '"ok":true' "$result"
 grep -Fq '"windows":3' "$result"
 if test "$1" != verify;then grep -Fq '"stale":true' "$result";fi
 if test "$1" != seed;then grep -Fq '"matched":true' "$result";fi
 echo CHECK "$1" "$proof" "$(sha256sum "$result"|cut -c1-64)"
}
close_segment(){
 quiet
 measure
 stop
 grep -Fq 'database system is shut down' "$D/$op.raw"
 test ! -e "$D/$root/app/data/postgres/postmaster.pid"
}
quiet
segment seed
seed=$proof
quiet
# Build the same synthetic writer receipt as assisted/capture.js using read-only SQL.
key=$D/private
writer=$(dx gosu postgres psql -XAtq -v ON_ERROR_STOP=1 -d gbrain -c "select b.source_id,b.source_incarnation,b.worktree_id,b.relative_path,w.owner_host_id,w.owner_epoch from persistence_source_bindings b join persistence_worktrees w on w.id=b.worktree_id where b.source_id='default' and w.state='active'")
test "$(echo "$writer"|wc -l)" -eq 1
test "${writer%%|*}" = default
wh=$(printf %s "$writer"|sha256sum|cut -c1-64)
parent=app/gbrain-home/.gbrain/persistence/source-parent-reservation.json
ph=$(sha256sum "$D/original/$parent"|cut -c1-64)
printf '{"schema":"364","fixture":"%s","route":"/source/brain","writer":"%s","parent":"%s"}\n' "$FIELD_ID" "$wh" "$ph" >"$key/orig"
sleep 12
quiet
point=$(dx aio backup create)
printf '%s\n' "$point"|grep -Eq '^[0-9]{8}T[0-9]{6}Z-manual$'
dx aio backup verify "$point"
test "$(dx aio backup restore "$point")" = "/restore/$point"
close_segment
admit
scope
src=$D/stage/$point
test "$(realpath "$src")" = "$src"
dest=$D/restored
mkdir "$dest"
mkdir "$dest/app" "$dest/app/data"
chmod 711 "$dest/app" "$dest/app/data"
for item in 'postgres app/data/postgres' 'state app/gbrain-home' 'brain docs' 'caddy app/caddy';do
 guard
 from=$src/${item%% *}
 to=$dest/${item#* }
 test "$(realpath "$from")" = "$from"
 cp -a "$from" "$to"
 diff -qr "$from" "$to" >/dev/null
done
note=docs/notes/aio-segment-xxmjeihj.md
cmp "$dest/$note" "$D/original/$note"
test "$(stat -c %i "$dest/$note")" != "$(stat -c %i "$D/original/$note")"
test "$(stat -c %i "$dest/app/data/postgres/PG_VERSION")" != "$(stat -c %i "$D/original/app/data/postgres/PG_VERSION")"
cmp "$dest/$parent" "$D/original/$parent"
(cd "$D";sha256sum "original/$note" "original/$parent" "backups/gbrain-aio/$point/manifest.json" >frozen)
root=restored
op=relocated
echo "$FIELD_ID-restored" >"$key/target"
mounts='/data/aio /field /source/brain'
admit
boot
dx sh -ec 'grep -q recovery_required /data/aio/gbrain-home/.gbrain/aio-status.json && test ! -e /run/gbrain-aio/verified && test ! -e /run/gbrain-aio/scheduled && test ! -e /run/gbrain-aio/ready'
test "$(docker ps -q --no-trunc)" = "$cid"
guard
docker exec -i -e GB_RESTORE_COPY="$FIELD_ID" -e EXPECTED=364 "$cid" sh -s >"$D/relocated.result" 2>"$D/relocated.private" <<'RELOCATE'
#!/bin/sh
# Disposable @SESSION@ relocated trial copies ONLY. Parent must verify cold copied mounts, no other writer, network none, 4 GiB and independent guard.
set -eu
umask 077
test -f /.dockerenv && test "$(id -u)" = 0 || exit 90
test "${GB_FIELD:-}:${GB_RESTORE_COPY:-}" = @SESSION@:@SESSION@ || exit 91
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296 || exit 92
test -f /field/target && test -f /field/orig || exit 93
exec bun --no-install - <<'JS'
import {spawnSync} from 'node:child_process'
import {readFileSync,realpathSync,statSync} from 'node:fs'
import {createHash} from 'node:crypto'
const r={fixture:'@SESSION@',schema:process.env.EXPECTED,pass:false}
const sha=x=>createHash('sha256').update(x).digest('hex')
const read=p=>JSON.parse(readFileSync(p,'utf8'))
const check=(b,k)=>{if(!b){r.check=k;throw Error()}}
const home='/data/aio/gbrain-home'
function cli(stage,...args){
 r.stage=stage
 const p=spawnSync('gosu',['gbrain','env','HOME='+home,'gbrain','sources','writer',...args,'--brain','host','--json'],{encoding:'utf8',timeout:90000,maxBuffer:4*1024*1024})
 if(p.status!==0){
   r.exit=p.status
   r.categories=[...new Set((p.stdout+' '+p.stderr).toLowerCase().match(/recovery_required|physical_root_directory_changed|pending|untracked|permission_denied|writer_transfer_conflict|writer_admin_state_changed|invalid_params|connection|unknown option|draining|missing|locked|manifest|unsupported|usage|ownership|stale_record|mismatch|timeout/g)||[])]
   throw Error()
 }
 return JSON.parse(p.stdout)
}
function status(step,state){
 const x=cli(step,'status')
 check(x.selected_brain==='host'&&x.mode==='managed'&&!x.mode_problem,'brain')
 check(x.admin_lock.locked===false&&x.blocking_effects.length===0,'locked-or-blocked')
 check(x.bindings.length===1&&x.host_id&&x.bindings[0].owner_host_id===x.host_id,'owner')
 const b=x.bindings[0]
 check(b.source_id==='default'&&b.state===state&&b.local_path&&b.worktree_id,'binding')
 check(typeof x.admin_state==='string'&&x.admin_state.length>0,'admin-state')
 return {b,admin:x.admin_state}
}
const sig=b=>sha([b.source_id,b.source_incarnation,b.worktree_id,b.relative_path,b.owner_host_id,b.owner_epoch].join('|'))
function physical(b,match){
 const root=b.local_path
 check(root==='/source/brain'&&realpathSync(root)===root,'root')
 const s=read(root+'/.gbrain-owner.json'),q=read(root+'/../.gbrain-owner-'+sha(root)+'.json')
 check(['brainId','token','root','worktreeId'].every(k=>s[k]&&s[k]===q[k])&&s.worktreeId===b.worktree_id&&s.root===root,'markers')
 const st=statSync(root,{bigint:true})
 check((s.inode===String(st.ino))===match&&(!match||s.device===String(st.dev)),'inode')
 return sha([s.brainId,s.worktreeId,s.root,q.coordinationPath].join('|'))
}
try{
 r.stage='fixture'
 const orig=read('/field/orig')
 check(r.schema==='364'&&orig.schema==='364'&&orig.fixture===r.fixture&&orig.route==='/source/brain','fixture')
 check(readFileSync('/field/target','utf8').trim()===r.fixture+'-restored','separate-target')
 const local=readFileSync('/source/.gbrain-owner-'+sha('/source/brain')+'.json')
 check(local.equals(readFileSync(home+'/.gbrain/persistence/source-parent-reservation.json')),'reservation')
 const first=status('status-before','active'),b=first.b
 check(sig(b)===orig.writer,'writer')
 r.before=sig(b);r.old_epoch=String(b.owner_epoch)
 const id=physical(b,false)
 const base=['--self-transfer','--confirm-relocated-root']
 const operation=(phase,admin,...more)=>['transfer',phase,'default',...base,...more,'--admin-intent','writer_transfer_'+phase,'--expected-state',admin]
 const prep=operation('prepare',first.admin)
 const dry=cli('prepare-preview',...prep,'--dry-run')
 check(dry.dry_run&&dry.relocated&&dry.binding.local_path===b.local_path&&dry.binding.worktree_id===b.worktree_id&&/^[a-f0-9]{64}$/.test(dry.manifest.digest),'preview')
 r.preview=true
 const made=cli('prepare',...prep)
 check(made.prepared&&made.source_id==='default'&&made.worktree_id===b.worktree_id&&String(made.owner_epoch)===r.old_epoch&&made.manifest.digest===dry.manifest.digest,'prepared')
 r.prepared=true;r.untracked=made.untracked_files||0
 check(r.untracked===0,'untracked')
 const mid=status('status-draining','draining')
 check(sig(mid.b)===r.before&&mid.b.local_path===b.local_path&&mid.b.manifest_digest===made.manifest.digest&&physical(mid.b,false)===id,'drain')
 const accept=operation('accept',mid.admin,'--path',b.local_path,'--expected-epoch',r.old_epoch,'--manifest',made.manifest.digest)
 const preview=cli('accept-preview',...accept,'--dry-run')
 check(preview.dry_run&&preview.manifest_matches&&String(preview.expected_epoch)===r.old_epoch&&preview.current.worktree_id===b.worktree_id,'accept-preview')
 r.manifest_matches=true
 const done=cli('accept',...accept)
 check(done.transferred&&done.binding.worktree_id===b.worktree_id,'accept')
 r.accepted=true
 const last=status('status-after','active')
 r.new_epoch=String(last.b.owner_epoch);r.after=sig(last.b)
 check(r.after===sig({...b,owner_epoch:String(BigInt(r.old_epoch)+1n)})&&last.b.local_path===b.local_path&&physical(last.b,true)===id,'continuity')
 const parentPath='/source/.gbrain-owner-'+sha('/source/brain')+'.json'
 const dest=home+'/.gbrain/persistence/source-parent-reservation.json'
 const current=readFileSync(parentPath)
 const old=JSON.parse(local), fresh=JSON.parse(current)
 const st=statSync('/source/brain',{bigint:true})
 const stamp=read('/source/brain/.gbrain-owner.json')
 const live={initialDevice:String(st.dev),initialInode:String(st.ino),initialBirth:String(st.birthtimeNs)}
 check(live.initialBirth===stamp.birth && live.initialInode!==old.initialInode,'live directory')
 const expected={...old,...live}
 check(Object.keys(expected).length===Object.keys(fresh).length&&Object.keys(expected).every(k=>expected[k]===fresh[k]),'only physical metadata')
 check(old.hostId&&old.token&&old.coordinationPath&&sha(local)===orig.parent&&local.equals(readFileSync(dest)),'prior record')
 const fs=await import('node:fs')
 for(const path of [parentPath,dest]){
  const info=fs.lstatSync(path)
  check(info.isFile()&&info.nlink===1&&info.uid===99&&(info.mode&511)===384&&info.size>0&&info.size<=16384,'private mode')
 }
 // Export the exact native bytes to the synthetic fixture only. No runtime writes.
 fs.writeFileSync('/field/native-parent',current,{flag:'wx',mode:0o600})
 fs.writeFileSync('/field/native-digest',sha(current),{flag:'wx',mode:0o600})
 r.physicalOnly=true
 r.pass=true
}catch{process.exitCode=94}
console.log(JSON.stringify(r))
JS
RELOCATE
grep -Fq '"pass":true' "$D/relocated.result"
grep -Fq '"physicalOnly":true' "$D/relocated.result"
close_segment
admit
scope
test "$root" = restored
p=$D/restored/$parent
test "$(realpath "$p")" = "$p"
test "$(realpath "$key/native-parent")" = "$key/native-parent"
test ! -e "$key/before-parent"
test ! -L "$key/before-parent"
test "$(stat -c '%u:%g:%a:%h' "$p")" = 99:100:600:1
cmp "$p" "$src/state/.gbrain/persistence/source-parent-reservation.json"
test "$(sha256sum "$key/native-parent"|cut -c1-64)" = "$(cat "$key/native-digest")"
mv "$p" "$key/before-parent"
(set -C;cat "$key/native-parent" >"$p")
chown 99:100 "$p"
test "$(stat -c '%u:%g:%a:%h' "$p")" = 99:100:600:1
cmp "$p" "$key/native-parent"
echo CHECK independent-cluster assisted-relocation physical-only
op=recovered
admit
boot
quiet
segment post "$seed"
edited=$proof
test "$edited" != "$seed"
close_segment
if cmp -s "$D/original/$note" "$dest/$note";then exit 95;fi
cmp "$p" "$key/native-parent"
op=again
admit
boot
quiet
segment verify "$edited"
test "$proof" = "$edited"
close_segment
cmp "$p" "$key/native-parent"
(cd "$D";sha256sum -c frozen >/dev/null)
echo CHECK raw-file-preserved independent-edit original-unchanged
echo PASS-segment
