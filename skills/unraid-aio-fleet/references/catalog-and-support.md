# Deliver an update through awesome-unraid

Users discover the app in Community Applications (CA). An app repository can be ahead of its image. A merged catalog can be ahead of the served feed. An existing container can retain older settings. Verify each boundary and report them separately.

## Check the source and public image

1. Read the [catalog instructions](https://github.com/wgross19/awesome-unraid/blob/main/AGENTS.md), [current templates](https://github.com/wgross19/awesome-unraid), [distribution guidance](https://github.com/wgross19/aio-fleet/blob/main/docs/distribution.md) and the exact app release. Record the app, Fleet and catalog commits.
2. Confirm the correct stable version, source SHA, tested platforms, versioned and floating tags, public index and native manifests on Docker Hub and GHCR. Pull anonymously and verify behavior before exposing new settings. Confirm the Git tag, release target and cumulative notes. Never publish a field, command or new required mount ahead of the image supporting it.
3. Follow [XML and upgrades](xml-and-upgrades.md). Compare the approved source XML and PNG against `fleet.yml` `catalog_assets`. The XML goes to the catalog root, the PNG to its case-sensitive `icons/` target. Check URLs, icon format, meaningful overview, license and attribution, project vs wrapper links, support destination, first-boot instructions, release notes and upgrade guide.

## Preview the change

From Fleet with adjacent trusted checkouts, this example uses a registered public app. Verify the working copy matches the approved source first. Quoted variables are shell values. The dry run describes changes without applying them.

```bash
APP=honcho-aio
git -C "../$APP" status --short --branch
git -C ../awesome-unraid status --short --branch
python -m aio_fleet sync-catalog --repo "$APP" --repo-path "../$APP" --catalog-path ../awesome-unraid --dry-run
python -m aio_fleet validate-catalog --catalog-path ../awesome-unraid
python -m aio_fleet catalog-audit --catalog-path ../awesome-unraid
python -m aio_fleet support-thread render --repo "$APP"
```

These validators examine files **already on disk**. To test proposed changes locally, use a disposable catalog copy with only the intended files applied. Rerun both checks against that path. Compare its diff to the approved sources. Plain `sync-catalog` writes local files and `--create-pr` can write to GitHub. An unpublished app with `catalog_published: false` cannot sync XML even in a dry run. An icon-only preview uses `--icon-only --dry-run`. It grants no listing or release.

### First listing and validator changes

- Check the [first-release constraints](production-integration.md). The current sealed update path reads previous catalog asset blobs and requires a changed XML. A never-listed app needs an explicit initial listing procedure. Plan it with image availability and public status. Do not introduce a dummy XML to make the update path work.
- Review the catalog README's installation table, template count, package list, icon, star history and `docs/index.md`. Update maintained indexes in their own approved change as needed. Check the support target and app links. Keep historical measurements attributed to the original fixtures. Never restate them as new release evidence.
- Inspect `.github/workflows/validate-catalog.yml` and `reliability.yml` in the catalog. Both can pin an older Fleet revision. Confirm their manifest includes the target and their code understands its fields. The reliability script iterates enrolled public repos while `scripts/ca_feed.py` scans root `*-aio.xml` files. A missing row is ambiguous until both inputs are checked.
- Check Fleet's `release_feed.compare` icon mapping, `release_chain.assets`, `release_catalog.VALIDATOR_BLOB`, expected job steps, repository and ruleset identities. A changed workflow needs independent review in both repos. Do not silently bless a new blob or weaken verification. A validator change and an exact-assets release belong in separate PRs.

Compare the committed validator blob against the trusted Fleet expectation from Fleet. Also read the file itself to identify the pinned Fleet revision. Repeat the comparison at the actual remote base and merge.

```bash
git -C ../awesome-unraid rev-parse HEAD:.github/workflows/validate-catalog.yml
git -C ../awesome-unraid show HEAD:.github/workflows/validate-catalog.yml
git grep -n VALIDATOR_BLOB -- src/aio_fleet/release_catalog.py
```

## Review, merge and observe

1. Use the [route-specific release procedure](release-and-recovery.md). Find the current signed PR or authorized proposal from the correct source. A sealed `catalog-pr` admits the exact changed release assets. Review every file against the base and source. No extra edits. Check the **whole** proposed tree and expected workflow.
2. Require `validate-catalog` from GitHub Actions on the current PR head. Re-propose after base or asset drift. Verify the approved head, resulting squash tree, new main SHA and separate successful push run. For sealed releases `release_catalog.check` requires the first run attempt for both PR and push checks. Rerunning a failed validator can turn it green without producing accepted evidence. Investigate the failed run and seek a reviewed resolution. The catalog tracks main continuously. It has no per-app release tag to publish.
3. Inspect the [primary feed](https://assets.ca.unraid.net/feed/applicationFeed.json) using the trusted verifier. Require one exact `TemplateURL`, matching app, repository, links, categories, complete field definitions and selected values. Reject deprecated, blacklisted or incomplete entries. Compare normalized fields using `release_feed.py`. Do not ignore user-visible differences.
4. Record `last_updated_timestamp` and the merge time in UTC. The current controller rejects a scan before the merge, over a day old or more than five minutes in the future. Fetch the known public XML and icon from the approved catalog paths and compare the **entire bytes** to the merge. Do not follow arbitrary feed URLs. If the feed omits `Changes`, verify the changelog indicator and the exact linked XML. Record which source supplied the notes.
5. Read the per-app results of the [reliability report](https://github.com/wgross19/awesome-unraid/actions/workflows/reliability.yml). Separate stable and latest attempt. A passing report, stale cache, matching backup feed or missing receipt cannot prove primary delivery. The controller's `catalog-check` can observe independently across known routes. For sealed channels only `finish` with the correct reservation and catalog PR closes a distributed release. After a delayed primary scan, use a fresh `finish` dispatch with the same selectors once the evidence matches.
6. With permission, verify actual Unraid discovery, installation, saved-template update, nondefault mappings, first login, relevant operation, persistence and recovery on an isolated system. Confirm the pulled digest. A feed match cannot prove what an existing user retained.

### Interpret missing evidence

If the primary scan predates the merge, preserve the existing release and reservation. Check any deployed Fleet delivery observation before manual polling. Use the feed's modification time as a polling hint, then verify the embedded scan time and full listing. Avoid predicting a fixed refresh interval or rebuilding the image. After `finish`, check the released floor, closed reservation and absence of a writer, then [verify the scheduled image archive](https://github.com/wgross19/aio-fleet/blob/main/docs/unraid-archive.md#close-and-rotate). Track installation data backups separately.

In the current catalog implementation, `scripts/reliability.py` reads `evidence/<app>/stable.json` and `attempt.json` from Fleet main and expects runs of `public-release.yml`. Check this assumption at the pinned and current revisions. These records and that workflow are absent from the Fleet revision reviewed for this guide. The report can show `Unverified` and still succeed. Do not synthesize receipts. Use the current release process and original run evidence.

The catalog's `scripts/ca_feed.py` can fall back to a mirror, emit warnings and compare a subset of field attributes without proving selected values, post-merge freshness or icon bytes. For a discrepancy use Fleet's stricter `release_feed.compare` and `verify` logic. Inspect the reporting workflow's own inputs as well as the actual primary feed.

## Support a real user

Use Fleet's `docs/support-thread-template.md` and the rendered output as a draft. The renderer can supply generic values like `/appdata` and placeholder advice. Replace them with the package's actual mount targets, requirements, first startup time, ports, authentication, known limits, migration steps and rollback. Remove scaffolding. Check the intended public support link and obtain authorization before posting.

Ask for Unraid version, CPU, app release and digest, installation vs update, prior version, relevant **redacted** field names and mount targets, exact failing step and the smallest sanitized log excerpt. Never request raw saved XML, appdata, tokens, full logs or an unfiltered diagnostic bundle. Keep a user's original data intact. Document who is affected, what to do before updating, signs of success or failure, where to stop, how to restore and how to handle writes after cutover.

If a report conflicts with the catalog, isolate the layer first. Compare the served feed, linked files, saved fields, actual image ID and runtime behavior. Fix the owning source, then follow the same review and verification path. Do not make a persistent catalog-only workaround that the next sync will overwrite.
