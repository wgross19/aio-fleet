# Change an existing app without losing an installation

Start from the **installed and publicly distributed contract**. Compare it to the proposed source. A wrapper-only change, new default or new mount can be as consequential as an upstream upgrade.

## 1. Reproduce the current behavior

- Record the app's working branch and the last published GitHub releases. Compare both registries' `latest`, exact version and full source SHA tags, per-platform digests, upstream revision and current service identity. Check Fleet's `docs/legacy-channels.json` for a shipment newer than the last formal release. Never infer the previous image solely from a changelog.
- Compare the source XML, catalog XML and icon, primary feed listing, exported contract, README and actual saved settings. Unraid [retains installation settings](https://docs.unraid.net/unraid-os/troubleshooting/common-issues/docker-troubleshooting/). Use synthetic reproductions. Do not collect or commit saved customer XML, private hosts, paths or credentials.
- When authorized to inspect an installation, request the minimum fields. Identify image ID and digest separately. Compare target, mount type, writable flag and port mappings privately. Avoid an unfiltered `docker inspect` or environment dump. Confirm the actual source and destination before changing anything.
- Reproduce the failing behavior in an isolated copy before editing. Determine whether it belongs to upstream, wrapper, saved schema, Fleet test harness or served catalog. Preserve old settings, permissions, data layout and startup order until a tested migration exists.

### Installed settings

Compare the published template, the user's saved XML and the running container separately. Their field counts can legitimately differ. Match by type, target and port protocol. Keep unknown controls, custom parameters, network choices, storage layouts and explicit overrides. Stop on ambiguous matches. When editing, preserve credential values and follow the approved masking flags. Never downgrade an existing mask. Compare privately on the host and report only names and match results. Never echo secrets, including in screenshots or command output.

For a UI-only request stay in the WebUI. Respect a stop before Save or Apply. Check the actual Unraid version and action labels. After a save-only change, reopen the form and compare the saved fields, then check whether the container ID and start time changed. A saved field alone proves nothing about the running process. Treat Apply and an image update as potential recreations. Before relying on an updater, verify its template selection and stop behavior. Publishing `latest` can trigger an existing updater even without touching the host.

For an authorized replacement, check for competing updates and capture a private baseline and follow the app's shutdown and recovery procedure. Prefer a per-container stop allowance where supported. Keep global settings and other workloads unchanged. After replacement check the image digest, actual mounts, ports, network, effective environment delta and service health. Check the stopped state before assuming the updater restarted the service. Keep unconfigured schedules and automatic backup jobs off.

## 2. Design the v2 form

Read Fleet `src/aio_fleet/validators.py`, `saved_template.py` and `ca_quality.py`. Compare [saved-template guidance](https://github.com/wgross19/aio-fleet/blob/main/docs/saved-templates.md) with the XML at the reviewed revision.

| Surface | Validate |
| --- | --- |
| Identity | `Container version="2"`, lowercase `Name` matching the target filename stem, Docker Hub shorthand such as `dub19/honcho-aio:latest`, exact registry URL without the tag, verified project, README and support links |
| Catalog | `TemplateURL` for the exact `awesome-unraid/main` XML, icon URL matching the case-sensitive mapped asset, supported category tokens, accurate overview and first-run guidance. Include both donation tags, either both blank or both populated. |
| Ports | A direct `Config Type="Port"` for each intended listener. Align the internal target and protocol with `EXPOSE`, actual listener and `WebUI` token. Preserve host overrides. Do not expose internal databases by default. |
| Storage | A direct `Config Type="Path"` for each persistent or user-visible mount with the correct target, mode, default and description. Required appdata paths must be covered by `VOLUME`. A Docker volume declaration can yield anonymous storage. |
| Variables | Stable target, meaningful display name, descriptive help, explicit required and mask flags. Use pipe-delimited options and select the first default. Do not nest `Option` elements. Keep credentials masked and empty by default. Verify behavior with omitted and empty fields. |
| Release notes | Generate `Changes` during release preparation. The heading starts `### YYYY-MM-DD`, followed by the exact generated changelog note and bullet lines. Update the changelog source. Keep wrapper impact, actions required and recovery clear. |

Example field. In the first release choose the real appdata target and mode. For a later release verify that a new required field is compatible with the prior installation.

```xml
<Config Name="Application data" Target="/data" Default="/mnt/user/appdata/orchard-aio/data" Mode="rw" Description="Keep application records across container updates." Type="Path" Display="always" Required="true" Mask="false">/mnt/user/appdata/orchard-aio/data</Config>
```

For a v2 form, legacy `Data/Volume` and `Networking/Publish` entries alone do not establish effective bindings. Compare direct `Config` fields by type, target and port protocol. Resolve conflicting modes, duplicate targets, changed flags and mismatched selected values. A newly mapped directory can **hide files** stored in an anonymous volume. Stop before recreating, inventory the old mount, preserve a consistent copy including hidden files, modes and ownership, and test the copy first. Never delete the original to make a recreation succeed.

## 3. Preserve the released baseline

The `saved_template` map in Fleet is a contract for existing users. Its fields are `paths` (target and mode), `ports` (target and protocol), `variables`, `masked` and `required` (type and target). Do not record host paths, secrets or values. Compare the actual released XML and older groups in `tests/fixtures/catalog-history.yml`. The baseline may legitimately differ from a later source XML.

- Preserve historical paths, modes, listener protocols, variable targets and masking. Do not newly require an input on old installations without a migration design. A relaxed requirement may still need a runtime default.
- The static check compares sets. It can accept an incorrect WebUI port token, a coordinated change to the default and selected host port, or a loosened required flag. Compare both XML values to the previous release and open the resolved WebUI using a nondefault mapping. Exercise absent fields, empty strings, explicit overrides, old saved defaults, previously generated secrets and values with spaces or special characters.
- Keep the released baseline during development. Do not edit it merely to clear a validation error. Add sanitized historical fixtures before changing behavior. Advance the baseline only from verified release evidence through review.
- Preserve the user-selected provider, model, data source, credentials, encryption keys and embedding dimensions. Test both native defaults and legacy wrapper settings. When the meanings conflict, stop early with actionable guidance instead of rewriting data.

## 4. Execute and classify the matrix

Cover supported CPUs with exact image identities. Start with the previous two stable releases when present and any later verified public digest. Add older field groups where behavior changed. Record an absent first-release history explicitly.

| Exercise | What proves success |
| --- | --- |
| Clean install | Explicit prerequisites, correct bindings, first login or API call, useful write, restart, recreation and new read |
| Saved update | Prior service demonstrably working, populated state, nondefault ports, existing settings and credentials, replacement reads old data, writes new data and survives recreation |
| Rejected input | Invalid or conflicting setting fails before initializing storage or modifying old data. Demonstrate no partial file or deferred job. |
| Interrupted migration | Interrupt at vulnerable boundaries on a copy, verify a single migration owner, safe retry or clear refusal, and preserved original state |
| Independent restore | Verify backup contents, restore into an empty isolated layout, start with matching credentials, read old records, write a new record and verify independence |
| Rollback | Restore the exact prior image with its matching pre-upgrade data. Plan how subsequent writes are reconciled. Never start an older database binary on a migrated store. |
| Docker Manager compatibility | Use the [packet-selected evidence](release-and-recovery.md#docker-manager-evidence). Report simulated coverage separately from observation on an actual Unraid host. |
| Actual Unraid, when applicable | Record Unraid version, effective settings, resolved host mappings, custom ports and outcomes from new install and saved-template update separately. |

**Classification matters.** If an older binary never boots, label storage recovery or a sibling-seeded exercise explicitly. A healthy replacement reading a compatible copy cannot establish a direct upgrade from that failed binary. Mark unsupported or manual paths and keep an automatic release held when required evidence is missing.

## Regressions worth checking

- **FastCRW** — Anonymous `/config` and `/data` volumes, host versus internal port, key lists, prior engine defaults vs custom lists, obsolete variables, renderer, search and authorization. Check which wrapper includes the fix.
- **GBrain** — Single and split appdata, historical `/my-brain` vs `/source/brain`, document source and writer reservation, read-only shares, HTTPS, MCP retrieval, persisted provider selection and vector dimensions. A rejected write must leave no record behind.
- **Honcho** — PostgreSQL, Redis and application state together, stable JWT and webhook material, sessions, local endpoint precedence, vector width and asynchronous derivation after restart. Prove background completion.

Review the user guide on the same branch. Include who needs action, how to identify the old layout and image, what to back up, numbered update steps, expected results, stop conditions, recovery steps and data written after cutover. Cross-check the [real app CI path](ci-and-debugging.md) before proposing a release.

## GBrain recovery

Use the [upgrade guide](https://github.com/wgross19/gbrain-aio/blob/main/docs/upgrading.md) at the installed and target revisions. Confirm the exact supported schema transition. Check native work before shutdown. A visible page can still have pending embedding, Git or projection work. For .893 allow at least 90 seconds and verify clean PostgreSQL shutdown before copying a stopped cluster.

1. Inspect actual backup coverage. An appdata backup can omit external documents. Protect all roots, hidden writer stamps and parent reservations, Git history, permissions, database, home, TLS state, any anonymous volumes, saved configuration and the matching old image. Verify checksums and distinguish an on-server copy from off-site recovery.
2. For an authorized private rehearsal restore into empty, disk-backed storage isolated from live writers, clients, remotes and inference. Keep customer data out of public CI and synthetic qualification. Start the old digest with its matching data and record any existing failures. Compare the candidate on a separate copy. Verify original rows and file hashes, source identities, links, vector coverage and dimensions, OAuth records, Git integrity and real reads across restart. Keep the original backup immutable.
3. Diagnose each source independently. A relocated copy can trigger `recovery_required` through changed filesystem identity. Verify exclusive ownership before any authorized native transfer. A ready primary writer can coexist with held secondary writers. For `legacy_import_pending` inspect historical import state separately on a copy. Preserve markers and avoid blanket sync or reimport. Check `graph_pending`, schedules and backup rotation separately from MCP availability.
4. Stop before live replacement if data is missing, required access remains unavailable or a working operation regresses. Preserve the old image and its pre-migration data together. Never start the old image on the migrated store. Keep any production repair separate from a transfer needed only by the copy.

## GBrain MCP search

Work from the symptom. Keep the connection, embedding request, vector results and delivered answer as separate checks.

1. **Access.** A 503 calls for readiness and migration checks. OAuth discovery returning 200 and an unauthenticated Bearer challenge returning 401 only establish reachability. Use the owner's existing authorized client for `whoami`, capabilities, exact search and repeat `get_page`. Compare source, identifier and revision privately. A native CLI read cannot verify client permissions.
2. **Execution.** Pick a known embedded page and several natural paraphrases. Scope `query` to the same source and record mode, expansion, result cache, vector status, attempts, fallback and server duration. Treat missing telemetry as unknown. A successful response can hide `partial_degraded`, `embed_timeout` and keyword fallback. A result-cache miss says nothing about embedding cache or model residency.
3. **Timeout.** Check the configured endpoint from the app's network, original model identity and vector width. Compare cold and warm latency with the query budget and sanitized provider timings. Avoid evicting a shared model. On .893 a roughly 21-second cold load exceeded the 6-second default. Verify runtime support before considering `GBRAIN_QUERY_EMBED_TIMEOUT_MS=30000`. Keep this override local to installations where measurements justify it. Test the default and proposed budget against the same delayed provider in isolated DinD, then verify real inference separately. A fixture cannot prove model compatibility.
4. **Retest.** For an authorized change verify the saved field and the HTTP process's effective setting, then repeat the same authenticated queries. Identify warm-only results. Record raw vector rank, pipeline rank, delivered rank and trimming separately. A relevant hit can survive ranking yet disappear during delivery. Compare request budgets without assuming a larger one will help.
5. **Quality.** If vectors ran and the page ranks poorly, benchmark a fixed set of questions against known pages on an isolated copy. Compare top-five delivery, omissions and latency. Vary one supported setting at a time. Preserve the production model and index. Equal dimensions alone cannot establish compatible weights. Verify model digests and use a separate index for a changed embedding space.
