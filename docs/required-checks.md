# Required Checks

## Enforced baseline on December 15, 2026

The main-only rulesets below require up-to-date PRs, allow zero mandatory
reviewers and prohibit force pushes and deletion. Their required checks
come from GitHub Actions (App ID `15368`). There are no bypass actors.

| Repository                                                                | Required checks             |
| ------------------------------------------------------------------------- | --------------------------- |
| [Fleet](https://github.com/wgross19/aio-fleet/rules/29607968)             | `test`, `infra`, `recovery` |
| [Catalog](https://github.com/wgross19/awesome-unraid/rules/29607972)      | `validate-catalog`          |
| [Starter](https://github.com/wgross19/unraid-aio-template/rules/29607977) | `starter`                   |

The three public app repositories require `aio-fleet / required` from
App ID `4643060`. Check the live settings and issuer before changing them.
The sections below describe the target policy. Verify each additional
check runs on normal pull requests before requiring it.

## Proposed additional controls

The following sections describe target settings. Use the baseline above for current requirements and [the release checklist](release-readiness.md) for separate publication evidence. Check live settings before changing any policy.

### App Repos

App repos should require:

- `aio-fleet / required`
- `Superagent Security Scan`
- `Contributor trust`

`aio-fleet` may still post detail checks for validation, tests, registry, and
catalog work, but those are diagnostic. Branch protection should key on the
single required control-plane check plus the two Superagent checks.

The check must be created by a GitHub App or another token with Checks write
permission. GitHub documents that check-run write access is available for GitHub
Apps, and the required permission is repository `Checks: write`.

The required check should also be pinned to the GitHub App producer. The live
branch protection API should report `aio-fleet / required` with app ID
`4643060`; `validate-github` treats any other app ID as drift.

The target policy also calls for `Superagent Security Scan` and
`Contributor trust` from the Superagent Security app (ID `3287076`).

### aio-fleet

Proposed checks include

- `test`
- `infra`
- `recovery`
- `Analyze (actions)`
- `Analyze (python)`
- `Superagent Security Scan`
- `Contributor trust`

The GitHub Actions contexts should be pinned to app ID `15368`; the standalone
`CodeQL` check reports app ID `57789`. The Superagent contexts should be pinned
to app ID `3287076`.

### awesome-unraid

Proposed checks include

- `validate-catalog`
- `CodeQL`
- `Analyze (actions)`
- `Superagent Security Scan`
- `Contributor trust`

The GitHub Actions contexts should be pinned to app ID `15368`. The Superagent
contexts should be pinned to app ID `3287076`.

### unraid-aio-template

Keep `starter`. Additional target gates include `aio-fleet / required`, `Security
scan`, and `Contributor trust`. The repo is public and should use the same
managed branch-protection/ruleset posture as active app repos so new AIO repos
start from a protected bootstrap baseline.

## Selected Actions

Active repos should keep GitHub Actions restricted to selected actions with SHA
pinning required. App repos should not need selected-action exceptions once
their local workflows are removed. Catalog-specific exceptions, such as
`peter-evans/create-pull-request`, should stay explicit and pinned.
