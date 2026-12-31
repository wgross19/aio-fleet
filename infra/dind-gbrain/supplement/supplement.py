"""Synthetic GBrain supplements inside the networkless DinD worker only."""

import concurrent.futures, hashlib, http.client, json, os, re, runpy, shutil, ssl, subprocess, sys, threading, time, traceback
from pathlib import Path
import urllib.parse
import xml.etree.ElementTree as ET

assert sys.flags.isolated and __debug__
os.umask(0o077)
root = Path.cwd()
name, daemon, job = sys.argv[1:]
assert root == Path("/home") / name and re.fullmatch("dm[a-f0-9]{16}", name)
assert (
    Path("/.dockerenv").is_file()
    and not os.getenv("DOCKER_HOST")
    and not os.getenv("DOCKER_CONTEXT")
)
assert re.fullmatch("[a-f0-9-]{36}", daemon)
image = "sha256:@CONFIG@"
php = "php@sha256:6e5bd1f1a3e53becac3e2ed3c268dcfa58d2b490d31385d9bab463872ede46ef"
stage = "admission"


def mark(s):
    global stage
    stage = s
    print("CHECK", s, flush=True)


def require_guard():
    assert (
        not Path("ABORT").exists()
        and 0 <= int(time.time()) - int(Path("hb").read_text()) <= 5
    )


def run(*args, stdin=None, timeout=110, success=True):
    require_guard()
    z = subprocess.run(args, input=stdin, capture_output=True, timeout=timeout)
    if not success:
        return z
    assert z.returncode == 0, z.returncode
    return z.stdout.decode().strip()


def dc(*args, **kw):
    return run("docker", "--host=unix:///var/run/docker.sock", *args, **kw)


def guard():
    assert dc("info", "-f", "{{.ID}}") == daemon
    assert not run("ip", "route", "show", "default")
    assert not run("ip", "-6", "route", "show", "default")


def ident(s):
    assert re.fullmatch("[a-f0-9]{64}", s)
    return s


def pin(s):
    return hashlib.sha256(s.encode()).hexdigest()


label = "org.wg.gbrain.field=" + name
flags = [
    "--pull",
    "never",
    "--label",
    label,
    "--cpus",
    "1",
    "--memory",
    "4g",
    "--memory-swap",
    "4g",
]
port = "127.0.0.1:43100:3132/tcp"
docs = root / "case00/docs"
pg = root / "case00/app/data/postgres"
witness = root / "case00/sessions/witness"
ca = "/data/aio/caddy/certs/ca.pem"


def plan():
    guard()
    assert not dc("ps", "-aq")
    run("sha256sum", "-c", "kit.sha")
    api = runpy.run_path("check.py")
    assert api["image"] == image
    b = root / "bundle"
    b.mkdir()
    for f in ["native.php", "NOTICE", "roundtrip.php", *sorted(root.glob("??.xml"))]:
        shutil.copyfile(f, b / Path(f).name)
    doc = ET.parse(b / "00.xml")
    for key, prior, owner in [
        ("BRAIN_UID", "99", "1317"),
        ("BRAIN_GID", "100", "1428"),
    ]:
        (item,) = doc.findall(f'Config[@Target="{key}"]')
        assert item.text == prior
        item.text = owner
    doc.write(b / "00.xml", encoding="utf-8")
    for f in b.iterdir():
        f.chmod(0o444)
    b.chmod(0o755)
    mark("save-reload")
    rows = json.loads(
        dc(
            "run",
            "--rm",
            *flags,
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--user",
            "65534:65534",
            "--tmpfs",
            "/tmp:size=16m",
            "--mount",
            f"type=bind,src={b},dst=/bundle,readonly",
            "--entrypoint",
            "php",
            php,
            "-d",
            "display_errors=stderr",
            "-d",
            "allow_url_fopen=0",
            "-d",
            "disable_functions=exec,system,passthru,shell_exec,popen,proc_open",
            "/bundle/roundtrip.php",
        ),
        object_pairs_hook=api["unique"],
    )
    assert len(rows) == 13
    args, env, mounts, labels = api["validate"](
        "00", "bridge", rows["case00"]["bridge"]
    )
    assert args.count("43100:3132/tcp") == 1 and args.count("--net=bridge") == 1
    assert env["BRAIN_UID"] == "1317" and env["BRAIN_GID"] == "1428"
    args[args.index("43100:3132/tcp")] = port
    assert set(mounts) == {"/data/aio", "/source/brain", "/session-logs", "/backups"}
    for path, mode in mounts.values():
        assert Path(path).parent == root / "case00"
        Path(path).mkdir(parents=True)
    (root / "case00/app").chmod(0o711)
    for sub in ("sessions", "backup"):
        os.chown(root / "case00" / sub, 99, 100)
    witness.write_text("synthetic")
    os.chown(witness, 99, 100)
    mark("owner-acl")
    assert not any(docs.iterdir())
    run("setfacl", "-m", "u:99:rwx", str(docs))
    assert docs.stat().st_uid == 0
    return args, env, mounts, labels


