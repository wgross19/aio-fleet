#!/usr/bin/env bash
# Run from Fleet's checkout, without Docker, GitHub App or package credentials.
set -euo pipefail
repo=wgross19/aio-fleet
case "${GITHUB_WORKFLOW_REF}:${GITHUB_EVENT_NAME}" in
  "$repo/.github/workflows/control-plane.yml@refs/heads/main:workflow_dispatch" | \
  "$repo/.github/workflows/control-plane.yml@refs/heads/main:schedule" | \
  "$repo/.github/workflows/publisher-probe.yml@refs/heads/main:workflow_dispatch") ;;
  *) echo "::error::Unexpected publisher workflow or event." >&2; exit 1 ;;
esac

if [[ "$GITHUB_REF" != refs/heads/main || "$RUNNER_ENVIRONMENT" != github-hosted ||
      ! "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ || "$(git rev-parse HEAD)" != "$GITHUB_SHA" ]]; then
  echo "::error::Expected checkout of the reviewed Fleet main commit." >&2
  exit 1
fi
current="$(GIT_TERMINAL_PROMPT=0 timeout 30s git ls-remote --exit-code "https://github.com/$repo.git" refs/heads/main)"
if [[ "$current" != "$GITHUB_SHA"$'\trefs/heads/main' ]]; then
  echo "::error::Fleet main advanced. Validate a fresh run before approval." >&2
  exit 1
fi
