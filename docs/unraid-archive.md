# Single-host release recovery on Unraid

Use this guide with [protected publishing](production.md). Check [production.json](../production.json) before starting. A `legacy` or `hold` route cannot use this release path. Building the worker creates no release and changes no server settings.

## What stays on the server

| Material                                              | Purpose                                                                                                                                                                           | Retention                                                                                                                  |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Published OCI tar                                     | Restore the exact public image, layers, manifests, configs, referenced statements and release identity.                                                                           | Keep three verified releases per app, including the current one.                                                           |
| Staged evidence                                       | Verify the exact candidate before publication. Includes native build and observation ZIPs, the complete candidate image, the tested predecessor, field evidence and an inventory. | Keep through closure and verification of all three published backups. A failed release or uncertain cleanup stays on hold. |
| Encryption key, role credentials and receipt journals | Decrypt, identify and check the stored versions.                                                                                                                                  | Keep private and separate from the data directory. Loss of the encryption key can make the archive unreadable.             |

The published window contains at most nine distinct releases across the three apps. Temporary staging and the next replacement can use extra space. The same release on two platforms counts once. Retries, duplicate tags and incomplete pushes do not advance the window. This policy has no AWS copy, calendar expiry, retention lock or second machine. Loss of the server can destroy every copy. Keep application data backups separately.

## Prepare the host

Use versioned SeaweedFS S3 storage with AES256 server-side encryption, the `aio-fleet-releases` bucket and no published ports. The staging worker joins the storage container's network namespace and addresses loopback only. Do not mount the Docker socket. The collection process needs outbound GitHub and anonymous registry reads. Never run an Actions runner on the archive host.

Keep three credentials separate. Mount one per process through a private stdin redirect. All files should be root-owned regular files, mode `0600` under a private directory. Never log them or pass them in command arguments.

- `actions-read` is a read-only Fleet Actions artifact credential with repository read access for verifying the public ledger. Use a token limited to Fleet. Give it no ledger or registry writes.
- `worker` contains the existing archive access ID and secret on separate lines. Only staging and explicitly reviewed cleanup use it.
- `recovery` is a separate read/list-only S3 identity in the same format. Test denial of writes before enrollment.

The existing storage writer can change stored data. The client checks only constrain these worker operations. This is a single-host risk even with separate credentials and versioning.

Build from a clean, reviewed Fleet revision on Linux AMD64. Pin the image by its local ID. Verify the checkout, independent of any incoming request. Update the image when Fleet policy, fixtures or worker code change.

```bash
set -euo pipefail
umask 077
docker build --platform linux/amd64 -f infra/unraid/Worker.Dockerfile -t fleet-archive-worker:review .
IMAGE=$(docker image inspect --format '{{.Id}}' fleet-archive-worker:review)
limits=(--rm --pull=never --read-only --user=1000:1000 --cap-drop=ALL
  --security-opt=no-new-privileges --pids-limit=64
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777
  --tmpfs /run/fleet-credentials:rw,nosuid,nodev,noexec,size=64k,uid=1000,gid=1000,mode=0700)
docker run "${limits[@]}" --network none "$IMAGE" selftest
```

The [worker image](../infra/unraid/Worker.Dockerfile) uses a pinned base and [hash-checked Linux dependencies](../infra/unraid/requirements-linux.txt). The offline self-test uses a disposable key. It verifies the signature tool, manifest, fixture, temporary credential mount and private evidence store. It prints the local policy fingerprint.

## Rehearse one app without a reservation

Dispatch [Qualify reserved images](../.github/workflows/qualified-build.yml) on Fleet main with `trial-honcho-aio`, `trial-gbrain-aio` or `trial-fastcrw-aio` and leave the reservation empty. The default `trial` runs all three. Each choice uses the same pinned revisions and native checks. Trial observations and image labels carry the literal version `trial`. They cannot qualify a release.

For Honcho, use the successful run ID, full Fleet commit and a new private directory. The first command needs Fleet Actions read access. Keep the printed `sha256:` digest separately as `REPORT_PIN`. The second command rechecks the saved ZIPs and OCI graph offline from the same reviewed Fleet revision.

