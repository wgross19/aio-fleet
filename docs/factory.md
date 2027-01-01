# Review a release with Fleet

Use `aio-fleet factory` to check a package or inspect a release. These commands cannot request a build, reserve a release, approve a job, change a registry, merge a PR or close a channel. The existing [protected controller](production.md) retains those permissions.

## Try the synthetic example offline

With Fleet installed, run this from the Fleet checkout. A source checkout with dependencies installed can also use `PYTHONPATH=src python -m aio_fleet` in place of `aio-fleet`.

```sh
aio-fleet factory check tests/fixtures/factory/index.json tests/fixtures/factory/receipts.json \
  --repo example/parcel-aio --version v1.2.4-aio.1 \
  --source aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --digest sha256:8d651783016aa84c2196293f1542a15333be38ff4219f674fff6e99f0152bea8 \
  --platform linux/amd64 --require search
```

The [index](../tests/fixtures/factory/index.json) and [receipts](../tests/fixtures/factory/receipts.json) describe a fictional package. They contain metadata only. Copy the two files to any private directory to repeat the check with the installed CLI. Change one test result to `skipped` in a copy to see a hold.

For another package, supply its exact OCI index bytes and the existing Fleet receipt mapping keyed by platform. Take the expected repository, source commit, version, index digest and platforms independently from the reviewed build. Repeat `--platform` for a second architecture and `--require` for each additional test. The CLI prints a Markdown report to standard output. Keep private inputs out of shared logs.

- Every requested CPU needs its own matching platform digest and receipt. A missing platform, an extra platform, a duplicate JSON key or a failed or skipped check blocks review.
- The default stateful profile includes backup, restore, prior reads, new writes, restarts, credentials and interrupted migration. Use `--profile stateless` only for a package with no persistent state. Both profiles keep the common test requirements.
- This local check compares the supplied claims. It cannot authenticate the issuer, inspect image layers, establish actual test execution or enroll a repository. It has no connection to the production decision. Never submit synthetic files as evidence.

## Inspect an enrolled channel

Run from the trusted Fleet checkout with read access and its own source on the Python path. Use an editable installation or replace `aio-fleet` below with `PYTHONPATH=src python -m aio_fleet` so the preview can identify the controller revision. Substitute an approved channel and actual pins. Run the commands separately at the corresponding stage. Only the offline check supports arbitrary package names.

| Command | Work performed | Result |
|---|---|---|
| `aio-fleet factory status APP --json` | Read the existing protected ledger and check its head again. Recheck public results when available. | Current checkpoint, recommended next inspection and any hold or schedule warning. Omit `--json` for text. |
| `aio-fleet factory preview APP VERSION NEW_DIRECTORY --upstream BARE_REPO` | Compare the eligible source, both proposed edits, previous releases, scope and required checks. | A private source review, existing JSON preview and both patches. No reservation. |
| `aio-fleet factory collect APP RESERVATION PRIVATE_DIRECTORY` | Look up existing first-attempt runs once. Verify available original artifacts with the existing collector. | A Markdown summary beside the original JSON review, or a pending result. Reuse the directory. |

Use directories outside Fleet. Preview requires a new directory. Collection needs the exact current clean Fleet main and an authorized, source-bound reservation. Existing reports must match on repeat collection. Preserve a conflicting copy and investigate. Native build evidence is only one component of field qualification. The existing [qualification rules](qualification.md) still apply.

Preview puts the proposed source and release metadata in a single review. Check both diffs, the controller and base revisions, upgrade paths and all relevant risks. A missing bare upstream comparison or an unknown change keeps extended coverage. Source edits, merge checks and binding remain separately protected.

**Exit codes.** Zero means the inspection succeeded, including when an external scan is still pending. One means a hold or invalid evidence. Two means the read-only collector needs more results or the command arguments are invalid. Never use the exit code as permission to publish.

## Recover without repeating work

| Observation | Next step |
|---|---|
| Writer present | Keep the fence. Check the run, exact ledger head and outstanding credentials before separately authorized recovery. |
| Source bound | Collect before requesting a build. Investigate failed, duplicate or uncertain runs. |
| Build bound or transfer interrupted | Preserve original bytes and receipts. Compare both registry states before recovering. Never substitute a rebuild. |
| Distribution recorded | Verify both destinations. Locate the public smoke run before requesting another. |
| Smoke verified | Reconcile any existing release and its exact commit. |
| Catalog or feed pending | Recheck later. Only an exact validated merge, served files and post-merge primary scan can support finish review. |
| Delivery verified | Review protected finish separately. Check scheduled archive retention after closure. |

The checkpoint warning appears when an active delivery has no recent successful scheduled checkpoint start within two hours. The warning concerns the scheduler only. It does not prove a delivery job ran or that the feed is current. Status does not run a background watcher.

## Test a platform change

```sh
PYTHONPATH=src python -m aio_fleet.strict_pytest -q tests/test_factory.py
```

Tests use synthetic registry responses, a disposable SQLite database and an in-memory catalog. They exercise the real Fleet policy and transfer loop with a test-only package. An in-memory owner review exercises the existing decision verifier against changed scope, substituted images, wrong reviewers, reruns and expiration. Network, child processes and qualification dispatch are blocked inside the tests. The existing CI test step discovers this suite automatically.
