# Unraid App Factory

Central control plane for building, validating, releasing, and publishing Unraid AIO application images.

Fleet manages FastCRW, GBrain and Honcho. The [daily release preview](docs/daily-release-preview.md) records eligible upstream releases without publishing. Existing protected release workflows remain in control. Read [saved template compatibility](docs/saved-templates.md) before changing a public interface.

Use the [protected publishing runbook](docs/production.md) to inspect a
channel, review the authenticated build, recover a retained image or advance a
release. The [Unraid archive](docs/unraid-archive.md) keeps the three latest
published releases per app on one server. The [cloud archive](infra/archive/README.md)
uses separate accounts and retention locks. Select one policy explicitly.
Both require reviewed enrollment, verified recovery and owner approval.

## Is an update ready?

Follow the [release and upgrade checklist](docs/release-readiness.md). Compare the source XML, [published catalog](https://github.com/wgross19/awesome-unraid), served Community Applications listing and actual saved settings. A green app PR or XML format version alone cannot establish that an upgrade has shipped. The [channel policy](production.json) selects the publisher for each app.

For an installed system, use the [FastCRW](https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md), [GBrain](https://github.com/wgross19/gbrain-aio/blob/main/docs/upgrading.md) or [Honcho](https://github.com/wgross19/honcho-aio/blob/main/docs/upgrading.md) update guide. Keep the previous image and matching, tested data backup until reads and writes survive recreation.

## Architecture

- `unraid-aio-template` bootstraps one app repository.
- App repositories own their Dockerfile, runtime wrapper, XML, tests, and app documentation.
- `aio-fleet` owns shared validation, release, registry, upstream, and catalog policy.
- `awesome-unraid` owns Community Applications-facing XML and assets.

## First setup

```bash
uv sync --extra dev
uv run aio-fleet doctor
uv run aio-fleet validate-template-common --all
uv run aio-fleet status --catalog-path ../awesome-unraid
```

## Onboarding flow

1. Create an app repository from `unraid-aio-template`.
2. Add the app to `fleet.yml`.
3. Export `.aio-fleet.yml` into the app repository.
4. Run central repository and template validation.
5. Test the exact candidate, saved templates, populated upgrades and independent recovery on each supported platform.
6. Verify the applicable release evidence and approvals, then verify public image digests and service behavior.
7. Synchronize the corresponding XML and assets into `awesome-unraid` through review. Verify the primary feed and test both installation paths.

Read the [public CA release readiness guide](docs/distribution.md) for the evidence behind each test, outstanding upgrade risks and production rollout order.
