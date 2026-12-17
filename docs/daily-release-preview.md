# Daily release preview

Run this from the Fleet checkout. Replace the illustrative `v0.53.0` with the upstream version from the last verified public AIO image. Check for [manual shipments](legacy-channels.json). A branch pin may be ahead of the public image. See [release readiness](release-readiness.md) before acting on a preview.

```bash
python -m aio_fleet.daily_release --app fastcrw-aio --current v0.53.0
```

For an offline replay, add `--snapshot releases.json --now 2026-12-07T05:37:00Z`.
Supply the complete JSON array of GitHub releases in the supported version
line. Use `--last-closed 2026-12-04` to include missed days from December 5
through December 6. The first eligible time is 12:37 AM in America/New_York.

The command reads releases from the primary upstream registered in Fleet.
It skips drafts, prereleases and versions at or below the published floor.
The highest eligible version wins. The included tags within the selection
window provide input for cumulative release notes. Reconcile the full range
since the last success separately if an earlier attempt failed.

This preview makes no writes and never queues a build. It cannot reconstruct
tag-only publication times or detect moved tags from the release list. Before
replacing the running monitor, integrate trusted first-seen records, verify
the selected commit, reserve the app and Eastern date atomically, persist the
inputs and reuse them on retries. A slot string alone does not reserve work.

## Publishing protection

After the registry environment wait, the composite action checks that the
requested SHA, local checkout and live app main branch agree. A failed lookup
halts the action. This protects new runs using this revision. Older workflows
retain their original code. This check does not lock the registry or remove
the need to verify freshness again at promotion.

## Daily checkpoints

At minute 37 of each hour the default-branch schedule reconciles the previous Eastern calendar day. The dedicated [checkpoint workflow](../.github/workflows/stable-checkpoint.yml) can write the isolated `factory-shadow-state` branch on schedule or by manual dispatch from main. Each commit contains a single journal file. The workflow never checks out the state branch or executes upstream code. A normal fast-forward push rejects an update from a stale parent. After a collision or ambiguous network error, read the remote head again before retrying.

Each entry identifies the input window, previous public versions, chosen tag, skipped versions, exact upstream commit and, for FastCRW, the release archive checksum. A missed day extends the next window for the affected app. A second observation of a closed window returns the frozen plan. Failure to resolve an app leaves its previous window unchanged. Git history preserves prior observations. The first run begins with yesterday.

These are rehearsal records. They grant no permission to create an app PR, consume registry secrets or publish. A completed observation is not proof of shipment. Production cutover requires a separate release ledger, a verified starting watermark for each app and retirement of duplicate publisher routes.

## Paired source proposal

The [preview workflow](../.github/workflows/stable-preview.yml) produces
`daily.json` and `proposals.json` in its artifact. Each proposed diff updates
only the selected app's Dockerfile version and commit or archive hash. The
generator reads the exact main revision twice and refuses ambiguous ARGs,
retags and downgrades. A tag already paired with the requested source produces
no diff. Changes to dependencies such as Bun require independent checks.

Treat previews as reports. An authorized writer must recompute the change
against the current base, compare the entire resulting tree, check the actual
signed commit and verify the issuer of the required result on that head.
A prior preview becomes stale as soon as app main changes.

## Existing PR monitor

The protected monitor uses the same closed Eastern calendar days for the
three primary application versions. While it lacks a verified release cursor,
it considers all eligible releases above the last published version and
never proposes a downgrade from the current Dockerfile. It verifies the
selected tag again after resolving the paired pins. A release published at
midnight belongs to the new day. Other component policies remain separate.

This affects new proposals only. It does not cancel prior branches, authorize
merges or change publication approvals. The 00:37 cutoff is the earliest
eligibility time. Hosted scheduler delays can move actual execution later.

### Missed checkpoint

If the scheduled checkpoint is absent, run **Daily stable checkpoint** on
Fleet main. Manual recovery uses the same Eastern eligibility window,
readback, frozen entries and concurrency group. There are no inputs. Inspect
the run result and the isolated `factory-shadow-state` branch for the closed
day and per-app entries. An unchanged journal does not need a new commit.
A manual run verifies the recording path only. Check scheduled delivery
separately. Neither event can authorize a build or advance the publication ledger.
