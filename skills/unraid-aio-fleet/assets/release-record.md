# Release or incident record

Copy relevant sections to private working notes. Mark each item **passed**, **failed**, **held**, **untested** or **not applicable** with evidence and reason. Keep private material in the approved evidence store. This worksheet cannot substitute for an official receipt or signature.

## Scope

- Requested result and actions authorized by the owner
- App, route, Fleet and app revisions, catalog revision and active policy identity
- Intended change, previous public release, manual shipments and actual previous `latest` digest
- Upstream tag, publication time, commit or checksum, version, full cumulative range and release notes
- Current owner, pending deployments, planned stop condition and last check time with zone

## CI and identity

| Subject | Base and head or merge | Run, attempt and issuer | Conclusion and artifact identity |
| --- | --- | --- | --- |
| Source PR and push | | | |
| Release PR and push | | | |
| Native qualification | | | |
| Recovery and replay | | | |
| Promotion and public smoke | | | |
| Catalog PR and push | | | |

## Application evidence

Repeat per platform, starting release, data layout and candidate digest. Record failed paths and unsupported combinations as precisely as passing ones.

| Exercise | Initial state and exact image | Observed behavior, measurement and evidence | Result |
| --- | --- | --- | --- |
| Fresh install and real operation | | | |
| Saved fields, overrides and secrets | | | |
| Working prior service and populated update | | | |
| Restart, recreate, read and durable write | | | |
| Refused input and interrupted migration | | | |
| Independent restore and old version rollback | | | |
| Actual Unraid install and update | | | |

## Custody and distribution

- Reservation, ledger head, preflight pin, previous graph, current claim and recovery criteria
- Candidate index, native manifest and configuration digests, original artifact hashes and availability deadline
- Field report digest, original Actions run, artifact IDs and expiry, inventory pin, owner review and published-image readback
- Docker Hub and GHCR observed tags, anonymous platform pulls and successful operations
- Release ID, tag, source tree, reviewed notes and link to the upgrade guide
- Catalog paths, approved hashes, validator blob and issuer, merged SHA and time
- Primary scan time, exact listing URL, field and linked-asset comparisons, change notes source
- Post-release observation, verified archival window, independent app-data backups and retention status

## Handoff

- Last confirmed transition and evidence link
- User-visible impact and anything still unverified
- Open disagreement, prior failed attempts, preserved evidence and actions to avoid
- Next safe operation, exact prerequisites, approval still needed and rollback boundary
- Public message or support draft, clearly marked as sent or unsent
