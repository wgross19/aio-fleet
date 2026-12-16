# Release evidence in Amazon S3

This directory contains a deployment example. Nothing in Fleet creates cloud
resources. Rendering is offline. Obtain explicit approval for both accounts,
regions, retention, storage costs, roles and environments before provisioning.
The example of 365 days with at least 90 remaining is illustrative. The policy
requires explicit values. Review [S3 Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)
before selecting them. Compliance mode prevents early removal of protected versions.
No expiry or lifecycle deletion is configured. Stacks retain buckets and their
boundaries on removal. Plan for ongoing charges, including replicated data.

## Boundaries

| Principal | Allowed access |
| --- | --- |
| Protected `archive-ingest` | Conditional creation and verification of primary objects |
| Protected `registry-publish` | Read specific primary objects after replication completes |
| Amazon S3 replication service | Replicate locked versions to the backup account |
| Protected `archive-recovery` | Independently recover replicas into a clean store |
| Backup account recovery operator | Assume the separate read-only rescue role without GitHub |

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

## Independent recovery

On an isolated machine, use a trusted offline copy of Fleet and AWS CLI v2.
Sign in as the backup operator and assume `aio-fleet-evidence-rescue` with
a session name matching `fleet-<run>-<attempt>`. Supply only that short-lived
session through the standard AWS environment credentials. Do not grant it
registry credentials. Obtain the exact inventory SHA-256 (including its
`sha256:` prefix) and byte count from the independent record. Choose a new
private output directory with an existing parent.

```sh
python -m aio_fleet.locked_archive "$CONFIG" "$POLICY" "$SESSION" "$APP" \
  "$RESERVATION" "$INVENTORY" "$BYTES" "$OUT"
```

The rescue path accepts older retained content and creates only a local
`rescue-` binding. Production still requires fresh independent verification
and sufficient remaining retention. These backups protect release evidence
and image bytes. Installed application data needs separate operator backups.
