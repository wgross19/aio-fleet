# GBrain Docker Manager evidence

The [qualification packet](production.md#qualify-and-transfer) selects the evidence format. There is no dispatch override. Keep archived evidence in its original format. Never edit a worksheet to switch modes.

| Protected selection | Evidence required |
|---|---|
| Unversioned or schema 2 `native` | Measurements from a disposable nonproduction Unraid installation |
| Schema 2 `dind_compat` | Signed native calibration and separately signed DinD replay |
| Schema 3 `dind_verified` | Reviewed synthetic expectations, fresh monitored DinD evidence and protected publication review. No native calibration or Unraid host is required. |

An unknown source defaults to native unless it collides with a protected transition. A selected route with stale records, drift or ambiguous selection holds. Never use a production host for qualification.

## Verified DinD for the reserved .893 source

The .893 reservation closed on 31 December 2026 UTC. Keep this section for historical interpretation and recovery only. Never dispatch another .893 build. For reusable preparation see [qualification and recovery](qualification.md).

The [protected policy](../src/aio_fleet/dind_policy.py) is the source-specific transition for GBrain `v0.60.893.0-aio.1` on Linux AMD64. Its scope is the signed [27d08e7 application tree](https://github.com/wgross19/gbrain-aio/commit/27d08e73d61d0d0bde47d0bdf574b16db7cc68bf), exact source-only ledger head, reservation, origin including prior images, application XML, saved inventory, harness and Docker version. Review this transition explicitly against the bound checklist's native testing requirement. The [checklist revision](https://github.com/wgross19/gbrain-aio/pull/166) was kept separate during reservation. Do not merge a new application head into the live binding.

The [expected traces](../infra/dind-compat/gbrain-893-traces.json) contain only five normalized digests for each of 13 synthetic cases. They matched the [disposable trial](https://github.com/wgross19/aio-fleet/actions/runs/52670361172) and two independent offline computations using the pinned helper, template fields, modeled engine configuration and expected phase sequence. The [supplement rehearsal](https://github.com/wgross19/aio-fleet/actions/runs/52678576843) established feasibility. None of those runs constitute approval, a native measurement or fresh evidence. Review the helper, UI and updater dependencies, image defaults, privileges, mounts and volumes, port handling, model and storage assumptions when changing the profile. Require a separate protected decision for each additional source. If a change depends on unmodeled GUI or plugin behavior, require native testing on a separate lab. Never regenerate expectations automatically on mismatch.

1. **Verify the policy window.** The .893 rule admits builds from the [original policy merge](https://github.com/wgross19/aio-fleet/commit/b3e9209eefeb1d1d906fc319164bae8829e6bd7c) at 2026-12-30 07:28:01 UTC until 2027-03-30 07:28:01 UTC (exclusive). The 90-day limit applies to new qualification and first transfer. Keep the original rule and traces for recovery of already bound evidence. Schema 3 uses protected publication review without separate key enrollment or a detached replay signature.
2. **Recheck the reservation.** Require the same pristine ledger and GBrain main, no writer, no image, only the original source record and no verified operations. Do not retire, rebind or rewrite the reservation. Stop on any change. After separate build authorization, use a new first-attempt protected build on the current protected Fleet main. Run `52589342681`, its controller and old worksheets cannot qualify. Collect the fresh packet and verify its candidate bytes. Never reuse old measurements even if a digest repeats. A new controller before first transfer requires a new build.
3. **Run both trials.** Use the offline matrix below and a separate monitored supplemental run on disposable Linux AMD64 workers. Keep the same exact candidate, harness and controller for both. Never run the rehearsal workflow unmodified because it pins the old image. Record distinct first-attempt run IDs after the protected build. Verify the run identities, source, controller, image configuration, ordered layers, raw monitor records, removal of workers and storage, and all application outcomes independently.
4. **Collect and review.** Follow the record contract below. Fleet validates the records and timing. A digest alone cannot authenticate the operator or prove a run took place. Before approving `registry-publish`, check the original artifacts, actual jobs, independent monitoring and private results against the exact report and preflight digest. Stop if these cannot be verified. Publication approval does not authorize deployment to an installation.

## Native-calibrated compatibility only

1. Use native Docker Manager for an unversioned form or a schema 2 form marked `native`. Use a separately approved disposable nonproduction Unraid installation. A form marked `dind_compat` is limited to GBrain Linux AMD64. No dispatch input selects a procedure.
2. Review the exact signed source, public XML, saved inventory, image defaults, command, startup privileges, storage and anonymous volumes, ports, UI and updater dependencies. Record a digest of that review as `interface`. A difference requires new native calibration. The [version 1 profile](../infra/dind-compat/v1/) pins the .893 interface and its predecessors. Preserve the approved profile and reference for historical verification. Introduce a new profile and reviewed verifier for different pins.
3. Establish a full native trace on a dedicated nonproduction Unraid lab or verify a previously retained trace of that exact interface. Capture both saves, decoded attributes, effective arguments, inspected engine settings and runtime observations for the fresh and every saved case. Compare like-for-like synthetic cases, including network modes. The [checker](../infra/dind-compat/v1/check.py) normalizes generated identities, bind prefixes and disposable secrets after equality checks. The [collector](../infra/dind-compat/v1/collect.py) projects the verified phase and schema sequence. Keep the native records privately. Never manufacture a native baseline from the nested run, a helper version, total counts or a release note. Hold if any part is missing.
4. Require a distinct native verifier and replay verifier. The native verifier signs canonical JSON under `aio-fleet-docker-manager-reference-v1`. Use the existing Fleet SSH verification format with the `fleet-qualification` principal and separately reviewed Ed25519 public keys. Keep private keys outside the packet and runner. The document fields are `app`, `source`, `version`, `platform`, `harness` (the first value of `docker_manager.profile()`), `interface`, `engine`, `measured_at`, `expires` and `cases`. Use absolute timestamps with offsets, at most 90 days apart. Each case from 00 through 12 has five sha256-prefixed digests named `xml`, `fields`, `argv`, `engine` and `runtime`.
5. A **separate protected Fleet PR** must review the reference, keys and policy before a new build. Keep the exact public, sanitized envelope containing only `document` and `signature` in `infra/dind-compat/references/<file-sha256-hex>.json`. Key the approval by the exact signed application source. The value is the tuple of prefixed file digest, native public key and independent replay public key. An explicit `"native"` entry instead selects versioned native evidence. Preserve old entries. A selected compatibility rule with missing, expired or changed evidence holds the release. Never use schema 2 to repurpose the .893 reservation or an earlier form.

## Prepare the isolated trial

Work from a trusted Fleet checkout on the controller revision. Keep the selected reservation and reviewed candidate bytes in private custody. Use Python 3.11 or later with assertions enabled. No customer XML, production daemon, external credentials, secrets, user data, mounted host socket or shared inference service belongs in this experiment.

- In an offline input directory place the exact public [Unraid 7.4.1 helper](https://github.com/unraid/webgui/blob/7.4.1/emhttp/plugins/dynamix.docker.manager/include/Helpers.php) and [update source](https://github.com/unraid/webgui/blob/7.4.1/emhttp/plugins/dynamix.docker.manager/include/CreateDocker.php) as `Helpers.php` and `CreateDocker.php`. Check their digests against [prepare.py](../infra/dind-compat/v1/prepare.py). Only the pinned helper slice executes.
- Supply `00.xml` from the signed GBrain source and `01.xml` through `12.xml` from `wgross19/awesome-unraid` at the revisions in [matrix.json](../infra/dind-compat/v1/matrix.json). All use the public path `gbrain-aio.xml`. Validate the source and generated fixture hashes. Stop on drift.
- Use a new single-use Linux AMD64 Docker-in-Docker lab with no network uplink or host shares. Require a private PID namespace, a local Unix-only daemon with a PID file, no existing containers, writable private `/home`, Python 3, Docker CLI, Bash, awk, coreutils and xargs. Preload the exact PHP image from [matrix.sh](../infra/dind-compat/v1/matrix.sh), the two pinned predecessor references from [lifecycle.sh](../infra/dind-compat/v1/lifecycle.sh) and the candidate from the verified OCI packet. Compare the config digest, source labels and ordered diff IDs independently. Do not pull a moving tag.
- Set `SESSION` to `dm` followed by 16 random lowercase hex digits, `CONFIG` to the full prefixed configuration digest and `DAEMON` to the independently verified nested daemon UUID. Use an absolute new private directory. Run the first command inside the prepared lab from the trusted Fleet root.

```sh
python3 -IB infra/dind-compat/v1/prepare.py "$INPUTS" "/home/$SESSION" "$CONFIG" "$DAEMON"
```

Verify the generated manifest against an independently prepared copy. The controller must continuously monitor memory, restart counts, daemon ownership, capacity and workload. Have the independent monitor atomically refresh `/home/$SESSION/hb` with Unix seconds at least every two seconds while healthy. Require an outer timeout and terminate the disposable lab on monitoring loss. The local guard also refuses a stale heartbeat, a mismatched socket, a busy daemon or a stop marker. Never bypass these checks or reuse a trial directory.

```sh
cd "/home/$SESSION"
bash run.sh
```

PHP runs unprivileged and disconnected, without a Docker socket. The trusted Python checker compares both bridge and disconnected arguments before emitting NUL-delimited disconnected launch plans. The runner tests eight mutations per case. It checks 13 create/inspect operations and 38 actual starts, including four manual schema 343 predecessors, eight schema 362 predecessors and 26 candidate starts. Only the empty seed gets a storage selector in cases 04–07. Candidate launches preserve the historical omissions. The synthetic loopback responder cannot verify real model behavior.

Unraid writes the current second to `DateInstalled` on each save. Check the timestamp against the save interval and require a single plain decimal element directly under `Container`. For the XML trace only, replace its value with `@save-time@` before hashing. Keep the original saved XML for reload, field checks and command generation. Use the same procedure for native calibration and isolated replay. A changed harness digest requires a new protected review and matching expectations.

Retain only reviewed, sanitized `observations.json` and independent monitoring evidence. Destroy the entire disposable daemon and private storage after verifying cleanup. Raw XML, command arguments, logs, client state and inspect output may contain generated credentials. A failure or interruption invalidates the run.

## Complete a selected DinD packet

On a separately authorized isolated runner, test live bridge reachability and port collision refusal, nondefault ownership, and clean shutdown with an open transaction. Use the same candidate and a private nested network with no host publication. Keep three independent evidence digests under `supplement`. Check actual volumes, persistence, successful scoped MCP edits, denied operations, TLS, disabled automation, read-only sessions, clean shutdown and representative concurrent workload. Observe every required check independently. Keep all application provider, interrupted migration and cold rollback tests. The disconnected runner alone cannot supply these outcomes.

### Schema 3 record contract

Use the fresh packet's `evidence` digest as `build` at collection time. Retain independent raw evidence privately. In the private records directory prepare the following files.

- `matrix.json` and `supplement.json` each contain only `controller` (the Fleet commit), `build`, `run` (positive integer GitHub run ID) and `attempt` (integer 1). Check both actual jobs against the build during review. The runs must be distinct and newer than the build.
- `matrix.telemetry` and `supplement.telemetry` each contain one sample per line with four space-separated integers. Record Unix seconds, free disk KiB, available memory KiB and worker memory bytes. Monitor from before the first launch through cleanup. Hold on gaps above five seconds, low resources, OOM, restart, unexpected workload or isolation failure. Keep the monitor running independently of the candidate.
- `bridge.json`, `custom_owner.json` and `transaction.json` are separate observations emitted during the new supplemental run. Use the exact field names and outcome checks in [validate_results](../src/aio_fleet/dind_policy.py). Each includes `test` matching the basename, `image` matching the configuration digest, `session_hash` as 64 lowercase SHA-256 hex digits for the common disposable session, `build` and the supplemental `run`. Collect readiness and shutdown milliseconds in fresh, restart, recreation order. Observe 18 reads over six three-client rounds on private loopback port 43100, an active transaction, read-only cluster control, committed and pending sentinels, and document ownership 1317/1428 with service 99/100. Keep the original raw files. The importer hashes canonical JSON for each record and the raw bytes for each monitor.
- Retain separate receipts for real provider tests (live, delayed, unavailable, wrong width and retrieval) and restored multi-source checks (writers, scoped MCP and data integrity). Record actual outcomes in `models`, `restoration` and `checks`. Include independent stateful, workload, upgrade and rollback evidence for the same candidate. Keep every receipt distinct. Neither fixtures nor prior test results replace these measurements.

From Fleet's root with `PYTHONPATH=src`, import observations into a new private file. The operator must compare the results to the protected form and inspect the approved expectations, including the native trace for schema 2 only. Only the observation values are imported. Fill the remaining checks and platform results on a copy named `reviewed.json`. Leave the receipt blank. Only schema 2 has a signature field. Leave it blank when generating the payload.

```sh
python -P -m aio_fleet.docker_manager "$PACKET/form.json" "$PACKET/partial.json" --observations "$PACKET/observations.json"
# Schema 3 only. Use the resulting copy to complete the remaining fields.
python -P -m aio_fleet.docker_manager "$PACKET/partial.json" "$PACKET/observed.json" --records "$PACKET/records"
# Both modes. Review and complete a separate reviewed.json first.
python -P -m aio_fleet.docker_manager "$PACKET/reviewed.json" "$PACKET/payload" --payload
```

For schema 3, compare the complete canonical payload with the measurements. Put the printed digest into `docker_man.receipt`. The digest includes the purpose `aio-fleet-dind-reviewed-v1` and all report fields except the receipt itself. Adding a `signature` or `verifier` field invalidates this form. A new digest cannot replace protected review. A changed report requires a new preflight and review.

For schema 2 compatibility, have the independent replay verifier review and sign the canonical payload under `aio-fleet-docker-manager-replay-v1`. Put the printed digest and detached SSH signature into `docker_man.receipt` and `docker_man.signature`. Both fields are excluded from that payload.

Fleet binds both formats to the build and source digests, reservation, controller, first attempt, prior images and per-case measurements. It checks layer order against the retained config and carries the records through preflight, publication and offline rollback. Preserve the 48,000-byte dispatch limit, 72-hour measurement window, artifact expiry and protected publication review. Keep the native-only historical proof path intact.
