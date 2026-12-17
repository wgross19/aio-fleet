# Bring an application into Fleet

Start with a working package, then connect it to shared validation. Plan publishing separately. A new entry in [fleet.yml](../fleet.yml) can change what scheduled jobs select. An application with no public history needs a reviewed first-release path.

Use the [Unraid AIO Fleet field guide](../skills/unraid-aio-fleet/SKILL.md) for the complete procedure. The guides below can be read directly without an agent.

## Choose a starting point

| Situation | Start here |
| --- | --- |
| Evaluating upstream | [Assess the runtime](../skills/unraid-aio-fleet/references/runtime-assessment.md) and record a [brief](../skills/unraid-aio-fleet/assets/runtime-brief.md) |
| New package | [Create an independent copy](../skills/unraid-aio-fleet/references/new-app.md) with a standalone example manifest |
| Existing package | Inventory current writers, CI, published images and [saved settings](saved-templates.md) before proposing a migration |
| Shared tooling | [Bundle diagnostics, the overlay and applicable backup support](../skills/unraid-aio-fleet/references/runtime-and-tools.md) |
| New application channel | [Review protected enrollment](../skills/unraid-aio-fleet/references/production-integration.md) before combining code, policy and live settings |

Use the [local environment](../README.md#work-on-fleet). Run the following from Fleet. The fictional Orchard example prints planning suggestions. It does not create a repository, register an app or confer publishing rights.

```bash
python -m aio_fleet onboard-repo --repo orchard-aio --mode new-from-template --shape single-image --profile changelog-version --local-path-base .. --image-name dub19/orchard-aio
```

Review the suggested commands before using them. They can assume a **public** repository and GitHub template mode. Confirm ownership, visibility and the starter's `is_template` flag. The [starter copy procedure](https://github.com/wgross19/unraid-aio-template/blob/main/docs/customization-guide.md#create-a-clean-copy) also works when the flag is off.

## Define the app contract

Keep app-specific files in the new repository. Replace the services, upstream pins, sample diagnostics profile, image name, helper defaults, tests, XML, icon and documentation. Remove the copied starter workflow from the derived app. Verify the behavior of each remaining service. The starter's example database service sleeps.

Model the contract **locally** first. Inspect [manifest validation](../src/aio_fleet/manifest.py) and [export](../src/aio_fleet/app_manifest.py). Use the [standalone example](../skills/unraid-aio-fleet/references/new-app.md#3-model-the-contract-locally) and adapt the following fields.

| Concern | Review |
| --- | --- |
| Identity | Manifest key, `github_repo`, `path` relative to the command's working directory, `app_slug`, `public` and `catalog_published`. Use explicit Boolean values. |
| Image and tests | `image_name` such as `dub19/your-app-aio`, `docker_cache_scope`, `pytest_image_tag`, `publish_platforms`, native dependencies, actual probe markers, test commands and timeouts |
| Release | `publish_profile`, `release_name`, `upstream_name`, `upstream_version_key`, `image_description`, release suffix and additional paths. Check what the chosen path actually supports. |
| Updates | `upstream_monitor` entries including provider, source repo, version key, separate immutable pin, stability and `pr` or `notify` strategy. Review files in `upstream_commit_paths`. |
| Distribution | `xml_paths`, `catalog_assets` with XML and PNG source and target, historical `saved_template` contract, and any `generated_template` and `generator_check_command` |

A new app has no historical template. Use a clearly labeled proposed interface for local tests. Omitting `saved_template` skips some validation. For an existing package derive the baseline from real shipped XML and retain regression fixtures. Compare host defaults, mode, masks and WebUI manually. Test prior saved fields on populated copies.

## Generate, test and review

1. Preview `export-app-manifest` with the local `--manifest` path before the subcommand. Review the destination. The `--write` variant replaces `.aio-fleet.yml` in the derived app. Check the resulting diff. Keep the source of truth in Fleet.
2. Run the [worked validation sequence](../skills/unraid-aio-fleet/references/new-app.md#4-generate-and-test-the-contract) for a new app or [existing-app checks](../AGENTS.md#local-development) for an enrolled one. Review configured generators as executable code. Inspect `cleanup-repo --verify` results before removing old files. `--fix` and `--remove` can delete local work.
3. Run real unit and integration tests in a disposable environment. Exercise the correct prebuilt tag, every advertised platform, persistent writes, authentication, failure, restart, upgrade and restore. Inspect executed and skipped counts. A `control-check --dry-run` only describes the plan.
4. Replace starter guides with product docs. Include `README.md`, `AGENTS.md`, `CHANGELOG.md` and a linked `docs/upgrading.md`. Document storage, credentials, provider precedence, safe backups, rollback, affected versions and support. Render a support draft and replace generic fields.
5. Plan the [GitHub App](github-app.md), [effective checks](required-checks.md), [GitHub policy](../infra/github/github-policy.yml), validation-only routing and protections before merging active registration. Prove `aio-fleet / required` from the expected issuer on a real app PR. Proposed extra contexts require separate verification. Existing writers and pending approvals need reconciliation.
6. Verify [the release path](release-model.md) and [readiness](release-readiness.md) before any distribution. `public: false` is a reporting boundary. `catalog_published: false` blocks ordinary XML sync. Neither turns off polling. The protected controller expects an explicit app identity, historical versions and a recoverable predecessor. Never fabricate them.
7. Distribute verified images first. Review the matching [catalog change and primary listing](../skills/unraid-aio-fleet/references/catalog-and-support.md). Verify a real install separately from updating a saved configuration.

## Other onboarding modes

- **Existing or rehab.** Use `--mode existing` for an established wrapper. `--mode rehab` and `--shape rehab-only` plan nonblocking work outside active `repos`. For an existing rehab entry, `promote-rehab --repo "$APP" --dry-run --format json` prepares a proposal. It does not edit the manifest. Check the branch, local changes, retired files, tests and proposed controls before moving an app into active automation.
- **Multiple upstreams.** A single image can track several dependencies. Use separate monitors, including notifications for dependencies that need a human decision. A daily candidate requires exactly one stable primary `pr` source matching the upstream version key.
- **Multiple images.** Use `--shape multi-component` for genuinely separate images. Define each component's context, Dockerfile, cache scope, tests, version argument, suffix, registry and XML. Capability in a manifest does not extend the publisher's destination list.
- **Submodules.** For `--shape submodule-backed` review `checkout_submodules`, `submodule_path` and `submodule_ref_template`. Include the gitlink in `upstream_commit_paths`. Verify both the selected revision and any fork-only patches.
- **Destination only.** A downstream catalog can be a dashboard destination without becoming an app or receiving release jobs.
