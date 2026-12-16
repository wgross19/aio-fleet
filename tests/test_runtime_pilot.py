"""Exercise the actual release-mode binaries. Local Fleet-only work can omit rustc."""

import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ["fastcrw-aio", "gbrain-aio", "honcho-aio", "template-aio"]


@pytest.mark.parametrize("app", PROFILES)
def test_diagnostic_binary(app, tmp_path):
    compiler = shutil.which("rustc")
    if not compiler and os.getenv("GITHUB_ACTIONS") != "true":
        pytest.skip("rustc unavailable locally")
    assert compiler, "hosted CI requires rustc"
    binary = tmp_path / "aio"
    subprocess.run(
        [
            compiler,
            "--edition=2021",
            "-Dwarnings",
            "-O",
            "-Cstrip=symbols",
            str(ROOT / "infra/runtime/aio.rs"),
            "-o",
            str(binary),
        ],
        env={**os.environ, "AIO_PROFILE": app},
        check=True,
        timeout=120,
    )
    sentinel = "never-include-this-input"

    def run(*args, **extra):
        result = subprocess.run(
            [str(binary), *args],
            check=False,
            capture_output=True,
            text=True,
            env={"POSTGRES_PASSWORD": sentinel, "AIO_APPDATA": sentinel, **extra},
            timeout=8,
        )
        assert sentinel not in result.stdout + result.stderr
        return result

    assert run("version").stdout.strip() == f"aio 0.1.0 ({app})"
    assert run("unknown").returncode == 64
    result = run("diagnostics", "export")
    assert result.returncode == 0
    assert json.loads(result.stdout)["app"] == app
    doctor = run("doctor", "--json")
    checks = json.loads(doctor.stdout)["checks"]
    assert any(c["name"] == "api" for c in checks)
    assert doctor.returncode == int(any(c["status"] == "fail" for c in checks))
    if app == "honcho-aio":

        def local(**extra):
            report = run(
                "config",
                "validate",
                "--json",
                CHAT_MODEL="local/test",
                EMBEDDING_MODEL="cloud/test",
                **extra,
            )
            return {c["name"]: c["status"] for c in json.loads(report.stdout)["checks"]}

        assert local()["local-provider"] == "fail"
        assert local(LOCAL_BASE_URL="http://localhost")["local-provider"] == "pass"
    if app == "fastcrw-aio":
        assert any(
            c["name"] == "search-configured" and c["status"] == "notice" for c in checks
        )

        for port in ("0", "9222", "65536", "03311", "+1", sentinel):
            result = run("config", "validate", "--json", CRW_SERVER__PORT=port)
            assert any(
                c["name"] == "api-port" and c["status"] == "fail"
                for c in json.loads(result.stdout)["checks"]
            )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            override = str(listener.getsockname()[1])
            result = run("doctor", "--json", CRW_SERVER__PORT=override)
            assert any(
                c["name"] == "api" and c["status"] == "pass"
                for c in json.loads(result.stdout)["checks"]
            )
        result = run("doctor", "--json", CRW_SERVER__PORT=override)
        assert any(
            c["name"] == "api" and c["status"] == "fail"
            for c in json.loads(result.stdout)["checks"]
        )

        def median_ms(command):
            samples = []
            for _ in range(17):
                start = time.perf_counter_ns()
                subprocess.run(
                    command, check=True, stdout=subprocess.DEVNULL, timeout=10
                )
                samples.append((time.perf_counter_ns() - start) / 1e6)
            return statistics.median(samples)

        # Both paths only print a version. This measures process startup, not Fleet throughput.
        rust = median_ms([str(binary), "version"])
        python = median_ms([sys.executable, "-c", "print('aio 0.1.0 (fastcrw-aio)')"])
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                print(
                    f"Version command, median of 17 runs. Rust {rust:.2f} ms, Python {python:.2f} ms. Rust binary {binary.stat().st_size} bytes.",
                    file=stream,
                )
