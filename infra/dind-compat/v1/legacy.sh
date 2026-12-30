 case "$mode" in
  write)
   sleep 10
   guard
   echo OBS registration "$key"
   timeout 100 docker exec -i "$cid" bash -s -- seed "$key" <register.sh >"case$key/seed.match" 2>"case$key/seed.private"
   docker exec "$cid" gosu gbrain git -C /my-brain rev-parse HEAD >"case$key/head"
   action=seed,auth;;
  edit|verify)
   timeout 100 docker exec -i "$cid" bash -s -- new "$key" <register.sh >"case$key/$mode.match" 2>"case$key/$mode.private"
   docker exec -i "$cid" sh -ec 'umask 077;set -C;cat >/tmp/gbdm-client' <"case$key/client"
   if test "$mode" = edit;then action=edit;else action=auth;fi;;
  *) exit 75;;
 esac
 echo OBS writer "$key" "$mode"
 quiet
 target="case$key/$mode.probe"
 timeout 120 docker exec -i -e EXPECTED_SCHEMA="$schema" -e GB_LAB_SOURCE=my-brain -e GB_LAB_ID="$key" -e GB_LAB_WORD="dm$key-v3" -e GB_LAB_PHASE="$action" "$cid" bun --no-install - <legacy.mjs >"$target"
 grep -Fq '"result":"pass"' "$target"
 grep -Fq '"readonly_denied":true' "$target"
 grep -Fq '"source_route":"external"' "$target"
 grep -Fq '"unauth":401' "$target"
 if test "$mode" = edit;then grep -Fq '"stale_denied":true' "$target";fi
 docker exec "$cid" cat /tmp/gbdm-client >"case$key/next"
 test -s "case$key/next"
 mv "case$key/next" "case$key/client"
 docker exec "$cid" gosu gbrain git -C /my-brain merge-base --is-ancestor "$(cat "case$key/head")" HEAD
 docker exec "$cid" gosu gbrain git -C /my-brain fsck --full >/dev/null
 echo OBS tested "$mode"
