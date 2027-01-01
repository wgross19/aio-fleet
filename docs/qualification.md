# Qualification and recovery

Use [production.json](../production.json), the [protected runbook](production.md) and the packet from the exact controller. All three current channels are sealed. The approval and evidence rules in the checked-out code still apply. No simulation, receipt importer, classification or scheduled observation grants permission.

For a read-only source review, passive evidence collection or a package check without enrollment, see the [Factory commands](factory.md). The standalone exercise uses only synthetic fixtures.

## Decide the scope

Use the union of all applicable rows. Inspect the upstream diff and dependency changes as well as the wrapper diff. A pin-only wrapper change can hide a new database migration. Apply lighter coverage only after reviewed enrollment. Current sealed main, candidate and publication checks remain mandatory. A documentation PR may use the existing narrow path only when the complete diff qualifies.

| Change | Always include | Additional or scheduled work |
|---|---|---|
| Prose only | Links, examples, redaction and applicable PR checks | No publication for prose. Reassess if packaged files, commands or generated output change. |
| Catalog metadata only | Exact released source, XML, icon, links, validator on PR and push, served primary values | Test saved settings on any functional field change. Use a catalog maintenance PR for pure metadata. |
| Any image, including a compatible upstream patch | Verify immutable source, dependency floors, policy and full checks. On every active CPU inspect bytes, provenance, layers and image ID. Boot fresh, upgrade populated predecessors, preserve configuration and mounts, check auth denial, durable operation, restart, recreation, clean stop, backup and independent restore. Check resource bounds, isolation, negatives and teardown. | Verify both registries and public smoke after promotion. Keep all packet cases. Schedule additional older permutations only beyond the mandatory set. |
| Dependency or security fix | Image baseline and affected ABI, ownership, package inventory and exploit regression | Recheck changed transitive services and health probes. |
| Runtime or wrapper | Image baseline plus startup order, users, signal handling, network, generated configuration and saved-template compatibility | Repeat the affected historical groups and interruption points. |
| Database migration | Full history, supported directed edges, pending work, interrupted writes, exact pre/post data, schema objects, constraints, indexes, cold restore and incompatible downgrade refusal | Require independent review. Never infer a path by sorting schema versions. |
| Storage or mounts | Full layout matrix, split and legacy roots, private files, aliases, permissions, missing/overlapping paths and partial destinations | Verify original ownership, writes after cutover and recovery on separate copies. |
| Authentication or grants | Old keys, tokens, sessions, denied cross-scope access, malformed inputs and no silent rotation | Verify TLS continuity and restart with stale overrides. |
| Embeddings or vector store | Saved provider, model and dimensions, delayed and failed requests, wrong width, old semantic reads, new vectors and restore | A fresh model test cannot establish equivalence to the old index. Never reindex implicitly. |
| Breaking, unknown, incomplete diff, first release | Full applicable profile plus owner review and advisory | First release requires enrollment and initial listing proof. Never fabricate predecessors. Escalate unmodeled Unraid behavior to a dedicated nonproduction system. |

For scheduled regression, rotate the extended historical tail, stress duration, architecture opt-in rehearsals and independent archive restores. Run affected cases immediately on a relevant diff. Never drop a mandated release case because a scheduled job passed.

Fleet owns trust, runner isolation, saved-template machinery, OCI identity, promotion, readback, catalog and closure. Apps own native behavior. For GBrain verify hidden writer records and parent reservations, all source identities, ownership and scoped MCP edits, persisted provider and vectors, TLS and a cold restore of every tree. For Honcho verify PostgreSQL, Redis, uploads, sessions and background processing together through the native API. For FastCRW verify both paths and historical volumes, custom TOML, rendering, search and key separation.

## Preview without opening a release

From the reviewed Fleet checkout, use a new private path outside the checkout. Supply the trusted bare upstream Git repository with both exact source commits when available. The preview reads current selection, public registries, ledger and app files. It refuses an occupied channel, version drift or changed file hashes. No release request is sent.

```sh
PYTHONPATH=src python -BP -m aio_fleet.qualification_preview gbrain-aio v0.60.896.0-aio.1 "$NEW_PREVIEW" --upstream "$BARE_REPOSITORY"
```

Use the actual expected version. Inspect `preview.json`, `source.patch` and `release.patch` together. Review the app wrapper diff independently. An unrecognized path or absent comparison selects all extended checks. A dirty local controller means a development preview. Record the exact revision and re-run on trusted main before formal preparation. A proposed edit, including a new upgrade safeguard, changes the candidate. Regenerate the preview after accepting a change. Never apply these files as a shortcut around the protected source process.

## Coordinate authorized qualification

The following helper requires a sealed, reviewed source already bound by the existing protected procedure. Use a clean checkout at the exact Fleet main revision and the same private directory outside it on every resume. Verify the installed workflow has the corresponding run names. For an in-flight release begun before that change, continue with the original run IDs and protected procedure. Never use missing titles to infer there was no earlier build.

```sh
PYTHONPATH=src python -BP -m aio_fleet.qualification_run "$APP" "$RESERVATION" "$PRIVATE_DIR"
```