```bash
PYTHONPATH=src python -P -m aio_fleet.qualification_packet trial-honcho-aio "$RUN" "$FLEET_SHA" "$TRIAL_DIR"
PYTHONPATH=src python -P -m aio_fleet.qualification_packet trial-honcho-aio "$RUN" "$FLEET_SHA" "$TRIAL_DIR" --offline-digest "$REPORT_PIN"
```

For replay on a second machine, copy `trial.json` and the entire `evidence/objects` directory into a new private directory. Preserve owner-only permissions (mode `0700` on directories). The empty `evidence/bindings` directory is optional. Supply the original report digest separately.

A trial produces `trial.json` and local evidence only. It does not stage data on Unraid, issue a qualification form or authorize a transfer.

## Authorize the specific policy

Only after independent infrastructure review, use the normal `hold` and `sealed` sequence. Set the following fields under `archive` in the reviewed policy. Leave `FLEET_ARCHIVE_CONFIG` unset in every GitHub environment. Keep S3 credentials, host addresses and both signing keys out of GitHub.

| Field          | Required value                                                                                |
| -------------- | --------------------------------------------------------------------------------------------- |
| `kind`         | `unraid-single-host`                                                                          |
| `policy`       | `70e99b6ddbdf3d679bf93fbe6c9a2d43012eaa0755c6dd84bb496cf522b3fc84`                            |
| `ingest`       | Numeric ID of the protected `archive-ingest` environment                                      |
| `restore`      | Numeric ID of the protected `archive-recovery` environment                                    |
| `recovery_key` | Reviewed OpenSSH Ed25519 **public** key of the independent recovery signer, without a comment |

The top-level `attestor` is the separate field signer's public key. Keep both private keys under independent control outside the archive worker and the controller. A shared key, a missing policy field or a cloud receipt stops local promotion. The activation pin remains a separate owner action.

## Collect and recover

Collection compares the packaged policy, manifest and saved-template history with the reviewed Fleet revision. It also verifies the protected release plan and source against the same reservation checks used by the publisher. A mismatch stops collection before any evidence is staged. Rebuild the worker from the reviewed Fleet revision if its packaged inputs are stale.

First complete the [field qualification](production.md) on the actual reserved build. Keep a copy of its public signed result as `field.json`. Use a new private workspace per reservation. Set `WORK` to an absolute directory writable by UID 1000 under a non-shared parent, with room for the original graphs, temporary OCI layouts and an independent restore. Set `CLIENT` to the protected credential directory. Lock against concurrent archive operations and verify the storage container identity.

Create `request.json` from the reviewed policy, protected ledger and successful first-attempt build. Check each of the seven fields. The two keys are public.

| Field         | Source                                                                            |
| ------------- | --------------------------------------------------------------------------------- |
| `app`         | Public Fleet package name                                                         |
| `ledger`      | Full 40-character SHA of the current release ledger head after binding the source |
| `fleet`       | Full 40-character SHA of the approved Fleet main used for the build               |
| `build`       | Numeric qualified build run ID                                                    |
| `reservation` | 64-character release reservation key                                              |
| `attestor`    | Reviewed public field key                                                         |
| `recovery`    | Reviewed public recovery key                                                      |

Run the following phases in separate short-lived containers. Use a new output file at each step. A lost upload acknowledgement can be retried with the same reservation and original bytes. For a failed independent readback use a new, empty output directory.

```bash
work=(--mount "type=bind,src=$WORK,dst=/work" -e TMPDIR=/work/tmp)
install -d -m 700 -o 1000 -g 1000 "$WORK/tmp"
docker run "${limits[@]}" "${work[@]}" -i --network bridge "$IMAGE" \
  collect /work/request.json /work/field.json /work/collected /work/pins.json \
  < "$CLIENT/actions-read"
docker run "${limits[@]}" "${work[@]}" -i --network container:SeaweedFS "$IMAGE" \
  stage /work/request.json /work/pins.json /work/collected /work/inventory.json \
  < "$CLIENT/worker"
docker run "${limits[@]}" "${work[@]}" -i --network container:SeaweedFS "$IMAGE" \
  recover /work/request.json /work/inventory.json /work/recovered /work/readback.json \
  < "$CLIENT/recovery"
```

