# Follow, verify or recover a release

Use the [release record](../assets/release-record.md) as a private working copy. Work from actual run inputs, tags and ledger state. The [production runbook](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md) and the code at the active Fleet revision control the operation. A request for diagnosis permits inspection. A dispatch, approval, signature or write needs authority for that operation.

## Shared Factory checks

Choose one inspection. Check `aio-fleet factory --help` against the trusted revision. If the installed CLI lags, run `PYTHONPATH=src python -m aio_fleet factory` from that checkout. For a platform-only exercise use the fictional example in `aio-fleet/docs/factory.md` and `tests/test_factory.py`. No online steps are needed.

**Check a local package offline.** Use the exact index bytes and a JSON mapping of platform to receipt. Get expected values independently from the reviewed build. Never copy expectations from the receipts under review.

```sh
aio-fleet factory check INDEX RECEIPTS --repo OWNER/REPO --version VERSION --source COMMIT --digest sha256:HEX --platform linux/amd64
```

Replace placeholders. Use the full source commit and index digest. Repeat `--platform` for every required platform and `--require TEST` for each additional check. Keep the default stateful checks unless the reviewed package genuinely has no persistent state. A match proves consistency only. Verify issuer, actual execution and authorization separately.

**Inspect a sealed channel.** Run from trusted Fleet source with read access and the default manifest. Replace APP with the enrolled key. Use private output directories outside Fleet.

- `aio-fleet factory status APP --json` answers where to resume. Read `stage`, `next` and any `warning`. Preserve a writer fence, original image and receipts. A recent scheduled run cannot prove catalog delivery. Recheck pending scans later.
- `aio-fleet factory preview APP VERSION NEW_DIRECTORY [--upstream BARE_REPO]` is for an idle channel before reservation. Use a fresh directory. Review `review.md`, `preview.json`, `source.patch` and `release.patch` together. Missing comparison data keeps extended checks. Repeat after pin or base changes.
- `aio-fleet factory collect APP RESERVATION PRIVATE_DIRECTORY` checks existing runs once on clean, current Fleet main. Use the exact source-bound reservation. Keep the JSON and Markdown report together. If jobs are pending, inspect run history and repeat with the same directory when results arrive. Preserve conflicts and investigate. A native build alone leaves field qualification open.

Exit 0 means the inspection succeeded and may still show pending delivery. Exit 1 means hold. Exit 2 means a usage error or an incomplete collection. Check the message before retrying. No result authorizes a dispatch, release, recovery write or closure.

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

