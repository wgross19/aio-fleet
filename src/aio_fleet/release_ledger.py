"""Release history on independent, fast-forward-only Git refs.

Call only from a trusted checkout under a separate channel writer lock.
The data records what a verified collector observed. It never grants permission
to run app code, sign commits or use credentials. No scheduled writer is enabled.
"""

import json
import re
from datetime import date, timedelta

from aio_fleet.journal import SHA, canonical, git, transaction
from aio_fleet.promotion import Hold, immutable_tags, reconcile
from aio_fleet.public_release import APP_TESTS, DIGEST, VERSION, decide
from aio_fleet.upstream import version_sort_key

RETIREMENT = "failed-qualification"

# Before any source PR, the protected tip is the published base itself.
# Only this exact pre-claim ledger may be retired without a source binding.
UNBOUND_GBRAIN = {
    "reason": "failed-before-source",
    "repo": "wgross19/gbrain-aio",
    "reservation": "618a508adffbd3c07e178335775b0509cbaf805d97856df22af7b73b7a845b5a",
    "version": "v0.60.890.0-aio.1",
    "floor": "v0.60.881.0-aio.1",
    "source": "69b22e3bbdb2f5b5701524c5bd3d10581481ea6d",
    "base": "69b22e3bbdb2f5b5701524c5bd3d10581481ea6d",
    "ledger": "b8a315a8adea4ad90e46d71c6f4e35e69b626578",
    "snapshot": "3ca155b1a1e04186ba048fbfd8b1a44b7bf8efe00080de5ddb80e7ab2fb46f44",
    "policy": "395245f4a7419cb17a94f50f7a2c679937fbc8cf01459f940149e8c94c4b9351",
}


def unbound_gbrain(review):
    return {k: v for k, v in review.items() if k != "fleet"} == UNBOUND_GBRAIN


def validate_retired(data):
    """A retired reservation or source can never become active again."""
    retired = data.get("retired", {})
    if not isinstance(retired, dict):
        raise Hold("Invalid retirement history")
    if not retired:
        return
    active = data.get("active") or {}
    source = active.get("records", {}).get("source", {}).get("state", {})
    for key, receipt in retired.items():
        if not isinstance(receipt, dict) or set(receipt) != {"review", "pin", "run"}:
            raise Hold("Invalid retirement receipt")
        review = receipt["review"]
        if (
            not isinstance(review, dict)
            or set(review)
            != {
                "reason",
                "repo",
                "reservation",
                "version",
                "floor",
                "source",
                "base",
                "ledger",
                "snapshot",
                "policy",
                "fleet",
            }
            or (
                not unbound_gbrain(review)
                if key == UNBOUND_GBRAIN["reservation"]
                else review["reason"] != RETIREMENT
            )
            or review["repo"] != data["repo"]
            or review["reservation"] != key
            or not all(isinstance(v, str) for v in review.values())
            or not VERSION.fullmatch(review["version"])
            or not VERSION.fullmatch(review["floor"])
            or not all(
                SHA.fullmatch(review[k]) for k in ("source", "base", "ledger", "fleet")
            )
            or not all(
                re.fullmatch("[a-f0-9]{64}", review[k])
                for k in ("reservation", "snapshot", "policy")
            )
            or type(receipt["run"]) is not int
            or receipt["run"] <= 0
            or receipt["pin"] != transaction(review)
        ):
            raise Hold("Invalid retirement proof")
        if (
            active.get("id") == key
            or source.get("main_sha") == review["source"]
            or active.get("origin", {}).get("base") == review["source"]
        ):
            raise Hold("Retired reservation or source")


