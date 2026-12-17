# Change an existing app without losing an installation

Start from the **installed and publicly distributed contract**. Compare it to the proposed source. A wrapper-only change, new default or new mount can be as consequential as an upstream upgrade.

## 1. Reproduce the current behavior

- Record the app's working branch and the last published GitHub releases. Compare both registries' `latest`, exact version and full source SHA tags, per-platform digests, upstream revision and current service identity. Check Fleet's `docs/legacy-channels.json` for a shipment newer than the last formal release. Never infer the previous image solely from a changelog.
- Compare the source XML, catalog XML and icon, primary feed listing, exported contract, README and actual saved settings. Unraid [retains installation settings](https://docs.unraid.net/unraid-os/troubleshooting/common-issues/docker-troubleshooting/). Use synthetic reproductions. Do not collect or commit saved customer XML, private hosts, paths or credentials.
- When authorized to inspect an installation, request the minimum fields. Identify image ID and digest separately. Compare target, mount type, writable flag and port mappings privately. Avoid an unfiltered `docker inspect` or environment dump. Confirm the actual source and destination before changing anything.
- Reproduce the failing behavior in an isolated copy before editing. Determine whether it belongs to upstream, wrapper, saved schema, Fleet test harness or served catalog. Preserve old settings, permissions, data layout and startup order until a tested migration exists.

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
| Actual Unraid | Record Unraid version, effective settings, resolved host mappings, custom ports and outcomes from new install and saved-template update separately. A disposable Docker test leaves this unverified. |

**Classification matters.** If an older binary never boots, label storage recovery or a sibling-seeded exercise explicitly. A healthy replacement reading a compatible copy cannot establish a direct upgrade from that failed binary. Mark unsupported or manual paths and keep an automatic release held when required evidence is missing.

## Regressions worth checking

- **FastCRW** — Anonymous `/config` and `/data` volumes, host versus internal port, key lists, prior engine defaults vs custom lists, obsolete variables, renderer, search and authorization. Check which wrapper includes the fix.
- **GBrain** — Single and split appdata, historical `/my-brain` vs `/source/brain`, document source and writer reservation, read-only shares, HTTPS, MCP retrieval, persisted provider selection and vector dimensions. A rejected write must leave no record behind.
- **Honcho** — PostgreSQL, Redis and application state together, stable JWT and webhook material, sessions, local endpoint precedence, vector width and asynchronous derivation after restart. Prove background completion.

Review the user guide on the same branch. Include who needs action, how to identify the old layout and image, what to back up, numbered update steps, expected results, stop conditions, recovery steps and data written after cutover. Cross-check the [real app CI path](ci-and-debugging.md) before proposing a release.
