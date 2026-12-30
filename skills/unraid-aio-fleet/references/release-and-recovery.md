# Follow, verify or recover a release

Use the [release record](../assets/release-record.md) as a private working copy. Work from actual run inputs, tags and ledger state. The [production runbook](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md) and the code at the active Fleet revision control the operation. A request for diagnosis permits inspection. A dispatch, approval, signature or write needs authority for that operation.

## Establish the route

1. Record Fleet main, the app main and PR heads, `production.json`, the actual image behind `latest`, prior versions, rollout owner and pending approvals. Check for a manual shipment in `docs/legacy-channels.json`. A changelog, release page or local tag can trail what users actually run.
2. Check the [enrollment requirements](production-integration.md). Unknown route, unverified recovery or conflicting registry observations mean hold. A channel on `hold` keeps validation running. Do not publish through another job or an older checkout.
3. Verify the version, exact upstream identity and paired source change. Check stable vs prerelease, release time, known dependency floors, changed defaults, saved fields and full notes since the last successful shipment. A tag name alone cannot prove a commit. Include wrapper-only changes.
4. Check [CI and issuers](ci-and-debugging.md), installation, populated upgrades, durable writes and rollback. Resolve every applicable [readiness gate](https://github.com/wgross19/aio-fleet/blob/main/docs/release-readiness.md). A PR success and an available image answer different questions.

### Know what writes

| Fleet workflow | Effect |
| --- | --- |
| `stable-preview.yml` | Reports proposed updates in artifacts. No reservation. |
| `stable-checkpoint.yml` | Scheduled at minute 37 each hour or manually dispatched. Can write the isolated `factory-shadow-state` journal. Never advances the production ledger. |
| `control-plane.yml` | Can post checks, update PRs, prepare releases and request protected legacy publication. Inspect mode and event. |
| `qualified-build.yml` | Native builds and tests. `trial` and `trial-<app>` use pinned rehearsals with empty reservation. A trial cannot become a release. |
| `production-publish.yml` | Manual. `status` and `catalog-check` observe across known routes. `inventory` and `rollback-check` are observations available only before bootstrap. Other operations can mutate reviewed state. No automatic daily publisher. |

The [daily window](https://github.com/wgross19/aio-fleet/blob/main/docs/daily-release-preview.md) closes at midnight in `America/New_York`. The earliest selection is 00:37 local time. Use the highest eligible stable version and reconcile cumulative changes over missed days. A late retry keeps the reservation. Never backdate or create a second reservation to catch up.

## Legacy, for an explicitly approved existing channel

1. Inspect `fleet.yml` and the [release model](https://github.com/wgross19/aio-fleet/blob/main/docs/release-model.md). The `notify` strategy reports. A `pr` monitor can propose a signed source update. Check every pin, changed file and proposed merge. The queued PR check has publication disabled.
2. For a formal app release, start with `python -m aio_fleet release prepare --repo "$APP" --dry-run` from Fleet. A hosted `mode=release-prepare` with `dry_run=true` still runs preparation in a temporary checkout and suppresses opening the PR. Verify the exact changelog heading, release notes, upstream revision, wrapper increment and generated XML changes. **Live preparation may request squash auto-merge**. Do not dispatch it if authorization covers a draft only. Verify the release commit and current main after any merge.
3. Inspect pending manual and poll targets before requesting work. Main polling can already have queued `poll-registry-publish`. A separate manual request targets Fleet main, `mode=control-check`, app key, exact current application main SHA, `event=push`, `publish=true`, `dry_run=false`. This is a publication request. Keep protected approval and integration evidence. Recheck both heads, selected components, trusted report and package grants after the wait.
4. Check the actual tag computation in `registry.py`, both registries and the GitHub release result. A successful build or a skipped push cannot prove the desired bytes are served. The manual workflow can open a separate catalog PR when files change. The poll publisher does not perform that sync. Locate existing proposals before making another. Complete the [catalog verification](catalog-and-support.md).

### Investigate an unexpected tag or failed sync

Identify the reference that moved. For an upstream Git tag compare the peeled commit with the pin and release history. For the app release tag compare the exact commit, bot and release. For image version, SHA and `latest` tags record the old and new index and native digests in **both** registries, with timestamps, writers and recorded approvals. Freeze further writes on an unexplained change or an ambiguous read. Preserve the original evidence.

Inspect `cli.cmd_registry_publish` and `_registry_tags_match_sha_digest`. A failed verification or divergent tag can cause a **new build and push of the whole tag set**, even without `--force`. The `registry=already-present` shortcut compares each repository's tags to its own SHA tag. It cannot prove equality across registries. Never replay a publisher just to repair a missing catalog PR. If the release and images are verified, investigate the catalog path separately.

Legacy jobs use their own credential names. Do not bridge them to sealed credentials. Never force a conflicting tag, weaken an issuer or merge a stale proposal to clear a queue.

## Sealed, only after commissioning and enrollment

Follow the exact sequence below for a qualified **existing** application. Use a fresh dispatch on Fleet main, attempt one. Compare preflight plan, policy, writer, ledger head and authorization before each protected action. Stop on a changed plan. The ledger's full 64-character lowercase hexadecimal reservation is required for the versioned operations. Supply only the indicated extra fields. Use numeric PR and run IDs, never a URL or job ID.

| Step | Required selection beyond the app | Verify before continuing |
| --- | --- | --- |
| `bootstrap` if absent, then `reserve` | Neither takes a reservation | Verified starting inventory. Record the reserved key or a proven empty window and stop. |
| `source-pr` | Reservation | Signed allowed source change against the correct base, required PR result |
| `merge-source` then `release-pr` | Reservation and `source_pr` for each | Exact source merge, successful push check, reviewed cumulative release files and release PR result |
| `merge-release` then `bind-source` | Reservation, `source_pr` and `release_pr` for each | Independent PR and merge push checks for both changes, exact resulting trees |
| Native build and field tests | See below | Original artifacts, measurements, predecessor and verified inventory |
| `promote` | Reservation and compact completed `qualification` JSON | Durable claim binds build and receipt. Verify both registry graphs and released claim. |
| Public smoke then `verify-smoke` | Real app and reservation in smoke workflow. Add `smoke_run` in controller. | All required platforms and registries, exact bytes and service behavior |
| `release` then `catalog-pr` | Reservation for each | Stable tag and GitHub Release at the source commit, signed catalog change |
| `merge-catalog` then `finish` | Reservation and `catalog_pr` for each | Protected PR result, merged tree, independent push result, live tags and fresh primary feed |

### Construct the evidence before promotion

Use [the release platform policy](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#choose-release-platforms) from the producing Fleet revision. Expect one build ZIP and one observation ZIP per selected CPU. Verify the AMD64-only default, every applicable prior upgrade and the complete original rollback index, including historic ARM64 objects. Never overwrite old versions or mix different app releases in one index. Warn ARM64 operators before advancing `latest`. Require a reviewed opt-in and compatible predecessors for any new ARM64 release.

1. Run `qualified-build.yml` for the actual app and reservation. Review the job list, run ID, trusted workflow revision, native architectures and each artifact identity. Preserve the original ZIPs. A new build from the same Git commit is a different candidate.
2. Follow [packet collection](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#qualify-and-transfer) from a trusted Fleet checkout with read-only Actions access. `BUILD` is the successful workflow run ID. `PACKET` is a new private absolute path without links or parent traversal. Review inputs before using this Linux example.

```bash
(
  set -euo pipefail
  export PYTHONPATH=src
  python -P -m aio_fleet.qualification_packet "$APP" "$BUILD" "$RESERVATION" "$PACKET"
  skopeo inspect --raw "oci:$PACKET/candidate:sealed" | sha256sum
)
```

3. Independently compare the index with `form.json`, native manifest and runtime image ID with the platform configuration digest. Test these bytes on clean isolated native hosts. Perform the [upgrade and restore matrix](xml-and-upgrades.md) and genuine Unraid exercise. Retain sanitized independent proof. Include representative workload, elapsed times, resource use, nonzero records, at least two concurrent requests and zero errors. Record timestamps with offsets after the build. Begin promotion within 72 hours of measurement and before artifact expiry. Never mark an unperformed test as passed.
4. Review the completed public form against private evidence. Follow the [Docker Manager evidence procedure](https://github.com/wgross19/aio-fleet/blob/main/docs/docker-manager.md) chosen by the protected packet. Unversioned forms require native evidence. GBrain shadow trials confer no release authority. Keep signed native calibration and signed replay for schema 2 compatibility. Schema 3 `dind_verified` requires a protected source rule within its validity window, a fresh first-attempt build, monitored matrix and supplements, a canonical receipt and protected review against the original jobs and private evidence. Omit signer fields for schema 3. No native calibration is required for this mode. Never change a bound worksheet or reuse shadow evidence. When the generated form includes [Honcho ARM64 recovery](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#honcho-arm64-recovery-evidence), verify the exact historical failure, candidate data continuity and independent restore on the working seed. Retain distinct receipts and complete every direct upgrade and rollback in the form. Never select a recovery path manually. Submit compact JSON as `qualification` on `promote`. The form names the original build run. Check the report hash, exact job and artifact identities, predecessor, inventory, ledger head and preflight pin before the owner approves `registry-publish`. See [qualification and transfer](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#qualify-and-transfer).
5. Both native images and observations expire after seven days. The runner downloads them again after approval and verifies every digest. Hold on expiry or mismatch. Never replace a bound build. There are no offline signing steps, cloud sessions or host-side staging jobs.

### Verify transfer and service

Inspect `promotion.immutable_tags`. Both destinations must match the exact release version, `sha-<full app commit>` and the upstream prefix preceding `-aio.` before `latest` moves. Verify all eight references, index, platforms, configuration, layers, source and release metadata. The registries cannot update atomically. A different digest already bound to any immutable tag requires review, including a wrapper-only revision sharing an upstream tag.

After the promotion claim is released, `release-smoke.yml` must use the real reservation. Its default `trial` is historical. Require anonymous digest pulls from each registry on each native platform, startup, real operations and applicable independent restore and recreation. The controller binds the verified smoke result before the release and [catalog sequence](catalog-and-support.md). The ledger records claims and intermediate results throughout the process. Confirm that `finish` advances the published version and closes the window for this release. A slow feed leaves that step pending.

## Resolve a sealed release interruption

| Failure | Safe next step |
| --- | --- |
| Preflight fails | Read the failing gate. No new writer was acquired by preflight. Re-evaluate authority and current state before a fresh dispatch. |
| Lost response or stopped writer | Compare `status`, ledger commit, prior run, current branches and tags. If a writer is still recorded, prove its run completed and allow at least 15 minutes from that run's `updated_at`. Supply the exact 40-hex ledger head in `recover` when resuming. If the transition already happened, standalone `recover` takes the app and recovery head only, with no reservation or other IDs. Never reset the branch. |
| Failed qualification requires a source change | Follow [unpublished retirement](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#retire-an-unpublished-source) while the signed app tip is unchanged. For the [pinned .890 exception](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#gbrain-890-before-source), require the unchanged .881 base and no proposals or binding. Skip reversion for that case. Otherwise require source-only state. Verify absence of public writes, no writer and an independent review. Use only `retire`, app and reservation. Confirm the receipt and unchanged floor before separately reverting unshipped edits by PR. Require a fresh selection, signed chain, build and field proof. |
| Partial transfer | Keep the same reservation, identical qualification form and bound build. Reconcile both registries and resume only from verified state. Preserve evidence of every write. A conflict or missing original ZIP blocks replay. |
| Promoted candidate fails before acceptance | Only before smoke acceptance and before a public Git tag or release, consider an authorized `rollback` with reservation and `rollback_to` set to the complete previous index digest. Verify all immutable tags and the predecessor. Only `latest` still pointing at the candidate may move back. Verify both destinations and the quarantined reservation. |
| Failure after acceptance, conflicting tag or missing predecessor | Stop automated movement. Retain the ledger, public observations and archives. Plan a reviewed incident response and recovery or forward fix. Never delete releases, downgrade databases or silently replace public bytes. |
| Catalog lag | Recheck primary scan time, merged files, validator and image identities. Repeat `finish` only when current evidence matches. Do not republish images to refresh the feed. |

### Retention after closure

The single-host policy keeps the **last three distinct published releases per app**. Multiple platforms count once. It provides no second copy offsite and does not protect customer data. Keep archive encryption material recoverable and separate.

After closure, verify the hourly job's finish time, per-app success, retained versions and root digest using [close and rotate](https://github.com/wgross19/aio-fleet/blob/main/docs/unraid-archive.md#close-and-rotate). GitHub expires candidate artifacts automatically. Never delete SeaweedFS objects to clean up a build.
