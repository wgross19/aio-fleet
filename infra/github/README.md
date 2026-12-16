# GitHub Infrastructure

This directory is the OpenTofu/Terraform home for GitHub-owned fleet state.

It is intentionally separate from source-file sync. Use it for repository
settings, topics, branch protections, required checks, Actions allowlists,
vulnerability alerts, and declared secret/variable names. Do not store secret
values here.

## Check scope before planning

Use the [active application manifest](../../fleet.yml), [required checks](../../docs/required-checks.md) and the actual GitHub settings. The import file and sample variables contain historical repository examples. They are not a complete map of the current six repositories. Do not apply them wholesale or infer effective protections from a sample.

## Local State

v1 uses local OpenTofu state. State files and local `.tfvars` files are ignored
by git; `.terraform.lock.hcl` is tracked so everyone uses the same provider
selection.

```bash
cd infra/github
tofu init
# Prepare a reviewed, scoped variable file and matching imports first.
tofu plan -var-file=reviewed.tfvars
```

## Adoption

[imports.tf](imports.tf) includes the Fleet, catalog and starter repositories along with older app names. Check every proposed import against the selected resources. Planning previews changes. Review any import or write separately before applying it. Keep the public starter's `starter` check distinct from the app, Fleet and catalog checks.

## Managed State

The module currently manages:

- public repo metadata, topics, homepage, and basic feature toggles
- `main` branch protection and required status checks
- signed commits, conversation resolution, review requirements, and strict checks
- merge method policy; rebase-merge stays disabled because it conflicts with
  required signed commits
- selected GitHub Actions allowlists
- SHA pinning for selected actions
- vulnerability alerts through `github_repository_vulnerability_alerts`
- the protected `aio-fleet` `registry-publish` environment used for live
  registry credentials
- declared secret and variable names as outputs only

Keep all secret values outside of the configuration. Verify presence by name only. Use the [GitHub App](../../docs/github-app.md) for generated changes. Keep the
dedicated `FLEET_DOCKERHUB_USERNAME` and `FLEET_DOCKERHUB_TOKEN` in
`registry-publish` only. The underlying personal token has broader account
access than its short-lived repository grants. Leave legacy credentials
in place until their consumers are migrated and retirement is reviewed.
See the [production runbook](../../docs/production.md) for the separate
ledger rules, protected archive environments, inspection and rollout.
Do not use the sample infrastructure inventory as an activation plan.

## Action Allowlist Model

The selected-actions allowlist uses:

```text
wgross19/aio-fleet/.github/workflows/aio-*.yml@*
```

GitHub SHA pinning remains enabled, so callers must still use a full commit SHA.
This avoids per-repo allowlist churn every time `aio-fleet` publishes a new
workflow commit while preserving the security property that reusable workflow
calls are pinned.

## Required Check Source

App repos require `aio-fleet / required` from the Fleet App. The policy also describes additional proposed checks. Confirm each check is delivered on normal PRs before enforcing it. The policy records the expected producer. `validate-github` checks `required_status_checks.checks[].app_id`, not
only the context name, so a same-name workflow cannot satisfy branch protection
by accident.

Known required-check producers:

- GitHub Actions: `15368`
- CodeQL: `57789`
- wgross19 AIO Fleet: `4643060`
- Superagent Security: `3287076`

The `github_branch_protection` provider resource only supports name-based
contexts, so app-bound required checks are enforced through the
`github_repository_ruleset.trusted_required_checks` ruleset. Branch protection
still owns the other branch controls such as signed commits and review policy.

## Registry deployment policy

The `registry-publish` environment requires the existing repository owner
as reviewer, permits that reviewer to approve their own deployment, blocks
administrator bypass and accepts protected branches only. Keep main
protected. Review any proposed change to the set of protected branches for
its effect on deployment eligibility. Verify the live reviewer before
applying changes. Use a scoped plan and avoid unrelated repository changes.
