# Release evidence in Amazon S3

This directory contains a deployment example. Nothing in Fleet creates cloud
resources. Rendering is offline. Obtain explicit approval for both accounts,
regions, retention, storage costs, roles and environments before provisioning.
The example of 365 days with at least 90 remaining is illustrative. The policy
requires explicit values. Review [S3 Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)
before selecting them. Compliance mode prevents early removal of protected versions.
No expiry or lifecycle deletion is configured. Stacks retain buckets and their
boundaries on removal. Plan for ongoing charges, including replicated data.

## Scope

Check [the active policy](../../production.json) and [production instructions](../../docs/production.md). This example describes a requirement of the sealed route. A local post-publication image archive does not establish independent custody of the tested artifacts and signatures. With no approved deployment, leave this path inactive. Do not put application data or user credentials in release evidence.

## Boundaries

| Principal                        | Allowed access                                            |
| -------------------------------- | --------------------------------------------------------- |
| Protected `archive-ingest`       | Conditional creation and verification of primary objects  |
| Protected `registry-publish`     | Read specific primary objects after replication completes |
| Amazon S3 replication service    | Replicate locked versions to the backup account           |
| Protected `archive-recovery`     | Independently recover replicas into a clean store         |
| Backup account recovery operator | Assume the separate read-only rescue role without GitHub  |

Choose different accounts, buckets and regions. Configure the GitHub Actions
OIDC provider with the STS audience in each account. Check the [immutable subject format](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)
against the real repository. The trust policies name Fleet by owner and repository
IDs and require the exact environment. Restrict those environments to protected
main and trusted reviewers. Keep administrator bypass disabled. Limit who can
change those environments, OIDC settings, reviewed workflows and IAM policies.
No developer, app build, registry writer or replication principal needs to
assume the backup operator role. The operator is an existing independent local
role in the backup account with permission to assume the generated rescue role.
Require MFA at that role's normal sign-in boundary.

Both buckets explicitly deny object reads outside the named local roles.
Only the ingest role may upload to primary. Backup denies direct uploads
and limits replication to the exact service role in the primary account.
This matters when an unrelated principal already has general S3 permissions.
Review organization controls over policy changes, service roles and the
independent operator. Protect the backup account separately from GitHub
and from primary administrators.

## Prepare and validate

1. Copy `example.json` outside the checkout. Supply both target account IDs,
   region names, globally unique bucket names, retention and minimum remaining
   days. Use the same configuration for both stacks. Keep it outside public logs.
2. Render each stack in the Fleet Python environment.

```sh
python -m aio_fleet.archive_stack "$CONFIG" backup > "$PRIVATE/backup.json"
python -m aio_fleet.archive_stack "$CONFIG" primary > "$PRIVATE/primary.json"
cfn-lint "$PRIVATE/backup.json" "$PRIVATE/primary.json"
```

3. Review the change sets. If authorized, create the backup stack first and
   supply the existing role name as `RecoveryOperator`. Use named IAM capability.
   Then create the primary stack. Both stacks must output the same `Policy`
   hash. A missing output means the account or region guard did not match.
   Retain this fingerprint independently. Pin the hash in reviewed Fleet
   policy. Changing a destination or retention requires another review.
4. Confirm versioning, owner enforcement, public access blocking, SSE-S3,
   compliance retention and the exact replication destination. No static AWS
   keys belong in GitHub. Verify an authorized small disposable test with the
   actual roles in both accounts before enabling a release. Check for
   [replication requirements](https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication-requirements.html)
   and confirm no delete markers replicate. A pending or failed replica holds
   promotion. Never skip recovery to meet a deadline.

The archive uses a separate prefix per application and reservation. It
retains the original qualification artifacts, proof, canonical release envelope
and every object in the OCI graph. Conditional puts carry SHA-256 checksums.
An interrupted retry checks the existing locked version. The inventory goes
last. Every reader checks the account, bucket policy settings, version ID,
retention, replication status, hash and size for every object, then reconstructs
the image and validates provenance and SBOM subjects. A successful put or
a successful replication status alone cannot pass this check. The ledger
retains the independently validated inventory pin. Keep an offline copy of
each pin, reservation, policy file and reviewed Fleet revision with the backup
operator so the recovery process has no dependency on GitHub availability.

## Commission storage before enrollment

Prepare the protected environments and pin the reviewed `archive` block
in `production.json`. This rehearsal can run with application routes
unchanged and production activation unset. Store the same compact JSON
as environment secret `FLEET_ARCHIVE_CONFIG` in `archive-ingest`,
`registry-publish` and `archive-recovery`. Keep this configuration out of
repository variables and public logs. Only the hash is committed. No
long-lived AWS keys are used. Review the actual account, role trust and
retention settings outside Actions before authorizing a write.

