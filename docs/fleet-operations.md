# Fleet Operations

`aio-fleet` is the single operator surface for upstream updates, required
checks, registry state, release readiness, and alerting across the active AIO
repos. App repos remain the source of truth for Dockerfiles, runtime code,
source XML, docs, and app-specific tests. `awesome-unraid` is downstream only:
catalog sync follows verified public image delivery. Read the [active policy](../production.json), [release checklist](release-readiness.md) and [required checks](required-checks.md) first. Use the [protected runbook](production.md) for sealed channels. The legacy CLI examples below cannot override a hold or completed cutover.

## Start with inspection

Run from a [trusted Fleet checkout](../README.md#work-on-fleet). Check the target app, source and route. Keep logs private until scrubbed. A local read, an authenticated read, a live probe and an operation that changes state have different effects.

| Operation | Effect |
| --- | --- |
| `infra doctor --skip-tofu` and plain `doctor --repo honcho-aio` | Local configuration and checkout checks |
| `validate` | Can execute a configured generator. Review the checkout first. |
| `doctor --app-checks` | Can post a neutral permission probe on GitHub even without `--live-auth` |
| `registry preflight` | Uses live authentication by default. `--offline` checks local credential presence. A delete-scope probe sends a deletion request for a random nonexistent tag. |
| `upstream monitor --write --create-pr --post-check` | Can change app files, branches, PRs and checks. Confirm authorization and route for every selected app. |
| `fleet-dashboard update --write` | Writes the public issue, including its encoded state. Apply the [privacy invariant](../AGENTS.md#public-dashboard-privacy-invariant). |

For a missing check follow the [CI trace](../skills/unraid-aio-fleet/references/ci-and-debugging.md). For a publication or retry follow [release and recovery](../skills/unraid-aio-fleet/references/release-and-recovery.md).

## Upstream Updates

Scheduled upstream monitoring runs in [Control Plane](../.github/workflows/control-plane.yml). Preview planned changes from a local checkout. The monitor can read remote providers.

```bash
python -m aio_fleet upstream monitor --all --dry-run --format json
```

`validate --all` is the fast local conformance gate for active fleet repos. It
checks the exported app manifest, source/catalog policy, workflow policy, tracked
artifact drift, and required manifest shape before any heavier registry or
runtime path runs.

```bash
python -m aio_fleet validate --all
python -m aio_fleet validate-github --repo fastcrw-aio
python -m aio_fleet standards reconcile --github --release --format json
```

`standards reconcile` is the operator drift queue. It reports generated
`.aio-fleet.yml` drift, retired shared files, GitHub policy drift, and optional
release/registry debt in one ordered JSON payload. **Write mode can overwrite app manifests and delete retired paths.** Inspect the plan and preserve local edits first. GitHub policy, releases, catalog sync and registry operations require separate actions.

`strategy: pr` opens or updates one source repo PR for the generated upstream
branch. The commit must be verified before the PR is considered actionable
under branch protection. `strategy: notify` never opens a PR; it appears in the
fleet dashboard for manual triage.

Generated PRs should contain upstream release links, changed source paths, and
the explicit rule that catalog sync follows source validation. They also include
an initial safety summary. The dashboard recomputes that safety state once the
PR, changed files, signed commits, and check results are visible.

Use the safety assessor before merging an upstream PR. Set `APP` and `PR` to the target app key and PR number.

```bash
python -m aio_fleet upstream assess --repo "$APP" --pr "$PR" --format json
```

Notify-only updates can be assessed without a PR:

```bash
python -m aio_fleet upstream assess --repo gbrain-aio --format json
```

Submodule-backed repos can still use `strategy: pr` when the monitor declares
the submodule path and ref template. Verify the target patch branch before proposing an update. The signed PR must include any required gitlink and source pin together.

Safety levels are deliberately pragmatic:

- `ok`: expected files changed, no obvious template/runtime risk signals, and
  review can proceed.
- `warn`: human review is required for release-note keywords, XML config target
  deltas, or other uncertainty.
- `blocked`: clear failures such as unexpected files, missing manifest-required
  template targets, failed required checks, failed runtime checks, or unverified
  generated commits.
- `manual`: notify-only updates where the packaged app path must be assessed
  before creating a source PR.

Full PR checks for the enrolled public apps include a local image build and strict Docker integration. Narrow cleanup changes may use a shorter path. The [assessor](../src/aio_fleet/safety.py) can report `configured-not-seen` when it cannot identify a runtime check in the rollup. Inspect the actual control report, job steps and test counts. A missing signal cannot prove a pass or an intentional deferral.

## Fleet Command Center

The durable operator view is one issue in `wgross19/aio-fleet`:

```bash
python -m aio_fleet fleet-dashboard update --dry-run
python -m aio_fleet fleet-dashboard update --dry-run --registry --include-activity
```

The issue is labeled `fleet-dashboard` and includes a hidden JSON state block so
scheduled jobs can compare transitions later. It tracks:

- active app repos from `fleet.yml`;
- destination repos such as `awesome-unraid`, rendered as catalog/downstream
  infrastructure rather than app packages;
- rehab repos, rendered as non-blocking onboarding work until they are
  explicitly promoted into the active fleet;
- open PR/issue counts, draft PRs, blocked PRs, stale PRs, clean PRs,
  response-needed issues, and the oldest actionable issue links;
- upstream current/latest versions;
- PR URL and merge state;
- `aio-fleet / required` check state;
- signed/verified commit state;
- safety level, config delta, template impact, and runtime smoke state;
- a `Safety Review` section that summarizes why each update is ok, warn,
  manual, or blocked;
- real registry verification for Docker Hub and GHCR when `--registry` is used;
- release readiness, latest formal release, next `aio.N` candidate, publish
  gaps, and catalog-sync needs;
- control-plane workflow health and dashboard control availability;
- cleanup drift from retired shared app-repo files, split between
  `remote-confirmed` fleet drift and `local-only` checkout hygiene;
- v4 command-center actions for upstream PRs, release transactions, protected
  registry publishes, catalog sync, standards drift repair, and failed-run
  retries;
- pending protected publish approvals with repo/component/SHA context;
- classified control-plane failures with exact next actions;
- catalog readiness, standards drift, and the new AIO candidate planning lane;
- an overall posture of `green`, `watch`, `action required`, or `blocked`;

Check how [Control Plane](../.github/workflows/control-plane.yml) handles the dashboard controls before relying on a checkbox.

- `Rescan dashboard` refreshes the dashboard issue in place.
- `Run upstream monitor` runs the central upstream monitor, opens or updates
  signed source PRs when needed, then refreshes the same dashboard issue.
- The dashboard parser recognizes `Run standards reconcile` and `Queue publish checks`, but the workflow does not act on either checkbox alone. For a local report use `python -m aio_fleet standards reconcile --format json` or `python -m aio_fleet fleet-queue generate --registry --format json`. The latter reads registry state. Neither report requests publication.

The workflow resets controls when it rewrites the issue. Review the proposed action and its scope before selecting a checkbox. A monitor request can change a source repository.

Use the following report commands without updating the issue. Supply the relevant report file, run ID or action ID for commands that need them. Read the result before requesting a dispatch.

```bash
python -m aio_fleet fleet-report generate --registry --include-activity --format json
python -m aio_fleet fleet-report closeout --format json
python -m aio_fleet fleet-report schema
python -m aio_fleet fleet-report validate --input fleet-report.json
python -m aio_fleet fleet-report explain-run --run-id "$RUN_ID" --format json
python -m aio_fleet fleet-queue generate --registry --format json
python -m aio_fleet fleet-queue dispatch --id "$ACTION_ID" --dry-run
python -m aio_fleet fleetbot render-command --command status --format json
```

Use `fleet-report generate` for future GitHub Pages, Discord, Raycast, or
GitHub Action surfaces. Those surfaces should consume the versioned report
object and avoid scraping the rendered issue body. The generated report and the
dashboard body are public-text guarded, so local paths, webhook URLs, and similar
operator-only strings are redacted before output.

Use `fleet-report closeout` for the final "is the fleet actually good" pass. It
keeps `remote_posture` separate from `local_posture`, so a scratch checkout
artifact such as an untracked `.trunk/` directory can produce a cleanup command
without queueing a protected workflow dispatch or degrading remote fleet posture.
Registry publish queue entries are created only when registry verification in
the same command run still reports missing tags after an immediate retry, and
the queued action carries the failed tag evidence.

Queue actions remain subject to checks, approval and channel policy. A suggested command is not authorization to execute it. Check the [manifest](../fleet.yml) for active apps and components.

## Fleet Doctor

Use the fleet doctor before release work when a failed job would otherwise burn
time on app checkout, Docker/QEMU setup, or registry publishing:

```bash
python -m aio_fleet doctor --publish --cleanup --alerts --format json
python -m aio_fleet doctor --repo gbrain-aio --format json
```

The examples above omit permission probes. Use `--app-checks` only for an approved GitHub write. The combination `--cleanup --check-delete-scope --live-auth` needs separate approval for a live Docker Hub delete-scope test.

The doctor classifies local checkout drift, detached branches, stale branches,
GitHub App check-run permission gaps, missing publish credentials, missing
Docker Hub delete-scope credentials, and alert configuration. The workflow also
writes a minimal control report when the initial check-run bootstrap fails, so
alerts can report `app-check-permission` instead of a generic missing-report
failure.

Missing alert secrets are warnings in the dashboard by default. They only become
failures when a command is run with an explicit required-alerts mode.

## Release And Publish Planning

The release planner answers whether app repos are current, need a formal
wrapper release, are missing registry tags, or need catalog sync after source
validation. Set `RELEASE_SHA` to the verified FastCRW app commit for this example. Use a real report file for reconciliation.

```bash
python -m aio_fleet release plan --all --format json
python -m aio_fleet release plan --repo honcho-aio --registry --format json
python -m aio_fleet release reconcile --input release-plan-report.json --format json
python -m aio_fleet release preflight --repo fastcrw-aio --mode transaction --format json
python -m aio_fleet release transaction --repo fastcrw-aio --sha "$RELEASE_SHA" --dry-run
```

The transaction command is the release checklist entrypoint. It records the
expected SHA, components, release-plan state, preflight findings, failure
classes, and the ordered publish/catalog phases in one JSON report. Write mode
is blocked unless the repo or component is explicitly allowlisted with
`release_transaction.autopilot: true` in `fleet.yml`; absence means dry-run and
operator review only. Write mode also requires a required-check success
attestation, so an allowlist alone is not enough to merge or publish.

For a legacy credential presence check use offline mode. It can fail on a development machine that correctly has no publish credentials. Never copy the hosted publishing token to make this local command pass.

```bash
python -m aio_fleet registry preflight --mode publish --offline --format json
```

The hosted manual and poll publishers have their own live preflight inside the protected job after validation. A legacy `registry=already-present` result checks each image's tags against its own SHA digest. Verify agreement across registries separately. A missing or mismatched tag can start a new build and push even without `--force`. Follow [the release model](release-model.md#registry-checks-and-recovery) before any retry.

For Docker Hub tag cleanup, use a delete-scoped token and verify it before
attempting cleanup. Set `REVIEWED_CLEANUP_IMAGE` explicitly and supply the cleanup credential through a trusted secret provider. The probe requires separate authorization and must not be run with a publication token.

```bash
python -m aio_fleet registry preflight \
  --mode cleanup \
  --image "$REVIEWED_CLEANUP_IMAGE" \
  --check-delete-scope \
  --format json
```

In local CLI runs, `DOCKERHUB_TOKEN` is the publish token. In GitHub Actions,
the legacy publisher logs in inside `registry-publish` using `DOCKERHUB_PUBLISH_TOKEN` and passes the resulting `DOCKER_CONFIG` to trusted publish code. Keep replacement environment credentials isolated from the legacy publisher and from application validation.
`DOCKERHUB_DELETE_TOKEN` is the cleanup token and must have Docker Hub tag
delete/admin permission. Keeping publish and delete credentials separate
prevents normal publish credentials from silently passing preflight and then
failing during cleanup.

`release-due` means there are commits since the latest formal release tag.
`publish-missing` means expected Docker Hub or GHCR tags are absent or
unreachable. `catalog-sync-needed` means a validated source update is ready for
review. Confirm that the corresponding public digests are approved and available before syncing any XML or icon.

Registry-only helper components are not formal catalog/release lanes unless
their component config declares GitHub prerelease history. Their release-plan
row should show the registry package tag and registry commands, not fake
changelog or GitHub release debt.

Use a reviewed application commit for `RELEASE_SHA`. For components, also select the manifest component. Do not treat a missing tag as permission to rebuild, overwrite or publish it.

GitHub prerelease publishing must consume the matching control report or an
explicit `--expected-sha`. It refuses to read release metadata if the app
checkout is dirty or if `HEAD` differs from the attested SHA, even if the
workflow reset step already ran. This keeps app-owned test commands from
mutating release notes, tags, or targets before the privileged token is used.

Component template contracts belong in `fleet.yml` under the component
`validation` block. Use that for lane-specific XML rules such as alpha beta
markers, alpha-only envs, and forbidden stable paths or image tags.

## Workflow And Drift Trust

Workflow YAML should stay thin. The hosted workflows now delegate checkout
fanout, summary rendering, registry audit fanout, and dashboard checkout
preparation to tested `aio-fleet workflow ...` CLI jobs. Use the workflow audit
before changing Actions:

```bash
python -m aio_fleet security audit-workflows --format json
```

The audit checks pins, permissions, checkout credential persistence, shell conventions, risky expressions and token exports. Its `shell-strictness` heuristic checks for literal shell text even in single-command steps. Run it on a clean tracked snapshot, compare with the base and inspect each change. It can return findings even when actionlint and required CI pass. It also scans untracked workflow YAML.
Dashboard cleanup drift uses the same retired-file policy as
`cleanup-repo --all --verify`.

## Auditing a protected app

Run `python -m aio_fleet registry verify --repo honcho-aio --format json` from the trusted Fleet root. On a held or sealed app the default live check reads public registry manifests and GitHub metadata. An explicit `--sha` checks the requested checkout, and `--dry-run` only previews checkout-derived tags. Neither proves what was shipped.

The scheduled monitor still reports upstream changes for held and sealed apps. It leaves the checkout clean and verifies the current Dockerfile inputs before reporting an update. Only the protected controller may prepare a release. Treat a modified monitor checkout, unavailable upstream or invalid report as an error.

Registry Audit uses the same public channel as the dashboard and release plan. A held app can have a later manual build on `latest`. Check its separate source tag and the numbered releases against the [reviewed manual inventory](legacy-channels.json) and catalog observations. A sealed app uses the ledger's verified history until delivery is complete. A source reservation alone never makes its version due in either registry. After delivery, verify the full set of tags and platforms at both destinations. The release plan's `sha` identifies the checkout and `registry_sha` identifies the audited build.

If an audit fails, inspect the pinned ledger and both public indexes. A busy ledger can be checked again once its writer exits. Investigate incomplete delivery, unexpected aliases or a withdrawal through the [protected runbook](production.md). Never fill gaps by publishing app main or reassigning an old version tag.

## Alerting

App repos stay notification-free. `aio-fleet` owns alert routing.

```bash
python -m aio_fleet alert doctor
python -m aio_fleet alert doctor --require-alerts
python -m aio_fleet alert test --dry-run
```

Secrets:

- `AIO_FLEET_KUMA_PUSH_URL`: Uptime Kuma push heartbeat.
- `AIO_FLEET_ALERT_WEBHOOK_URL`: JSON or text webhook for rich digest alerts.

Alerts should stay low-noise: new update, new blocker, new failure, recovery,
missing registry tags, or blocked release readiness. Routine successes update
the heartbeat without sending a separate webhook digest.

## Troubleshooting

- For an unsigned generated PR, inspect the editor App identity, approved scope and writer. Regenerate only through the authorized verified path and check the commit API. A personal signature cannot stand in for a required bot identity.
- Required check spoof/drift: run `python -m aio_fleet validate-github`; verify `aio-fleet / required` against the [enforced issuer and proposed checks](required-checks.md).
- Signed-commit merge failure: do not use GitHub rebase-merge. Use squash,
  merge commit, or a local signed merge from an authorized maintainer.
- Stale upstream PR: rerun upstream monitor; older generated upstream PRs are
  closed as superseded when a newer generated branch is created.
- Notify-only update: review the upstream release manually, decide whether the
  packaged app path is affected, then create a source repo PR only if needed.
- Missing submodule ref: create or update the configured patch branch, rerun
  upstream monitor, and confirm the app PR includes the gitlink under the
  expected changed paths.
- Missing alert delivery: run `alert doctor`, add the missing secret, then run
  `alert test`.
- For catalog drift compare the approved source, released image, merged files and primary feed first. Use `sync-catalog --dry-run` with a reviewed app and catalog path. Plain sync writes locally. Follow the [catalog procedure](../skills/unraid-aio-fleet/references/catalog-and-support.md) for a reviewed proposal.
