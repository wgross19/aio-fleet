# Recover the private GHCR base overlay

The [manual workflow](../.github/workflows/base-enrollment.yml) is limited to
`ghcr.io/wgross19/aio-base`. It cannot change package visibility or permissions,
delete a tag, build an image, or publish to Docker Hub. The [original run](https://github.com/wgross19/aio-fleet/actions/runs/32688981673)
failed. The [archive recovery](distribution.md#recover-the-original-base)
preserves that result.

Keep the following identities in the review record.

| Object | Expected value |
| --- | --- |
| Source | `dub19/aio-base:s6-3.2.1.0` and `dub19/aio-base:latest` |
| Index | `sha256:203e643ac3360e7c0930aa007fcaa0780d69cb068b5ce1bfe55bf1dfa4f36126` |
| OCI archive | `sha256:180b7f1d8fde704fb0a7d684e5a913dce2ad8a70267dfcf8ce01905a9149dc37` |
| Archive contents | 5,376,000 bytes and 14 objects, including both native images and attached evidence |

## Confirm the existing package

The [interrupted transfer](https://github.com/wgross19/aio-fleet/actions/runs/49971483009)
stored nine blobs and the AMD64 manifest. The registry initially created a
public package. The visibility check stopped the transfer before any tag.
The owner has since restricted the package to private. Never start a fresh
package with this procedure. A missing package, HTTP 404 from GitHub's
package API or a changed package identity is a hold.

Use current protected Fleet main and a fresh run for each operation. Keep
the [regular base publisher](../.github/workflows/aio-base.yml) disabled.
Check for outstanding jobs and approvals, review the owner's complete
package and version inventory, and confirm there are no independent
writers. Verify private visibility, Fleet linkage, inherited permissions,
Fleet as the only Actions writer and the expected reader access. Repeat
the owner checks before each approval and after each stage. A workflow
token cannot list every writer. Registry writes cannot exclude an
independent client racing a tag update.

Start with **inspect**. The read-only job reconstructs the exact archive,
tests two loopback registries and checks both Docker Hub references. For
GHCR the job verifies all of the following.

- The private package, owner, repository and original untagged AMD64
  version agree with the [recorded identity](https://github.com/wgross19/aio-fleet/actions/runs/49973453882).
  The [controller](../src/aio_fleet/base_enrollment.py) pins the SHA-256
  of the colon-separated package ID, version ID and full AMD64 digest.
  An anonymous pull grant must be denied.
- Every one of the nine blobs has the original length and digest. The
  first child is `sha256:fdd85370b9bdf3ed4b56384b62506065b48f61c80630a8f53c7c33177f0d1b8e`.
  Each existing manifest must match the archived bytes. Before the first
  tag, only consecutive children in the original index order are allowed.
- GitHub's full version list, registry tag list, individual digest reads
  and both tag reads agree. GHCR can return an explicit null tag list
  for the untagged package. Missing fields, extra versions, unexpected
  tags, public access or incomplete inventories block staging.

A successful partial inspection reports the number of verified children,
nine blobs and no tags. It does not mean the base has been restored.

## Choose one operation

| Operation | Owner review | Expected index | Effect |
| --- | --- | --- | --- |
| `inspect` | `none` | Leave empty | Read and verify the existing package |
| `version` | `private-partial-fleet-only` | Full index above | Complete missing children and add only `s6-3.2.1.0` |
| `latest` | `private-version-fleet-only` | Full index above | Add only `latest` to the verified version |

1. Choose **version** after confirming the private, untagged inventory.
   At the `registry-publish` review, compare the run title, Fleet commit,
   inventory and archive hash. Never paste credentials into an input.
   Preflight binds the version IDs and tags to the protected job.
   If they change while waiting, the approval cannot be used.
2. After approval Fleet checks the paused publisher, main, deployment
   review, both Docker Hub references and private contents before each
   write. Each write can add only the next missing manifest. Fleet
   verifies the resulting version IDs, tags and bytes before continuing.
   It cannot open upload sessions, replace blobs or recreate the package.
3. Recheck the owner's settings and run **inspect** again. Require all 14
   objects, exactly the version tag at the pinned index, and independent
   denial of anonymous pulls. Keep the package private.
4. Only then request **latest** in a new run. Review it separately. Check
   both private tags by digest, repeat **inspect** and the owner checks,
   and record both deployments. Leave the regular publisher paused. The
   [normal publisher](distribution.md#shared-base-overlay) still requires
   two publicly verified predecessors. Visibility is a separate decision.

## Interruptions

Read the last `Base recovery` lines in the failed step. A missing HTTP status
does not establish whether a write reached GHCR. A successful status alone
does not prove the readback. Keep grants, signed URLs and raw responses
out of logs and issues.

Stop on any failure. Repeat the owner inventory and **inspect** before
requesting a new deployment. If the last write completed, verify the new
state. A new **version** request can resume an exact untagged prefix, even
if all four children are already present. If the version is already tagged,
review the readback and proceed only to the separate **latest** step.
When both tags match, no further write is needed. The procedure cannot
repair a mismatch, remove an unexpected object or change package access.
