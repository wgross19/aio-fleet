"""Exercise the pinned FastCRW wrapper without any host mounts, keys or published ports."""

import os
import platform
from contextlib import ExitStack

from migration_replay import image
from settings_replay import fast
from stateful import require


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT")
        and platform.machine() == "x86_64",
        "Disposable AMD64 runner required",
    )
    with ExitStack() as stack:
        fast(image("compat:local", "amd64"), stack)


if __name__ == "__main__":
    main()
