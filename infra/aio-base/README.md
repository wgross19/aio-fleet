# Shared s6 overlay

This build stage supplies a checksum-verified s6-overlay root filesystem and the `aio-harden` helper for apt sources, retries, timeouts and certificate cleanup. It does not run an application. The [starter](https://github.com/wgross19/unraid-aio-template/blob/main/Dockerfile) and [FastCRW](https://github.com/wgross19/fastcrw-aio/blob/main/Dockerfile) use a pinned overlay. Check each consumer's Dockerfile independently. GBrain and Honcho currently install s6 in their own builds.

## Use the reviewed image

Verify the version and index digest against [the transfer baseline](../../src/aio_fleet/base_transfer.py). Pin each consumer explicitly. This example shows the reviewed overlay reference. Replace the upstream placeholder and install only the packages the application requires.

```dockerfile
FROM dub19/aio-base:s6-3.2.1.0@sha256:203e643ac3360e7c0930aa007fcaa0780d69cb068b5ce1bfe55bf1dfa4f36126 AS aio-base
FROM <pinned-upstream-image>
COPY --from=aio-base /aio-overlay/ /
RUN aio-harden pre \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y dist-upgrade \
    && aio-harden post
ENTRYPOINT ["/init"]
```

`/aio-overlay` contains the platform-specific s6 files and `/usr/local/bin/aio-harden`. Test the consumer's startup, health, shutdown, update and recovery behavior on each supported architecture.

## Review a base change

1. Update [the Dockerfile](Dockerfile) and checksums or [the helper](aio-harden) through review. Select a new immutable version in [the workflow](../../.github/workflows/aio-base.yml) for a changed image. Do not overwrite an existing version.
2. The PR builds a multi-platform OCI archive and rehearses a transfer to two disposable local registries. The PR cannot publish. An edit limited to this README still runs that rehearsal and does not request a deployment after merge. Changes to other files under `infra/aio-base/` still trigger the main workflow.
3. Follow [the base distribution runbook](../../docs/distribution.md#shared-base-overlay). On main, a read-only check of both public registries must succeed before a deployment can request approval. Verify the previous version and stable tags in Docker Hub and GHCR. The protected job repeats the check before login. A missing, private or conflicting predecessor requires separate review. Never initialize a missing package through the normal writer.
4. After a successful protected transfer, verify the same index and platform digests at both destinations. Review the new baseline constants and consumer pins in follow-up PRs. Consumers keep their pinned bytes until their own upgrades are tested and published.