3. Independently compare the index with `form.json`, the native manifest and the runtime image ID with the platform configuration digest. Test these bytes on isolated hosts with the selected CPU. Follow the [upgrade and restore matrix](xml-and-upgrades.md) and [Docker Manager evidence](#docker-manager-evidence) selected for this release. Retain sanitized proof of workload, elapsed times, resource use, nonzero records, at least two concurrent requests and zero errors. Record timestamps with offsets after the build. Begin promotion within 72 hours of measurement and before artifact expiry. Never mark an unperformed test as passed.
4. Review the completed public form against private evidence. When the generated form includes [Honcho ARM64 recovery](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#honcho-arm64-recovery-evidence), verify the exact historical failure, candidate data continuity and independent restore on the working seed. Retain distinct receipts and complete every direct upgrade and rollback in the form. Never select a recovery path manually. Submit compact JSON as `qualification` on `promote`. The form names the original build run. Check the report hash, exact job and artifact identities, predecessor, inventory, ledger head and preflight pin before the owner approves `registry-publish`. See [qualification and transfer](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#qualify-and-transfer).
5. Both native images and observations expire after seven days. The runner downloads them again after approval and verifies every digest. Hold on expiry or mismatch. Never replace a bound build. Schema 3 needs no offline signing. Preserve schema 2 signature requirements. Do not add cloud sessions or host-side staging jobs.

### Docker Manager evidence

Read the protected packet, source-specific policy and [Docker Manager procedure](https://github.com/wgross19/aio-fleet/blob/main/docs/docker-manager.md) at the producing controller revision before provisioning a lab. A native CPU build and a native Unraid UI test are separate facts. Keep the application head fixed while its source is reserved. Never change a bound worksheet, reuse shadow evidence or assume one release's exception covers the next.

| Packet selection | Required evidence |
| --- | --- |
| Unversioned or schema 2 `native` | Disposable nonproduction Unraid measurements. If no lab is available, report the gap. |
| Schema 2 `dind_compat` | Signed native calibration and separately signed replay under the selected rule. |
| Schema 3 `dind_verified` | Valid protected source rule, reviewed synthetic expectations, fresh monitored DinD matrix and supplements, canonical receipt and protected review. Omit signer fields. This mode requires neither a native Unraid test nor a detached replay signature. |

GBrain .893 is closed. Preserve its original rule for replay. For a new schema 3 selection verify the policy window, fresh first-attempt build and distinct first-attempt matrix and supplemental runs. Match the controller, candidate configuration and ordered layers across runs. Check pinned helper and XML inputs, the nested daemon identity, continuous independent monitoring, timestamp offsets, workload stability, lifecycle results and cleanup. Compare original jobs and private evidence before approval. Keep actual model checks separate from synthetic responses. Never attach a production socket or use a customer installation to satisfy a test.

Where present on the verified controller, use the optional schema 3 importer in `docs/qualification.md` to check original archives and produce the draft. A shadow kit only prepares fixtures. It cannot authorize a new source or establish that any test ran.

When the checked-out Fleet revision includes `qualification_preview`, use the no-reservation preview in `docs/qualification.md` for a prospective candidate. Check the complete upstream range, local controller status and wrapper changes. Unknown scope needs full coverage. Recompute after a changed base or guard. Inspect ownership markers and credential precedence on relevant upgrades, even with an unchanged schema number.

With separately authorized source binding and qualification, prefer `qualification_run` where supported. Its default is observation. Only allow dispatch for the approved main SHA and current workflow format. Retain the private working folder, reconcile uncertain requests and reuse successful first attempts. A retry needs each failed run ID. Preserve the earlier manual procedure for releases already in progress. Never infer authority from a preview, run title or review report.

If the verified Fleet revision contains `docs/qualification-sequence.md`, follow it for authorized main-branch GBrain rehearsals. Verify both scopes and all six jobs, including the current predecessors. The resulting review report cannot replace a production form. Treat the publication sequence as inactive until reviewed enrollment and actual protected workflow wiring are verified. Keep all existing environment and independent decisions.

Hold on policy drift, ambiguous selection, expired admission or a missing required case. Escalate unmodeled GUI or plugin behavior to a dedicated lab. Compatibility evidence does not establish that an individual installation was updated.

### Verify transfer and service

Inspect `promotion.immutable_tags`. Both destinations must match the exact release version, `sha-<full app commit>` and the upstream prefix preceding `-aio.` before `latest` moves. Verify all eight references, index, platforms, configuration, layers, source and release metadata. The registries cannot update atomically. A different digest already bound to any immutable tag requires review, including a wrapper-only revision sharing an upstream tag.

After the promotion claim is released, `release-smoke.yml` must use the real reservation. Its default `trial` is historical. Require anonymous digest pulls from each registry on each native platform, startup, real operations and applicable independent restore and recreation. The controller binds the verified smoke result before the release and [catalog sequence](catalog-and-support.md). The ledger records claims and intermediate results throughout the process. Confirm that `finish` advances the published version and closes the window for this release. A slow feed leaves that step pending.

## Resolve a sealed release interruption

Read the active reservation and writer first. A recorded build fixes the available bytes. A recorded distribution moves work to public smoke. A recorded smoke moves work to release metadata. A GitHub release moves work to catalog inspection. After a lost response, reconcile the remote operation before any retry. A bound listing with an open reservation needs a fresh finish check. A closed reservation needs archive confirmation only. Never dispatch from these hints alone.

Where supported by the deployed revision, use the promotion summary and scheduled delivery observation. If the primary scan predates the merge, leave the reservation open and return the exact app, reservation and catalog PR for resumption. Keep the original artifact and report pins. The observer cannot approve, write or close. Use a new authorized finish only after fresh delivery verification. Never wait on a production server or start another build to resolve catalog delay.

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
