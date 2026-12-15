from aio_fleet.validators import bootstrap_failures


def test_keep_env_and_failure_barrier(tmp_path):
    init = tmp_path / "rootfs/etc/cont-init.d"
    init.mkdir(parents=True)
    (tmp_path / "Dockerfile").write_text("ENV S6_KEEP_ENV=1")
    first = init / "01-bootstrap.sh"
    first.write_text("aio_secret example >/run/s6/container_environment/PASSWORD")
    assert len(bootstrap_failures(tmp_path)) == 2
    first.write_text(
        "rm -f -- /run/app-bootstrap-ready\naio_secret example\n: >/run/app-bootstrap-ready\n"
    )
    second = init / "02-init-postgres.sh"
    second.write_text("initdb")
    assert len(bootstrap_failures(tmp_path)) == 1
    second.write_text(
        "if [[ ! -f /run/app-bootstrap-ready ]]; then\nexit 64\nfi\ninitdb"
    )
    assert not bootstrap_failures(tmp_path)
    first.write_text(first.read_text() + "exit 1")
    assert bootstrap_failures(tmp_path)


def test_old_layout_without_auto_generation_is_unchanged(tmp_path):
    init = tmp_path / "rootfs/etc/cont-init.d"
    init.mkdir(parents=True)
    (tmp_path / "Dockerfile").write_text("ENV S6_KEEP_ENV=1")
    (init / "01-bootstrap.sh").write_text("echo hello")
    assert not bootstrap_failures(tmp_path)
