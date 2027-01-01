---
name: unraid-aio-fleet
description: Use aio-fleet factory check, preview, collect and status to inspect release evidence and recovery. Assess or build Unraid App Factory packages, troubleshoot saved templates and GBrain AIO upgrades or MCP search, qualify images with aio-fleet, or verify delivery through awesome-unraid and Community Applications.
---

# Unraid AIO Fleet

Use this field guide for the `wgross19` Unraid App Factory. Work from the user's objective through the last step they authorized. A request to assess a project, improve docs or debug a failed job does not authorize commissioning or shipping it.

For an offline package check or a synthetic platform exercise, go directly to [Shared Factory checks](references/release-and-recovery.md#shared-factory-checks). Stay in Fleet and leave live channels alone.

## Orient first

1. Read the target repository's `AGENTS.md`, the relevant code and the [factory map](references/factory-map.md). Locate Fleet, the starter, the application and the catalog as needed. Record actual branches and revisions. Do not assume a sibling checkout or a workflow run represents current main.
2. Read Fleet's `fleet.yml`, `production.json` and effective workflow for the target. Identify the app key, upstream pin, image destinations, CPU platforms, saved interface and selected route. Missing policy, unknown destination or conflicting evidence blocks publishing. Local analysis can continue.
3. Distinguish requested changes from operational authority. Keep customer installations, real credentials, private evidence, public tags and release ledgers out of experiments. Use isolated fixtures. Respect a request to leave commissioning or a server alone.

## Choose the procedure

Read the references needed for the job. Paths beginning with `aio-fleet/`, `unraid-aio-template/` or `awesome-unraid/` refer to those checkouts, independent of where this skill is installed.

| Request | Read | Produce |
| --- | --- | --- |
| “Can we package this project?” | [Runtime assessment](references/runtime-assessment.md) | A go, conditional go or hold backed by a source pin, runnable proof, resource and migration findings |
| “Create a new AIO app” | [New app](references/new-app.md) and [runtime and tools](references/runtime-and-tools.md) | An independent app repository, working wrapper, reviewed tool pins, local Fleet contract and tests |
| “Change the app or fix an upgrade” | [XML and upgrades](references/xml-and-upgrades.md) and the relevant runtime section | A reproducer, compatible change, migration matrix, rollback proof and user instructions |
| “Update my installed container” or “Why does GBrain search fail?” | [Installed settings](references/xml-and-upgrades.md#installed-settings), [GBrain recovery](references/xml-and-upgrades.md#gbrain-recovery) or [MCP search](references/xml-and-upgrades.md#gbrain-mcp-search) as applicable | A private before/after comparison, evidence of actual client access and any remaining limits on writes or retrieval |
| “Check receipts, preview an update, collect results or diagnose a stalled release” | [Shared Factory checks](references/release-and-recovery.md#shared-factory-checks) | Matching evidence, proposed edits or a read-only checkpoint and the next safe action |
| “Why didn't CI run?” or “Improve Fleet” | [CI and debugging](references/ci-and-debugging.md) | An issuer and revision trace, scoped fix, positive and negative tests |
| “Connect a new app to production” | [Production integration](references/production-integration.md) | A dependency-ordered enrollment plan, tested controls and a clear first-release disposition |
| “Prepare, qualify in DinD, promote, resume or withdraw a release” | [Release and recovery](references/release-and-recovery.md) and the checked-out runbook | The evidence mode selected by the packet and the next authorized operation or specific hold |
| “Get this into Community Applications” | [Catalog and support](references/catalog-and-support.md) | Verified public image, reviewed catalog change, primary feed comparison and user support notes |

Use the [runtime brief](assets/runtime-brief.md) for new product work and the [release record](assets/release-record.md) for changes affecting existing users. Copy only relevant sections into working notes. Keep private evidence separate. Do not commit the worksheets to a customer's application by default.

## Decision rules

- Carry the owner’s stated scope forward. Batch routine checks and give one decision report with the exact candidate, recovery findings, open risks and remaining authority. Do not ask again for an authorized operation. Never equate chat permission with an environment approval, an independent review or a grant to change protection.
- Keep the application wrapper, source XML, product tests and user docs in the app. Keep shared policy and CI in Fleet. Keep the distributed XML and icon in the catalog. The starter owns a runnable example.
- Treat the generated app manifest, an approved publishing destination, a working diagnostics profile and a verified Community Applications listing as separate results. A new `fleet.yml` entry can affect automation immediately.
- For a prospective release, prefer the verified Fleet preview where available. Check the full upstream change range and wrapper before requesting any release reservation.
- Follow the actual route. A legacy publisher, a held channel and a sealed controller have different permissions. A preview, rehearsal build or green PR cannot be promoted as release evidence. Never substitute rebuilt bytes for a qualified candidate.
- Verify one real user operation. Exercise durable writes in isolation unless live writes are explicitly in scope. Keep recovery-only results separate from direct upgrades. A rollback of `latest` cannot reverse a database migration.
- Stop external writes on ambiguous ownership, stale approvals, a changed target or unverified recovery. Diagnose the state, retain the exact evidence and identify the smallest safe next step.

## Finish with evidence

Report the affected repositories and commits, behavior tested, CPU and data coverage, failed or skipped cases and what changed externally. Distinguish local builds, hosted validation, registry availability, catalog merge, primary feed delivery and actual Unraid operation. State any remaining decision or blocker in terms the owner can act on.
