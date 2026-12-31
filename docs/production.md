# Protected application publishing

The [controller](../.github/workflows/production-publish.yml) starts in read-only
`status` mode. It has no schedule. Inspect [policy](../production.json) for the
active route of each application. The new jobs cannot write
until the release policy, live protections, independent evidence and owner
approval agree. Keep that gate during qualification.

## Scope of the controller

Read the [application checklist](release-readiness.md) and inspect [the current routes](../production.json). Only `sealed` uses this promotion sequence. A `legacy` entry leaves the existing protected path in place. A `hold` prevents publication while validation continues. Status and trial results do not certify a public update.

Fleet keeps candidates and native observations in GitHub Actions for seven days.
The owner reviews measurements and artifact identities before promotion. After
closure the existing hourly [SeaweedFS job](unraid-archive.md) backs up the
last three published releases per app, including the current release. There
is no independent pre-publication backup. No hosted runner needs archive
access, AWS credentials or offline signing keys.

## Prepare and inspect GitHub controls

Use a private GitHub App dedicated to fast-forward ledger updates. Limit
the installation to Fleet, with Contents write, mandatory metadata read,
no webhook, no workflow administration and no access to the application
or catalog repositories. Verify the installation selection in GitHub. The
controller requests a single-repository token and checks its permissions.

From a trusted Fleet checkout, generate three proposed JSON files in a
new private directory. Use the numeric App ID, not its installation ID.

```sh
PYTHONPATH=src python -P -m aio_fleet.release_setup plan "$LEDGER_APP_ID" "$NEW_DIRECTORY"
```

