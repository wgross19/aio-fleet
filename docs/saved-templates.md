# Saved Unraid templates

Fleet checks source and catalog XML against each app's stable interface in
`fleet.yml`. Keep this baseline in Fleet so app pull requests cannot grant
themselves an exception. The checks protect container targets, protocols,
mount modes, variable names, masked fields, stable image selection and optional
inputs. Host paths and values are user choices.

## How to interpret the fixtures

The [catalog snapshot](https://github.com/wgross19/awesome-unraid/tree/481b5f358a40be6c471cec341de773c83518bcc2)
covers 23 revisions of the three XML paths, grouped into nine sets of fields.
Each revision in `tests/fixtures/catalog-history.yml` identifies a commit in
that repository. To reproduce a case, read `<app>.xml` at that commit and
pass its parsed root to `aio_fleet.saved_template.interface`. The fixture
stores sets relative to a fixed reference. Subtract absent entries and add
legacy entries. Keep this reference fixed when evolving the Fleet baseline.

Unraid [6.12.10](https://github.com/unraid/webgui/blob/6.12.10/emhttp/plugins/dynamix.docker.manager/include/Helpers.php#L108-L166)
and [the inspected WebGUI revision](https://github.com/unraid/webgui/blob/710b0f0b75dcae42171b544574fd1bd237785983/emhttp/plugins/dynamix.docker.manager/include/Helpers.php#L270-L343)
read legacy volume and networking entries only for templates other than v2.
The FastCRW reference therefore has no effective v2 path fields. The legacy
entries do not prove the presence of bind mounts. Verify actual mounts before
recreating an older container. Adding a host path can hide existing files.

## Qualification still required

A static comparison does not prove a successful upgrade. Recreate containers
from populated, disposable storage with the old fields, including the GBrain
layout with /my-brain and /data/aio but no AIO_APPDATA. Check retained records
and new writes after a second recreation. Test the prior two stable images,
custom host mappings, credential preservation and recovery independently.
Hold the stable tag if migration needs manual intervention or proof is missing.
