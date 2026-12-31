#!/bin/bash
set -euo pipefail
umask 077
[[ "$PWD" == /home/dm* && "$PWD" == "/home/$FIELD_ID" && "$FIELD_ID" =~ ^dm[0-9a-f]{16}$ ]]
[[ "$(ls /sys/class/net)" == lo && "$(docker info -f '{{.ID}}')" == "$DIND_ID" ]]
[[ "$(docker info -f '{{.ServerVersion}}')" == 28.5.2 ]]
[[ ! -f ABORT && ! -f END && -s hb ]]
for i in {1..40};do
 if [[ $(wc -l <telemetry) -gt 10 ]];then break;fi
 sleep 1
done
[[ $(wc -l <telemetry) -gt 10 ]]
run(){
 local test=$1 script=$2 rc=0 log=$1.private
 echo "Isolated check $test"
 bash -e -o pipefail "$script" "$test" >"$log" 2>&1 || rc=$?
 if [[ $rc != 0 ]];then
  echo "Stopped $test with status $rc"
  grep -E '^OBS (recover-index [0-6]|(boot|graph) [a-z_]+|recovered|modern-fenced|snapshot [a-z_]+ [0-9]+)|File "<stdin>", line [0-9]+' "$log" |tail -9 || :
  grep -E '^RESIDENT [0-9]+ [0-9]+ [0-9]+ [0-9]+$|^CHECK direct-decision [0-9.]+ [0-9.]+$|^HOLD provider [a-z]+ calls [0-9]+ forwarded [0-9]+ invalid [0-9]+ width [0-9]+$' "$log" |tail -6 || :

  grep -Eo '(fixture line [0-9]+|visible swap table lines [0-9]+|^ready [a-z_]+|^CHECK (stale-digest-refused|setup-functions|metrics|KiB|review|expired)|^OBS (boot|graph) [a-z_]+)' "$log" |tail -12 || :

  grep -Eo '^(OBS (boot|graph|stopped|backup|review-read|verified|cold-checked|git-seed|recovered|blocked-503|scoped-graph-held|secondary-restored)|CHECK[- ][a-zA-Z_]+|PASS-[a-zA-Z_-]+)( [a-z_]+)?$' "$log"|tail -8 || :
  grep -Eo 'line [0-9]+|[a-zA-Z]{1,30}Error|[a-zA-Z]+Exception|Permission denied|not found|timed out|[Nn]o such file|[Ii]nvalid [a-z]+|[Mm]emory limit|[a-z]+: FAILED|^[a-z]+\.sh: line [0-9]+' "$log"|tail -9 || :
  exit 1
 fi
 [[ ! -e ABORT && -z "$(docker ps -aq)" && -z "$(docker volume ls -q)" ]]
 grep -Eo 'visible swap table lines [0-9]+' "$log"|sort -u || :
 grep -Fxq "PASS-$test" "$log"
 echo "Verified $test"
}
case @PHASE@ in
 models)
  for x in decision provider semantic options;do run "$x" trial.sh;done
  grep -Fxq PASS-systemone decision.private
  grep -Fxq CHECK-delayed-ready semantic.private
  grep -Fq 'provider injected 503 refused' provider.private
  grep -Fq 'provider live 768 rejected for expected 1024' provider.private
  grep -Fq 'provider delayed relay live 768' provider.private
  ;;
 history)
  run history trial.sh
  grep -Fxq 'OBS modern-fenced' history.private
  grep -Fxq PASS-cold-restoration history.private
  test "$(grep -c '^OBS recovered$' history.private)" = 7
  test "$(grep -c '^retrieved [0-6] True$' history.private)" = 28
  ;;
 continuity)
  run continuity compare.sh
  ;;
 workload)
  for x in consent segment backupcheck;do run "$x" "$x.sh";done
  run workload workload.sh
  run verify workload.sh
  ;;
 *) exit 1;;
esac
python3 -IB - <<'PY'
import hashlib,json
from pathlib import Path
phase='@PHASE@'
cases={'continuity':['continuity'],'models':['decision','provider','semantic','options'],'workload':['consent','segment','backupcheck','workload','verify'],'history':['history']}[phase]
proof={p:hashlib.sha256(Path(p+'.private').read_bytes()).hexdigest() for p in cases}
out={'observations':proof}
if phase=='continuity':
 out['verified']=Path('verified').read_text().splitlines()
if phase=='workload':
 doc=json.loads(Path('library-workload/private/workload.json').read_bytes())
 out['metrics']={k:doc[k] for k in ['records','requests','concurrency','errors','growth_bytes','peak_bytes','triple_overlap','final_records']}
if phase=='history':
 text=Path('history.private').read_text().splitlines()
 out['recovered']=text.count('OBS recovered')
 out['retrieved']=sum(s.startswith('retrieved ') and s.endswith(' True') for s in text)
 out['transfers']=[text.count('OBS transfers '+mode+' 7') for mode in ('preview','repair')]
 out['snapshots']=sum(s.startswith('OBS snapshot ') for s in text)
if phase=='models':
 out['pins']={p:hashlib.sha256(Path(p+'.json').read_bytes()).hexdigest() for p in ('gem','d1')}
with open('outcome.json','x') as f:json.dump(out,f,sort_keys=True)
PY
