# Linux AMD64. Pinned Python 3.13.18 with OpenSSH's offline verifier.
FROM python:3.13-trixie@sha256:ca81d035cacccd636ec15c9b31e027828f4f0ffa41b3fd360dd673c556b3d2b9
# OpenSSH resolves the invoking user even when it only verifies a signature.
RUN groupadd --gid 1000 archive && \
    useradd --uid 1000 --gid archive --no-create-home --no-log-init \
      --home-dir /nonexistent --shell /usr/sbin/nologin archive && \
    test "$(id -u archive)" = 1000 && test "$(id -g archive)" = 1000
WORKDIR /opt/fleet
COPY infra/unraid/requirements-linux.txt ./
RUN test -x /usr/bin/ssh-keygen && \
    python -I -m pip install --disable-pip-version-check --no-cache-dir \
      --require-hashes --no-deps --only-binary=:all: -r requirements-linux.txt && \
    python -I -m pip check
COPY src/aio_fleet/ src/aio_fleet/
COPY tests/fixtures/catalog-history.yml tests/fixtures/
COPY fleet.yml production.json ./
COPY infra/unraid/entrypoint.py ./
USER 1000:1000
ENTRYPOINT ["python", "-IB", "/opt/fleet/entrypoint.py"]
