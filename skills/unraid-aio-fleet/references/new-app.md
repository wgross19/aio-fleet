# Create a new application without activating it

Use a separate sibling directory for each checkout. This example uses the fictional `orchard-aio`. Its names illustrate the owner's naming convention. They do not identify a live package, grant a registry destination or establish a supported CPU. Replace them together after [assessing the runtime](runtime-assessment.md).

## 1. Bootstrap independently

Work from the common parent. Confirm the owner, name and visibility. Inspect the current starter files and choose a reviewed commit. Use the [starter copy procedure](https://github.com/wgross19/unraid-aio-template/blob/main/docs/customization-guide.md#create-a-clean-copy) or the equivalent local Bash sequence below. It requires an unused destination.

```bash
(
  set -euo pipefail
  APP=orchard-aio
  REV=$(git -C unraid-aio-template rev-parse --verify 'HEAD^{commit}')
  git -C unraid-aio-template show -s --format='%H %s' "$REV"
  mkdir "./$APP"
  git -C unraid-aio-template archive "$REV" | tar -xf - -C "./$APP"
  git -C "./$APP" init -b main
  git -C "./$APP" remote -v
)
```

Record the printed starter SHA. The copy has no Git history, remote or uncommitted files from the starter checkout. It does contain tracked sample files, including its workflow. Inspect before committing. Remove the copied `.github/workflows` directory from the **derived** app. Keep it in the starter. A workflow-free app receives its required check centrally.

For an authorized remote creation, first read `gh api repos/wgross19/unraid-aio-template --jq .is_template`. If true, [GitHub template creation](https://docs.github.com/en/repositories/creating-and-managing-repositories/creating-a-repository-from-a-template) is available as an alternative to the local export. Verify the resulting revision and files. If false, use the tracked export. After reviewing and committing the local app, [GitHub CLI](https://cli.github.com/manual/gh_repo_create) supports `gh repo create "wgross19/$APP" --private --source "./$APP" --remote origin` from the parent with `APP` set. This creates a remote and configures it. Review the destination before a separately authorized push. Do not run both creation paths or silently enable a repository setting. Resolve an ambiguous creation by checking the remote first.

## 2. Replace starter assumptions

- Rename `template-aio.xml` to `orchard-aio.xml`, replace `assets/app-icon.png`, review the support and sponsorship destinations, project, WebUI, installation help and complete settings. Replace `example-aio`, `yourapp-aio`, `template-aio`, `aio-template`, `APP_EXAMPLE` and the demo secrets. Search hidden files, tests, scripts and sample docs.
- Implement the [runtime and tools](runtime-and-tools.md). Remove the sample web server, unused database hook and sleeping service. Replace startup and readiness with real upstream behavior. Replace the example service's shell sourcing of the writable generated environment file with a strictly parsed, allowlisted data format before privilege drop. Reject malformed input without printing secrets. Update `tests/helpers.py`, the prebuilt tag and integration assertions in lockstep. Retain `Dockerfile`, `pyproject.toml`, `README.md`, `.aio-fleet.yml` and `tests/integration/test_container_runtime.py` for derived checks.
- Rewrite `README.md`, `AGENTS.md`, `CHANGELOG.md` and applicable guides. Remove obsolete samples. Add a linked `docs/upgrading.md`. Include installation, first login, working operation, persisted paths, credentials, backups, rollback and support. Ensure the XML and docs make only demonstrated claims.
- Review [XML and upgrades](xml-and-upgrades.md) before finalizing the interface. Use an accepted category such as `Tools:Utilities` when suitable. The starter's `Tools:` placeholder fails `validate-repo` and can pass `validate-derived`. Set the Docker Hub namespace, URL and icon target from the intended manifest. Never use the starter's sample manifest, tag, diagnostic profile or advertised platforms as proof.
- Adapt the test helper. For a local daemon bind the HTTP test port to `127.0.0.1` explicitly. The starter publishes on all host interfaces and can include raw logs in assertion failures. Use synthetic secrets, redact diagnostics and clean up only owned resources. Fit the readiness deadline **inside** the per-test limit with time for teardown. The starter's 180-second poll exceeds the 90-second example below.

### Write for the next maintainer and the first user

In the derived README lead with the operation the package makes possible, who needs it, bundled services and any separate requirement. Give the exact CA name, tested CPU list, mappings, first-run time and one expected WebUI or API result. Identify the backup and rollback route before the first update. Document upstream vs packaging support and remove any link or badge that points at the starter.

In the app's `AGENTS.md` map the Dockerfile stages, service order, configured UID, upstream pin pair, credential precedence, persistent layout and failure behavior. Name the matching `fleet.yml` entry, shared tool commits, check issuer, actual fixture tag and local tests. Describe the supported upgrade matrix, user docs and when to change Fleet instead. State the app-specific release and catalog limits. Update these details in the same PR as the behavior they describe.

## 3. Model the contract locally

In Fleet, print a planning checklist. Review it as generated suggestions. Its sample commands can request a **public** repository or assume GitHub template mode. They do not create a repo, change the manifest or establish eligibility by being printed.

```bash
APP=orchard-aio
python -m aio_fleet onboard-repo --repo "$APP" --mode new-from-template --shape single-image --local-path-base .. --image-name "dub19/$APP"
```

For local validation, save the following standalone example **outside Fleet**, in `../orchard-review.yml`. Adapt it to the actual runtime. Only the application path points at the sibling working copy. Fleet resolves relative paths from the current working directory. Never replace the live `fleet.yml` with this file.

```yaml
schema_version: 1
owner: wgross19
default_branch: main
awesome_unraid_repository: wgross19/awesome-unraid
defaults:
  unit_pytest_args: tests --ignore=tests/integration --ignore=tests/release -m "not integration"
  integration_pytest_args: tests/integration -m integration --timeout=90
repos:
  orchard-aio:
    path: ../orchard-aio
    github_repo: wgross19/orchard-aio
    public: false
    catalog_published: false
    app_slug: orchard-aio
    image_name: dub19/orchard-aio
    docker_cache_scope: orchard-aio-image
    pytest_image_tag: orchard-aio:pytest
    publish_platforms: linux/amd64
    publish_profile: changelog-version
    release_name: Orchard AIO
    upstream_name: Orchard
    upstream_version_key: UPSTREAM_VERSION
    runtime_healthcheck_markers:
      - urllib.request.urlopen
    # Proposed test interface only. No prior release is claimed.
    saved_template:
      paths: ["/config:rw", "/data:rw"]
      ports: ["8080:tcp"]
      variables: []
      masked: []
      required: ["Path:/config", "Path:/data", "Port:8080"]
    xml_paths:
      - orchard-aio.xml
    catalog_assets:
      - source: orchard-aio.xml
        target: orchard-aio.xml
      - source: assets/app-icon.png
        target: icons/orchard.png
```

This example models a Python health check. Use the real probe, and use the default `curl -fsS` marker when applicable. Never suppress a failing runtime probe by editing a marker alone.

The proposed `saved_template` models the two mounts and listener after removing the example variable. Without this key, Fleet skips both saved-interface comparison and additional field-quality checks in `ca_quality.py`. Adapt it to the test case. Before active registration add a reviewed monitor and resolve the real baseline. Never present this synthetic interface as historical evidence or replace a released contract with it.

## 4. Generate and test the contract

From Fleet, use a trusted environment and a local-only manifest. Inspect `path` and any generator before running it. Preview the output. `--write` overwrites the generated file even if the destination was edited. Review the change before committing.

```bash
APP=orchard-aio
PLAN=../orchard-review.yml
python -m aio_fleet --manifest "$PLAN" export-app-manifest --repo "$APP"
```

After verifying the path, generate and validate. Check each exit status. The copied starter intentionally fails several of these checks before customization. A draft outside the enrolled prebuild list can rely on a slower in-test build. Prebuild the fixture image and verify its use as part of local testing.

```bash
python -m aio_fleet --manifest "$PLAN" export-app-manifest --repo "$APP" --write
python -m aio_fleet --manifest "$PLAN" validate-derived --repo-path "../$APP" --strict-placeholders
python -m aio_fleet --manifest "$PLAN" validate-repo --repo "$APP" --repo-path "../$APP"
python -m aio_fleet --manifest "$PLAN" validate --repo "$APP"
python -m aio_fleet --manifest "$PLAN" cleanup-repo --repo "$APP" --verify
```

After committing the intended application changes in the derived repository, inspect the validation plan.

```bash
APP_SHA=$(git -C "../$APP" rev-parse HEAD)
python -m aio_fleet --manifest "$PLAN" control-check --repo "$APP" --repo-path "../$APP" --event pull_request --sha "$APP_SHA" --dry-run
```

`validate-derived` looks for specific files and placeholders. A wording change can escape it. Search for starter comments and demo behavior even on success. `validate-repo` checks runtime and XML policy. `validate` adds generated manifest and shape checks and can execute a configured generator. A dry run prints commands. None of them proves the real app can serve requests. Execute the tests in [CI and debugging](ci-and-debugging.md).

## 5. Prepare enrollment separately

- For a single wrapper with several dependencies, use one app and multiple monitor entries. Define the provider, repo, stable channel and version argument. Use `notify` for evaluation or an auxiliary dependency. The current three public primary paths in `upstream.evaluate_monitor` require `source: github-tags`, `stable_only: true` and `strategy: pr`. The daily selector requires exactly one such primary matching `upstream_version_key`. Verify actual publication timestamps and dependency floors.
- Match the source identity to its Dockerfile pair. In `fleet.yml` Honcho pairs `HONCHO_VERSION` with `commit_key: HONCHO_GIT_SHA`. FastCRW pairs `CRW_VERSION` with `tarball_sha_key: CRW_TARBALL_SHA256`. GBrain's Bun monitor pairs `BUN_VERSION` with `digest_key: BUN_DIGEST`. A new provider must support immutable resolution, changed-tag rejection and cumulative release notes before automating proposals.
- For a Git submodule review `checkout_submodules`, version-specific ref, gitlink and `upstream_commit_paths`. For multiple independently published images review component contexts, Dockerfiles, cache IDs, tags, suffixes, XML and tests. General manifest support does not expand the protected publisher.
- Reconcile the real Fleet defaults, `infra/github/github-policy.yml`, generated contract, actual visibility, tests and [production integration](production-integration.md). Keep `public` and `catalog_published` explicit. The latter defaults to true when omitted from export. False suppresses ordinary XML sync. Neither flag is a general scheduler or publication lock.
- Coordinate app and Fleet PRs so there is a working validation path before making a new check mandatory. Verify the issuer and actual target. Resolve the first-release route, inventory and rollback policy explicitly. Never invent historical data, or publish a tag just to make enrollment pass.
