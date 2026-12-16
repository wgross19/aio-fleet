# AGENTS.md

This repository is the fleet control plane for the wgross19 Unraid AIO repos.

## Intent

- Keep shared CI/release/drift policy out of individual app repos.
- Keep app repos focused on app runtime, Docker, XML, docs, and tests.
- Treat `fleet.yml` as the canonical manifest for repo metadata and exceptions.

## Rules

- Prefer reusable workflows and generated thin callers over copied workflow YAML.
- Do not move app-specific runtime logic into this repo unless it is genuinely shared.
- Keep `unraid-aio-template` as the repo bootstrap template.
- Keep `awesome-unraid` as the downstream Community Apps catalog.
- Any publish-related change must preserve integration-test gates.

## Release and documentation review

- Follow [release readiness](docs/release-readiness.md), [required issuers](docs/required-checks.md) and [the active route](production.json). Keep PR validation independent from promotion. A passing trial or checkpoint cannot authorize publication.
- Before changing a public interface, compare the app README, AGENTS, user upgrade and recovery guide, generated manifest, runtime tests, XML, catalog assets and saved-field fixtures. Keep example commands tied to registered packages. Label historical observations and proposed controls.
- Test previous public images and later manual digests with populated copies. Verify both reads and durable writes, interruption safety and rollback on the exact target. Preserve the original evidence. Never replace the qualified bytes during distribution.
- For [single-host recovery](docs/unraid-archive.md), keep storage credentials on the archive host. Recheck the exact native artifacts, predecessor, independent signatures and receipt before transfer. A local restore establishes no offsite redundancy. Retire temporary evidence only against the signed version list after closure and a full check of three published backups.
- Verify catalog propagation independently of image publication. Keep the [production gates](docs/production.md) intact and stop on missing evidence, ambiguous ownership or a stale approval.

## Public Dashboard Privacy Invariant

- Treat the Fleet Update Dashboard issue body, including hidden/base64 JSON state, as public.
- Treat any manifest repo whose `public` field is not exactly `true` as private.
- Never collect or embed private repo GitHub identifiers, PR/issue details, release tags, commit SHAs, Docker Hub/GHCR tags, registry failures, cleanup paths, local branch state, or command strings containing private identifiers in the dashboard.
- Private repo dashboard rows may include only the manifest repo key and redacted status labels such as `private-skipped`.
- Any new dashboard state field must either be generated only for public repos or passed through a whitelist redaction helper before `render_dashboard()`.
- Add or update a regression test that decodes the hidden dashboard state any time dashboard registry, release, activity, cleanup, workflow, or future Fleetbot report fields are added.
