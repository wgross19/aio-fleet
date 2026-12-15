# Daily release preview

Run this from the Fleet checkout with the upstream version from the last
verified public AIO image. A branch pin may be ahead of that image.

```bash
python -m aio_fleet.daily_release --app fastcrw-aio --current v0.53.0
```

For an offline replay, add `--snapshot releases.json --now 2026-12-07T05:37:00Z`.
Supply the complete JSON array of GitHub releases in the supported version
line. Use `--last-closed 2026-12-04` to include missed days from December 5
through December 6. The first eligible time is 12:37 AM in America/New_York.

The command reads releases from the primary upstream registered in Fleet.
It skips drafts, prereleases and versions at or below the published floor.
The highest eligible version wins. The included tags within the selection
window provide input for cumulative release notes. Reconcile the full range
since the last success separately if an earlier attempt failed.

This preview makes no writes and never queues a build. It cannot reconstruct
tag-only publication times or detect moved tags from the release list. Before
replacing the running monitor, integrate trusted first-seen records, verify
the selected commit, reserve the app and Eastern date atomically, persist the
inputs and reuse them on retries. A slot string alone does not reserve work.

## Publishing protection

After the registry environment wait, the composite action checks that the
requested SHA, local checkout and live app main branch agree. A failed lookup
halts the action. This protects new runs using this revision. Older workflows
retain their original code. This check does not lock the registry or remove
the need to verify freshness again at promotion.
