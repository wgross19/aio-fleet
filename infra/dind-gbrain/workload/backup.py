"""Exclusive, fresh profile DinD trial. Do not use on installed applications."""

from datetime import UTC, datetime, timedelta
import hashlib, os, re, runpy, shutil, stat, subprocess, sys
from pathlib import Path

PIN = "de0a7bbb4234d651d9d1aedbc7598605ca267572776ac2a5886dc43d32f215f4"
APP = "gbrain-aio"


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def expect(reason, fn, *args):
    try:
        fn(*args)
    except ValueError as e:
        if str(e) == reason:
            return
        raise
    raise RuntimeError("missed expected backup refusal")


def cli(*args):
    return subprocess.run(
        ["/usr/local/bin/aio", "backup", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=160,
        check=True,
    ).stdout.strip()


def inspect_copy(b, point, scratch, restore):
    # Never modify a backup point. Mutate a distinct, newly staged copy only.
    scratch.mkdir(mode=0o700)
    copy = scratch / point.name
    subprocess.run(["/bin/cp", "-a", point, copy], check=True, timeout=90)
    assert b["verify"](copy, APP)["schema"] == 2
    note = copy / "payload/brain/case-amber.md"
    assert note.is_file() and not note.is_symlink() and note.stat().st_nlink == 1
    assert not note.samefile(point / "payload/brain/case-amber.md")
    mode = stat.S_IMODE(note.stat().st_mode)
    note.chmod(mode ^ 0o200)
    expect(
        "GBrain ownership or permissions differ from the manifest",
        b["verify"],
        copy,
        APP,
    )
    note.chmod(mode)
    with note.open("ab") as stream:
        stream.write(b"\nSynthetic checksum test\n")
    for fn, args in [("verify", ()), ("restore", (restore,))]:
        expect("Recovery point failed checksum verification", b[fn], copy, APP, *args)
    assert not any(restore.iterdir())
    print(
        "backupcheck copy-only mode=refused content=refused restore=refused output=empty",
        flush=True,
    )


def rotation(b, base, manual):
    # Exercise the shipped implementation, including actual pg_basebackup.
    # Only the helper's explicit "now" argument supplies the synthetic dates.
    os.environ.update(AIO_BACKUP_DAILY="1", AIO_BACKUP_WEEKLY="2")
    assert b["gbrain_limits"]() == (1, 2)
    now = datetime.now(UTC)
    monday = (now - timedelta(days=now.weekday() + 7)).replace(hour=4)
    created = []
    for offset in (-7, 0, 1):
        when = monday + timedelta(days=offset)
        tag = when.strftime("%Y%m%dT%H%M%SZ-scheduled")
        expected = [manual] + created
        assert b["points"](base) == sorted(expected)
        for name in expected:
            assert b["verify"](base / name, APP)["schema"] == 2
        assert b["create"](base, APP, scheduled=True, now=when) == tag
        created.append(tag)
    kept = sorted([manual, created[0], created[2]])
    assert not os.path.lexists(base / created[1])
    assert b["points"](base) == kept
    assert all(b["verify"](base / n, APP)["schema"] == 2 for n in kept)
    return kept


def main():
    if not __debug__ or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise RuntimeError("require python3 -IB")
    os.umask(0o077)
    assert Path("/.dockerenv").is_file() and os.geteuid() == 0
    assert re.fullmatch("@SESSION@", os.environ["GB_FIELD"])
    assert os.environ["AIO_APPDATA"] == "/data/aio"
    assert os.environ.get("AIO_BACKUP_ENABLED", "false") in ("", "false")
    assert os.environ["AIO_BACKGROUND_TASKS"] == "false"
    for stem in ("amber", "cobalt", "jade"):
        p = Path("/source/brain/case-" + stem + ".md")
        assert p.is_file() and not p.is_symlink()
    helper = Path("/usr/local/lib/aio-backup.py")
    assert digest(helper) == PIN
    b = runpy.run_path(str(helper))
    b["separate_gbrain_storage"](Path("/proc/self/mountinfo").read_text(), "restore")
    root, restore = b["ROOT"], b["RESTORE"]
    for d in (root, restore):
        assert not any(d.iterdir()) and shutil.disk_usage(d).free > 4 * 1024**3
    b["gbrain_readiness"]()
    manual = cli("create")
    assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-manual", manual)
    base = root / APP
    point = base / manual
    anchor = digest(point / "manifest.json")
    with b["locked"](base, private=True):
        inspect_copy(b, point, root / ".copy-only", restore)
        kept = rotation(b, base, manual)
    assert cli("list").splitlines() == kept
    for name in kept:
        assert cli("verify", name) == "Verified " + name
    assert digest(point / "manifest.json") == anchor and not any(restore.iterdir())
    print(
        "backupcheck scheduled=3 simulated-dates daily=1 weekly=2 retained=2 expired=1 manual=preserved verified=3"
    )
    print("backupcheck manual_manifest_sha256", anchor)
    print("PASS-backupcheck")


if __name__ == "__main__":
    main()
