"""Exercise real public blob serving without a registry login or release state."""

from aio_fleet import release_readback as public
from aio_fleet import release_rollback as rollback
from aio_fleet.promotion import Hold
from aio_fleet.release_origin import Anonymous


def main():
    trial = public.trial()
    app = trial["app"]
    item = {"previous": trial["index"], "history": trial["platforms"]}
    clients = rollback.endpoints(app, Anonymous(app), lambda: False)
    for name, client in zip(public.REGISTRIES, clients, strict=True):
        raw = client.read(trial["tags"][0])
        if not raw or client.read(item["previous"]) != raw:
            raise Hold("Historical public fixture unavailable")
        rollback.graph(client, raw, item)
        print("Verified public graph", name, item["previous"], flush=True)


if __name__ == "__main__":
    main()
