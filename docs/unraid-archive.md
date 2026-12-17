# Published image backups on Unraid

[Production publishing](production.md#qualify-and-transfer) uses GitHub Actions
for temporary native images and observations. Both expire after seven days.
The independent hourly Unraid job **AIO Fleet Release Archive** reads published
images from the public registries. It has no role in approving a candidate.
Keep SeaweedFS private to the server. No additional container, signing key,
GitHub reader token, inbound port or cloud service is required for staging.

## Close and rotate

1. Verify the release, public pulls, catalog and primary feed. Run `finish` for
   a sealed channel. Check the closed ledger on `factory-release-<app>`.
   The backup job requires no active reservation or writer, matching version,
   image digest and GitHub release ID, matching build and evidence records,
   public smoke and listing evidence, and no withdrawal.
2. After the next hourly run, inspect the installed script's status and
   inventory. Check the finish time, per-app success, full version, root digest
   and retained versions. A successful GitHub job cannot prove a backup exists.
3. Count the current release and two preceding distinct releases **per app**.
   Architectures and tag aliases do not consume extra slots. A new version
   can temporarily use a fourth slot. The job reads back the encrypted upload
   and verifies the retained images before committing the new inventory and
   retiring only the superseded versions. A failed verification must preserve
   the previous window. Investigate a stale status, conflicting registry
   digest, missing object, unexpected version or failed cleanup before another
   rollout. Never force rotation with a bucket-wide expiry rule or delete.

## Verify and recover

Use the server's private archive directory and its installed recovery guide.
Run these read-only checks one at a time as an authorized host administrator.

```sh
jq . state/status.json
bash bin/run.sh inventory
bash bin/run.sh verify honcho-aio
```

For an authorized export choose an exact retained app and version from the
inventory. Run `bash bin/run.sh export "$APP" "$VERSION"` and keep the
unencrypted OCI tar under `state/exports/` private. Compare its checksum to
the saved receipt and inspect the index and platform digests before testing
an isolated restore. A busy lock means wait for the current job to finish.
If state is damaged, follow the installed recovery guide with the recovery
account. Preserve the existing key, object versions and tracking files.

The host job and encryption key are managed on Unraid. The `storage` values
in [production.json](../production.json) describe the contract and do not
configure the server. Verify the host separately when changing the policy
or onboarding an app. There is no offsite replica. Loss of the server or key
can destroy every retained image. Keep appdata, database backups and private
test records separately. An exported image cannot authorize registry writes
or take the place of expired candidate evidence.
