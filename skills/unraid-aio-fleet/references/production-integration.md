# Enroll an application in Fleet

Use this when a working package needs central validation or approval to publish. Start with the [new app contract](new-app.md) and [CI trace](ci-and-debugging.md). Keep a written list of intended destinations, owners and authorized changes. Treat enrollment, policy activation and release as separate decisions.

## Decide which problem you have

| Situation | Next useful work | Stop condition |
| --- | --- | --- |
| Local prototype | Standalone manifest, local checks and isolated builds | No remote, App installation, automation or public tag needed |
| Existing app joining central CI | Inventory existing writers and protections, test proposals and verify the check producer | Do not enforce a check that cannot run. Do not leave two publishers enabled. |
| Existing public app with history | Verify the real predecessor, both registries and the catalog. Model and test the protected channel. | An unknown public digest, incomplete history, unverified backup or pending writer blocks cutover. |
| Brand new product | Design and test initial distribution and recovery separately. Preserve a nonpublishing path for validation. | The current sealed controller cannot create the first release from an empty history. Do not invent a predecessor. |

### Why a new app needs engineering

Read `publisher_policy.APPS`, `public_release.APP_TESTS`, `nightly.prior_releases`, `channel_audit.expected` and `release_origin.initial` against the current checkout. Three identities have explicit policies today. The public decision requires an enrolled name and both `public` and `catalog_published` set to true. Daily discovery needs a previous stable release. Origin verification expects **two distinct published versions** with matching per-platform observations from both registries. Recovery also needs the actual previous `latest` graph. Controller `bootstrap` seeds a ledger from existing public history. It does not make the first image.

For a new package, propose a reviewed first-release path covering empty destinations, verified absence vs denied access, first immutable tags, visibility, approval, independent recovery of the candidate, failure before and after first exposure, first listing and the transition through one to two real releases. Include explicit expectations for an absent predecessor and rollback. Test that established channels still reject missing history. Require owner review **before** any shipment. Never manufacture release records, mark an unpublished listing public, or route around a held channel using a direct push.

## Stage changes in dependency order

Use separately reviewable changes. Keep coupled code and policy edits together where an exact-set invariant requires it. Verify the actual default branches between steps.

1. **Establish the product.** Finalize upstream identity, wrapper, tests, supported platforms, XML, upgrade instructions, monitored pins, immutable dependencies and the [tool profile](runtime-and-tools.md). Verify that tests can run without release credentials. Add representative history only from known public evidence.
2. **Add safe validation coverage.** Review `fleet.yml`, `manifest.py`, `app_manifest.py`, `infra/github/github-policy.yml` and the generated app `.aio-fleet.yml` together. Keep the GitHub policy coverage consistent with the active manifest, Fleet and catalog. Arrange editor access and checks through a separately authorized operator. Prove a real app PR and push can report on the right head before requiring the context.
3. **Plan the automation boundary before merging registration.** `poll.py` considers registered repositories even when private or excluded from catalog sync. Unrecognized app names do not automatically enter `hold`. Main changes may be selected for publishing. An eventual protected-job refusal is too late to count as isolation. Test a fail-closed validation-only path first. If needed, implement it as a reviewed Fleet change before adding the app to active scheduling. Keep dashboard redaction intact.
4. **Model the channel.** Update the explicit identities and rejection cases below. Design the protections, environment access, package grants and recovery path. Test the held configuration, existing channels, synthetic negative cases, native worker and independent restore. Do not change live policy or create resources as a side effect of tests.
5. **Reconcile evidence and authority.** The operator reviews histories, real check issuers, environment IDs, branch rules and bypasses, queue, storage and other writers. Document any gap. A validated policy file or a local test is insufficient to activate a channel.

## Implementation review map

Run this from Fleet. Search names as well as lists, defaults and `else` branches that assume every other app shares one implementation.

```bash
git grep -nE 'fastcrw-aio|gbrain-aio|honcho-aio' -- src/aio_fleet .github/workflows .github/actions infra/runtime infra/unraid tests
git grep -nE 'APP_TESTS|IMAGE_CASES|TRIAL_APPS|factory-release-|catalog_published|require_legacy_writer' -- src/aio_fleet .github tests
```

