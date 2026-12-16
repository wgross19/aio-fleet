"""One durable writer per release channel, including across hosted runners.

The remote fast-forward update is the arbitration point. No heartbeat, local
clock or queue timeout can vacate a claim. A crashed worker leaves a visible
fence. Recovery needs an independently reviewed commit, proof the previous
hosted job ended, and a new run. Never use this to fence unrelated clients.
"""

import os
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from aio_fleet.journal import transaction, validate_entry
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.release_ledger import Ledger

WORKFLOW = ".github/workflows/production-publish.yml"
REPOSITORY = "wgross19/aio-fleet"
RECOVERY_DELAY = timedelta(minutes=15)


def _identity(owner):
    if (
        not isinstance(owner, dict)
        or set(owner) != {"run", "attempt", "fleet", "nonce"}
        or any(type(owner[k]) is not int or owner[k] <= 0 for k in ("run", "attempt"))
        or not isinstance(owner["fleet"], str)
        or not SHA.fullmatch(owner["fleet"])
        or not isinstance(owner["nonce"], str)
        or not re.fullmatch("[a-f0-9]{64}", owner["nonce"])
    ):
        raise Hold("Invalid channel owner")
    return owner


def _ended(owner, read_run, now):
    # Require a separate dispatch, not a rerun in progress. A rerun cannot
    # reclaim the old fence, even if it carries identical workflow inputs.
    run = read_run(owner["run"])
    if (
        run["id"] != owner["run"]
        or run["run_attempt"] != owner["attempt"]
        or run["repository"]["full_name"] != REPOSITORY
        or run["event"] != "workflow_dispatch"
        or run["path"] != WORKFLOW
        or run["head_branch"] != "main"
        or run["head_sha"] != owner["fleet"]
        or run["status"] != "completed"
        or not run["conclusion"]
    ):
        raise Hold("Prior publisher not confirmed stopped")
    stopped = datetime.fromisoformat(run["updated_at"])
    if not stopped.tzinfo or now - stopped < RECOVERY_DELAY:
        raise Hold("Review prior transfer and wait for credentials to expire")


class Owner:
    def __init__(self, ledger, identity, authorized):
        self.ledger = ledger
        self._identity = identity
        self._authorized = authorized
        self._pid = os.getpid()
        self._active = True

    def held(self):
        return (
            self._active
            and os.getpid() == self._pid
            and self.ledger.data.get("writer") == self._identity
            and self._authorized() is True
            and self.ledger.head == self.ledger._remote()
        )

    def check(self):
        if not self.held():
            raise Hold("Lost release ownership")

    def save(self, active):
        self.check()
        self.ledger._save({**self.ledger.data, "active": active})
        self.check()

    def reserve(self, entry, version, *, origin=None):
        self.check()
        validate_entry(self.ledger.repo.name, entry)
        key = self.ledger.reserve(entry, version, origin=origin)
        self.check()
        return key

    def bind(self, key, phase, value):
        """Single assignment across runners. Never replace a prior candidate."""
        self.check()
        updated = self._binding(self.ledger.data.get("active"), key, phase, value)
        if updated is not None:
            self.save(updated)

    @staticmethod
    def _binding(active, key, phase, value):
        """Validate without writing, so the first build can share the claim commit."""
        if not active or key != active["id"] or key != transaction(active["claim"]):
            raise Hold("Different reservation")
        if phase not in (
            "source",
            "build",
            "evidence",
            "distribution",
            "smoke",
            "github_release",
            "listing",
            "rollback",
            "restored",
        ):
            raise Hold("Unknown publication phase")
        if not isinstance(value, dict) or not value:
            raise Hold("Empty release binding")
        records = active.get("records", {})
        if phase in {"rollback", "restored"}:
            if (
                not active.get("image")
                or {"smoke", "github_release", "listing"} & records.keys()
            ):
                raise Hold("Rollback window closed")
        elif {"rollback", "restored"} & records.keys():
            raise Hold("Withdrawn reservation is quarantined")
        if phase in records:
            if transaction(records[phase]) != transaction(value):
                raise Hold("Release binding differs")
            return
        predecessor = {
            "build": "source",
            "evidence": "build",
            "distribution": "evidence",
            "smoke": "distribution",
            "github_release": "smoke",
            "listing": "github_release",
            "rollback": "evidence",
            "restored": "rollback",
        }.get(phase)
        if predecessor and predecessor not in records:
            raise Hold("Missing prior publication phase")
        return {**active, "records": {**records, phase: value}}

    def approves(self, app, key, pin):
        active = self.ledger.data.get("active")
        if not active or app != self.ledger.repo.name or active["id"] != key:
            return False
        records = active.get("records", {})
        if {"rollback", "restored"} & records.keys():
            return False
        record = records.get("evidence", {})
        digest, size = pin
        return (
            isinstance(digest, str)
            and DIGEST.fullmatch(digest) is not None
            and type(size) is int
            and size > 0
            and record.get("envelope") == [digest, size]
            and self.held()
        )


@contextmanager
def own(
    ledger: Ledger,
    *,
    run,
    attempt,
    fleet,
    authorized,
    recover=None,
    read_run=None,
    promotion=None,
):
    """Run only after live policy verification and before any external write."""
    identity = _identity(
        {"run": run, "attempt": attempt, "fleet": fleet, "nonce": secrets.token_hex(32)}
    )
    if not ledger.head or not ledger.data or authorized() is not True:
        raise Hold("Missing verified ledger or authority")
    prior = ledger.data.get("writer")
    if prior is not None:
        _identity(prior)
        if (
            not recover
            or recover != ledger.head
            or read_run is None
            or run == prior["run"]
        ):
            raise Hold("Channel occupied. Review exact ledger commit before recovery")
        _ended(prior, read_run, datetime.now(UTC))
    elif recover is not None:
        raise Hold("No crashed owner at this commit")
    if authorized() is not True:
        raise Hold("Authorization changed before ownership")
    data = {**ledger.data, "writer": identity}
    if promotion is not None:
        # Advancing the ledger without the receipt would invalidate its signed
        # head. Preserve the complete verified build even on a lost push reply.
        key, build = promotion
        updated = Owner._binding(data["active"], key, "build", build)
        if updated is not None:
            data["active"] = updated
    ledger._save(data)
    owner = Owner(ledger, identity, authorized)
    try:
        owner.check()
        yield owner
        # A successful exit relinquishes ownership only after the last
        # synchronous side effect. Ambiguous failures leave the fence in place.
        owner.check()
        ledger._save({**ledger.data, "writer": None})
    finally:
        owner._active = False
