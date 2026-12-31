# Verifying a public Unraid update

Use this checklist for every candidate, including a wrapper-only change. Record the exact source, template and image versions. Stop if the evidence belongs to a different revision, digest, field set or architecture.

## Start with the installation

| Package                                            | User instructions                                                                           | What to preserve and verify                                                                                 |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| [FastCRW](https://github.com/wgross19/fastcrw-aio) | [Upgrade and rollback](https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md) | Both storage mounts, API keys, listener and host port, renderer and external search                         |
| [GBrain](https://github.com/wgross19/gbrain-aio)   | [Upgrade and rollback](https://github.com/wgross19/gbrain-aio/blob/main/docs/upgrading.md)  | Actual appdata layout, document share, database, TLS, writer reservation and authenticated reads and writes |
| [Honcho](https://github.com/wgross19/honcho-aio)   | [Upgrade and rollback](https://github.com/wgross19/honcho-aio/blob/main/docs/upgrading.md)  | PostgreSQL, Redis, application state, signing material, existing sessions, dimensions and background work   |

Unraid [stores user templates](https://docs.unraid.net/unraid-os/troubleshooting/common-issues/docker-troubleshooting/). Compare four things separately. The app repository contains proposed settings. [The catalog](https://github.com/wgross19/awesome-unraid) contains published assets. The [primary feed](https://assets.ca.unraid.net/feed/applicationFeed.json) is what Community Applications serves. An existing installation can use a different saved template. A `version="2"` declaration alone cannot distinguish these revisions.

For every interface change, compare effective `Config` entries by type and target. Check missing and added entries, defaults, modes, protocols, required flags, descriptions and masking. Review `Repository`, `TemplateURL`, `Icon`, `ReadMe`, `Support`, `Project`, `Overview`, `WebUI` and generated change notes. Verify the icon bytes and referenced documentation too.

## Before selecting the candidate

1. Read [the manifest](../fleet.yml), [active channel policy](../production.json) and [required checks](required-checks.md). A preview, source PR or successful check is insufficient to publish. Follow the route rules in the [release model](release-model.md).
2. Inventory both registries and the latest formal releases. Include [later manual shipments](legacy-channels.json) where applicable. A floating tag, wrapper tag and upstream version can identify different builds. Record each platform image and index digest.
3. Compare the README, AGENTS, upgrade instructions, support information, app manifest, source XML, Dockerfile, bootstrap, integration tests and catalog mapping. Label source-only features clearly. Test both a clean install and a saved-template update.
4. Check the actual merge tree and issuer. A new base or changed release PR invalidates stale source evidence. Use [the production runbook](production.md) for protected operations.

## Qualification and recovery

- Use the exact candidate bytes on every supported architecture. Exercise the previous two stable releases and later public digests with populated, isolated data. Preserve ownership, credentials, hidden files and nonstandard host ports. Never use a customer installation as a test target.
- Replay [saved settings](saved-templates.md), including missing fields. Verify a functional request, a durable write, restart and recreation. Check that an unsupported input fails before damaging data. Test interrupted migration and an independent restore with the old image and its matching data.
- Distinguish a test harness from an actual Unraid Docker Manager install and update. For a native lab run record the Unraid version, resulting mounts, application behavior and manual interventions without disclosing user configuration. Document untested combinations and recovery limitations. Block unattended updates where evidence is incomplete.
- Keep original build artifacts, verified identities and independent qualification evidence as required by the selected route. A post-release copy from a registry can help restore an image. It cannot reconstruct missing test receipts or a user's database.

## Distribution and follow-up

1. Verify the approved platform and index digests in Docker Hub and GHCR, then pull each public image and exercise its service. Confirm release metadata and the source commit. Never rebuild an already approved candidate to fix a delayed catalog update.
2. Submit the matching XML and icon through a reviewed [catalog PR](https://github.com/wgross19/awesome-unraid/pulls). Verify the merged assets, rendered help links and install instructions. Do not overwrite a newer or unrelated catalog change.
3. Read the [catalog report](https://github.com/wgross19/awesome-unraid/actions/workflows/reliability.yml). A completed reporting job can still show missing evidence. Confirm the primary feed, check any change notes omitted from the feed in the linked XML and repeat install and update checks. A backup-feed match leaves primary delivery pending.
4. Keep [historical observations](https://github.com/wgross19/awesome-unraid/blob/main/docs/image-observations.md) separate from the new release record. If a step fails, follow the [recovery runbook](production.md) before changing any public tag.

## Local consistency checks

From Fleet with the three application repositories and the catalog checked out as siblings, run the following against the revisions under review.

```sh
set -eu
for app in fastcrw-aio gbrain-aio honcho-aio
do
  uv run aio-fleet validate-repo --repo "$app" --repo-path "../$app"
done
uv run aio-fleet validate-catalog --catalog-path ../awesome-unraid
uv run aio-fleet catalog-audit --catalog-path ../awesome-unraid
```

These checks validate source and catalog policy independently. Compare the actual bytes and effective field sets separately. A difference can be intentional while a release is pending.

## Read the packet before booking a lab

Apply the [qualification matrix](qualification.md). The selected native or schema 2 route retains its original requirements. Schema 3 permits monitored isolated compatibility tests within the reviewed model. Escalate unmodeled behavior to a separately approved nonproduction lab. Never use production for qualification.
