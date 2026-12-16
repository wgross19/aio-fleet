"""Cold-start sampling on isolated fixtures. This is not a restore qualification."""

import os
import re
import subprocess

import stateful

original = stateful.docker


class Sample(Exception):
    pass


def classify(text):
    return [
        item
        for item in (
            "No such file or directory",
            "Files changed during copy",
            "Permission denied",
            "Backup failed",
            "pg_basebackup",
            "pg_verifybackup",
            "gbrain-home",
            "/source/brain",
            "/data/aio/caddy",
            "/backups/",
            "/.git/",
            "/.gbrain/",
            "runtime.env",
            "last-doctor.json",
            "index.lock",
            "need-first-doctor",
            "need-first-sync",
            "need-graph-backfill",
            "first-sync.job",
            "first-sync.enqueued",
            "writer",
            "daemon",
            "/logs/",
            "/cache/",
            "/locks/",
            "/workers/",
            "/.bun/",
            "/.config/",
            "/.local/",
            "/persistence/",
            "session",
            "telemetry",
            "config.json",
            "aio-status.json",
            ".tmp",
            ".temp",
            ".sock",
            ".lock",
            ".json",
            ".log",
            ".pid",
            "tmp-",
            ".db",
            "/.cache/",
            "/run/",
            "/tmp/",
            "postgres",
            "REGISTRY",
            "server",
            "token",
        )
        if item in text
    ]


def snapshot(*args, **kwargs):
    if len(args) != 5 or args[0] != "exec" or args[2:] != ("aio", "backup", "create"):
        return original(*args, **kwargs)
    run = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=600, check=False
    )
    if run.returncode:
        # Never publish arbitrary output, filenames, job identifiers or environment values.
        print("Failed sample categories", classify(run.stderr), flush=True)
        raise Sample("failed")
    point = run.stdout.strip()
    stateful.require(
        re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Unexpected backup name"
    )
    original("exec", args[1], "aio", "backup", "verify", point, timeout=600)
    raise Sample("verified")


def probe():
    stateful.require(os.environ.get("APP") == stateful.GBRAIN, "GBrain only")
    stateful.docker = snapshot
    successes = 0
    for n in range(6):
        try:
            stateful.main()
        except Sample as result:
            print("Cold snapshot", n + 1, str(result), flush=True)
            successes += int(str(result) == "verified")
        else:
            raise RuntimeError("Snapshot sample missing")
    print("Verified first attempts", successes, "of 6", flush=True)
    stateful.require(successes == 6, "At least one cold snapshot failed")


if __name__ == "__main__":
    probe()
