"""Read both public copies. Restore the archived image to an empty loopback name."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import previous_image
from aio_fleet import release_readback as public
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import compare_blobs, copy
from aio_fleet.release_origin import Anonymous


def main():
    trial = public.trial()
    app = trial["app"]
    item = {
        "tag": trial["tags"][0],
        "previous": trial["index"],
        "history": trial["platforms"],
    }
    clients = previous_image.endpoints(app, Anonymous(app), lambda: False)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = EvidenceStore(root / "prior")
        # Historical trial stays pinned to its original tag if latest advances.
        pins, media = previous_image.capture(store, clients, item, current=False)
        del clients
        output = root / "previous"
        previous_image.replay(
            store, item["previous"], dict(pins), [item["history"]], output=output
        )
        source = "oci:" + str(output) + ":previous"
        raw = subprocess.check_output(
            ["/usr/bin/skopeo", "inspect", "--raw", source], timeout=90
        )
        previous_image.old_manifest(raw, item["previous"], item["history"])
        local = "docker://127.0.0.1:5121/factory/rescued"
        copy(source, local + ":previous", "--dest-tls-verify=false")
        returned = root / "recovered"
        copy(
            local + "@" + item["previous"],
            "oci:" + str(returned) + ":readback",
            "--src-tls-verify=false",
        )
        if compare_blobs(output, returned) != len(pins):
            raise Hold("Historical rescue failed")
        print(
            "Verified offline export and loopback readback",
            app,
            media,
            item["previous"],
            len(pins),
            flush=True,
        )


if __name__ == "__main__":
    main()
