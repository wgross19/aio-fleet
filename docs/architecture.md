# AIO Fleet architecture

The Unraid App Factory maintains independent application repositories with a shared control plane. A user installs an app from Community Applications (CA). They need neither a Fleet checkout nor access to the publishing system.

## Repository ownership

| Repository | Maintains | Handoff |
| --- | --- | --- |
| [unraid-aio-template](https://github.com/wgross19/unraid-aio-template) | Starter Dockerfile, service layout, sample XML, tests and its own starter workflow | Authors copy a reviewed revision once and replace the sample. |
| [FastCRW](https://github.com/wgross19/fastcrw-aio), [GBrain](https://github.com/wgross19/gbrain-aio), [Honcho](https://github.com/wgross19/honcho-aio) | Product, upstream pins, wrapper, source XML and icon, migration, tests and user docs | Fleet checks the exact app commit against a generated contract. |
| [aio-fleet](../README.md) | [Manifest](../fleet.yml), CI, shared tools, upstream monitoring, publication and recovery controls | Reports the app check, verifies artifacts and coordinates approved delivery. |
| [awesome-unraid](https://github.com/wgross19/awesome-unraid) | Public XML, icons, installation index, historical observations and catalog checks | CA indexes catalog main. Verify the primary scan and linked bytes independently. |

## From a change to an installation

1. **Define the package.** [Onboarding](onboarding.md) starts with an isolated plan. `export-app-manifest` renders the app's `.aio-fleet.yml` from Fleet. Registration also affects scheduling. The [GitHub model](../infra/github/README.md) describes desired settings. Compare actual effective rules with the [required-check baseline](required-checks.md).
2. **Select work.** [Control Plane](../.github/workflows/control-plane.yml) polls same-repository PRs and app main commits. An upstream `pr` monitor can open a signed source change. `notify` leaves review to an operator. Monitor and release PRs can queue validation immediately. Review the [daily window](daily-release-preview.md) separately.
3. **Validate.** `control-check` selects the applicable steps. A narrow cleanup change may use the fast path. Full checks include repository policy, dependencies, tests, image build and Docker integration for current enrolled apps. Fleet reports `aio-fleet / required` on the app commit. The external ID is `<repo>:<sha>:<policy-hash>`. Verify the issuer separately. PR targets have publication disabled.
4. **Publish through the selected writer.** Read [production.json](../production.json). A legacy main target can request protected publication. A hold keeps validation while blocking publication and automatic upstream proposals. A sealed channel uses the [protected controller](production.md), independent field evidence, verified exact-image recovery, protected ledger and owner approvals. A rehearsal, preview or approval request cannot establish shipment.
5. **Check delivery.** Verify both public registries and the service, GitHub release and catalog change. The app supplies approved XML and icon files. The catalog checks them with a pinned Fleet revision. [Verify the primary feed](../skills/unraid-aio-fleet/references/catalog-and-support.md) and a real install. An existing user may still have [saved settings](saved-templates.md).

## Shared tools and recovery

The [base overlay](../infra/aio-base/README.md) provides reusable s6 and hardening files. The [runtime directory](../infra/runtime) contains the Rust diagnostics CLI, a backup helper for supported layouts and test fixtures. An app opts in using reviewed version and digest pairs. See [how to bundle tools](../skills/unraid-aio-fleet/references/runtime-and-tools.md).

Application backups protect user data. The [release archive](unraid-archive.md) protects images and evidence. [Base image recovery](base-enrollment.md) covers a separate build input. Verify each independently. Keep archive credentials and private signing keys off hosted runners.

## Operator surfaces

- [Fleet operations](fleet-operations.md) covers `doctor`, `standards reconcile`, dashboard reports, registry audits and alerts. Write mode can overwrite generated files or remove retired paths. Dashboard state is public, including encoded data.
- [CI diagnosis](../skills/unraid-aio-fleet/references/ci-and-debugging.md) traces a missing check from target selection through issuer and conclusion. A passing job can still report an excluded app, failed observation or unresolved gate.
- [Release model](release-model.md) distinguishes the two publication paths. [Release readiness](release-readiness.md) lists the installation, update and distribution evidence. Use the [agent instructions](../AGENTS.md) for implementation and test commands.