The default checks status and verifies completed work. Only with explicit qualification authority, append `--dispatch "$REVIEWED_FLEET_SHA"` to submit missing build and lab jobs and wait up to three hours. Only GBrain uses the two Docker Manager groups. Other apps still need their own approved qualification evidence. Re-run the default command to check progress. A local `.sent` marker records an attempted request, including lost replies. Reconcile against Actions and the ledger before changing the directory or any marker. Stop if the outcome is uncertain.

Review failures first. For a justified new first attempt, add one `--retry-failed RUN` per failed scope alongside the approved dispatch option. A successful sibling stays intact. Never rerun an accepted build. At 1,000 matching history records, incomplete pages, multiple successful matches or identity drift, use the original run IDs and the independent verification procedure instead. The command cannot recover a stopped writer.

Keep the reviewed report and original lab ZIPs together. Verify them again before use. The report is a review aid. Only the current [protected qualification form](production.md#qualify-and-transfer) and required independent reviews admit an image.

## Run the reusable lab

See [reusable qualification and scoped publication](qualification-sequence.md) for the separate matrix and checks runs, exact predecessor probe, combined review report and unpublished controller adapter. The standalone profile below is useful for debugging fixture preparation. The historical push importer is for the original lab format only.

## Rehearse a compatible GBrain patch

The v1 profile can prepare a **shadow** matrix on the same schema 364 and original historical fixtures. Keep its baseline XML at the reviewed digest and place the proposed source XML at `00.xml` beside the existing reviewed public inputs. Use an independently verified build identity and a fresh absolute output path with a real, non-symlink parent and basename `dm` followed by 16 lowercase hex digits. Use the verified nested daemon ID. Run this from Fleet with `PYTHONPATH=src`.

```sh
python -P -m aio_fleet.dind_profile "$IDENTITY" "$BASE_XML" "$INPUTS" "$OUTPUT" "$DAEMON_ID"
```

Only plain Changes text can vary in the XML. The generated kit adjusts the current revision, raw XML digest and expected native runtime version. The protected v1 files, synthetic fixture hashes, schema probe and lifecycle stay fixed. This does not verify candidate provenance, add the newest predecessor, run a daemon or select schema 3. Follow [isolation requirements](docker-manager.md) and run additional actual predecessor tests separately. A changed interface, predecessor, engine, helper, migration, provider contract or privileged behavior needs review before reuse.

## Reconcile schema 3 observations

The [packet exporter](production.md#qualify-and-transfer) also saves the build identity and approved source locally for schema 3. Keep the directory private. The optional importer supports the five independently reviewed push jobs used by the original lab. It verifies Actions metadata with read access, archive hashes and membership, exact build, monitored times and required successful steps. It cannot establish the trustworthiness of branch code by itself. Review the expected commit, complete execution tree, workflow, cleanup, negative tests, actual outcomes and operator records independently. Never derive expected pins solely from the files under test.

Place the original ZIPs in a private directory named by phase (`matrix.zip`, `supplement.zip`, `models.zip`, `history.zip`, `workload.zip`). In a separate private JSON review file provide the following fields.

- `jobs` maps each phase to its numeric run, independently reviewed commit and workflow path under the keys `run`, `commit` and `workflow`.
- `evidence` is the exact packet build digest. `measured_at` is an offset timestamp after the five jobs. `outcomes` maps models, history and workload to the SHA-256 of their reviewed canonical outcome JSON, prefixed with `sha256:`.
- Copy only observed outcomes for `checks`, `models` and `restoration` from the reviewed Docker Manager section, `stateful` and `upgrades` from the reviewed AMD64 section and `workload_receipt` from its independent workload evidence. Preserve original field names and independent receipts. Never fill a result from job success alone.

```sh
python -P -m aio_fleet.dind_review "$PACKET" "$REVIEW" "$ARCHIVES" "$NEW_DRAFT"
```

This replaces separate observation import, monitor import, payload generation and manual receipt insertion for supported jobs. It produces one draft with observed metrics. No approval, dispatch or ledger update occurs. Compare the draft with private evidence before submitting it through the unchanged protected procedure. Older formats keep their original readers. Do not refresh timestamps or replace expired evidence.

## Resume from the last confirmed write

Use status and actual destinations first. After a writer interruption follow [recovery](production.md#stop-and-resume). The promotion summary appears only after successful preflight. Check its exact index, source, build, ledger, report and pin, plus independent recovery findings before approving. A bound build must resume with the same report and original artifacts. A conflicting or missing object is a hold.

The scheduled checkpoint checks for a recorded GitHub release in an active reservation. Only then does a separate read-only job inspect delivery. It discovers the catalog proposal among the last 100 updated closed PRs, then calls the normal finish preparation. A recent pre-merge scan is pending. Failure, ambiguity, stale data or mismatched assets cannot close the reservation. Inspect the Actions summary, then use a fresh authorized `finish` with the same reservation and PR. If discovery is inconclusive, check the original PR directly. The normal protected finish independently recomputes the pin, checks live delivery and writes under the channel lock. Do not republish to refresh a listing. After closure check [scheduled archive readback](unraid-archive.md#close-and-rotate).
