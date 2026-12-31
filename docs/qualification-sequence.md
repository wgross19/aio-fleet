# Reusable GBrain labs and scoped publication

Fleet main includes the read-only [GBrain hosted lab](dind-lab.md). The local publication adapter is inactive. The [protected procedure](production.md), both protected environments and independent reviews remain in force.

## Qualification

Follow the [lab procedure](dind-lab.md) with a separately authorized, reviewed reservation and an eligible sealed build. Keep the same protected Fleet revision, reservation and original first-attempt build across both lab groups. Only reuse a successful group after its pairing and evidence are reverified. A failed or cancelled group needs investigation and a fresh run. A changed reservation, source or Fleet revision requires reassessment. Never replace a bound build or recreate .893.

Review the six sets of observed outcomes and their native receipts while the original ZIPs are available. Lost monitoring, missing cleanup, changed schema or client behavior and incomplete results are holds. A lab report alone cannot grant publication access. Preserve the previous evidence readers and native fallback until any change to the accepted evidence or independent reviews has separate approval.

## Publication after qualification

```mermaid
flowchart TD
  A[Reviewed reserved source] --> B[Qualified exact candidate]
  B --> C[Required evidence and independent review]
  B -. GBrain rehearsal .-> D[Matrix and checks]
  D -. review only .-> C
  C --> E[Inventory and immutable publication plan]
  E --> F[Owner reviews exact scope]
  F --> G[Promote original bytes to both registries]
  G --> H[Isolated public pulls and native smoke]
  H --> I[Verify receipts and GitHub release]
  I --> J[Exact catalog PR and independent validation]
  J --> K[Check merge, push, XML and icon]
  K --> L{Primary feed delivered?}
  L -->|Scan predates merge| M[Exit without a write]
  M -. Later protected resume .-> K
  L -->|Yes| N[Close]
  N --> P[Observe scheduled archive separately]
  L -->|Wrong or ambiguous| O[Hold]
```

The local sequence begins after source review. It uses the existing production qualification verifier, so no shadow observation can become permission to promote. The proposed owner decision covers exactly promotion, smoke verification, GitHub release, catalog PR, validated merge and finish. The original report, prior registry indexes, immutable receipt, Fleet and application revisions, reservation, policy, metadata and exact catalog changes are bound in the plan. The catalog base is deliberately strict. Another catalog merge requires new review, even if unrelated. No authority extends to changing source, enrollment, rollback, stopped-writer recovery or archive administration.

| Function in `release_sequence.py` | Boundary |
|---|---|
| `prepare` and `summary` | Read-only preflight reconstructs the original candidate and inventory. Present the complete report, exact diff and proposed approval comment. |
| `decision` | Recheck the original owner dispatch, workflow, identities, timing and native registry review. Require the exact comment `approve <plan digest>` on that one environment. Missing, duplicate, cancelled, rejected or conflicting authority stops the sequence. |
| `resume` and `reconcile` | Derive one next operation from the current protected ledger and public services. Check approval on every wakeup. Never infer a completed write from a dispatch. |
| `smoke_request` and `discover_smoke` | Return the exact request or locate one public pull run on Fleet main. Run titles aid discovery only. The existing native job and artifact verifier must accept both pulls. |
| `protected_step` | Recompute the operation before ledger access and check again inside the existing publisher, smoke binder or listing path. Use one role per job. |

The proposed scope expires. Start promotion by the earlier of 72 hours from measurement and the build retention deadline. Stop automatic continuation before the configured build retention deadline, currently seven days after completion. Earlier evidence expiry and missing ZIPs still block admission. These conservative ceilings limit an unattended grant. They do not extend freshness or invalidate historical receipts.

### Interruption and recovery

| Observed state | Next step |
|---|---|
| Occupied writer or partial registry transfer | Stop for the existing separately approved stopped-writer recovery. Verify the exact head, custody and both registries. Resume only missing writes under the existing protocol. |
| Distributed, no smoke receipt | Look up the isolated public pull run before requesting one. On a lost dispatch reply, reconcile Actions before retrying. Multiple matches, truncated results, reattempts or failure require investigation. |
| Release or catalog write reply lost | Reconcile the exact release, signed branch, proposal or merge. Respect writer locks. Do not repeat a confirmed write. |
| Validator running on the exact PR or merge | Exit without a write and recheck later. Missing, ambiguous or failed checks hold. Full catalog verification remains mandatory. |
| Primary scan predates the merge | Return `await-scan`. A later observation must verify both registries, GitHub, XML, icon and actual feed delivery before finish. A regressed listing, wrong icon or ambiguous feed holds. |
| Exact closure already committed | Return `closed` without replay. Verify scheduled archive retention separately. |
| Scope expired or authority withdrawn | Stop delegated work. Use the existing protected procedure with preserved evidence for any further recovery. Never reset the ledger or downgrade migrated data. |

### Rehearsal and activation decisions

Run the local tests with Fleet's pinned test dependencies. They use disposable repositories and simulated services.

```sh
PYTHONPATH=src python -m aio_fleet.strict_pytest -q \
  tests/test_release_sequence.py tests/test_release_watch.py tests/test_release_smoke.py
```

No entry point dispatches these steps. `registry-publish` and `release-control` still require their own approvals. Before activation, review the proposed lifetime, revocation between writes and how each narrowly scoped continuation job would obtain only its own credentials. Test real environment comment readback and cancellation without publication. Current dispatch and smoke receipt checks require owner identity. Any proposed machine identity needs separate review and specific authorization. Never share registry secrets with control jobs.

After those decisions, retain the exact plan with its approved run, serialize smoke dispatch and reconcile ambiguous responses. Schedule short rechecks for catalog and feed delays. Keep the observer read-only until a closure-only writer is separately approved. Withdrawal leaves the existing protected routes and historical receipts intact.
