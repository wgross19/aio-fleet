#!/usr/bin/env bash
# Fresh settings for public Docker and Skopeo reads in the current job.
set -euo pipefail
umask 077
config="$(mktemp -d "$RUNNER_TEMP/fleet-public.XXXXXXXX")"
printf '%s\n' '{"auths":{}}' > "$config/config.json"
printf 'DOCKER_CONFIG=%s\nREGISTRY_AUTH_FILE=%s/config.json\n' "$config" "$config" >> "$GITHUB_ENV"
