# GitHub App Automation Track

The Fleet editor GitHub App signs generated changes and produces the required app check. Keep it separate from the Fleet-only release ledger App, the registry publisher and the independent attestor. See [protected publication](production.md) for the boundaries and [required checks](required-checks.md) for the issuer.

## Editor App scope

Start with the smallest app permission set that supports the fleet jobs:

- Metadata: read
- Contents: write
- Pull requests: write
- Checks: write
- Actions: read

Use a separately reviewed operator identity for repository administration. Do not grant administration or secret management to the editor or ledger writer. Keep app jobs free of publishing credentials.

## Current Control-Plane Support

The control-plane workflows resolve automation credentials through
`aio_fleet.github_app`:

- If `AIO_FLEET_APP_ID`, `AIO_FLEET_APP_INSTALLATION_ID`, and
  `AIO_FLEET_APP_PRIVATE_KEY` are present, `aio-fleet` mints a short-lived
  installation token. [The resolver](../src/aio_fleet/github_app.py) prefers the numeric App ID as the JWT issuer and retains `AIO_FLEET_APP_CLIENT_ID` as a fallback. Keep the numeric App ID configured.
- Generated commit paths must use that App token. Missing App credentials are a
  `credential-gap`; do not fall back to a PAT or the repository `GITHUB_TOKEN`
  for generated release/catalog commits.
- API commit payloads must not set custom `author`, `committer`, or `signature`
  fields. GitHub applies bot verification only when the commit is authored by
  the App/bot identity through the supported API or action path.

Release PR creation should not use `RELEASE_TOKEN` as a generic fallback. That
token can be valid for release/tag operations while still lacking pull-request
write access and verified bot-signing behavior. Prepare-release workflows should
fail early when the GitHub App token cannot be created.

Verify `aio-fleet / required` from App `4643060` on the exact application head. Inspect both the context and the issuer. The [required-check guide](required-checks.md) distinguishes proposed additional checks from the enforced baseline. A same-name workflow cannot provide the authorized App's result.

Required signed commits stay enabled. Generated commits use the GitHub App
contents API with no custom author, committer, or signature fields so GitHub can
apply bot signature verification. `aio-fleet` then checks the commit API and
fails before PR creation if GitHub reports `verified=false`.

Run the signing doctor before merging or publishing generated fleet work:

```bash
python -m aio_fleet signing doctor --all --format json
```

The doctor checks App credentials, signed-commit branch protection, open
generated PR commit verification, repo-local workflow writers, local hooks, and
stray `.trunk/` overlays outside `aio-fleet`.

Do not use GitHub rebase-merge on protected AIO repos. GitHub documents that
its rebase-merge path rewrites commits and cannot sign those rewritten commits.
With required signed commits enabled, the secure merge methods are squash or
merge commit through GitHub's signed web flow, or a local signed merge pushed by
an authorized maintainer.

GHCR package publishing is separate from GitHub App check-runs. The central
publish jobs use the short-lived workflow `GITHUB_TOKEN` with `packages: write`.
If a package is associated with an app repository rather than `aio-fleet`, add
`aio-fleet` to the package's **Manage Actions access** list with Write access.

Keep `AIO_FLEET_GHCR_TOKEN` available for local/operator preflight only. Do not
route it into app validation runs or normal protected publish jobs.

The private key secret should contain the PEM text. Escaped `\n` sequences are
accepted so the value can be stored in GitHub Secrets without preserving literal
newlines.

Do not configure the GitHub App client secret for fleet automation. Client
secrets are for OAuth user-authorization flows, while Fleetbot automation uses
the App client ID, private key, and short-lived installation tokens.

## Verifying the installation

1. Check installation scope and the [current manifest](../fleet.yml). Use only the permissions needed for the selected job.
2. Check the App ID, installation ID and private key configuration on Fleet. Do not copy the private key into the application repositories or substitute a personal token.
3. Run the signing doctor, then validate a real PR with publishing disabled. Confirm the verified commit, exact head and required issuer.
4. Review the branch protections and selected-action policy. Check [the distribution guide](distribution.md) before reviewing any registry or catalog update.
5. Keep the ledger App restricted to Fleet and its distinct protected environments. A credential working for the editor does not establish production readiness.