The environment file proposes the release-control reviewer gate. The
two [ruleset](https://docs.github.com/en/rest/repos/rules) files restrict
creation and updates of the three named ledger branches to the dedicated
App. The history ruleset forbids force pushes and deletion with no bypass.
Keep the existing registry environment and main rules unchanged. The
command only writes files locally. Review the proposed changes and IDs
before any live setup.

Use an authenticated owner's GitHub CLI on a trusted computer for the
following GET-only inspection. Do this before each cutover, after settings
changes and when reviewing a recovery. Keep the administrator identity
off hosted jobs.

```sh
PYTHONPATH=src python -P -m aio_fleet.release_setup inspect
```

The inspection checks the repository and every environment for legacy
Docker Hub username, publication, deletion and general token names.
[An environment secret can override a repository secret](https://docs.github.com/en/actions/reference/security/secrets).
Treat `legacy-docker-credentials-still-present` as a cutover blocker.
Check the protected overlay, manual and scheduled writers, and any external
clients before removing credentials. A name inventory cannot establish
token scope or rule out copies under other names. Never copy the dedicated
publishing token to a legacy job.

Check `pending_legacy_publishers` before switching any route. A positive
count blocks that channel. A null report means the controller could not
establish which jobs can still publish. Repeat the inspection after the
queue settles. The status of a legacy channel may still be inspected.
A sealed operation stops if the queue cannot be verified.

Review every entry in `configuration_findings`. The command verifies
the checked-out policy against Fleet main, effective checks and issuers,
immutable OIDC subject format, environment gates and credential names. It
requires complete bypass lists, which GitHub hides from read-only workflow
tokens. It never reads secret values. Missing settings can be listed even
when the command succeeds. With a sealed
channel the command exits unsuccessfully on unresolved credential placement,
missing protected environments, or pending or unverifiable legacy writers.
The runtime also checks the ledger rules and any visible bypasses. Use the
owner inspection to verify the full lists before activation and after changes.
An empty list alone cannot authorize a release.
The published-image recovery check, installer access, catalog validation, package permissions,
independent qualification and owner approvals remain separate checks.

## Prepare one application

1. Dispatch `inventory` on current Fleet main. Review all public digests,
   previous releases, the additional manually shipped versions and the
   activation hash. The first selection includes the prior shipment day
   to capture upgrades published later that day. Keep the reviewed hash.
2. Verify the hourly [SeaweedFS archive](unraid-archive.md) is healthy and
   confirm restoration of a retained image. Keep archive credentials and
   encryption material on Unraid. Reject obsolete archive secrets in Fleet.
3. Protect `release-control` and the existing `registry-publish`. Each needs the
   owner as sole required reviewer, self-approval allowed, protected branches
   only and administrator bypass disabled. Reserve a new GitHub App with
   Contents write on Fleet only. Restrict creation and updates of
   `factory-release-<app>` to this App. A second rule prevents force pushes
   and deletion even by that App. Keep main protected independently. The
   ref contains only `release.json`. Never run a workflow from it.
4. Store that App's key as `FLEET_LEDGER_PRIVATE_KEY` in release-control and
   registry-publish only. Use the existing Fleet editor App for application
   PRs. The registry job receives neither editor key nor app checkout.
   Confirm GHCR package access and the dedicated environment credentials
   `FLEET_DOCKERHUB_USERNAME` and `FLEET_DOCKERHUB_TOKEN` for dub19.
   Eliminate competing clients and retire redundant credentials through a
   separately reviewed change. Repository-scoped fallback is prohibited.
5. In a reviewed policy change set one route to `hold`. Wait for prior
   registry writers, including pending approvals, to drain. Inspect outstanding
   upstream PRs and source changes. A hold disables legacy publication and
   automatic upstream proposals for that channel. Full validation continues.
   Run maintenance with an up-to-date editable Fleet checkout. Direct CLI
   publication (including `--force`), legacy release and catalog PR writes,
   and Docker Hub cleanup also honor the cutover. The installed control-plane
   worker reads its policy from the matching Fleet main commit. Live cleanup
   of managed images is restricted to alpha tags even on the legacy route.
   Older checkouts and independent registry clients are outside this guard.
   Remove their write access before enabling a replacement channel.
6. Review a second change setting that route to `sealed` with `activation`
   from the inventory. Retain the reviewed `storage` settings. Set `controller`
   to numeric `app`, `installation`, `environment`, `ledger_rule` and `history_rule`
   IDs. Use the release-control environment ID. Only after
   reviewing the whole policy and qualifying the live infrastructure,
   set `FLEET_ACTIVE_POLICY` to the SHA-256 of the canonical policy.
   Obtain it with the following command from the trusted Fleet checkout.

```bash
PYTHONPATH=src python -P -c 'from aio_fleet.release_build import policy,transaction; print(transaction(policy()))'
```

The status operation prints only the public channel summary. Verify the read-only
report before requesting a protected operation. A GitHub reviewer must inspect
the operation, inputs, exact ledger head and preflight pin. A changed plan,
issuer, runtime policy or ledger head invalidates the dispatch. Each operation
uses a fresh run from Fleet main, attempt one.

## Select and prepare

| Operation       | Required selectors beyond the app | Result                                                                      |
| --------------- | --------------------------------- | --------------------------------------------------------------------------- |
| `bootstrap`     | None                              | Seed a missing ledger from the reviewed public state                        |
| `reserve`       | None                              | Reserve the highest eligible stable version or record a proven empty window |
| `source-pr`     | Reservation                       | Open or verify the exact bot-signed source pair                             |
| `merge-source`  | Reservation and source PR         | Squash the verified PR head                                                 |
| `release-pr`    | Reservation and source PR         | Verify the source push, then propose cumulative release files               |
| `merge-release` | Reservation and both PR numbers   | Squash only the approved release head                                       |
| `bind-source`   | Reservation and both PR numbers   | Verify all four independent checks and both resulting trees                 |
| `retire`        | Reservation only                  | [Retire an unpublished source](#retire-an-unpublished-source) after review  |

Use the full reservation key from the ledger. Leave unused fields empty. Wait
for each Fleet pull request or push check before requesting its dependent step.
The first eligible selection is at 00:37 Eastern for the window ending at
midnight. A late retry uses the same reservation. A manual approval can
delay the availability target. Never waive checks to catch up.

## Choose release platforms

Fleet targets `linux/amd64` by default for new application releases. Read [fleet.yml](../fleet.yml) at the exact Fleet revision that owns the run. GBrain and Honcho retain their dual-platform schema-v1 app manifests. Their `supported_platforms` field keeps those contracts reproducible without editing signed app sources. Only Fleet's effective `publish_platforms` selects builds, transfer artifacts, native qualification and smoke jobs. FastCRW remains AMD64-only. The shared base overlay has a separate pinned two-platform recovery contract.

- **For ARM64 operators**, pin a tested immutable version or index digest before `latest` changes. Keep its matching data backup. An AMD64-only index has no ARM64 child. An unchanged running container does not guarantee that an update or recreation will work. Honcho's ARM64 `v3.3.0-aio.2` is the recovery seed. Avoid the broken ARM64 `v3.3.0-aio.1`. For GBrain a manual release followed its last formal tag. Inspect the [pinned manual index](legacy-channels.json) and verify the running digest before changing a tag.
- **For maintainers**, compare both registries with the protected origin. Preserve all previously published version and commit tags, indexes, children and statements. Only a separately approved promotion may advance a floating tag. Avoid tag pruning and never splice an old ARM64 child into a newer AMD64 release. Three local release backups are a rolling window. They cannot replace permanent public version pins.
- **For a new build**, require one first-attempt native build and qualification pair per selected CPU. Each pair supplies a candidate ZIP and an observation ZIP. For AMD64, require both prior AMD64 upgrades and rollbacks and any pinned manual predecessor. The form binds the entire original history, including earlier ARM64 digests. Recovery must replay every object in the previous index. Missing layers or extra candidate platforms block promotion.
- **For a source-only reservation**, confirm the exact ledger key, source, four checks, catalog, policy and original channel still match. Require an idle writer, no image, no records beyond source, and no verified writes. Use a fresh build and fresh evidence under the new Fleet revision. Never replace a bound image or reuse an earlier packet. Use the original reviewed Fleet revision when replaying historical trial reports.
- **For an ARM64 opt-in**, review the app's dependencies and add `publish_platforms: linux/amd64,linux/arm64` only to the selected app. Keep the global default on AMD64. Export and compare the app contract, run both native suites and verify both artifact pairs, real upgrades, recovery, workloads and both registries per CPU. If a predecessor lacks a compatible ARM64 image, stop for a reviewed enrollment and migration plan. Never count empty upgrade results. When retiring a platform, record the full original platform set for each affected predecessor in [channel audit](../src/aio_fleet/channel_audit.py) and test the mixed history.

## Qualify and transfer

See [qualification and recovery](qualification.md) for the scope matrix, optional schema 3 importer, review summary and read-only delivery observation. GBrain .893 has closed. Its following transition requirements describe retained proof only.

Dispatch [native qualification](../.github/workflows/qualified-build.yml) with
the app and reservation. Download that successful run into a new private
directory. Use the trusted checkout, its runtime dependencies and a read-only
GitHub identity. Use absolute paths with no links or parent traversal.

```bash
export PYTHONPATH=src
python -P -m aio_fleet.qualification_packet "$APP" "$BUILD" "$RESERVATION" "$PACKET"
```

The command outputs the candidate index, native manifest and runtime
configuration digests. It also reconstructs `candidate/` from the verified
build bytes. Compare the OCI index with `form.json` independently.

```sh
set -euo pipefail
skopeo inspect --raw "oci:$PACKET/candidate:sealed" | sha256sum
```

Use a fresh isolated test host for each supported architecture. Verify its
runtime image ID against the configuration digest for that platform. Keep
the layout, original ZIPs under `evidence/`, form and output together until
the new published backup has been verified. Never load the prior build into a user's container.
If collection stops, discard the incomplete packet and use a new directory.

Follow the [Docker Manager procedure](docker-manager.md) selected by the packet.
An unversioned form requires native measurements. GBrain schema 2 compatibility
requires native calibration. Schema 3 `dind_verified` permits isolated DinD
without native calibration for an explicitly reviewed source. The
[.893 transition](docker-manager.md#verified-dind-for-the-reserved-893-source)
requires the exact source-only reservation, a fresh protected build within
the policy window, both monitored trials and review of the complete report
against the original evidence. Schema 3 uses a canonical digest and protected
`registry-publish` review without a separate replay signer. Rehearsal runs grant
no release authority. Never add a mode to an existing packet.

Exercise the exact images using disposable data and the historical templates.
Record real measurements and independent evidence hashes in a copy of
`form.json`. Never put secrets, database content or private diagnostic details
in this form. Review the candidate digests, signed source, field results and
recovery observations before requesting owner approval.

Use the literal value `passed` only for checks that actually passed.
For each receipt use the SHA-256 of the independent evidence, prefixed
with `sha256:`. Retain private supporting records separately. Enter
`measured_at` with an explicit time zone after the build finishes. Start promotion
within 72 hours of that observation and before build artifacts expire.
Use integer workload counters, at least two concurrent requests, nonzero
records and peak usage, and zero errors. A passing small synthetic trial
cannot substitute for representative measurements.

The [historical baseline workflow](../.github/workflows/baselines.yml) samples active CPUs for diagnostics. Its warning-only observations cannot replace complete historical pins or native qualification. Keep the original catalog inventory for prior ARM64 images.

### Honcho ARM64 recovery evidence

Follow this procedure only for an ARM64 target when the generated form requests it. An AMD64-only release still requires both AMD64 predecessor tests.

The [native history test](../infra/runtime/honcho-history.py) checks the
ARM64 manifest of `v3.3.0-aio.1` for an executable format failure. Its s6
binary targets x86-64. This image cannot create a working installation or
serve as a rollback target. The [form generator](../src/aio_fleet/field_evidence.py)
recognizes only the reviewed ARM64 digests for that image and the working
`v3.3.0-aio.2` seed, in that published sequence. It creates a separate
`platforms["linux/arm64"].recovery` record. Never add a recovery record to
a form that lacks one.

1. On native ARM64 start the pinned seed with disposable PostgreSQL, Redis
   and Honcho storage. Write and read a message, record its ID, stop cleanly
   and retain an independent copy of all data, settings and credentials.
2. On a working copy reproduce the failed start with the exact `failed_image`.
   Require a nonzero exit and the specific `exec format error` in the container
   logs. Record the numeric container exit code in `failure.exit_code` and
   that literal text in `failure.reason`. Stop on any other result, including
   a timeout or registry error.
3. Start the exact candidate on that copy. Verify the prior message, write
   a new one and read both after recreation. Record `read_previous`,
   `write_new` and `read_after_recreation` under `candidate`.
4. Restore the independent pre-upgrade backup into separate empty storage.
   Run the pinned seed, repeat the three checks there and record them under
   `restore` along with `independent_backup`. Keep the candidate data separate.

Record a distinct SHA-256 receipt in each of `failure`, `candidate` and
`restore`. Retain evidence identifying the exact images, platform,
timestamps and observations privately. The direct ARM64 upgrade and rollback
from `v3.3.0-aio.2` need their own receipt. Both AMD64 predecessors still
require direct upgrade and rollback. The saved-template, Docker Manager,
stateful and workload checks remain mandatory.

### GBrain assisted PostgreSQL migration

This exception applies only to the reserved v0.60.881.0-aio.1 source
`69b22e3bbdb2f5b5701524c5bd3d10581481ea6d` on AMD64. Check
[the exact reservation and predecessor](../src/aio_fleet/field_evidence.py)
against the ledger. Stop on any drift. Never retire a source merely to
refresh a build. Use a newly authorized build from this controller, verify
both original Actions ZIPs and reconstruct the blank form. The prior run
50573091108 cannot qualify. A new run needs new evidence even if the image
bytes match. Keep all private material off GitHub.

Only v0.60.607.0-aio.1 may use the assisted section. Record the earliest
field observation in `first_observation` and finish in `measured_at` with
explicit zones. Both must follow build completion. Allow at most 72 hours
from the first observation to fresh authorization and respect shorter
artifact lifetimes. Use separate disposable data. Collect four independent
receipts with the checks specified by the generated form.

1. **Refusal.** Check PostgreSQL 17 schema 294, owner 100:102 and a writable
   GBrain home independently. On a cold copy confirm the exact ownership
   refusal before migration and compare the unchanged copy and original.
   An inaccessible home can give the same error. Stop if the cause is ambiguous.
2. **Preparation.** On another verified stopped copy change only the verified
   PostgreSQL subtree to 997:997. Compare inventory, modes, bytes and the
   untouched original. Reject links, mixed owners and incomplete storage.
   Verify schema 358, client permissions, document ownership, Git history,
   credentials, relationships and vectors. Read, edit and reread after recreation.
3. **Restore.** On independent pre-upgrade storage use the original pinned
   .607 image, schema and owners in isolation. Repeat continuity checks.
   Never boot an old image on migrated storage.
4. **Safeguards.** Independently review the above records, confirm the
   published warning and verified ARM64 recovery pin, test refusal of unattended
   migration and verify preserved legacy paths. Obtain separate authorization
   before public communication. Keep the private review record with the
   advisory URL, measurements and hashes. A hash alone cannot verify a claim.

Require direct upgrade and recovery for both remaining predecessors. Require
all saved-template cases in Docker Manager, including an existing matching
registration for each /my-brain case. Changed-path refusals and simulated
writer status cannot pass those fields. Earlier schemas 131 and 149 remain
unsupported. Never generate ownership records or redate evidence.

For this reservation only, compare the preflight inventory, report hash and
`assisted_decision` against independent observations before approving
`release-control`. Its read-only job repeats preflight and binds the decision
to that dispatch, ledger head and reviewed pin. Then separately review
`registry-publish` below. Both environments require the same owner.
Independent technical review is a separate obligation. The first claim
binds the exact inventory and decision in custody. Recovery of a bound
transfer requires fresh approvals for the identical evidence. Any changed
report or build must stop. These approvals never authorize another release.

### Review and promote

For `promote` supply the app, reservation and **qualification** as the completed
public form in compact JSON. The form contains the original `build_run`.
To prepare the input locally, run `jq -c . filled.json`. Inspect every field
for disclosure. Keep raw measurements and private logs out of workflow inputs.
Use the original field report on retries. No archive run or signature is needed.

1. Read the preflight output. Check the owner-dispatched first attempt of
   `qualified-build.yml`, Fleet revision, app source, run ID, artifact IDs,
   digests, target index and predecessor. Check the report hash against
   `PYTHONPATH=src python -P -c 'import json,sys; from aio_fleet.journal import transaction; print(transaction(json.load(sys.stdin)))' < filled.json`.
   Compare each result with independent observations. GitHub authenticates
   the reviewer. It cannot independently establish what happened on a test host.
2. Review the ledger head and pin before approving `registry-publish`. The job
   downloads the original ZIPs again, validates them and both previous public
   images, and requires the same inventory hash. It rehashes staged content
   and checks live artifact identities before distribution. It never executes
   app code with publishing credentials.
3. The writer binds the exact build and evidence to the ledger, then transfers
   the verified graph. A successful transfer still needs public smoke, listing,
   closure and a [backup rotation check](unraid-archive.md#close-and-rotate).

## Verify public service

After distribution has released its claim, dispatch [Verify public release
pulls](../.github/workflows/release-smoke.yml) with the application and
reservation. Each platform and registry uses a fresh hosted runner. The
worker verifies the native manifest, runtime configuration, source and
version labels. It pulls anonymously by digest with a new Docker config
and tests the service using disposable volumes. For a stateful application
it backs up, restores to separate volumes, changes the restored data and
checks recreation. An unavailable public pull or an incomplete platform
matrix keeps acceptance pending.

Use the controller operation `verify-smoke` with the reservation and
`smoke_run` ID. Review the artifact and job list from preflight. The
controller independently checks the issuer, digests, runtime reports and
all eight tags again. It binds the observations without registry write
permission. The default `trial` uses one historical FastCRW image and
cannot qualify a release.

## Release and verify the catalog

Keep the same reservation through all four operations. The controller
rechecks both registries, the source commit and the bound public smoke
record. The editor token is limited to the application or the catalog
repository for a single operation. No registry credentials are supplied.

| Operation       | Additional input       | Acceptance requirement                                                                                                                       |
| --------------- | ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `release`       | None                   | Create the stable GitHub release once at the approved commit with cumulative notes. Verify the tag, latest release ID, bot, body and target. |
| `catalog-pr`    | None                   | Prepare the exact XML and any changed icon through a signed bot PR on the current catalog base.                                              |
| `merge-catalog` | Catalog PR number      | Verify the complete tree, protected validator workflow, PR job and reviewed head before squash merge.                                        |
| `finish`        | Same catalog PR number | Verify the merged tree, separate push validation, current assets, fresh primary feed and live image tags before recording success.           |

Wait for the catalog check on each commit. If an unrelated change lands
before merge, open a new proposal from the new base and verify it separately.
The controller never force-pushes the old branch. A later commit may follow
the completed merge if ancestry, protection and all application files still
verify. A changed catalog validator requires review of its new blob ID.

The primary Community Applications feed must be fresh, include the exact
template URL and have a scan timestamp at or after the merge. The verifier
checks the app identity, categories, links, settings and field values. It
downloads the public XML and icon separately and compares the entire files.
If the feed omits the change notes, the receipt identifies the linked XML
as their source. A mirror, stale listing or network error leaves the release
open. Check the scheduled delivery observation and use a fresh authorized `finish` when ready. A failure in
preflight has no writer to recover.

Use `catalog-check` for an independent read-only comparison of the current
catalog main, protected validator and served files. This operation can run
before enrollment and cannot close a release. Only `finish` advances the
published version and the last successful window after a distribution.

## Stop and resume

When a dispatch loses a response, read `status`, the exact ledger commit,
prior run, current branches and both registries. Resolve competing writers.
If the stopped writer is still present, supply its exact ledger head as
`recover` on a new dispatch after the 15-minute minimum. The controller
requires proof the old run stopped. Use the standalone `recover` operation
to clear a stopped owner whose transition already took effect. This keeps
all bindings intact. Never delete or reset the ledger. After any partial
promotion, use the original reservation and identical completed form.
The first writer claim binds the complete receipt, including build identity,
artifact IDs, report hash and inventory. A lost acknowledgement cannot
authorize a different build. Preserve the packet and verify the binding.
If artifacts expire, disappear or change, promotion stops. Before any claim,
a new qualified run needs fresh evidence and approval. Once bound, hold the
reservation for incident review. Never substitute a rebuild, a local ZIP or
a published backup. If eligible, review withdrawal separately.
If an immutable tag conflicts, stop for investigation. The two independent
registries cannot provide an atomic cross-registry update.

## Retire an unpublished source

Use `retire` only when qualification failed and the source must change.
For the one failure before a source PR, see [GBrain .890](#gbrain-890-before-source).
A temporary build or runner failure can be retried against the same source
with fresh evidence. Never replace a binding in place. The operator is
responsible for confirming the failed qualification and preserving its report.

1. Stop competing work and review `status`, the complete ledger commit, the
   failed run and the current app and Fleet tips. Confirm no other publisher
   can write the channel. The app must still be at the signed release merge.
   Keep the original branches and evidence intact. Use a separately approved
   `recover` first if a stopped writer remains.
2. From protected Fleet main select `retire`, the app and its full active
   reservation. Leave every other field empty. Inspect the preflight
   version, source, base, policy, snapshot digest, Fleet commit, ledger
   head and review pin. Approve only the exact `release-control` deployment.
   This operation has no editor key, registry credentials or publishing job.
3. The controller accepts only the original source binding, no image and no
   observations. It verifies the frozen window, both signed merges, all four
   checks, catalog files, public history and unchanged `latest` on both
   registries. It must be able to read the prior public Git tag and release.
   The proposed GitHub tag and release and all six immutable image references
   must be absent. A build recorded in the ledger, partial transfer, unknown
   record, failed read or changed source blocks retirement. Stop for review.
4. The controller rechecks before claiming the writer and under ownership.
   A single fast-forward update clears `active` and appends
   `retired[reservation]`. The receipt records the reason, review pin,
   approving workflow run and exact pre-claim ledger commit. Inspect
   `release.json` at that commit to recover the full original reservation.
   Its snapshot digest covers the canonical ledger without the transient
   writer field. Verify the release floor, closed day, prior shipment and
   earlier receipts are unchanged. Confirm the writer is clear. On a lost
   response, inspect the receipt before following [recovery](#stop-and-resume).
   Never retry retirement to clear a writer.

### GBrain .890 before source

The first .890 reservation failed the isolated upgrade check from .881
before either proposal. Reject the waiting source job and verify its final
state. Review the exact key, ledger head, snapshot, policy and published
base in [the pinned exception](../src/aio_fleet/release_ledger.py).
Follow the same protected retirement and receipt checks above. For this
key only, require no records, no proposal branches or PRs, and the original
.881 tip. Repeat source preflight, verify .881 on both registries including
its SHA tag, and require absence of both .890 version tags on each registry
and of the GitHub tag and release. No .890 source SHA exists.

The `failed-before-source` receipt records the unchanged base in both
source and base fields. Do not revert the released .881 files. After
verified retirement, merge the reviewed upgrade fix separately and require
a fresh reservation, both signed proposals, build and qualification.

### GBrain .879 retirement review

Only the failed GBrain reservation `3760d7bc` at ledger `8d5445a5` has a
second reviewed selection. Stable .881 entered the same frozen Eastern window
after .879 was reserved. During retirement, verify the complete reviewed .881
plan and reconstruct the original .879 plan using its live release time and
Git ref. The [retirement checks](../src/aio_fleet/release_retirement.py)
pin both plans, the original signed source, policy and ledger snapshot. Any
further change requires another review. All unpublished checks and the
protected approval still apply, including verification under the writer lock.
Building or publishing the displaced selection remains blocked. A replacement
must pass fresh selection and qualification.

### Prepare a corrected source

Retirement leaves app main, public releases, registry tags and the catalog
untouched. A retired key or source cannot become active again. On a separate,
reviewed app PR reverse only the two unshipped changes against the recorded
base. Inspect the Dockerfile pair, generated README block, changelog and XML
changes. Verify the restored tree against the old base and preserve unrelated
work. If intervening edits exist, stop for a manual reconciliation. Never
reset main or reset the ledger.

Land the fix through normal app review and verify its push check. Run a fresh
selection against the still-open window. Until a new shipment advances the
floor, Fleet previews both changes before reserving again. Each of the four
files must change. A leftover generated README section or XML block that
would result in an unchanged file blocks selection. Verify the chosen
upstream, history, version and new key.
Repeat the two signed PRs, four independent checks, source binding, native
builds, upgrade and recovery tests and review. Discard all earlier forms as
promotion inputs. No earlier build, approval or receipt authorizes this release.

## Withdraw a failed promotion

Before bootstrap, use the read-only `rollback-check` operation for each
application. It locates the exact public `latest` by digest and by its
historical version or manual source tag. It rehashes every child manifest,
config and layer from both registries, including attached attestations.
It reconstructs a local OCI layout from retained bytes and discards that
temporary copy. Registry reads prove availability at the time of observation
only. Before promotion the controller verifies both public predecessors and
retains the tested graph on the temporary runner. Withdrawal still depends
on the original immutable public graph being available.

An interrupted promotion can usually resume. If the release must be
withdrawn after a partial move or failed public smoke, stop forward work.
Use `rollback` only before smoke acceptance and before a public Git tag
or GitHub release exists. Supply the active reservation and set
`rollback_to` to the full previous index digest from its reviewed origin.
The most recent formal version may differ from the image previously on
`latest`. Use `recover` as above if the old writer has stopped. Review
both observed tags, the source, the proposed digest and the ledger head
before approving the separate registry job.

The worker verifies both prior images, all six candidate version tags and
every current `latest` before recording the rollback intent. It restores
only `latest` on a destination still serving the candidate. An unrecognized
image, competing writer or missing old blob stops the operation. A lost
response requires another reviewed rollback with the same digest. The
controller rechecks public reads and records `restored` on success. Neither
the published floor nor the closed window advances. The active reservation
stays quarantined and cannot be promoted again. Keep immutable tags and
evidence for incident review. A replacement needs a reviewed recovery
change. This operation does not revert Git, change user installations,
undo a migration or restore a customer's data.

If either registry has lost the prior graph, keep the reservation held.
Use the backup operator's read-only session to recover and inspect the
two image layouts. Reintroducing missing public objects requires a separate
review of the incident, destination, expected digests and write authority.
An offline export has no authority to change public tags.