1. Run [Exercise protected archive storage](../../.github/workflows/archive-drill.yml)
   with `inspect` and the configuration fingerprint. Check the marker size,
   unexpired owner session, reviewed Fleet revision and all environment IDs.
   This step does not assume a cloud role.
2. Only after accepting the cost and retention commitment, request `lock`
   with the same fingerprint. Review the new run and approve ingest. It
   writes a single small public JSON marker under `fleet/v1/drills/`, retries
   the conditional create and reads the original version back. Each fresh
   `lock` dispatch creates another retained marker. It never deletes one.
3. Approve the separate primary read and independent backup restore.
   The primary version hash must match the created object and replication
   must have completed. Record the original run, marker digest, policy
   and the **backup** version hash out of band. No registry credentials or
   ledger keys are passed to this workflow. If replication is pending or
   a job stops, use `verify` with the original marker run ID for a
   read-only check. Use a new dispatch, never a rerun of a failed attempt.
4. Test the independent account using the rescue session described below.
   Disconnect access to the primary account and GitHub. Use the original
   marker run ID, even when a later `verify` run provided the backup hash.

```sh
python -m aio_fleet.archive_drill rescue "$CONFIG" "$POLICY" "$SESSION" \
  "$ORIGINAL_RUN" "$BACKUP_VERSION_HASH"
```

The offline operator must recover the same marker from the same replica
version. A rehearsal cannot satisfy release qualification. Each actual
image still needs the full archive, replica restoration and evidence checks.

## Independent recovery

The `fleet-archive-v2` inventory covers one candidate and the exact previous
`latest`, including manual shipments, as well as the qualification evidence.
Before ingest, the reader checks both registries anonymously and verifies the
previous tag and its digest throughout collection. Each distinct object
appears only once per reservation. Both graphs must be complete. The
previous image must match a tested upgrade across all supported platforms.
The reader rejects earlier inventory formats lacking that protection.

Before losing primary access, store the full verified `custody.json` outside
GitHub and the primary account. Keep a trusted copy of the corresponding
Fleet source, dependencies, manifest, signed results and cloud configuration
available to the recovery operator. Record the approved configuration hash,
app, reservation, `inventory` pair and `versions` hash for that exact replica
restore. Keep the independently approved public key from that release in
`$ATTESTOR`, a local file containing the Ed25519 public key without a comment.
Never use a key supplied by the recovered bundle. Keep the signing key
off the recovery machine. Do not infer the previous image from the newest
version number.

On an isolated machine, use a trusted offline copy of Fleet and AWS CLI v2.
Sign in as the backup operator and assume `aio-fleet-evidence-rescue` with
a session name matching `fleet-<run>-<attempt>`. Supply only that short-lived
session through the standard AWS environment credentials. Do not grant it
registry credentials. Obtain the exact inventory SHA-256 (including its
`sha256:` prefix) and byte count from the independent record. Choose a new
private output directory with an existing parent.

```sh
python -m aio_fleet.locked_archive "$CONFIG" "$POLICY" "$SESSION" "$APP" \
  "$RESERVATION" "$INVENTORY" "$BYTES" "$OUT" \
  --export-images "$VERSIONS" --attestor "$ATTESTOR"
```

The export requires the independently recorded hash of the backup version
set. The verifier checks the signed source record, reconstructs the native
build from the original ZIPs and compares the complete provenance, workload,
runtime labels and tested digests. It uses the archived observations taken
at qualification. This does not issue a fresh approval. No hosted workflow
or registry access is needed. The verifier rehashes both graphs and makes
both layouts available together under
`$OUT/images`. A mismatch leaves no new export. Inspect the exact original
manifest bytes offline and compare to the reported index digests.

```sh
set -euo pipefail
skopeo inspect --raw "oci:$OUT/images/candidate:sealed" | sha256sum
skopeo inspect --raw "oci:$OUT/images/previous:previous" | sha256sum
```

Omitting both optional flags recovers only the content-addressed evidence
store and prints a receipt. The backup verifier, the independent operator
and the primary consumer each receive distinct local bindings. Only the
primary consumer can make a production binding. The ingest role cannot
perform a recovery.

The rescue path accepts older retained content and creates only a local
`rescue-` binding. Production still requires fresh independent verification
and sufficient remaining retention. These backups protect release evidence
and image bytes. Installed application data needs separate operator backups.