Supply only the reviewed public inputs and the required workspace to each process. Keep original receipts separately. Ensure files are readable by the unprivileged worker. Verify the independent reader actually fetched each pinned object from storage into a new store. A recovery signature attests to that readback. It cannot guarantee future availability.

On the separate recovery signing system, compare the inventory hash, version-set hash, ledger, app, source, build, signer fingerprints and image index against the approved records. Transfer only `readback.json` for review. Sign its exact canonical bytes and return the signed result.

```bash
ssh-keygen -Y sign -f "$RECOVERY_KEY" -n aio-fleet-unraid-recovery-v1 readback.json
PYTHONPATH=src python -P -m aio_fleet.field_evidence readback.json \
  --signature readback.json.sig --output signed-readback.json
```

Place `signed-readback.json` in the private workspace and run the offline packaging step with no credential.

```bash
docker run "${limits[@]}" "${work[@]}" --network none "$IMAGE" \
  package /work/request.json /work/signed-readback.json /work/recovered /work/public.json
```

Review `public.json` for disclosure before submitting it. It contains the field report and the signed readback. Never include raw application data, secret values, private paths or private logs. Keep plaintext workspaces private. Remove temporary working copies only after verifying durable recovery and the original receipts.

## Verify and promote

Dispatch [Review local archive recovery](../.github/workflows/nas-receipt.yml) on the same Fleet main with the app, reservation, build and compact contents of `public.json` as `result`. Compare the preflight digest before approving each environment. The first job checks signatures. Ingest reconstructs the inventory from the original GitHub ZIPs and both public registries. Recovery rechecks the independent signature and retains the public receipt. These jobs use read-only GitHub permissions. No job connects to the NAS.

After successful review, supply this workflow's run ID as `archive_run` for `promote`. The registry job checks the approved identity again, replays the original bytes and revalidates the graph before it may bind or transfer anything. The cloud credentials step is skipped. The existing publishing job retains its ability to request an OIDC token for a separately configured cloud policy.

**If original hosted artifacts expire**, hosted replay stops. Do not rebuild, substitute a newer run or release a partial graph. Keep the staging copy and signed receipt. Use the local read-only recovery path for investigation. A new transfer route or recovery procedure requires separate review. After public closure the retained tars can recover published images but cannot reconstruct all native qualification ZIPs.

## Close and rotate

Finish the [public smoke, release, catalog and feed checks](production.md#verify-public-service). The existing host archive worker is the only owner of `releases/` rotation. It must verify three distinct current backups and complete its pending retirement journal before any staged content is released.

Before creating a cleanup plan, the worker checks the recorded public smoke pulls from Docker Hub and GHCR against each restored native image configuration. Preserve the staging copy if either registry lacks a matching observation.

The host adapter for [staging cleanup](../src/aio_fleet/nas_retention.py) supplies a current pinned read-only ledger and the existing backup reader. Under the same exclusive archive lock, use `prepare` with the independent reader, a fresh store and a deep check of all three backups. Save the exact plan and its digest before `retire`. Reopen the writer restricted to that plan. On interruption, reuse that plan. Each deletion names one signed staging version. The inventory is last. The worker refuses public tar deletion, a changed version set, an open reservation, a withdrawal or missing readback. Do not enable staging until this adapter has been verified on the target host.

If a verified empty release window moves the ledger while the latest release stays
the same, discard the old approval for any remaining deletions. With all versions
intact, run `prepare` again. After partial deletion, use `replan` with the original
head, plan, approved digest and complete recovered store. The independent reader
rechecks the original signatures, all three backups and every remaining version
in new scratch space. Review the new digest before continuing. If the latest
release or backup window changed, keep the remaining evidence for investigation.

A merge installs no host software, credentials, schedules, environments or publishing authority.
