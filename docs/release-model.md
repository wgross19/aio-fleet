# Release model

Start with the app in [fleet.yml](../fleet.yml), its route in [production.json](../production.json) and a verified record of what users run. Application code and public release state can differ. Inspect both registries, including manual shipments in [legacy-channels.json](legacy-channels.json). Use [release readiness](release-readiness.md) before any write.

| Route | What may happen |
| --- | --- |
| `legacy` | The existing control plane can request protected publication for an eligible main commit. Application PRs validate with publishing disabled. |
| `hold` | Validation continues. Publication and automatic upstream proposals are blocked for the channel. Reconcile waiting jobs, older workflows and outside writers. |
| `sealed` | Follow the [protected runbook](production.md) with approved source, independent qualification, recovered artifacts and a reservation bound to the protected ledger. |

All three current app entries select `sealed`. Use the [qualification and recovery guide](qualification.md). Check the file again at the operation's revision. A policy change, a generated manifest or an environment name alone cannot commission a new channel. For a first product read [enrollment and first-release constraints](../skills/unraid-aio-fleet/references/production-integration.md).

## App repos and version selection

The three active packages use `changelog-version`. A formal wrapper release takes its exact changelog version, for example `v0.39.1-aio.1`. A later wrapper change with the same upstream can increment the suffix to `v0.39.1-aio.2`. Check for immutable upstream tag conflicts before any sealed transfer. The CLI also supports `upstream-aio-track` and component profiles. The starter versions its own scaffolding separately.

The central `upstream monitor` reads Fleet's manifest. The app's `.aio-fleet.yml` is exported from it. Review version arguments, immutable partner pins, release time, dependencies and changed paths. A `notify` source reports findings. A `pr` source can create or update a signed proposal. Inspect the [editor identity](github-app.md) and every generated commit. Monitor-generated PRs can be checked in the same run without waiting for the poll. A later main target can still request publication.

A [daily preview](daily-release-preview.md) reports eligibility. The hourly checkpoint can write a separate shadow journal. Neither reserves a production release. Reconcile the full interval since the previous shipment even after a missed day or failed proposal.

## Plan a legacy release

Run from a trusted, up-to-date Fleet checkout with a clean app sibling and complete history. Review Git status, local tags and the actual remote first. These examples plan a registered channel. They do not request a deployment.

```bash
APP=honcho-aio
RELEASE_SHA=$(git -C "../$APP" rev-parse HEAD)
python -m aio_fleet release status --repo "$APP"
python -m aio_fleet release prepare --repo "$APP" --dry-run
python -m aio_fleet release preflight --repo "$APP" --sha "$RELEASE_SHA" --mode transaction --format json
python -m aio_fleet release transaction --repo "$APP" --sha "$RELEASE_SHA" --dry-run --format json
python -m aio_fleet registry verify --repo "$APP" --sha "$RELEASE_SHA" --dry-run --verbose
```

Inspect the reported status, expected SHA, preflight findings and proposed commands. A registry dry run can print `registry=ok` for the planned tag set without contacting either registry. A release transaction is a [planning report](../src/aio_fleet/release_transaction.py). Its write eligibility includes `release_transaction.autopilot`, checkout integrity, metadata and required-check evidence. A ready report does not execute or authorize the listed phases. Legacy dispatch uses the relevant commands in protected jobs.

`release prepare` uses Fleet's git-cliff configuration to generate the changelog and XML `Changes`. For generated XML review its sources, renderer and generator check. Keep release scripts and shared configuration in Fleet. For independently published components review each suffix, changelog, registry target and PR or prerelease policy. A registry-only component does not acquire a CA listing automatically.

## Dispatch-driven formal releases

For an authorized **legacy** operation, inspect the current [control-plane workflow](../.github/workflows/control-plane.yml). A hosted dry run can still use credentials and modify the runner's temporary checkout. Use local planning for an inspection-only request.

1. Review the proposed version, cumulative notes, user actions and recovery. A live `mode=release-prepare` with the app key and `dry_run=false` can open a `chore(release)` PR, queue validation and **request squash auto-merge**. Confirm authority for that behavior before dispatch. Verify the resulting source tree and checks.
2. Check whether the poller already selected the main SHA. For a separately authorized manual publish use Fleet main, `mode=control-check`, exact application key and main SHA, `event=push`, `publish=true` and `dry_run=false`. Review any component selector. Require full integration, the trusted validation report, current Fleet and app heads and protected `registry-publish` approval.
3. Inspect the registry and GitHub release steps separately. A successful job may have no formal release due. Verify the exact release tag, commit and notes. The optional prerelease path also needs the expected SHA or matching report and a clean checkout.
4. The manual publisher can propose a catalog sync when assets change. The poll publisher can publish images and a GitHub release without proposing that sync. Inspect the catalog before requesting another PR. Never republish an image merely to refresh XML.

## Registry checks and recovery

- [Registry tag computation](../src/aio_fleet/registry.py) uses the central manifest, component, app checkout and commit. Check the expected `latest`, upstream version, `sha-<commit>` and formal package tags for both registries as applicable. Docker Hub uses the `dub19` namespace. GHCR uses the GitHub owner `wgross19`. Unraid templates use Docker Hub.
- The legacy publisher authenticates in `registry-publish` with `DOCKERHUB_USERNAME`, `DOCKERHUB_PUBLISH_TOKEN` and the job-scoped GitHub package token. Verify GHCR Actions access on the intended package. Keep the dedicated replacement credentials separate. See [operator precautions](fleet-operations.md#release-and-publish-planning).
- Inspect provenance and SBOM attachments on the actual build. Verify index, native manifests, configuration, source and functional behavior from both destinations. Tag presence alone cannot establish byte equality. [Registry Audit](../.github/workflows/registry-audit.yml) reports missing tags on schedule. Manual runs can request `fail_on_missing`.
- A legacy `registry=already-present` checks related tags against the SHA digest **within each image repository**. On a mismatch or lookup failure the live command may build and push the entire tag set even without `--force`. Stop on ambiguous reads, changed digests or competing writers. Preserve the observed versions. Recheck independently before deciding on any write.
- For `sealed`, preserve the original reservation, exact artifacts, approved predecessor and signed receipt. Use [stop and resume](production.md#stop-and-resume) or [withdrawal](production.md#withdraw-a-failed-promotion) only within their stated bounds. A tag rollback does not restore a migrated database.

## Catalog sync

Verify the working public image before sending matching assets to [awesome-unraid](https://github.com/wgross19/awesome-unraid). Check the signed proposal, protected validator, resulting main tree and push job. Verify the [primary feed](https://assets.ca.unraid.net/feed/applicationFeed.json), linked XML and icon after the merge. [Catalog guidance](../skills/unraid-aio-fleet/references/catalog-and-support.md) covers changed validators, delayed scans and support. Follow [Fleet operations](fleet-operations.md#alerting) for alerting.