| Boundary | Files to inspect in Fleet | Prove |
| --- | --- | --- |
| Identity and destination | `publisher_policy.py`, `production.json`, `release_build.policy`, `.github/scripts/require-current-publisher.sh` and protected publishing action | Exact app set, Docker Hub `dub19/<app>` and GHCR `ghcr.io/wgross19/<app>`. Reject aliases to a protected image, user-selected repositories, stale heads and direct writes on held channels. |
| Validation and automated updates | `control_plane.py`, `workflow_jobs.py`, `poll.py`, `change_scope.py`, `checks.py` | Inspect the separate prebuilt-image app list and upstream write guard. Prove the tested image is the intended build and a held channel cannot propose changes. |
| Source and version | `upstream.py`, `daily_release.py`, `nightly.py`, `source_preview.py`, `source_evidence.py`, `release_chain.py`, `customer_notes.py` | One stable primary PR monitor, supported archive or commit identity, allowed file diff, source pin pair, cumulative notes and exact issuer on the two PRs and two pushes |
| Qualification | `candidate_rehearsal.py`, `release_build.py`, `public_release.py`, `field_evidence.py`, `baselines.py` and `infra/runtime/` | Fixed trial pins, CPU matrix, RAM budget, required diagnostic names, app cases, native reports and real measurements. Check the FastCRW-specific install/recreate path and the restore assumption for other apps. |
| Saved evidence | `tests/fixtures/catalog-history.yml` and `field_evidence.challenge` | Include every relevant saved revision and the two or three actual image history records covering all platforms. Collect each required test on the right target. |
| Public and historical images | `release_origin.py`, `channel_audit.py`, `image_statements.py`, `release_smoke.py`, `docs/legacy-channels.json`, catalog `docs/image-observations.json` | Exact stable release tags and manual shipments, prior graph, statements, platform manifests, registry grants, anonymous pulls and service tests |
| Workflow surface | `control-plane.yml`, `qualified-build.yml`, `production-publish.yml`, `release-smoke.yml`, `nas-receipt.yml`, `archive-release.yml`, preview, checkpoint and audit workflows | Inputs, choices, matrices, event filters, environment restrictions, issuer, artifact names, attempts, permissions, timeouts and concurrency. Keep trials nonpromotable. |
| Ledger and recovery | `release_setup.py`, `release_gate.py`, `release_ledger.py`, `release_owner.py`, `release_dispatch.py`, `release_controller.py`, `nas_*.py` and `infra/unraid/` | Exact protected ledger refs, no stale owners, signed recovery, receipt replay, retention per application and safe interruption. Test that a fourth app cannot affect another app's ledger or backups. |
| Catalog | `release_catalog.py`, `release_listing.py`, `release_feed.py` and [catalog procedure](catalog-and-support.md) | Required checks, pinned validator, complete tree, public URL, application metadata, icon and fresh primary feed |

For architecture changes include a test proving existing channels behave as before. Cover unknown names, missing or duplicate channels, expired artifacts, forged or cross-app evidence, changed source after approval, concurrent writers, partial publication and retries. Run the [CI suites](ci-and-debugging.md). Test permissions with inert fixtures before seeking any live change.

## Operational trust boundaries

Use [GitHub App guidance](https://github.com/wgross19/aio-fleet/blob/main/docs/github-app.md), [required issuers](https://github.com/wgross19/aio-fleet/blob/main/docs/required-checks.md) and the [controller runbook](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md). Verify these requirements against the live configuration.

- The **editor App** signs generated changes and reports the app check. Verify the required issuer and selected repository. Never use an operator PAT as a fallback for a bot signature.
- The **ledger App** has Contents write and required Metadata read on Fleet alone. Its key belongs only in `release-control` and `registry-publish`. Restrict creation and update of `factory-release-<app>` to this App. Forbid deletion and force pushes without bypass. Each branch contains only `release.json`. Never run code from it. Keep main protection separate.
- **Approval gates** are `archive-ingest`, `archive-recovery`, `release-control` and `registry-publish`. Verify the owner as sole reviewer, protected branches only, self-approval allowed and administrator bypass disabled. An agent may prepare evidence without approving its own work.
- The **sealed publisher** receives the dedicated `FLEET_DOCKERHUB_USERNAME` and `FLEET_DOCKERHUB_TOKEN` through `registry-publish`. Verify actual GHCR package access independently. A Docker Hub account token can cover more repositories than the workflow accepts. Never expose it to the app, CI tests or logs. Check old repository and environment credentials and independent writers.
- The **field attestor** and **recovery signer** use different independently controlled offline keys. Archive credentials and encryption material stay on the archive host. Verify the approved [Unraid archive](https://github.com/wgross19/aio-fleet/blob/main/docs/unraid-archive.md) and [base image recovery](https://github.com/wgross19/aio-fleet/blob/main/docs/base-enrollment.md) independently. Keep the storage network private.

## Cutover review for an established app

Use a trusted matching Fleet main checkout. If the owner has authorized settings inspection, the following uses GitHub GET requests. Keep output private.

```bash
PYTHONPATH=src python -P -m aio_fleet.release_setup inspect
```

Read every `configuration_findings` item and `pending_legacy_publishers` value even on exit zero. Unknown queue state, remaining broad credentials, unexpected reviewers or bypasses, and an unresolved recovery or access finding block activation. The report cannot locate every external copy of a token.

For an authorized cutover, inventory and verify rollback first. Review the move from `legacy` to `hold` separately. Drain prior writers and approvals, inspect clients and verify proposal suppression and continued validation. The `sealed` change requires the reviewed activation hash for that app, archive policy fingerprint and environment IDs, independent public keys and actual controller and rule IDs. The final `FLEET_ACTIVE_POLICY` pin is a hash of the full canonical policy. These hashes are different. Recheck all approvals and effective state. Never activate or rotate credentials while merely authoring a plan. Proceed to [release and recovery](release-and-recovery.md) only when authorized.
