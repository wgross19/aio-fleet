# Unraid App Factory

Central control plane for building, validating, releasing, and publishing Unraid AIO application images.

Fleet manages FastCRW, GBrain and Honcho. The [daily release preview](docs/daily-release-preview.md) records eligible upstream releases without publishing. Existing protected release workflows remain in control. Read [saved template compatibility](docs/saved-templates.md) before changing a public interface.

Use the [protected publishing runbook](docs/production.md) to inspect a
channel, review the authenticated build, recover a retained image or advance a
release. The [archive guide](infra/archive/README.md) covers locked storage
and independent recovery. Each channel starts on its existing route. The
new controller requires explicit enrollment and owner approval.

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
5. Build and test the image.
6. Publish only after the required checks pass.
7. Synchronize the validated XML and assets into `awesome-unraid`.

Read the [public CA release readiness guide](docs/distribution.md) for the evidence behind each test, outstanding upgrade risks and production rollout order.
