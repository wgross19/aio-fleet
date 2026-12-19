from aio_fleet.validators import (
    BACKUP_GBRAIN_VERIFIED,
    BACKUP_LEGACY,
    BACKUP_SOCKET_AWARE,
    recovery_helper_failures,
)


def test_gbrain_requires_socket_aware_backup_pair(tmp_path):
    def check(app, pair):
        source, digest = pair
        (tmp_path / "Dockerfile").write_text(
            f"RUN curl https://raw.githubusercontent.com/wgross19/aio-fleet/{source}/infra/runtime/backup.py "
            f"&& printf '%s  %s' '{digest}' '/build/backup.py'\n"
            "COPY --from=aio-diagnostics /build/backup.py /usr/local/lib/aio-backup.py\n"
        )
        return recovery_helper_failures(app, tmp_path)

    assert check("gbrain-aio", BACKUP_LEGACY)
    assert not check("honcho-aio", BACKUP_LEGACY)
    assert not check("gbrain-aio", BACKUP_SOCKET_AWARE)
    assert check("gbrain-aio", ("main", BACKUP_SOCKET_AWARE[1]))
    assert check("honcho-aio", (BACKUP_SOCKET_AWARE[0], BACKUP_LEGACY[1]))
    (tmp_path / "Dockerfile").write_text("FROM local\n")
    file = tmp_path / "rootfs/usr/local/lib/aio-credentials.sh"
    file.parent.mkdir(parents=True)
    file.touch()
    assert recovery_helper_failures("gbrain-aio", tmp_path)
    assert check("gbrain-aio", BACKUP_GBRAIN_VERIFIED)
    assert check("honcho-aio", BACKUP_GBRAIN_VERIFIED)
    (file.parent / "gbrain_schema.py").touch()
    assert not check("gbrain-aio", BACKUP_GBRAIN_VERIFIED)
    assert check("gbrain-aio", BACKUP_SOCKET_AWARE)
    assert check("gbrain-aio", BACKUP_LEGACY)
    assert check("gbrain-aio", (BACKUP_SOCKET_AWARE[0], BACKUP_GBRAIN_VERIFIED[1]))
    assert check("gbrain-aio", (BACKUP_GBRAIN_VERIFIED[0], BACKUP_SOCKET_AWARE[1]))
    assert check("gbrain-aio", ("main", BACKUP_GBRAIN_VERIFIED[1]))
    assert check("honcho-aio", BACKUP_GBRAIN_VERIFIED)
    assert not check("honcho-aio", BACKUP_SOCKET_AWARE)
    assert not check("honcho-aio", BACKUP_LEGACY)
