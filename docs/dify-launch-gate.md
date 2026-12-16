# Historical Dify launch checklist

This is a historical packaging example. Dify is absent from the [current app manifest](../fleet.yml) and the [published catalog](https://github.com/wgross19/awesome-unraid). The steps below describe the former source checkout. They do not register an app or authorize a catalog change.

For current work use [onboarding](onboarding.md), [release readiness](release-readiness.md) and the reviewed application route. A new listing requires fresh qualification and an explicit manifest entry.

## Checks in the historical source tree

```bash
python scripts/validate-template.py --all
python scripts/generate_dify_template.py --check
bash scripts/validate-derived-repo.sh .
python -m pytest tests/unit tests/template
python -m pytest tests/integration -m 'not extended_integration'
AIO_PYTEST_USE_PREBUILT_IMAGE=true python -m pytest tests/integration -m extended_integration
git diff --check
```

Then confirm:

- required template fields remain minimal;
- secret-like fields are masked;
- generated defaults do not include upstream placeholders;
- advanced vector, storage, database, cache, mail, and security fields still match the intended source surface;
- `TemplateURL` and `Icon` point to `awesome-unraid`;
- `python -m aio_fleet sync-catalog --repo dify-aio --catalog-path ../awesome-unraid --dry-run` reports the exact catalog XML/icon changes;
- a catalog PR would require explicit registration, an approved public image and verified catalog assets.
