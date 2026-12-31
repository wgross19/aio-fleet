# Trace a check and improve Fleet

Begin with the repo, event, base, full head, run ID, attempt, producer and failing step. Distinguish “no check”, “waiting for approval”, “failed job” and “successful report with a held result”. Read logs locally and redact credentials and user inputs.

## What is supposed to run?

| Change | Producer and check | Entry point |
| --- | --- | --- |
| Fleet PR into main or main push | GitHub Actions, `test`, `infra` and `recovery` | `.github/workflows/ci.yml`. Other workflows have path filters. A skipped diagnostic is no proof of its behavior. |
| Starter PR into main | GitHub Actions, `starter` | `unraid-aio-template/.github/workflows/starter-check.yml` builds a Linux AMD64 example |
| Registered application PR | Fleet editor App, `aio-fleet / required` | [Control Plane](https://github.com/wgross19/aio-fleet/blob/main/.github/workflows/control-plane.yml) in Fleet checks the **app SHA**. App repos do not need local workflow callers. |
| Catalog PR and main push | GitHub Actions, `validate-catalog` | `awesome-unraid/.github/workflows/validate-catalog.yml` checks out a pinned Fleet revision. Verify both events. |

The [baseline](https://github.com/wgross19/aio-fleet/blob/main/docs/required-checks.md) identifies Actions as `15368` and the Fleet editor as `4643060`. Read effective rules again. Proposed security checks, configuration defaults and historical successes are distinct from current requirements.

From a trusted authenticated terminal use GET-only inspection for public targets. This example assumes a PR number supplied in `PR`. For an app, look for the required check on that app and the execution in **Fleet**. The Fleet workflow's head SHA can differ from the app SHA.

```bash
REPO=wgross19/honcho-aio
gh api "repos/$REPO/pulls/$PR" --jq '[.state,.base.ref,.base.sha,.head.repo.full_name,.head.sha]'
BASE=$(gh api "repos/$REPO/pulls/$PR" --jq '.base.ref | @uri')
SHA=$(gh api "repos/$REPO/pulls/$PR" --jq '.head.sha')
gh api "repos/$REPO/rules/branches/$BASE" --jq '.[] | select(.type=="required_status_checks") | .parameters'
gh api --paginate "repos/$REPO/commits/$SHA/check-runs?filter=all&per_page=100" --jq '.check_runs[] | [.name,.app.id,.head_sha,.external_id,.status,.conclusion,.details_url]'
gh run list --repo wgross19/aio-fleet --workflow control-plane.yml --limit 20
```

If the PR changed between reads, refresh the snapshot. Use the matching run's job list and targeting data. When a failed step matters, inspect that specific job's logs. Never paste entire logs publicly. A base update, new app commit or permission change can make the original result stale.

## Follow a target

1. **Selection.** Check the event and workflow revision. `poll.py` examines same-repository PR heads and current main. Forks are excluded. A PR-list read error can also yield an empty list. Verify the open PR independently. The schedule polls at minute 17 and runs a separate upstream pass at 10:43 UTC. Selected Fleet main changes trigger unseen PR checks without main. Monitor-generated PRs and prepared release PRs can be queued directly. An app push alone does not start a local workflow.
2. **Scope.** Inspect `change_scope.py`, status and path metadata. Unknown changes and publishing require full validation. Only recognized cleanup changes can take the narrow fast path. A docs-only main commit may still cause the poller to inspect recent publish-related history. Confirm the selected components and SHA.
3. **Identity.** `checks.py` computes `repo:sha:policy-hash` from the event and selected configuration. Validate the name, issuer, event, target, external ID, conclusion and associated run. The hash does not encode every line of Fleet. For a changed checker, establish evidence from the relevant revision. Check the deployed match logic. Earlier versions could skip work on a copied external ID from another App. Require the issuer, name, head and external ID together. Scheduled polls skip matching success. Selected Fleet main pushes can skip any matching result.
4. **Execution.** Trace `workflow_jobs.py` and `control_plane.central_check_steps` through validation, caller checks, dependency floor, Trunk, test dependency installation, strict unit tests, image build and strict Docker integration. Inspect skipped floor lookups. A missing file or unrecognized constraint can be skipped by `floors.py` even when the general check succeeds.
5. **Result.** Inspect the trusted validation report, job and completion step. A scheduled duplicate waiting on the same publisher can be deferred by `publish_waits.py`. If queue lookup fails it retains normal targets. Deferral never grants success. Reconcile active, waiting, pending and older runs before requesting another. Do not cancel or approve stale jobs without authority.

## Reproduce locally

Use a trusted checkout and the [development environment](factory-map.md). Use real relative paths and a clean app commit. Previewing the exact plan is useful before running expensive tests.

```bash
APP=honcho-aio
SHA=$(git -C "../$APP" rev-parse HEAD)
python -m aio_fleet validate --repo "$APP"
python -m aio_fleet cleanup-repo --repo "$APP" --verify
python -m aio_fleet control-check --repo "$APP" --repo-path "../$APP" --sha "$SHA" --event pull_request --dry-run
```

Without change metadata this local plan shows the full path. For diagnosis replay the actual file list and statuses with `--changed-files-json`. For example, appending `--changed-files-json '[{"path":"docs/upgrading.md","status":"modified"}]'` to the local dry run selects the narrow path on the current policy. A Dockerfile change selects the full plan. Never substitute this example for the real diff.

For application tests, install `python -m pip install -e '../aio-fleet[app-tests]'` from the app in a disposable test environment. Use the actual generated arguments and tag. A single-image example follows. It assumes `honcho-aio` as the current directory, a local AMD64 Docker runner and the current default arguments. Inspect custom timeouts and CPU requirements first.

```bash
python -I ../aio-fleet/src/aio_fleet/strict_pytest.py tests --ignore=tests/integration --ignore=tests/release -m 'not integration'
docker build --progress=plain --platform linux/amd64 -t honcho-aio:pytest .
AIO_PYTEST_IMAGE=honcho-aio:pytest AIO_PYTEST_USE_PREBUILT_IMAGE=true python -I ../aio-fleet/src/aio_fleet/strict_pytest.py --aio-strict-require-docker tests/integration -m integration --timeout=90
```

Check the image tag used by the fixture, Docker context, mount permissions, timeouts and readiness. Require executed tests, zero failures, zero skips and a valid JUnit report. `strict_pytest.py` checks Docker before integration and rejects empty selections. The three enrolled public apps have an explicit prebuild in `control_plane.py`. A new private prototype may rely on the fixture to build on demand. A cold build can consume the first test's timeout. Review the plan and build the actual fixture tag independently for local testing. If the app uses Fleet's `app_testing.py`, configure its repository root, mount and port mappings, test image and health path explicitly. Review `DockerRuntime` and `ensure_pytest_image` defaults before assuming native architecture. Many existing apps use local helpers. Protect real data and keep secret-bearing environments out of the test process.

When a hosted app validation is requested and authorized, inspect the current `control-plane.yml` inputs. Select the current Fleet main, `mode=control-check`, exact repo key and app SHA, `event=pull_request` and `publish=false`. A hosted `dry_run=true` can still obtain a token, check out code and print a simulated success payload. Inspect executed steps. A dry run cannot satisfy the real check. Setting it false can post checks. Even `doctor --app-checks` writes a permission probe. Use the correct event for a push. Never fake a PR event to replace a required release push. A general poll or upstream monitor can do additional work.

## Triage by symptom

| Symptom | Inspect first | Evidence required to proceed |
| --- | --- | --- |
| Missing or pending app check | Same-repo head, poll output, App installation, queued runs, `checks.py`, completion step | A fresh result from the correct issuer on the intended head |
| Export drift, unresolved XML or cleanup failures | `fleet.yml` vs rendered contract, `validators.py`, `saved_template.py`, `ca_quality.py`, `cleanup.py` | Reviewed generated diff, correct mappings, no retired paths. `--fix` removes files. |
| Unit pass, boot failure | Image actually loaded, service command, init ordering, mount access, credentials, database major, architecture | Minimal reproduced failure and successful user request after restart |
| Historic pull fails | Pinned digest and CPU, empty client configuration, HTTP status, alternate registry and `historical_pull.py` | Identical pinned native bytes. Distinguish transport, anonymous rate limits and digest conflict. Never use a floating fallback. |
| Release PR missing or wrong changes | Monitor strategy, cutoff, tag identity, dependency floor, bot signature, source diff, git-cliff and current ledger | Correct signed changes and event checks. Never use a personal token as a signing fallback. |
| Publish job waits or fails | Route, environment, Fleet and app heads, validation report, package grants, queue and previous registry writes | Fresh identity and authorized operation. An HTTP 404 alone cannot establish package absence. |
| Report green, app absent | Per-app conclusion, source digest, catalog revision, pinned validator and timestamp of primary scan | Independent [delivery checks](catalog-and-support.md) |
| Lost response or partial publication | Run, attempt, writer, ledger head, reservation, receipts and observed tags | [Recovery procedure](release-and-recovery.md). Preserve the original inputs. |

## Change Fleet without weakening its gates

- Start with a failing reproduction on the effective branch. Follow the input from CLI or workflow to validation, state transition and externally observed result. Make a narrow change and test a legitimate success plus invalid and interrupted cases. Preserve signing, issuer checks, immutable action refs, timeouts, concurrency and retry semantics.
- Keep scripts and data separate. Review untrusted PR and upstream code only in an isolated step. Verify the trusted checkout is restored before validating the handoff or performing an authorized write. Shell variables must carry untrusted text as data. Do not give app tests registry tokens. Do not copy hosted runner cleanup commands into a user's working checkout.
- Inspect both manual and poll paths, any composite actions and direct CLI access. Check `publisher_policy.py`, `.github/scripts/require-current-publisher.sh`, `.github/actions/publish-registry-images/` and the authorized destination set together. Test stale Fleet and app heads after approval.
- Use `python -m aio_fleet security audit-workflows --format json` to compare a clean base and proposal. It also scans untracked workflows. A `shell-strictness` finding can mean a single-command step lacks a literal strict-mode directive. Inspect the command, effective shell and exit handling. Report the difference and avoid broad workflow edits unrelated to the task.
- Preserve public dashboard privacy, including hidden state. Maintain tests for redaction and rejected private data. Test-only workflows and synthetic fixtures must never be promotable.

Run focused suites from Fleet, then the full suite. Install git-cliff and Rust. Mirror `ci.yml` for actionlint and OpenTofu. The offline policy check omits live settings and OpenTofu validation.

```bash
python -m aio_fleet.strict_pytest -q tests/test_poll.py tests/test_change_scope.py tests/test_checks.py tests/test_publish_waits.py tests/test_control_plane_workflow.py
python -m aio_fleet.strict_pytest -q tests/test_release_dispatch.py tests/test_release_owner.py tests/test_production_publish.py tests/test_release_rollback.py
python -m aio_fleet infra doctor --skip-tofu
python -m aio_fleet.strict_pytest -ra tests
```

Verify required checks on the resulting PR and compare the merged tree. A docs PR should leave workflows, routes, protected settings and release artifacts alone. Report untested services or missing native coverage explicitly.
