# Public CA release readiness

The product is the installable, recoverable application delivered through Unraid Community Applications. A successful build alone establishes very little about a user's next update. Do not remove the existing production reviewer to activate automatic releases.

## Checking an update

Start with the [per-application checklist](release-readiness.md), [historical field sets](saved-templates.md) and [active channel policy](../production.json). Check the exact previously shipped digests, including the November 29 manual images. A tested source build cannot be substituted for the digest promoted to users.

The [catalog](https://github.com/wgross19/awesome-unraid) and primary feed can still carry earlier v2 XML while a source change is under review. Do not publish a path, optional password, diagnostic command or backup control ahead of compatible images. Verify both a clean install and an update retaining saved settings.

## What runs today

The [protected controller runbook](production.md) describes the sealed route. It needs explicit enrollment and live approvals. The legacy publisher has separate jobs and credentials. A hold stops both routes from publishing the affected application.

- The [stable checkpoint](../.github/workflows/stable-checkpoint.yml) resolves release metadata. The [daily window](daily-release-preview.md) closes at midnight Eastern. A checkpoint records an observation. It does not replace the release ledger.
- The [control plane](../.github/workflows/control-plane.yml) checks app pull requests through the existing GitHub App. Trusted changes on Fleet main to the workflow or validation policy can also pick up unseen PRs. This event ignores main-branch app commits, existing check runs and all publishing jobs.
- The [catalog report](https://github.com/wgross19/awesome-unraid/actions/workflows/reliability.yml) distinguishes an attempted candidate, a verified release, the served CA fields and change notes in linked XML. A missing receipt stays unverified.
- Review the [historical image observations](https://github.com/wgross19/awesome-unraid/blob/main/docs/image-observations.md). The prior GBrain arm64 release and Honcho offline startup failures need a documented, tested recovery route. Keep old saved settings unchanged during replay. A boot that needs a new variable fails the compatibility gate.

## Evidence and limits

| Exercise                                               | What it verifies                                                                        | What still requires a real candidate                                                         |
| ------------------------------------------------------ | --------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| [Credentials and diagnostics](../infra/runtime/aio.rs) | Profile-specific output, local listener and mount checks, fixed diagnostic fields       | Provider auth, integration requests and user storage continuity                              |
| [Recovery](../infra/runtime/recovery-test.sh)          | PostgreSQL 17 restore, recovered Redis data and files, independent writes after restart | Populated app API, all supported saved templates, interrupted migration                      |
| [Distribution](../tests/test_promotion.py)             | Exact OCI manifest copy, rejected conflicts and restart after one registry moves        | Production lock, scope and provenance verification, destination pulls and service probes     |
| [Release decision](../src/aio_fleet/public_release.py) | Reject missing or inconsistent observations                                             | A trusted collector must supply facts. A JSON flag from an app never authorizes publication. |

## Cutover order

1. Freeze a candidate per app and local day with the verified stable floor, upstream commit, dependency pins and both previous releases. Reject a moved or withdrawn tag. Keep the last successful watermark until the transaction closes.
2. Produce signed, allowlisted source and release changes. Validate the exact bot, base, head and Fleet check issuer. Revalidate the resulting merge SHA.
3. Build each native platform once in isolation. Bind SBOM, provenance, tests, resources and upgrade receipts to those digests. Require real service operations, retention of existing credentials, supported historical XML and populated backup recovery. Qualify each application independently.
4. Reconcile outstanding protected publisher requests before enabling a mutually exclusive publishing path. Never approve an old run to clear a queue. Preserve existing protection for unrelated changes and keep registry credentials out of app code.
5. With a per-channel lock, copy both versioned manifests before moving either stable tag. Re-read both registries after any ambiguous failure. Resume a partial update using the same digests. Never rebuild to reconcile delayed metadata.
6. Verify public pulls, release notes, merged catalog content and the independent CA listing. Keep catalog propagation pending until verified. A late morning deadline cannot waive a failed gate.

## Recovery of a partially published release

The [release ledger](../src/aio_fleet/release_ledger.py) uses a separate
fast-forward Git ref for each app. The [rehearsal](../.github/workflows/promotion-rehearsal.yml)
uses a disposable Git remote and two loopback registries. It simulates loss of
the first stable write acknowledgement and recreates both adapters. The
ledger records the source plan, public floor, immutable image identities,
previous registry state and the tags read back successfully. A new candidate
cannot replace an unfinished transaction, even on a later day.

The protected controller can seed
each cursor from independently verified publication history, hold a single
writer lock through distribution, and collect fresh evidence at each step.
A branch update alone cannot lock an external registry. A failed or delayed
CA check leaves the release open and the prior completed window intact.
Do not use the shadow journal as the production cursor.

## November 29 manual releases

The [FastCRW v0.49.3 job](https://github.com/wgross19/aio-fleet/actions/runs/46276840237/job/141392061848)
and [GBrain v0.60.784.0 job](https://github.com/wgross19/aio-fleet/actions/runs/46276837926/job/141393328540)
published images newer than the last formal AIO releases. On December 15
both registries served each manual build under its full source SHA tag and
`latest`. See [index and platform pins](legacy-channels.json). Honcho's
`latest` still matched v3.3.0-aio.2. Its attempted v3.7.0 source tag
`sha-cefdf9449cc718203ce1978d6c8044d70b2d8591` was absent on both registries.
Do not invent a release or backfill that tag from a rebuild.

The read-only PR inventory verifies both historical versions and both live
registries, including the two additional pinned SHA tags. A successful
inventory proves the observed bytes match. It cannot authorize a release.
Include the additional images as upgrade sources and preserve their actual
digests as rollback references. Test data recovery separately. Do not
redirect latest to the older versioned tags.

Manual dispatch and the default CLI retain strict comparison of latest
against the newest formal release. Expect a hold until the release histories
align. A new formal release invalidates the corresponding legacy record and
requires updated evidence. Never treat an old inventory as a production lock.

## Verify an open source proposal

From a trusted Fleet checkout, supply a frozen journal from the trusted
collector. For example, for the December 14 Eastern snapshot, run
`python -m aio_fleet.source_evidence fastcrw-aio 81 journal.json`.
Do not accept the journal or verification result from an app checkout.
The read-only collector requires a single signed Fleet bot commit on current
main, the exact two frozen pins, unchanged remaining Git tree and a passing
Fleet App check bound to the same head. It re-reads the PR and base.
This snapshot cannot authorize a merge. Repeat under a lock, reconfirm the
upstream pin and release window, then verify the merge result independently.

## Check the actual merge

The public release evaluator requires evidence for both the source and
release merges. Use `source_evidence.verify_merge` on the trusted observation
of each PR immediately after its merge, while holding the release lock. The
release PR must start from the source merge. The collector checks the PR
identity, exact tree, signature, base and parents, then reads main again
after verifying the original PR check and a separate push check. Both checks
must match the Fleet App and the corresponding event's current policy ID.

A missing push check holds the transaction. Keep the frozen proposal for a
retry. A changed tree, base, PR check or main head needs fresh review.
A successful check on the pre-merge commit cannot replace a push check.
This read-only helper does not generate or validate a release diff, provide
independent evidence storage, take the lock or perform any write.

## Existing protected publishers

Manual and poll publication share `aio-fleet-publish-<repo>` across revisions
and component selections. The entire publish job holds the group. Validation
continues in parallel. Both paths still require environment approval and
recheck the app checkout against the live main SHA after waiting. Approval
does not make a superseded commit eligible.

GitHub's [concurrency queue](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
can retain up to 100 pending jobs with `queue: max`. A newer request should
not replace a pending review under normal load. Duplicate suppression runs
separately. Monitor the queue for superseded work and do not rely on order.

The [queue rehearsal](../.github/workflows/publish-queue-rehearsal.yml)
uses an isolated per-run group without registry permissions. Verify that all
three jobs finish and their execution intervals do not overlap. The pinned
actionlint parser predates the queue key. CI excludes only its unknown-key
diagnostic for that key in concurrency sections. The workflow tests check
queue values and reject cancellation on a multi-entry queue.

This serializes these two Fleet jobs only. It cannot fence old workflow
revisions, another repository or a direct credential holder. The production
controller still needs exclusive credentials and a durable channel lock.

## Check published image statements

With the catalog checkout used by the channel audit workflow, run
`python -m aio_fleet.channel_audit --inventory --statements`. This reads
the pinned historical indexes and the attached BuildKit statements on
both registries. It verifies descriptor sizes and hashes, platform
subjects, SPDX package presence, SLSA provenance, the claimed Fleet
builder and the source commit against the GitHub release and tag.
For manual builds it also checks the recorded publishing run ID.
Only summary fields and digests are reported.

Treat these as historical observations. Matching unsigned statements
cannot prove who produced an artifact or that the software inventory is
complete. Require an independently trusted build receipt and test the
same immutable platform image before any future promotion.

## Waiting for publisher review

The app publishers check Fleet main after checkout, before registry login and
before the publish action. The action separately checks the app checkout
against app main. The private identity check verifies Fleet main before
using the replacement credentials. If the reviewed revision is stale or
cannot be confirmed, validate a new run on current main. Existing workflow
runs retain their original code. These checks cannot lock the branch or
prevent concurrent writes during a transfer.

## Staging a replacement Docker Hub publisher

Keep the existing personal Docker ID `dub19`. Use an expiring, dedicated
**Repo Read & Write** PAT without Delete or Cloud Sandboxes access. The
[Docker PAT](https://docs.docker.com/security/access-tokens/reference/)
can push to any managed repository. A restricted exchange protects the
transfer path only. Treat compromise of the original token as account-wide
repository exposure. Verify its scope and expiry in the owner interface.

1. Create the private repository `dub19/aio-fleet-rehearsal`. Do not use
   a public repository for testing. No collaborator invitation is needed.
2. Put `FLEET_DOCKERHUB_USERNAME` (dub19) and `FLEET_DOCKERHUB_TOKEN`
   only in the protected `registry-publish` environment. Check for name
   collisions at repository scope before review. Keep secrets out of chat,
   logs, artifacts and application jobs.
3. On current main dispatch [Verify replacement publisher](../.github/workflows/publisher-probe.yml)
   in private mode. Review only that job. The probe checks the account and
   private repository, requests one short-lived pull/push grant from Docker's
   TLS endpoint and checks its claims. The registry verifies the signature.
   One random non-executable probe tag is retained. Compare the downloaded
   config, layer and manifest bytes. Repeat the privacy check.
4. Separately review grants mode. It requests one temporary grant per
   approved public target and inspects the replies without writing to a public
   registry. Owner-level repository metadata is expected. Neither mode
   proves the parent PAT lacks delete rights or verifies the PAT expiry.
5. Application targets are `dub19/fastcrw-aio`, `dub19/honcho-aio` and
   `dub19/gbrain-aio`, paired with the corresponding `ghcr.io/wgross19`
   repositories. The separate base job has the fixed `aio-base` target.
   Keep cleanup credentials separate. Require isolated app builds and
   tested immutable transfers before switching writers. Verify rollback
   readiness and other consumers before separately revoking old credentials.

The probe cannot authorize a release. Legacy app publishers still use their
original credentials. A successful check does not validate GHCR access.

## Shared base overlay

The [base workflow](../.github/workflows/aio-base.yml) builds a multi-platform
OCI archive on an unprivileged job. A second job uses the same archive to
rehearse a two-registry transfer and an idempotent retry on loopback.
On a main push or manual run, the rehearsal job then checks the current
main revision, the same archive, both public predecessors and any existing
version tags without a registry login. The writer requests deployment
approval only after that step succeeds. A failed or skipped check keeps
the writer closed. Pull requests use only the loopback registries.

After approval the writer repeats the preflight before login. This catches
changes while review was pending. Only the protected job uses the dedicated
`FLEET_DOCKERHUB_USERNAME` and `FLEET_DOCKERHUB_TOKEN` pair. It requires
the `dub19` identity and has no fallback to the legacy publishing token.
Keep this pair in `registry-publish` only. Check placement with
`python -P -m aio_fleet.release_setup inspect` from the trusted checkout
with `PYTHONPATH=src` before approving the job.

The writer verifies the archive SHA-256, index,
architectures and attached manifest references before copying the tested
bytes without rebuilding. Docker Hub uses
`dub19/aio-base` and GHCR uses `ghcr.io/wgross19/aio-base`.

Editing the workflow or [base guide](../infra/aio-base/README.md) triggers a PR rehearsal. A main push changing only that guide and files outside `infra/aio-base/` does not request publication. Any other changed file inside `infra/aio-base/` still requests the protected workflow, even when the README also changes. Manual dispatches retain the same gates.
Check both destinations before approving. Use the manual
[read observation](../.github/workflows/registry-readiness.yml) from current
Fleet main. The job compares anonymous pulls from Docker Hub and GHCR with
Fleet's read-only GHCR pull of each public index. `hold` means keep the
channel closed. Inspect the rows even when the observation job succeeds.
Missing metadata can reflect limited visibility. The job cannot prove write
access, distinguish all denial cases or authorize enrollment.

Before login and again before each copy, the writer requires both previous
version tags to match the reviewed SHA-256 in
[base_transfer.py](../src/aio_fleet/base_transfer.py). Each latest must
still reference that image or the exact tested replacement. A partially
moved latest requires both replacement version tags to be intact. Never
initialize a missing package in this workflow. Stop for separate review if
the previous image is missing, private or differs, or if a version already
holds different bytes. Review the new overlay version and consumer pins
together. Update both baseline constants in a subsequent PR after a
successful publication. Rehearsal does not grant production access. Archive retention is one
day, so an expired transfer needs a fresh reviewed build. Rerun all jobs
together. The current publisher credentials remain unchanged until cutover.

### Recover the original base

The [historical workflow](https://github.com/wgross19/aio-fleet/blob/f58aa3a3a82f1a5b17ee88ed3d6b6ffafa894f70/.github/workflows/aio-base.yml)
used the Docker Hub namespace on GHCR. [The run](https://github.com/wgross19/aio-fleet/actions/runs/32688981673)
failed during a GHCR push. Keep that failure in the record even though
Docker Hub serves the complete overlay. The image is a build stage only.
Its existing consumer pin identifies the authoritative bytes for recovery.

The [recovery workflow](../.github/workflows/base-recovery.yml) has read-only
repository access. It pulls the exact digest anonymously, validates native
images and attached SPDX and SLSA statements, and packages all 14 objects
in a reproducible OCI archive. It restores each image into two empty
loopback registries, repeats the transfer and compares every returned object.
Verify a downloaded copy offline from a trusted checkout.

```sh
PYTHONPATH=src python -P -m aio_fleet.base_recovery inspect "$ARCHIVE"
```

Require SHA-256 `180b7f1d8fde704fb0a7d684e5a913dce2ad8a70267dfcf8ce01905a9149dc37`
for the 5,376,000-byte archive. The index identity is
`sha256:203e643ac3360e7c0930aa007fcaa0780d69cb068b5ce1bfe55bf1dfa4f36126`.
Keep the report alongside the archive. A rebuild from the same source
does not establish byte identity. This trial neither enrolls a new package
nor changes visibility, tags or production permissions.

Use the [private recovery procedure](base-enrollment.md) only for the
verified partial GHCR package. It requires an owner inventory, the original
untagged AMD64 manifest, all nine existing blobs and separate deployment
approvals for the version and stable tags. It cannot create a package or
change visibility.

## Isolated application rehearsal

Public-image tests start with an empty Docker and Skopeo configuration in
a private runner directory. The [shared setup](../.github/scripts/public-container-reads.sh)
runs from the Fleet checkout. Jobs with only an app or a sparse checkout
use the same inline commands. Keep publishing tokens out of those jobs.
If anonymous reads fail, check the affected registry and wait for service
recovery before a fresh qualification. Preserve the original failed run.

[Native archive rehearsal](../.github/workflows/candidate-rehearsal.yml)
uses the same pinned app revisions as the historical upgrade exercises.
Each builder has read-only repository access, no registry login and no
checkout of the deployment controller. A separate native runner imports a
one-day archive into loopback, checks platform and statement subjects,
matches the claimed source and build run, then pulls by platform digest.
It requires the Docker image ID to match the manifest config digest before
running the existing upgrade and recovery workload. Successful jobs keep
a small observation for 30 days. Rerun the whole workflow after an expired
artifact or a change of attempt.

The archive and checksum travel together. They detect accidental changes,
not a dishonest builder. The observations still require independent
verification and durable storage. These fixtures confer no release
authority. No application or registry credentials are supplied.

The [Honcho exercise](../infra/runtime/honcho-history.py) keeps full release
tags with each native manifest digest. It tests `v3.1.0-aio.1` and both
`v3.3.0` releases on AMD64 and ARM64. On ARM64 the two `aio.1` images
package x86_64 startup binaries. The test requires a failed start with
the expected executable-format error. It uses data from `v3.3.0-aio.2`
and records recovery separately. A generic timeout or a different error
fails the exercise. Check the original message and a new write again after
recreating the candidate on the same volumes.

The history check pulls each pinned native manifest once per runner. If the
Docker Hub pull fails, the check can use the same digest from the public
GHCR copy. It records the source, verifies the local platform and digest,
and runs without further pulls. A wrong platform, digest verification error
or missing copy on both registries stops the check. This fallback tests the
historical application. Publication still requires both registry readbacks.

## Offline comparison of native rehearsal artifacts

Use a trusted Fleet checkout with the pinned fixture revisions. Obtain both
original ZIP files and their SHA-256 digests from the same successful
candidate rehearsal run and attempt. GitHub's test merge SHA is the revision
recorded by the qualification job for a pull request. Verify its parents and
tree separately. A PR branch head can have the same tree and a different SHA.

```bash
python -m aio_fleet.archive_audit build.zip observation.zip \
  --build-digest "$BUILD_ZIP_DIGEST" --report-digest "$REPORT_ZIP_DIGEST" \
  --app "$APP" --arch "$ARCH" --run "$RUN_ID" --attempt "$ATTEMPT" \
  --revision "$TESTED_FLEET_SHA"
```

Supply `sha256:` prefixes on the ZIP digests. The verifier checks the archive
checksum, the OCI index, each referenced object and the statement subjects,
then compares the resulting metadata with the qualification report. It uses
temporary storage for one uncompressed archive. It never runs an image or
extracts a named file from the archive. Independently compare its output
with the build digest, runtime config and successful recovery job.
The comparison cannot verify a compromised producer, replace signed
evidence storage or authorize a deployment.

## Rehearsing transfer of the qualified applications

After every native qualification job succeeds, a fresh runner for each app
downloads its archives and observations from the same run and attempt. It
checks the expected platform set, object hashes, source, statements, runtime
configuration and receipt. It assembles one OCI index with the original
image and attestation descriptors. Assembly creates a new index digest.
The platform manifests, layers and statements retain their original digests.

The runner copies the index to one loopback registry and stops before the
second. A fresh pass reads both tags, refuses conflicts, writes only the
missing destination, then pulls by digest from both and hashes the returned
objects. A 30-day transfer report links the combined index to the native
receipts. No app image is built or run in this job. The workflow has no
registry login, package write access, production destination or release
authority. The pinned fixtures and their reports still require independent
review. Live promotion requires trusted receipts and a single writer.

## Rechecking retained rehearsal evidence

The [report digests](transfer-rehearsal.json) record the
[loopback run](https://github.com/wgross19/aio-fleet/actions/runs/49675964056).
The two SHA-256 values identify exact report bytes. Before recording them,
the operator checked all 13 artifact IDs, sizes and digests plus 14 job
IDs and outcomes against GitHub. The checksums were collected after the
exercise. Their purpose is to detect changes to that retained copy.

Read the digest file from the reviewed Fleet commit, separately from the
archive being checked. Use the run, attempt, head and revision from that
file with `python -m aio_fleet.transfer_audit --help`. Supply the two
original JSON reports and keep the five referenced evidence ZIPs beside
the first report. Require an exact match to all three output indexes.

The compact evidence omits the runtime layers. It cannot recreate an image,
authorize a release, or prove that another build is equivalent. Production
still needs a trusted evidence collector and retention of all artifacts
needed for a digest-only transfer, with a separate writer lock.

## Retaining a qualified image for transfer

The protected controller uses the transfer library after enrollment. It accepts
a verified local OCI layout. It has no build command. The protected controller
must independently attest the source, test results, approved index and registry
ownership before it can use that library. No app check may approve itself.

1. Collect the exact tested index and every referenced blob. Use
   `sealed_transfer.retain` with an `EvidenceStore` and an independently
   verified index digest. Store the original build and qualification reports as
   well. Verify their external digests while streaming. Replicate the evidence
   to a separately protected backup before an expiring artifact disappears.
2. Verify a restore using `sealed_transfer.recover`. It reconstructs a private
   layout from the index, checks the size and hash of every referenced blob,
   checks platform identity and the BuildKit statements, and compares the
   source revision and build run. Statement consistency alone cannot authenticate
   the collector. Keep the approval pin outside the store.
3. Use the existing Git ledger reservation. Write a canonical JSON receipt with
   `EvidenceStore.receipt`. Bind the returned digest and size exactly once under
   `<scope>-<app>-<reservation>`. Keep the following fields in the receipt.

| Field          | Meaning                                                                                   |
| -------------- | ----------------------------------------------------------------------------------------- |
| scope          | Either rehearsal or production. Each uses separate bindings and destinations.             |
| repo           | Exact enrolled GitHub repository including owner                                          |
| reservation    | Existing ledger claim ID                                                                  |
| qualification  | Independently collected release policy inputs before staging, with platform test receipts |
| build_run      | String ID of the verified Fleet build                                                     |
| index and size | SHA-256 and byte length of the exact approved OCI index                                   |
| previous       | Last good index digests under dockerhub and ghcr                                          |

4. Supply the independently approved receipt pin to `sealed_transfer.distribute`.
   Its default is a loopback rehearsal. The authority callback receives the
   app, reservation and pin and must freshly check the approved release, current
   main, reviewer gate and exclusive writer authority. Return true only while
   each still holds. Never supply an unconditional approval in production.
5. Use one private 0700 lock directory per controller shared by all participants,
   with a common UID and working POSIX locks. Both registries and every tag of
   one app share a lock. Keep the directory and files in place. Separate hosted
   runners with their own disks cannot provide mutual exclusion. Stop competing
   jobs and out-of-band writers first. Supervise the copy subprocesses so a
   crashed controller cannot leave a detached writer.
6. The adapter reads by digest and compares every recovered object before it
   accepts the destination. A timeout requires fresh observation under the same
   binding. A different image, version conflict, missing proof or lost authority
   stops progress. The call leaves the ledger open for independent public smoke,
   release and catalog verification.

The evidence API never overwrites a binding. Its private POSIX directory uses
create-only links and filesystem sync. Administrators can still modify storage.
Use a separate retention policy and backups. Protect the ledger from force pushes
and deletion independently. Only the protected promotion job can invoke
the production adapter with registry credentials.

## Shared channel ownership and registry transport

Hosted runners have separate disks. The controller adds a durable [owner
record](../src/aio_fleet/release_owner.py) to the per-app Git ledger, with a
unique nonce, run ID, attempt and reviewed Fleet SHA. A normal fast-forward
push arbitrates simultaneous claims. A second worker must see a clean handoff
before it can publish. A change to the remote tip invalidates the holder.
Protect this ref against deletion, rewinding and unrelated writes before use.

Only a successful exit clears the owner. A crash or ambiguous response leaves
the channel occupied. Stop competing clients, check both registries and inspect
the last ledger commit. A recovery dispatch must explicitly name that commit.
It must independently confirm that the old hosted dispatch ended and wait at
least 15 minutes after the recorded update for short-lived grants to expire.
The delay alone never grants control. A failed request to GitHub leaves the
owner in place. Recovery preserves the reservation, source, build and evidence.
Do not recover by deleting a branch or replacing the image.

The [OCI client](../src/aio_fleet/registry_transport.py) runs synchronously
without a Docker daemon, login file, app checkout or child copy process. It
requests repository-specific grants from the two fixed issuers. It streams
verified local objects, checks the destination bytes by digest, and rejects
unknown upload locations. Signed blob redirects receive no authorization.
It stages the package version, full source SHA and upstream alias on both
destinations before moving either latest tag. Existing mismatched tags stop
the transfer. It verifies all eight tag observations and rechecks the
entire graph on each updated stable destination. The reviewer and separation
of credentials remain necessary. A Git record cannot exclude a second client
holding an independent registry token.

The local [registry tests](../.github/workflows/promotion-rehearsal.yml)
exercise the older copy routine and the new HTTP transport. The HTTP test
loses the response on write seven, reopens the Git ledger, takes the explicit
recovery path and proves a third pass causes no additional writes. The test
uses no registry credentials or public targets.