def check_inspect(cid, plan, running):
    (d,) = json.loads(dc("inspect", cid))
    args, env, mounts, labels = plan
    h = d["HostConfig"]
    c = d["Config"]
    assert d["Id"] == cid and d["Image"] == image and d["Name"] == "/" + name + "-x00"
    assert (
        d["State"]["Running"] == running
        and not d["State"]["OOMKilled"]
        and d["RestartCount"] == 0
    )
    assert h["NetworkMode"] == "bridge" and not any(
        h.get(v)
        for v in ["Privileged", "PublishAllPorts", "Devices", "CapAdd", "VolumesFrom"]
    )
    assert (
        h["Memory"] == h["MemorySwap"] == 4294967296
        and h["NanoCpus"] == 10**9
        and h["PidsLimit"] == 2048
    )
    assert c["StopTimeout"] == 90 and c["Hostname"] == name + "-x00"
    assert c["Labels"]["org.wg.gbrain.field"] == name and all(
        c["Labels"][k] == v for k, v in labels.items()
    )
    binding = [{"HostIp": "127.0.0.1", "HostPort": "43100"}]
    assert h["PortBindings"] == {"3132/tcp": binding}
    if running:
        assert d["NetworkSettings"]["Ports"]["3132/tcp"] == binding
        assert set(d["NetworkSettings"]["Networks"]) == {"bridge"}
    assert {
        m["Destination"]: (m["Source"], "rw" if m["RW"] else "ro")
        for m in d["Mounts"]
        if m["Type"] == "bind"
    } == mounts
    assert len(d["Mounts"]) == len(set(m["Destination"] for m in d["Mounts"]))
    for m in d["Mounts"]:
        if m["Type"] != "bind":
            assert (
                m["Type"] == "volume"
                and m["Destination"]
                in {"/data/postgres", "/var/lib/gbrain", "/config/caddy"}
                and re.fullmatch("[0-9a-f]{64}", m["Name"])
            )
    effective = dict(s.split("=", 1) for s in c["Env"])
    assert len(effective) == len(c["Env"]) and all(
        effective[k] == v for k, v in env.items()
    )
    assert (
        effective.get("AIO_BACKGROUND_TASKS", "") in ("", "false")
        and effective.get("AIO_BACKUP_ENABLED", "false") == "false"
    )
    return sorted(m["Destination"] for m in d["Mounts"] if m["Type"] == "volume")


def dx(*args, **kw):
    return dc("exec", cid, *args, **kw)


def sql(query):
    return dx(
        "gosu",
        "postgres",
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        "gbrain",
        "-c",
        query,
    )


def quiet():
    ok = 0
    for _ in range(40):
        got = dc(
            "exec",
            "-i",
            cid,
            "gosu",
            "postgres",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "gbrain",
            stdin=Path("quiet.sql").read_bytes(),
        )
        assert got.splitlines()[0] == "364"
        ok = ok + 1 if got.splitlines()[-1] == "0|0|0|0|0|0" else 0
        if ok >= 2:
            return
        time.sleep(1)
    raise AssertionError()


