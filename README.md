# Unraid AIO Fleet

**Build, test and distribute all-in-one applications for Unraid.** Fleet is the shared Python CLI and GitHub Actions project behind the Unraid App Factory. It checks application changes, follows upstream releases, verifies container images and coordinates updates to the Community Applications catalog.

## Installing or updating an app?

Start in the **Apps** tab in Unraid or browse the [published catalog](https://github.com/wgross19/awesome-unraid). You can use these apps without installing Fleet. Check the guide for your application before replacing a container.

| Application | First install | Existing installation |
| --- | --- | --- |
| FastCRW | [Search and scraping](https://github.com/wgross19/fastcrw-aio#readme) | [Check storage, renderer and API settings](https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md) |
| GBrain | [Knowledge service](https://github.com/wgross19/gbrain-aio#readme) | [Preserve the brain, database and source identity](https://github.com/wgross19/gbrain-aio/blob/main/docs/upgrading.md) |
| Honcho | [Memory service](https://github.com/wgross19/honcho-aio#readme) | [Keep data, signing keys and provider settings together](https://github.com/wgross19/honcho-aio/blob/main/docs/upgrading.md) |

Unraid can reuse an older [saved template](docs/saved-templates.md) when you update an image. Check the actual host mappings and keep a tested copy of the matching data and previous image. Two XML files marked `version="2"` can expose different settings.

New application releases target **Linux AMD64** for 64-bit Intel and AMD systems. ARM64 users should pin an existing, tested version or digest before updating. An AMD64-only `latest` has no native ARM64 image. Fleet preserves existing versioned images and their digests. See [release platforms and upgrade guidance](docs/production.md#choose-release-platforms).

## How a change reaches users

1. **Package the runtime.** The [starter](https://github.com/wgross19/unraid-aio-template) seeds one application repository. Each app owns its Dockerfile, services, tests, XML, icon and user guides.
2. **Check the change.** [Fleet's manifest](fleet.yml) describes the packages. The [control plane](.github/workflows/control-plane.yml) checks the application commit and reports `aio-fleet / required` on that commit. App PR checks run with publishing disabled.
3. **Verify the release.** Follow the [active channel policy](production.json). Test supported architectures, upgrades from populated installations and recovery. Verify the published image in Docker Hub and GitHub Container Registry (GHCR).
4. **Distribute the matching template.** Review the XML and icon in [awesome-unraid](https://github.com/wgross19/awesome-unraid). Confirm the [primary Community Applications feed](https://assets.ca.unraid.net/feed/applicationFeed.json) has picked them up. A merged PR alone cannot confirm delivery.

Check [each channel's route](production.json) before acting. A hold pauses publishing. The [protected controller](docs/production.md) requires separate enrollment and approval. The [daily preview](docs/daily-release-preview.md) and qualification trials provide evidence for review.

## Review a release

Run `aio-fleet factory --help` for offline package checks, source previews, evidence collection and recovery status. The [standalone example](docs/factory.md) uses a synthetic package and needs no application checkout, Docker daemon or credentials.

## Work on Fleet

Use a trusted clone with Git and Python 3.11 or newer. CI uses Python 3.13. From the repository root, set up an isolated environment and check the local policy files.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]' 'git-cliff>=2,<3'
python -m aio_fleet --help
python -m aio_fleet infra doctor --skip-tofu
```

For an application check, place its clone alongside Fleet. This example reads the sibling Honcho checkout. Review any configured generator before running validation.

```bash
python -m aio_fleet validate --repo honcho-aio
python -m aio_fleet cleanup-repo --repo honcho-aio --verify
```

## Use the agent field guide

The [Unraid AIO Fleet skill](skills/unraid-aio-fleet/SKILL.md) links nine task guides plus reusable [runtime](skills/unraid-aio-fleet/assets/runtime-brief.md) and [release](skills/unraid-aio-fleet/assets/release-record.md) worksheets. Read the Markdown directly or install the entire `skills/unraid-aio-fleet` directory in your agent's skills folder. Include `references/`, `assets/` and `agents/`. For Codex using a personal `$CODEX_HOME/skills` directory, copy a reviewed revision there under `unraid-aio-fleet`. Review changes before refreshing an installed copy.

Example request for a new package

> Use $unraid-aio-fleet to assess this upstream release. Identify the minimum services and persistent data, check AMD64 and ARM64 support, and plan a local prototype. Leave registration and publication for review.

## Contributor guides

- **Package a new app** with [onboarding](docs/onboarding.md) and the [worked starter example](skills/unraid-aio-fleet/references/new-app.md).
- **Change CI or diagnose a run** with [AGENTS.md](AGENTS.md), the [architecture](docs/architecture.md), [operator guide](docs/fleet-operations.md) and [required checks](docs/required-checks.md).
- **Review an update** with the [release model](docs/release-model.md), [readiness checklist](docs/release-readiness.md) and [distribution evidence](docs/distribution.md).
- **Handle a failed qualification** with the [unpublished source procedure](docs/production.md#retire-an-unpublished-source). It preserves release history and requires separate approval before an unshipped source can be retired.
- **Investigate recovery** using the [Unraid archive](docs/unraid-archive.md) or [shared base procedure](docs/base-enrollment.md). Protected promotion uses seven-day GitHub Actions artifacts. The hourly SeaweedFS job retains the last three published releases per app, including the current version. An image archive cannot restore a user's database.

Report an app-specific problem in the application repository. For a Fleet problem, include the public commit, workflow, failed step and sanitized reproduction. Keep secrets, saved user XML and private installation details out of issues.
