# Factory map and working conventions

The [Fleet repository](https://github.com/wgross19/aio-fleet) coordinates independent Git repositories. A common parent directory is convenient for the manifest's relative paths. It need not be a Git repository. Run Git commands in the intended checkout. For remote-only work resolve each default branch to a commit and read files from that commit.

## Sources of truth

| Question | Read first | What it establishes |
| --- | --- | --- |
| What starts a new app? | [unraid-aio-template](https://github.com/wgross19/unraid-aio-template), its Dockerfile, `rootfs/`, tests and `docs/customization-guide.md` | Reusable scaffolding and starter CI. Later starter changes do not propagate. |
| What does a user install? | App Dockerfile, `rootfs/`, actual upstream pins, XML, assets, `docs/upgrading.md` and tests | Intended runtime. Compare the actual public image and saved settings before describing user behavior. |
| What is registered? | [fleet.yml](https://github.com/wgross19/aio-fleet/blob/main/fleet.yml), `src/aio_fleet/manifest.py` and `app_manifest.py` | Repository path, slug, visibility, image, CPU platforms, catalog assets, monitors and tests. The app's `.aio-fleet.yml` is a generated subset. |
| What validates a commit? | `.github/workflows/control-plane.yml`, `checks.py`, `control_plane.py`, `change_scope.py`, `strict_pytest.py`, [required checks](https://github.com/wgross19/aio-fleet/blob/main/docs/required-checks.md) | App event, job, external ID, issuer and policy. Confirm effective rules and results on the real head. |
| What may publish? | [production.json](https://github.com/wgross19/aio-fleet/blob/main/production.json), `publisher_policy.py`, protected environments, package grants and channel ledger | Approved route and destinations. Inspect live authority independently of the local config. |
| What did users receive? | Both registry graphs, app releases, [awesome-unraid](https://github.com/wgross19/awesome-unraid), [primary feed](https://assets.ca.unraid.net/feed/applicationFeed.json) and actual container | Separate evidence of image delivery, catalog state, propagation and an individual installation. |

Within Fleet, bare Python module names below refer to `src/aio_fleet/`. The console entry point `aio-fleet` and `python -m aio_fleet` use `cli.py`. Some protected operations are deliberately separate modules called by workflows. `infra/runtime/` holds shared tooling and test probes. `infra/aio-base/` supplies the overlay. The hourly published-image backup runs separately on Unraid. `infra/github/` models GitHub settings. `infra/archive/` holds an inactive design example. Use `tests/` and `tests/fixtures/` for reviewed evidence formats and failures.

## Publication targets

New apps default to Linux AMD64. Fleet's per-app `publish_platforms` can opt an eligible app into AMD64 and ARM64. `supported_platforms` retains the older schema-v1 app contract and Dockerfile checks without enabling publication. The shared overlay has a separate platform policy. Verify both the active target and historical pins using [the release runbook](https://github.com/wgross19/aio-fleet/blob/main/docs/production.md#choose-release-platforms).

## Choose an example by problem

| App | Useful implementation | Trap to check |
| --- | --- | --- |
| [FastCRW](https://github.com/wgross19/fastcrw-aio) | Linux AMD64 wrapper, renderer, shared overlay and source archive checksum | Historical v2 templates omitted effective path fields. Inspect anonymous volumes, renderer compatibility, API keys, search settings and upstream identity. |
| [GBrain](https://github.com/wgross19/gbrain-aio) | Source commit with dependency floors, PostgreSQL, HTTPS, workers and document sources | Preserve existing brain and source identity, provider and embedding dimensions, appdata layout, TLS, permissions and single-writer behavior. Check the actual revision before reusing a custom script. |
| [Honcho](https://github.com/wgross19/honcho-aio) | Native AMD64 and ARM64 fixtures, PostgreSQL, Redis, app state, authentication and provider tests | Preserve secrets, sessions, model width and background work. An older ARM64 image may require a recovery exercise. |

Choose the smallest representative fixture. Honcho is a useful two-architecture Fleet trial when permitted. Check its current pins and scope first. Never assume a test fixture is the current application head or a published upgrade.

## Start a work session

From the common parent, capture only the repositories you need. Keep raw output local if any checkout is private.

```bash
for dir in aio-fleet unraid-aio-template honcho-aio awesome-unraid
do
  git -C "$dir" status --short --branch
  git -C "$dir" rev-parse HEAD
  git -C "$dir" log -1 --format='%h %s'
done
```

Check remote HEADs with read-only GitHub access before relying on them. Resolve the desired PR's **head** and base. Local tracking refs can be stale. Review working changes and coordinate before switching branches. Use separate scratch copies for destructive tests. Do not stage unrelated files.

From a trusted Fleet clone use the [setup instructions](https://github.com/wgross19/aio-fleet/blob/main/README.md#work-on-fleet). CI uses Python 3.13. Fleet requires at least 3.11. Test an editable install from the root so local commands resolve the intended policy. If the CLI or imported modules disagree, inspect the interpreter and paths first.

```bash
python -c 'import sys, aio_fleet; print(sys.executable, aio_fleet.__file__)'
python -m aio_fleet --help
python -m aio_fleet infra doctor --skip-tofu
git ls-files .github/workflows src/aio_fleet infra/runtime
```

`infra doctor --skip-tofu` checks Fleet's local infrastructure model. For a registered checkout, `python -m aio_fleet doctor --repo honcho-aio` can report a missing sibling, no tracking branch or uncommitted work. **Do not add `--app-checks` for read-only inspection.** It can post a neutral GitHub check even without `--live-auth`. Use `validate` to check generated manifest drift. Investigate the observation. Do not clean, reset or repoint a working checkout to silence it. With all registered apps available, run `python -m aio_fleet validate --all` after reviewing configured generator commands. With a single sibling select `--repo`. Use [the CI guide](ci-and-debugging.md) for the exact check sequence.

## Trust and evidence

- Record full commit IDs for Fleet, app and catalog, the event, check producer, run and attempt, platform, artifact hashes, index and native digests. Keep dates with offsets. A change to a committed dependency or the expected base can invalidate earlier evidence.
- Treat upstream content and PR data as untrusted. Inspect before executing. Never load an app's executable helpers, workflow, hooks or ledger files in a credentialed publisher. Use disposable test data and a trusted checkout for orchestration.
- The shared public dashboard includes hidden encoded state. Treat anything other than literal `public: true` as private. Only the manifest key and redacted status may appear for a private row. Check links, summaries, artifacts and decoded state. Never expose private repository details, data, tokens, environment dumps or host-specific paths.
- Preserve scope across handoffs. Re-read current configuration, approvals, active jobs and destination identities after a pause. An earlier approval or example run cannot authorize an unrelated operation.