def request(path, data=None, token=None, expected=200):
    conn = http.client.HTTPSConnection("127.0.0.1", 43100, context=ctx, timeout=25)
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if path == "/token":
        data = urllib.parse.urlencode(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    conn.request("GET" if data is None else "POST", path, data, headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    assert resp.status == expected, resp.status
    return raw


def collide():
    mark("port-collision")
    other = ident(
        dc(
            "create",
            *flags,
            "--name",
            name + "-collision",
            "--network",
            "bridge",
            "-p",
            port,
            "--entrypoint",
            "php",
            php,
            "-v",
        )
    )
    bad = dc("start", other, success=False)
    assert bad.returncode and re.search(
        b"port is already allocated|address already in use|port is already in use",
        bad.stderr.lower(),
    )
    assert dc("inspect", "-f", "{{.State.Running}} {{.State.Pid}}", other) == "false 0"
    assert dc("rm", "-v", other) == other
    request("/health")


def workers():
    mark("concurrent-scoped-reads")
    file = "/data/aio/gbrain-home/.gbrain/compat-note-10"
    pair = json.loads(dx("cat", file))
    src = sql(
        "select id from sources where local_path in ('/source/brain','/my-brain')"
    )
    assert src and "\n" not in src
    barrier = threading.Barrier(3, timeout=35)

    def work(i):
        token = json.loads(
            request("/token", dict(pair, grant_type="client_credentials", scope="read"))
        )["access_token"]

        def rpc(method, **kwargs):
            raw = request(
                "/mcp",
                dict(jsonrpc="2.0", id=i + 1, method=method, params=kwargs),
                token,
            )
            rows = [
                json.loads(v[5:]) for v in raw.splitlines() if v.startswith(b"data:")
            ] or [json.loads(raw)]
            result = next(x["result"] for x in rows if x.get("id") == i + 1)
            assert not result.get("isError")
            return result

        rpc(
            "initialize",
            protocolVersion="2025-06-18",
            capabilities={},
            clientInfo={"name": "supplement", "version": "1"},
        )
        periods = []
        for _ in range(6):
            barrier.wait()
            before = time.monotonic_ns()
            data = rpc(
                "tools/call",
                name="get_page",
                arguments=dict(
                    source_id=src, slug="compat-note-0", include_content=True
                ),
            )
            periods.append((before, time.monotonic_ns()))
            assert "RidgewatchConfirmed" in json.dumps(data)
        return periods

    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        results = list(ex.map(work, range(3)))
    overlap = sum(
        max(a for a, b in group) < min(b for a, b in group) for group in zip(*results)
    )
    assert overlap >= 1
    return overlap


def boot(mode):
    global ctx
    mark("start-" + mode)
    guard()
    start = time.monotonic()
    assert dc("start", cid) == cid
    check_inspect(cid, plan_data, True)
    dc(
        "exec",
        "-d",
        "-u",
        "99:100",
        cid,
        "bun",
        "--no-install",
        "-e",
        Path("fixture.mjs").read_text(),
    )
    for _ in range(65):
        s = dx(
            "sh",
            "-ec",
            'test -f /run/gbrain-aio/verified && test -s "$1" && curl -q -fsS --max-time 3 --cacert "$1" https://127.0.0.1:3132/health >/dev/null',
            "lab",
            ca,
            success=False,
        )
        if not s.returncode:
            break
        assert dc("inspect", "-f", "{{.State.Running}}", cid) == "true"
        time.sleep(2)
    else:
        raise AssertionError()
    elapsed = round((time.monotonic() - start) * 1000)
    assert elapsed <= 130000
    mark("tls-" + mode)
    cert = dx("cat", ca)
    ctx = ssl.create_default_context(cadata=cert)
    request("/health")
    request("/mcp", {}, expected=401)
    assert (docs.stat().st_uid, docs.stat().st_gid) == (1317, 1428)
    assert dx("gosu", "gbrain", "id", "-u") == "99"
    assert dx("gosu", "gbrain", "id", "-g") == "100"
    dx(
        "sh",
        "-ec",
        "test ! -e /run/gbrain-aio/scheduled && test ! -e /run/gbrain-aio/awaiting-import",
    )
    assert dx("sh", "-c", "echo nope > /session-logs/witness", success=False).returncode
    assert witness.read_text() == "synthetic" and not any(
        (root / "case00/backup").iterdir()
    )
    if mode == "fresh":
        collide()
    quiet()
    return elapsed, pin(cert)


def test(mode):
    mark("mcp-" + mode)
    result = dc(
        "exec",
        "-i",
        cid,
        "gosu",
        "gbrain",
        "bash",
        "-c",
        'set -ae; . /run/gbrain-aio-cli.env; export HOME="$GBRAIN_HOME" PYTHONPATH=/usr/local/lib; exec python3 -uB - "$@"',
        "lab",
        mode,
        ca,
        stdin=Path("probe.py").read_bytes(),
        timeout=190,
    )
    assert (
        "OBS tested " + mode in result
        and "read disk scopes 0" in result
        and "verified edit 0" in result
    )
    if mode == "fresh":
        assert "OBS stale denied 0" in result
    quiet()
    assert (docs / "compat-note-0.md").stat().st_uid == 99
    assert "RidgewatchConfirmed" in (docs / "compat-note-0.md").read_text()
    # The native default source writes plain files on an empty mount.
    mark("plain-note-" + mode)
    assert not os.path.lexists(docs / ".git")
    note = docs / "compat-note-0.md"
    assert not note.is_symlink() and note.is_file()
    st = note.stat()
    return (
        hashlib.sha256(note.read_bytes()).hexdigest(),
        st.st_uid,
        st.st_gid,
        st.st_mode,
    ), pin(
        sql(
            "select system_identifier from pg_control_system();select b.source_id,b.source_incarnation,b.worktree_id,b.relative_path,w.owner_host_id,w.owner_epoch,w.state,s.local_path from persistence_source_bindings b join persistence_worktrees w on w.id=b.worktree_id join sources s on s.id=b.source_id order by 1;select client_id,client_secret_hash,scope,source_id,federated_read from oauth_clients order by client_id"
        )
    )


def stop():
    mark("stop")
    before = time.monotonic()
    assert dc("stop", "-t", "90", cid) == cid
    elapsed = round((time.monotonic() - before) * 1000)
    assert 0 < elapsed < 90000
    check_inspect(cid, plan_data, False)
    assert dc("inspect", "-f", "{{.State.ExitCode}}", cid) == "0"
    assert not (pg / "postmaster.pid").exists()
    log = dc("logs", cid, success=False)
    assert (
        log.returncode == 0
        and b"database system is shut down" in log.stdout + log.stderr
    )
    return elapsed


def create():
    guard()
    assert not dc("ps", "-aq")
    obj = ident(dc("create", *flags, "--stop-timeout", "90", *plan_data[0]))
    assert check_inspect(obj, plan_data, False) == [
        "/config/caddy",
        "/data/postgres",
        "/var/lib/gbrain",
    ]
    return obj


def dispose():
    assert (
        dc("rm", "-v", cid) == cid
        and not dc("ps", "-aq")
        and not dc("volume", "ls", "-q")
    )


def main():
    global cid, plan_data
    plan_data = plan()
    mark("create")
    cid = create()
    first = cid
    t1, cert = boot("fresh")
    identity = test("fresh")
    overlap = workers()
    quiet()
    mark("transaction")
    sql("create table public.fieldlab_tx(id text primary key)")
    sql("insert into public.fieldlab_tx values('committed')")
    cmd = [
        "docker",
        "--host=unix:///var/run/docker.sock",
        "exec",
        cid,
        "gosu",
        "postgres",
        "env",
        "PGAPPNAME=fieldlabtx",
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        "gbrain",
        "-c",
        "begin; insert into public.fieldlab_tx values('pending'); select pg_sleep(180); rollback;",
    ]
    with subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as pending:
        for _ in range(12):
            if (
                sql(
                    "select count(*) from pg_stat_activity where application_name='fieldlabtx' and state='active' and wait_event='PgSleep' and xact_start is not null and backend_xid is not null"
                )
                == "1"
            ):
                break
            time.sleep(1)
        else:
            raise AssertionError()
        assert (
            sql("select id from public.fieldlab_tx") == "committed"
            and pending.poll() is None
        )
        elapsed = stop()
        assert pending.wait(timeout=15) != 0
    mark("pg-control-readonly")
    info = dc(
        "run",
        "--rm",
        *flags,
        "--network",
        "none",
        "--read-only",
        "--entrypoint",
        "gosu",
        "--mount",
        f"type=bind,src={pg},dst=/check,readonly",
        image,
        "postgres",
        "/usr/lib/postgresql/17/bin/pg_controldata",
        "-D",
        "/check",
    )
    assert re.search("^Database cluster state: +shut down$", info, re.M)
    t2, cert2 = boot("restart")
    assert (
        cert == cert2
        and sql("select id from public.fieldlab_tx order by id") == "committed"
    )
    assert test("verify") == identity
    second = stop()
    dispose()
    mark("recreate")
    cid = create()
    assert cid != first
    t3, cert3 = boot("recreate")
    assert (
        cert == cert3
        and sql("select id from public.fieldlab_tx order by id") == "committed"
    )
    assert test("verify") == identity
    final = stop()
    dispose()
    guard()
    run("sha256sum", "-c", "kit.sha")
    for file, record in {
        "bridge": dict(
            port=43100,
            anonymous=401,
            conflict=True,
            reads=18,
            overlap=overlap,
            tls=True,
            scoped=True,
            ready_ms=[t1, t2, t3],
        ),
        "custom_owner": dict(
            uid=1317,
            gid=1428,
            service_uid=99,
            service_gid=100,
            read_only=True,
            retained=True,
            edited=True,
            denied=True,
            quiescent=True,
            automation_off=True,
            verified_mounts=True,
        ),
        "transaction": dict(
            active=True,
            committed=True,
            pending=False,
            clean=True,
            control=True,
            stop_ms=[elapsed, second, final],
            restarted=True,
            recreated=True,
        ),
    }.items():
        with open(file + ".json", "x") as f:
            json.dump(
                dict(
                    record,
                    run=int(job),
                    build="sha256:@BUILD@",
                    image=image,
                    test=file,
                    session_hash=pin(name),
                ),
                f,
                sort_keys=True,
            )
    mark("complete")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "FAILED",
            stage,
            type(exc).__name__,
            [
                f.lineno
                for f in traceback.extract_tb(exc.__traceback__)
                if f.filename == __file__
            ],
            flush=True,
        )
        if (
            isinstance(exc, AssertionError)
            and len(exc.args) == 1
            and type(exc.args[0]) == int
        ):
            print("status", exc.args[0])
        sys.exit(1)
