# GBrain hosted rehearsal

This workflow is for isolated testing only. It cannot opt a release into a publication profile or replace the existing [protected procedure](production.md). Never use a production host, live credentials, production data or remote inference.

On protected Fleet main, after authorization, supply the active GBrain source reservation and its completed first-attempt qualified build run ID to **GBrain isolated qualification**. Use the same controller and inputs for two dispatches. Select `matrix` and `checks` separately to preserve independent run identities. One group exercises the saved templates and lifecycle. The other runs supplementary checks, CPU models, historical restoration, workload and direct predecessor continuity on separate hosted VMs.

Only the read step gets the read-only GitHub token. The pinned Docker-in-Docker base still resolves Alpine support packages during setup. The staging daemon downloads public inputs. The application runs only inside the disconnected worker with monitored resources and disposable volumes. The model jobs download pinned public assets and run inference locally inside the lab. No application image is rebuilt or published. Review the privileged outer worker and the pinned dependencies before use.

The supported profile requires an unchanged template interface except for plain release history, matching wrapper checksums and an observed database schema of 364. Direct predecessors come from the reserved history. The exact .890 digest uses its reviewed schema 362 and wrapper pins. The separate history trial exercises the .890 legacy migration and recovery cases. Do not infer schema compatibility from version ordering. Only a verified independent cold restore is started on the old image. A changed interface, unmodeled predecessor, failure or ambiguity is a hold.

Collect from a clean checkout of the producing main with Actions read access and Fleet's pinned Python requirements. Put the output outside the checkout.

```sh
PYTHONPATH=src python -BP -m aio_fleet.dind_lab collect \
  "$RESERVATION" "$BUILD_RUN" "$MATRIX_RUN" "$CHECKS_RUN" "$NEW_REPORT"
```

The collector verifies host identities and job steps, the six ZIPs, the exact build and generated tools, monitoring and sanitized outcomes. Collect while the original artifacts and freshness checks remain valid. Reruns are ineligible. If a scope fails, investigate and run a fresh authorized scope on unchanged inputs. A changed Fleet revision or reservation requires reassessment. Do not substitute an archive, edit the ledger or waive a failing probe. Any branch rehearsal is a separate historical regression test and cannot be imported by this command.
