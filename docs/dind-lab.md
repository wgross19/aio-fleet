# GBrain hosted rehearsal

This workflow is for isolated testing only. It cannot opt a release into a publication profile or replace the existing [protected procedure](production.md). Never use a production host, live credentials, production data or remote inference.

## Check compatibility

Before reservation, `dind_lab.prospective(version, baseline, xml, origin)` takes the reviewed template bytes, candidate template bytes and predecessor inventory from `release_origin.current`. It returns a static `gbrain-dind-preview-v1` describing the intended tests. A preview cannot establish runtime compatibility.

The reusable profile covers increasing GBrain `v0.60.<patch>.0-aio.<revision>` patch releases on Linux amd64. It pins the harness, reference traces and complete saved-template inventory. Only plain release history may differ in the XML. The two predecessor manifests and index digests come from the last closed release. The collector checks the reserved pair against that history, the public releases and both registries, including their latest tags. For .896 after .893 this means .893 and .890. Ordinary compatible updates require no new source pin in the review code.

Version order only excludes downgrades. The lab must observe the expected wrapper checksums and database schema 364. The exact .890 predecessor has a reviewed exception for schema 362 and its own wrapper pins. The separate history trial exercises the .890 legacy migration and recovery cases. Only a verified independent cold restore is started on the old image. A changed interface, missing template, unmodeled predecessor, failed probe or ambiguous result requires investigation and profile review.

## Run and resume

After a separately authorized reservation and bound source, use a clean checkout of the producing Fleet main with pinned Python dependencies and a private working directory outside the checkout. By default the driver checks for existing jobs and collects completed work with read access.

```sh
PYTHONPATH=src python -BP -m aio_fleet.qualification_run \
  gbrain-aio "$RESERVATION" "$WORK_FOLDER"
```

Only with qualification authorization, add `--dispatch "$APPROVED_FLEET_SHA"` to start missing jobs. Reuse the directory on resume. The GBrain driver uses a first-attempt native build and two dispatches of **GBrain isolated qualification** with the same reservation, build run and Fleet main revision. The `matrix` scope exercises saved templates and lifecycle. The `checks` scope runs supplementary checks, CPU models, historical restoration, workload and direct predecessor continuity on separate hosted VMs. GitHub reruns are ineligible. Investigate a failure before explicitly requesting a new first attempt for that scope. A changed controller, app revision or reservation requires reassessment.

Only the lab read step gets the read-only GitHub token. The pinned Docker-in-Docker base still resolves Alpine support packages during setup. The staging daemon downloads public inputs. The application runs only inside the disconnected worker with monitored resources and disposable volumes. The model jobs download pinned public assets and run inference locally inside the lab. No application image is rebuilt or published by the lab. Review the privileged outer worker and the pinned dependencies before use.

## Collect and recheck

To collect manually from known run IDs, use Actions read access. Supply a new report path and optionally a new archive directory under an existing private parent outside Fleet.

```sh
PYTHONPATH=src python -BP -m aio_fleet.dind_lab collect \
  "$RESERVATION" "$BUILD_RUN" "$MATRIX_RUN" "$CHECKS_RUN" "$NEW_REPORT" \
  --archives "$WORK_FOLDER/labs-$BUILD_RUN-$MATRIX_RUN-$CHECKS_RUN"
PYTHONPATH=src python -BP -m aio_fleet.dind_lab recheck "$NEW_REPORT"
```

The collector checks the exact build and generated tools, revalidates hosted run and job identities, and verifies monitoring, ZIP digests, sanitized outcomes and the final repository heads. The driver retains the six reviewed ZIPs together as `<phase>.zip`. Repeating collection accepts an existing directory only if its six files match exactly. Keep conflicting files intact and investigate before choosing another directory.

The canonical `gbrain-dind-review-v1` report records receipts, observations, source and image pins, plus a summary with `review_until` in Unix seconds. The existing freshness limit is 72 hours from the earliest monitored start. Loss of the original Actions artifacts or a change in trusted inputs can invalidate the review sooner. Recheck reconstructs the report from live observations and compares every byte. It never accepts a local ZIP or report hash as authority. Retained files support historical investigation after expiry. The historical .893 importer and branch rehearsal remain separate and cannot qualify a new release. Preserve the existing publication gates and ledger.