class Ledger:
    def __init__(self, repo):
        if repo.name not in APP_TESTS or repo.github_repo != "wgross19/" + repo.name:
            raise Hold("Unenrolled ledger")
        self.repo = repo
        self.ref = "refs/heads/factory-release-" + repo.name
        self.head = self._remote()
        self.data = None
        if self.head:
            git("fetch", "--depth=1", "--no-tags", "origin", self.ref)
            if git("rev-parse", "FETCH_HEAD") != self.head:
                raise Hold("Concurrent fetch, reload ledger")
            if git("ls-tree", "--name-only", self.head) != "release.json":
                raise Hold("Unexpected ledger tree")
            self.data = json.loads(git("show", self.head + ":release.json"))
            if (
                self.data["schema"] != 1
                or self.data["repo"] != repo.github_repo
                or not VERSION.fullmatch(self.data["floor"])
            ):
                raise Hold("Invalid release ledger")
            validate_retired(self.data)
            active = self.data["active"]
            if active and active["id"] != transaction(active["claim"]):
                raise Hold("Damaged release reservation")
            if (
                "initial" in self.data
                and active
                and (
                    not active.get("origin")
                    or active["claim"].get("origin") != transaction(active["origin"])
                )
            ):
                raise Hold("Damaged release origin")

    def _remote(self):
        out = git(
            "ls-remote", "--exit-code", "--refs", "origin", self.ref, allowed=(0, 2)
        )
        if not out:
            return None
        sha, ref = out.split()
        if ref != self.ref or not SHA.fullmatch(sha):
            raise Hold("Invalid remote ref")
        return sha

    def _save(self, data):
        if self._remote() != self.head:
            raise Hold("Stale writer, reload ledger")
        validate_retired(data)
        history = (self.data or {}).get("retired", {})
        updated = data.get("retired", {})
        if any(updated.get(k) != v for k, v in history.items()):
            raise Hold("Cannot rewrite retirement history")
        if updated.keys() - history.keys():
            self._check_retirement(data)
        elif self.data and self.data.get("active") and not data.get("active"):
            # A normal close retains the published reservation in full.
            # A failed source must take the reviewed retirement path above.
            active = self.data["active"]
            if not active.get("image") or data != {
                **self.data,
                "last": active,
                "active": None,
                "floor": active["claim"]["version"],
                "closed": active["claim"]["closed"],
            }:
                raise Hold("Cannot drop an active reservation")
        encoded = canonical(data)
        if encoded == canonical(self.data):
            return
        blob = git("hash-object", "-w", "--stdin", data=encoded + "\n")
        tree = git("mktree", data=f"100644 blob {blob}\trelease.json\n")
        commit = git(
            "-c",
            "user.name=Factory ledger",
            "-c",
            "user.email=factory@localhost",
            "commit-tree",
            tree,
            *(["-p", self.head] if self.head else []),
            "-m",
            "Record stable release state",
        )
        git("push", "origin", f"{commit}:{self.ref}")
        if self._remote() != commit:
            raise Hold("Unexpected write acknowledgement, reload ledger")
        self.head = commit
        self.data = json.loads(encoded)

    def _check_retirement(self, data):
        """Allow one append, tied to this writer and the exact active snapshot."""
        before = self.data or {}
        active = before.get("active") or {}
        writer = before.get("writer") or {}
        key = active.get("id")
        receipt = data["retired"].get(key)
        unbound = key == UNBOUND_GBRAIN["reservation"]
        if (
            not receipt
            or key in before.get("retired", {})
            or receipt["run"] != writer.get("run")
            or receipt["review"]["fleet"] != writer.get("fleet")
            or (
                "records" in active or not unbound_gbrain(receipt["review"])
                if unbound
                else set(active.get("records", {})) != {"source"}
            )
            or active.get("image") is not None
            or active.get("verified") != []
            or data
            != {
                **before,
                "active": None,
                "retired": {**before.get("retired", {}), key: receipt},
            }
        ):
            raise Hold("Unexpected retirement transition")
        review = receipt["review"]
        original = {k: v for k, v in before.items() if k != "writer"}
        if (
            review["snapshot"] != transaction(original)
            or review["ledger"] != git("rev-parse", self.head + "^")
            or review["floor"] != before["floor"]
            or review["source"]
            != (
                active["origin"]["base"]
                if unbound
                else active["records"]["source"]["state"]["main_sha"]
            )
            or review["base"] != active["origin"]["base"]
            or review["version"] != active["claim"]["version"]
        ):
            raise Hold("Retirement differs from original snapshot")

    def seed(self, floor, closed, *, initial=None):
        """Bootstrap only with an independently verified floor and prior closed day."""
        if self.head or not VERSION.fullmatch(floor):
            raise Hold("Invalid initial release")
        if initial is not None and (
            initial["app"] != self.repo.name
            or initial["floor"] != floor
            or initial["closed"] != closed
        ):
            raise Hold("Different initial publication inventory")
        self._save(
            dict(
                **({"initial": initial} if initial is not None else {}),
                schema=1,
                repo=self.repo.github_repo,
                floor=floor,
                closed=date.fromisoformat(closed).isoformat(),
                active=None,
            )
        )

    def reserve(self, entry, version, *, origin=None):
        if not self.data:
            raise Hold("Missing verified floor")
        plan = entry["plan"]
        selected = plan["candidate"]
        if (
            not selected
            or transaction(plan) != entry["id"]
            or plan["app"] != self.repo.name
        ):
            raise Hold("Missing or invalid frozen plan")
        day = date.fromisoformat(plan["window_end"])
        start = date.fromisoformat(plan["window_start"])
        if (
            start != date.fromisoformat(self.data["closed"]) + timedelta(days=1)
            or start >= day
            or entry["closed"] != (day - timedelta(days=1)).isoformat()
            or self.data["floor"] != plan["previous"][0]
            or selected["slot"] != f"{self.repo.name}/stable/{day}"
            or not SHA.fullmatch(selected["upstream_sha"])
            or not VERSION.fullmatch(version)
            or version.rpartition("-aio.")[0] != selected["tag"]
            or version_sort_key(selected["tag"])
            <= version_sort_key(self.data["floor"].rpartition("-aio.")[0])
        ):
            raise Hold("Release floor, window or upstream mismatch")
        claim = dict(
            plan_id=entry["id"],
            plan=plan,
            slot=selected["slot"],
            version=version,
            upstream_sha=selected["upstream_sha"],
            closed=entry["closed"],
        )
        if origin is not None:
            if (
                not SHA.fullmatch(origin["base"])
                or origin["versions"] != plan["previous"]
                or origin["floor"] != self.data["floor"]
                or origin["previous"]
                != dict.fromkeys(("dockerhub", "ghcr"), origin["indexes"]["latest"])
            ):
                raise Hold("Invalid release origin")
            claim["origin"] = transaction(origin)
        elif "initial" in self.data:
            raise Hold("Require reviewed release origin")
        key = transaction(claim)
        if key in self.data.get("retired", {}):
            raise Hold("Cannot reserve a retired candidate")
        if self.data["active"]:
            if self.data["active"]["id"] != key or self._remote() != self.head:
                raise Hold("Recover the in-flight release first")
            return key
        active = {"id": key, "claim": claim, "image": None, "verified": []}
        if origin is not None:
            active["origin"] = origin
        self._save({**self.data, "active": active})
        return key

    def _active(self, key, state):
        active = self.data["active"]
        if (
            not active
            or key != active["id"]
            or {"rollback", "restored"} & active.get("records", {}).keys()
            or self._remote() != self.head
            or any(
                active["claim"][k] != state.get(k) for k in ("version", "upstream_sha")
            )
        ):
            raise Hold("Inactive or mismatched release")
        return active

    def distribute(
        self, key, state, source, digest, targets, registry, guard, *, full_tags=False
    ):
        active = self._active(key, state)
        if not guard() or not DIGEST.fullmatch(digest):
            raise Hold("Distribution lock or digest missing")
        frozen = dict(
            index=digest,
            platforms=state["candidate"],
            source=state["main_sha"],
            previous={t.registry: t.previous for t in targets},
        )
        if full_tags or not registry.rehearsal:
            frozen["tags"] = list(immutable_tags(state))
        if active["image"] and active["image"] != frozen:
            raise Hold("Cannot substitute a new build or stable baseline")
        inputs = {
            k: v
            for k, v in state.items()
            if k not in {"dockerhub", "ghcr", "stable_tags", "delivered_key"}
        }
        if decide(self.repo, inputs).action != "stage_dockerhub":
            raise Hold("Missing qualification")
        self._save({**self.data, "active": {**active, "image": frozen}})

        def checkpoint(registry_name, tag, observed):
            current = self._active(key, state)
            if observed != digest or not guard():
                raise Hold("Observation changed")
            marks = sorted(set(current["verified"]) | {registry_name + "/" + tag})
            self._save({**self.data, "active": {**current, "verified": marks}})

        return reconcile(
            self.repo,
            state,
            source,
            digest,
            targets,
            registry,
            lambda: guard() and self.head == self._remote(),
            checkpoint,
            full_tags=full_tags,
        )

    def close(self, key, state):
        active = self._active(key, state)
        if "initial" in self.data:
            records = active.get("records", {})
            if (
                not self.data.get("writer")
                or not all(
                    records.get(k)
                    for k in (
                        "source",
                        "build",
                        "evidence",
                        "distribution",
                        "smoke",
                        "github_release",
                        "listing",
                    )
                )
                or records["github_release"]["source"] != state["main_sha"]
                or records["github_release"]["tag"] != state["version"]
                or not records["listing"].get("catalog")
                or not records["listing"].get("feed")
            ):
                raise Hold("Missing protected closing evidence")
        image = active["image"]
        tags = (state["version"],)
        if image and ("tags" in image or active.get("records")):
            tags = immutable_tags(state)
            if image.get("tags") != list(tags):
                raise Hold("Wrong release tags")
        expected = {
            reg + "/" + tag
            for reg in ("ghcr", "dockerhub")
            for tag in (*tags, "latest")
        }
        if (
            not image
            or image["platforms"] != state.get("candidate")
            or image["source"] != state.get("main_sha")
            or set(active["verified"]) != expected
            or decide(self.repo, state).notification != "passed"
        ):
            raise Hold("Distribution or public verification incomplete")
        self._save(
            {
                **self.data,
                "floor": state["version"],
                "closed": active["claim"]["closed"],
                "last": active,
                "active": None,
            }
        )
