# Author the image and bundle Fleet tools

Read the [starter Dockerfile](https://github.com/wgross19/unraid-aio-template/blob/main/Dockerfile), the real upstream entrypoint and the application Dockerfile side by side. Preserve the upstream's supported initialization, upgrade and shutdown semantics. Make app-specific behavior testable in the app. Land reusable helpers and their tests in Fleet before pinning consumers.

## Image and process contract

1. **Reproducibility.** Pin the Dockerfile frontend, each external stage and tool download. Resolve an image index that actually contains all selected platforms. Record the upstream release version in a stable argument and pair it with a commit, source archive checksum or image digest. For an upstream bump update both members of the pair. Avoid floating dependency refreshes and build credentials in `ARG`, layers, labels, cache, logs or provenance.
2. **Runtime selection.** Check shell, package manager, libc, filesystem permissions, certificates, time zone, CPU features, pre-existing `USER` and `CMD`, binary dependencies and platform-specific package names. Test executable format in the final image. Separate the builder from the runtime. Explicitly fail unsupported architectures.
3. **Process layout.** For the standard s6 wrapper use `rootfs/etc/cont-init.d/` for ordered, idempotent setup and `rootfs/etc/services.d/<service>/run` for foreground services. Ensure the files are executable in the built image. Use `exec`, bounded dependency checks, an unprivileged service UID and a writable HOME. Use a finite startup allowance and stop on failed stage two. The standard primary Dockerfile expects `ENTRYPOINT ["/init"]`, `S6_CMD_WAIT_FOR_SERVICES_MAXTIME` and `S6_BEHAVIOUR_IF_STAGE2_FAILS=2`. Fleet has a distinct `tini` validation path. Adopt it only with a matching process model and tests.
4. **Storage and secrets.** Initialize only confirmed fresh targets. Detect old layouts before making directories. Protect generated secrets with restrictive permissions and atomic writes. Preserve explicitly supplied values and existing persisted credentials, and document conflicts. Read settings as data. Do not execute a writable mount as shell code. Avoid recursive ownership changes across shares. Keep two containers from migrating the same store at once.
5. **Readiness.** Match the process port to `EXPOSE`, the health probe and XML target. Separate the public host port from the internal listener. Probe required services without relying on a paid provider. Check startup with a slow database and later a dead worker. Verify an authenticated operation independently of Docker health. For s6 the default marker is `curl -fsS`. Set `runtime_healthcheck_markers` for an actual alternative.
6. **Failure handling.** For wrappers using the `aio_secret` protocol inspect `validators.bootstrap_failures`. Invalidate the volatile ready marker before secret initialization and write it only after success. Dependent initialization scripts must stop before touching storage on failure. With `S6_KEEP_ENV=1`, avoid assuming `/run/s6/container_environment/` exists. Test the actual environment seen by the service as well as the init script.

## Select and pin each tool

| Tool | Source and purpose | Consumer obligations |
| --- | --- | --- |
| `aio-base` and `aio-harden` | [Build-only overlay](https://github.com/wgross19/aio-fleet/tree/main/infra/aio-base) providing s6 and apt helpers | Use a reviewed version plus index digest. Copy `/aio-overlay/` into a compatible final image. Use `aio-harden pre` before apt work and `post` after it in the same layer. The helper assumes Debian-style apt paths. |
| `aio` | [Rust CLI](https://github.com/wgross19/aio-fleet/blob/main/infra/runtime/aio.rs) providing local diagnostics | Build a supported compile-time profile. Verify the fetched file by SHA-256 and copy the binary to `/usr/local/bin/aio`. Check the actual binary in each final image. |
| `aio backup` | [Stateful Python helper](https://github.com/wgross19/aio-fleet/blob/main/infra/runtime/backup.py) called by selected profiles | Supported layouts and database tooling are explicit. Check the reviewed pin pair, dependencies, mounted recovery paths and restore protocol. No generic database support is implied. |
| CI probes | Fleet `infra/runtime/` fixtures and replay programs | Exercise test containers from the trusted harness. Keep synthetic providers, evaluation scripts and test credentials out of customer images. |

The starter and FastCRW show the overlay pattern. Check any existing independent s6 installation before changing it. Verify the overlay against `src/aio_fleet/base_transfer.py` and [the base guide](https://github.com/wgross19/aio-fleet/blob/main/infra/aio-base/README.md). A missing GHCR predecessor is an operator issue. Never republish a shared version to solve an application build.

## Add a real diagnostics profile

The known CLI profiles are explicit. Check the pinned file, since Fleet main and consumer versions can differ. A binary compiled with an unknown name can compile successfully and exit **64 even for version**.

1. Define the new app's checks in `infra/runtime/aio.rs`. Update both profile acceptance and `inspect`. Include precise mount targets and service ports. Use `fail` for unmet required conditions, `notice` for optional ones and fixed, actionable advice. Keep input, secrets, paths chosen by the user, PII and logs out of reports. Account for old valid layouts and nondefault listeners.
2. Extend `tests/test_runtime_pilot.py` with the profile, valid and invalid settings, consistent exits and sentinel redaction on both streams. Match the required check names in `release_build.REQUIRED` as part of separate production integration. Check [the enrollment guide](production-integration.md) for other explicit maps. Do not claim a profile is present until the consumer pins a reviewed commit that includes it.
3. From Fleet, compute the source checksum from the committed blob, independently of any working copy changes. This read-only example uses the starter's historical pin. Substitute the reviewed full commit for a real app.

```bash
FLEET_REV=9b0753d5589b43e5a8cc87a081b016609cb24cdb
python - "$FLEET_REV" <<'PY'
import hashlib, subprocess, sys
ref = sys.argv[1]
blob = subprocess.check_output(["git", "show", ref + ":infra/runtime/aio.rs"])
print(hashlib.sha256(blob).hexdigest())
PY
```

If a shallow clone lacks the object, retrieve the reviewed revision before computing the hash. The example's checksum is `c687f0cfc15a7e62b104120019a3cdd1180ec2bd587c06b5d9eb81f78a0edf8a`. It only identifies that exact file.

4. Follow the starter's `aio-diagnostics` stage. Use a pinned Rust builder, a full commit in the raw GitHub URL and `ADD --checksum=sha256:…` or a download with an independent failure-checked checksum. Compile with `AIO_PROFILE=<reviewed-app-key> rustc --edition=2021 -Dwarnings -O -Cstrip=symbols /build/aio.rs -o /build/aio`. Copy the binary into the correct final stage. Ensure the architecture and dynamic loader match. Do not simply rename `template-aio`.
5. On a disposable running instance, compare `aio version` with the expected profile. `aio config validate --json` checks settings and mount presence. `aio doctor --json` and `aio status --json` also check local listeners. Validate required names and outcomes. `aio diagnostics export` intentionally emits a report even with failed checks. Parse its contents. Test with a fake sentinel and verify stdout, stderr and serialized output. A listener cannot prove an authenticated operation or a durable host mapping.

### Update an existing consumer

Compare each old and new blob with `git diff OLD NEW -- infra/runtime/aio.rs` in Fleet using the two reviewed commits. Determine which behavior actually changed for this profile. In the app update only the Rust download URL and its matching checksum. A Dockerfile can reuse one Fleet SHA for both `aio.rs` and `backup.py`. A global replacement can move an independently reviewed backup helper. Verify the separate checksum and the allowed pin in `validators.py`. Keep the profile unless the contract intentionally changes. The displayed CLI version can stay the same across commits. Verify the downloaded bytes and the changed behavior inside the resulting images.

## State and recovery

The existing backup helper handles **GBrain and Honcho**. Its CLI launches `/usr/bin/python3 -I /usr/local/lib/aio-backup.py`. It expects PostgreSQL 17 tools, `gosu` and app-specific components. Verify the exact consumer revision. `validators.recovery_helper_failures` checks reviewed commit and checksum combinations for the applicable packages. GBrain requires the socket-aware variant.

- Verify PostgreSQL with a supported backup and `pg_verifybackup`. Honcho also verifies Redis data and application files. GBrain includes home state, document files and Caddy state. Inventory authoritative storage, external services, certificates, credentials and host settings that may require separate handling. A successful file checksum cannot guarantee cross-service consistency under writes.
- For supported wrappers use a dedicated persistent `/backups` mapping. On a disposable source exercise `aio backup create`, `aio backup list` and `aio backup verify POINT`. For `aio backup restore POINT` provide a distinct **empty** `/restore` mapping. The helper materializes a verified copy. Start an isolated instance using the documented target layout, check ownership and credentials, authenticate, read, write, restart and verify again. Never target the running database.
- Keep scheduling opt-in. Local application-data backup counts are independent of Fleet's three-release image archive. Do not inherit retention, include private user data in Fleet, or install a backup service for an unsupported app by copying another profile.
- For a new database or file format, implement and test a consistent snapshot, versioned schema, integrity check, invalid-input refusal, restore to a new target, interruption recovery and safe retention. Decide explicitly which features the app can advertise. Validate them in the final container, including missing mounts, corrupt input, wrong identity, old major versions and nonempty destinations.

Finish with [the compatibility matrix](xml-and-upgrades.md). Keep the current working image available until recovery and persistent writes have been proven.
