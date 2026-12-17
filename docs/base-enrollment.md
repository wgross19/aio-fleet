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

## Review the owner inventory

Use current protected Fleet main, the repository owner and a fresh run for
each step. Never paste a token into dispatch inputs. Start with **inspect**.
It requests only read access. A package hidden from the workflow identity
remains unresolved even if the workflow succeeds.

GitHub can return either `Not Found` or `Package not found.` for an
unlisted package. The read-only result in either case is a hold for owner
review. [GitHub can also hide private resources behind a 404](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#404-not-found-for-an-existing-resource).
Never infer absence from this response. Conflicting status fields,
unrecognized responses and permission errors stop the inspection.

Review the authenticated owner's full container package inventory including
private packages, pending changes and any previous recovery attempts. Record
the inventory time and result outside the public log. A failed pull or a
workflow-token 404 cannot establish absence. Pause the regular base publisher,
drain pending approvals and confirm there are no other registry writers.
Keep that exclusion in effect throughout both stages. A registry tag update
cannot atomically exclude an independent writer.

For initial staging, the registry must also return a single `NAME_UNKNOWN`
error with HTTP 404. Before requesting the version review, the read-only
job checks this response and requires both expected manifest names to be
missing. The protected job repeats the registry inventory with its own
identity. A visible registry repository with no tags can be a
partial upload. Stop if it disagrees with the package inventory. Once the
first child manifest is accepted, the controller requires current private,
Fleet-linked package metadata before any further write. If this check
fails, inspect the partial package with the owner before any new action.

## Choose a single operation

| Operation | Owner review | Expected index | Effect after approval |
| --- | --- | --- | --- |
| `inspect` | `none` | Leave empty | Report private readback or a hold |
| `version` | `absent-exclusive` | Full index above | Stage only the missing private `s6-3.2.1.0` |
| `latest` | `private-version-fleet-only` | Full index above | Add only the missing private `latest` |

1. Choose **version** only when the owner inventory confirms the package
   is genuinely absent and all other writers have stopped. At the protected
   `registry-publish` review, compare the run title, approved Fleet commit,
   recovered archive and source pins with the inventory again. Approve only
   that run. A denied or ambiguous GHCR response stops the operation.
2. Reopen the owner's package settings. Verify the numeric owner, private
   visibility, exact Fleet repository linkage, only Fleet as Actions writer,
   unchanged reader access, and the single version tag. Check for unexpected
   untagged versions and inherited permissions. Run **inspect**. Confirm a
   complete readback and separately check that an anonymous client cannot
   retrieve the private version. The workflow token alone cannot attest
   to the full list of package writers.
3. Only after this review, request **latest** in a new run. Check both Docker
   Hub references again. Approve separately. The worker rechecks the private
   package, reads all 14 objects and requires the old version to match before
   setting the missing tag. It then rechecks the graph and both private tags.
4. Keep visibility private. Record both reviewed runs and the independent
   owner checks. The [normal overlay publisher](distribution.md#shared-base-overlay)
   still requires two publicly verified predecessors. This procedure leaves
   that check in place.

## Interruptions

Read the last `Base recovery` lines in the failed step. An operation with
no HTTP status has no confirmed response. A status reports the exchange
only. For example, HTTP 202 starts an upload session and the client must
still validate its location. A rejected location stops the transfer.
Keep signed URLs, grants and raw service responses out of logs and issues.

The [OCI upload sequence](https://github.com/opencontainers/distribution-spec/blob/main/spec.md#post-then-put)
uses the session location returned by the registry. After a POST to
`blobs/uploads/`, GHCR can return a [singular upload path](https://gist.github.com/shizhMSFT/b77f2d7f993268a1bdd45a7462866906)
with a UUID or a [dotted session identifier](https://github.com/smg-project/smg/issues/2344).
Fleet accepts these variants only on `https://ghcr.io` inside the selected
repository. It preserves the identifier and query and appends the verified
blob digest. A changed origin, different repository, encoded or nested path,
empty identifier component or supplied digest stops the upload.

A timeout may occur after GHCR accepts a write. Stop and repeat the owner
inventory and **inspect**. Never approve a blind retry. If a reviewed tag
already exists with matching bytes, retain the readback and continue only
to the next separately reviewed step. A partial package, missing metadata,
wrong link, unknown digest, extra tag, public package or incomplete readback
requires separate operator review. This workflow cannot repair those states.
If the existing Fleet workflow token cannot establish access, keep the
operation on hold.
