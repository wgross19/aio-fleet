# Saved Unraid templates

Fleet checks source and catalog XML against each app's stable interface in
`fleet.yml`. Keep this baseline in Fleet so app pull requests cannot grant
themselves an exception. The checks protect container targets, protocols,
mount modes, variable names, masked fields, stable image selection and optional
inputs. Host paths and values are user choices.

For users, start with [the three update and rollback guides](release-readiness.md#start-with-the-installation). A new catalog field may never appear in a saved installation. Compare actual mounts, listener mappings and environment names before any recreation. Keep saved values private.

## How to interpret the fixtures

The [catalog snapshot](https://github.com/wgross19/awesome-unraid/tree/481b5f358a40be6c471cec341de773c83518bcc2)
covers 23 revisions of the three XML paths, grouped into nine sets of fields.
Each revision in `tests/fixtures/catalog-history.yml` identifies a commit in
that repository. To reproduce a case, read `<app>.xml` at that commit and
pass its parsed root to `aio_fleet.saved_template.interface`. The fixture
stores sets relative to a fixed reference. Subtract absent entries and add
legacy entries. Keep this reference fixed when evolving the Fleet baseline.

Unraid [6.12.10](https://github.com/unraid/webgui/blob/6.12.10/emhttp/plugins/dynamix.docker.manager/include/Helpers.php#L108-L166)
and [the inspected WebGUI revision](https://github.com/unraid/webgui/blob/710b0f0b75dcae42171b544574fd1bd237785983/emhttp/plugins/dynamix.docker.manager/include/Helpers.php#L270-L343)
read legacy volume and networking entries only for templates other than v2.
The FastCRW reference therefore has no effective v2 path fields. The legacy
entries do not prove the presence of bind mounts. Verify actual mounts before
recreating an older container. Adding a host path can hide existing files.

## Interpreting replay results

The [native storage trial](../.github/workflows/migration-replay.yml)
checks all six GBrain layout groups twice, including /my-brain and /data/aio
without AIO_APPDATA. When the saved parent reservation is missing, existing
records must remain readable and a rejected write must leave no row or file.
Preserve the original reservation and writer state. Never invent a replacement. Test the prior two stable images,
custom host mappings, credential preservation and recovery independently.
Hold the stable tag whenever proof is missing. Hold manual migrations except
for the [protected GBrain .607 procedure](production.md#gbrain-assisted-postgresql-migration)
on its one reserved AMD64 release. It requires a verified unchanged refusal,
a separate offline migration, independent matching-image recovery and a
public warning before approval. It grants no saved-template exemption.

## FastCRW anonymous storage rehearsal

The five historical FastCRW v2 templates have no effective path fields.
The three tested public images declare Docker volumes at `/config` and `/data`.
Inspect the actual mounts before replacing any container. Do not assume an
empty host directory contains the old data or remove the original volumes.

[The hosted rehearsal](../.github/workflows/fastcrw-rehearsal.yml) starts
each digest without explicit mounts and requires two distinct volumes. It
stops the old container, copies both read-only sources to fresh temporary
bind directories, and checks hidden markers and file ownership and modes.
It exercises search, rendered scrape and writes on the replacement and
checks persistence after recreation. Finally it restarts the original to
verify that the old data is independent of writes on the copy.

This exercises synthetic data on a disposable Linux runner. It cannot
identify a user's mounts, verify a live Unraid backup or authorize migration.
An original container can only recover the state before the copy. Preserve
and reconcile subsequent writes separately before any rollback.

## FastCRW saved settings before an upgrade

A [later compatibility run](https://github.com/wgross19/aio-fleet/actions/runs/49691916235) replayed all five revisions on AMD64 builds with v0.49.3 and v0.56.2. The updated wrapper preserves an allowed internal port, strips obsolete default engine strings and refuses custom lists before rewriting configuration. Confirm the destination image contains this fix and that the container and host mapping agree. A custom list still requires a decision. Test on a copy and keep the previous image usable.

### How to check an updated wrapper

The [v0.56.3 trial](https://github.com/wgross19/aio-fleet/actions/runs/49850665053) reused the [native build artifact](https://github.com/wgross19/aio-fleet/actions/runs/49845270405) on AMD64. It verified Docker health, `aio doctor`, protected search with two keys and retained files with the original defaults, an internal listener on 3311, blank fields and current fields. Both custom engine settings stopped startup separately. Restoring the original defaults recovered access.

For an existing installation, keep the host mapping and the saved internal listener consistent. Verify both Docker health and the API on that port. A closed port 3000 is expected when the application listens on 3311. With the current template, use 3000 inside the container and choose the host port in Unraid. Check the [upgrade guide](https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md) before recreating either volume.

The [saved-settings rehearsal](../.github/workflows/settings-replay.yml) and [release qualification](../.github/workflows/qualified-build.yml) use the same [FastCRW probe](../infra/runtime/settings_replay.py). These runs use disposable settings. Test the actual release and the saved Unraid template separately.

### Earlier wrappers with a fixed health check

The following workaround applies to the earlier wrapper. Keep a copy of the saved settings and confirm the actual fields in Docker Manager.

The [native settings rehearsal](https://github.com/wgross19/aio-fleet/actions/runs/49684897081/job/153043556906)
used the v0.56.2 candidate at `831cdc4`. The two earliest template revisions
exposed fields that can prevent a healthy start. Fleet rejects these fields
in source and catalog XML even if a template makes them optional. Fleet
does not inspect or edit an installed template on your server.

1. Save a private copy of your template and verify a restorable backup of both
   actual volumes. Keep the existing container and its image available for rollback.
2. Inspect the saved variables before recreating. The old string defaults for
   `CRW_SEARCH__GITHUB_ENGINES` and `CRW_SEARCH__RESEARCH_ENGINES` failed
   to parse. Record any custom choices and remove both obsolete fields from
   the test copy. Do not assume custom engine choices will carry over.
3. Remove `CRW_SERVER__PORT` from the test copy. Keep the container port at 3000. A custom host port such as 3311 can map to 3000. Setting the
   internal listener to 3311 left the image health check on the wrong port.
4. Preserve the existing API keys, search provider and volume mappings.
   Test on a separate copy. Verify health and search with each key, check
   that unauthenticated requests fail, then recreate and check again.

The fixture verified both temporary keys on the recovered configuration.
It did not exercise DockerMan or prove automatic conversion. Keep unattended
upgrades on hold for affected installations until that path is qualified.

## Stateful upgrade evidence

The [GBrain storage replay](https://github.com/wgross19/aio-fleet/actions/runs/49682159966) covers twelve revisions in six field groups. [Schema replay](https://github.com/wgross19/aio-fleet/actions/runs/49693781280) interrupted changes from schema 343 to 350 and 351 on both advertised architectures. Preserve the writer reservation, TLS state and document share with the database.

The [Honcho migration exercise](https://github.com/wgross19/aio-fleet/actions/runs/49684896949) used 3.7.0 and 3.8.1 with six interruption points and a local provider. Repeat qualification for the selected public predecessors and actual release candidate. None of these fixtures establishes delivery of a catalog change.

## Honcho signing key

Keep the original signing key with its matching data. The six historical
XML revisions share a field set. Both tested architectures kept the original
key and authenticated records with a blank override on recreation, refused
a conflicting key, and recovered with the original value. Do not discard a
stored key or replace it as a workaround. Test restoration on an isolated
copy before changing credentials.
