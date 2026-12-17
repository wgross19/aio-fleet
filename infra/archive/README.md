# Release evidence in Amazon S3

This is an inactive design example for future evaluation. The [protected
controller](../../docs/production.md) uses GitHub Actions staging and
[SeaweedFS backups](../../docs/unraid-archive.md). It has no AWS session,
cloud workflow, cloud approval gates or signed recovery step. Do not provision
these resources or configure cloud credentials for the current controller.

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

The renderer and historical export format remain available for offline
evaluation. Any future use requires a new integration, independent testing,
cost review and explicit authorization.
