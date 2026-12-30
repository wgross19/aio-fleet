# GBrain Docker Manager evidence

The [qualification packet](production.md#qualify-and-transfer) selects the procedure. **The compatibility profile ships in shadow mode.** The protected [approval table](../src/aio_fleet/docker_manager.py) is empty. This change leaves every existing native challenge and archived native report in its original format. Never add a mode to an existing report. A shadow run cannot authorize release.

## Select and calibrate

1. Use native Docker Manager for an unversioned form or a schema 2 form marked `native`. Use a separately approved disposable nonproduction Unraid installation. A form marked `dind_compat` is limited to GBrain Linux AMD64. No dispatch input selects a procedure.
2. Review the exact signed source, public XML, saved inventory, image defaults, command, startup privileges, storage and anonymous volumes, ports, UI and updater dependencies. Record a digest of that review as `interface`. A difference requires new native calibration. The [version 1 profile](../infra/dind-compat/v1/) pins the .893 interface and its predecessors. Preserve the approved profile and reference for historical verification. Introduce a new profile and reviewed verifier for different pins.
3. Establish a full native trace on a dedicated nonproduction Unraid lab or verify a previously retained trace of that exact interface. Capture both saves, decoded attributes, effective arguments, inspected engine settings and runtime observations for the fresh and every saved case. Compare like-for-like synthetic cases, including network modes. The [checker](../infra/dind-compat/v1/check.py) normalizes generated identities, bind prefixes and disposable secrets after equality checks. The [collector](../infra/dind-compat/v1/collect.py) projects the verified phase and schema sequence. Keep the native records privately. Never manufacture a native baseline from the nested run, a helper version, total counts or a release note. Hold if any part is missing.
4. Require a distinct native verifier and replay verifier. The native verifier signs canonical JSON under `aio-fleet-docker-manager-reference-v1`. Use the existing Fleet SSH verification format with the `fleet-qualification` principal and separately reviewed Ed25519 public keys. Keep private keys outside the packet and runner. The document fields are `app`, `source`, `version`, `platform`, `harness` (the first value of `docker_manager.profile()`), `interface`, `engine`, `measured_at`, `expires` and `cases`. Use absolute timestamps with offsets, at most 90 days apart. Each case from 00 through 12 has five sha256-prefixed digests named `xml`, `fields`, `argv`, `engine` and `runtime`.
5. A **separate protected Fleet PR** must review the reference, keys and policy before a new build. Keep the exact public, sanitized envelope containing only `document` and `signature` in `infra/dind-compat/references/<file-sha256-hex>.json`. Key the approval by the exact signed application source. The value is the tuple of prefixed file digest, native public key and independent replay public key. An explicit `"native"` entry instead selects versioned native evidence. Preserve old entries. A selected compatibility rule with missing, expired or changed evidence holds the release. Never repurpose the current reservation or older form.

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

Unraid writes the current second to `DateInstalled` on each save. Check the timestamp against the save interval and require a single plain decimal element directly under `Container`. For the XML trace only, replace its value with `@save-time@` before hashing. Keep the original saved XML for reload, field checks and command generation. Use the same procedure for native calibration and isolated replay. A changed harness digest requires a new reference.

Retain only reviewed, sanitized `observations.json` and independent monitoring evidence. Destroy the entire disposable daemon and private storage after verifying cleanup. Raw XML, command arguments, logs, client state and inspect output may contain generated credentials. A failure or interruption invalidates the run.

## Complete a selected compatibility packet

On a separately authorized isolated runner, test live bridge reachability and port collision refusal, nondefault ownership, and clean shutdown with an open transaction. Use the same candidate and a private nested network with no host publication. Keep three independent evidence digests under `supplement`. Check actual volumes, persistence, successful scoped MCP edits, denied operations, TLS, disabled automation, read-only sessions, clean shutdown and representative concurrent workload. Observe every required check independently. Keep all application provider, interrupted migration and cold rollback tests. The disconnected runner alone cannot supply these outcomes.

From Fleet's root with `PYTHONPATH=src`, import observations into a new private file. The operator must compare the results to the protected form and inspect the native trace. Only the observation values are imported. Fill the remaining checks and platform results on a copy named `reviewed.json`. Keep the receipt and signature blank until the independent signing step.

```sh
python -P -m aio_fleet.docker_manager "$PACKET/form.json" "$PACKET/partial.json" --observations "$PACKET/observations.json"
python -P -m aio_fleet.docker_manager "$PACKET/reviewed.json" "$PACKET/payload" --payload
```

Have the independent replay verifier review the complete canonical payload and sign those exact bytes under `aio-fleet-docker-manager-replay-v1`. Put the printed payload digest and detached SSH signature into `docker_man.receipt` and `docker_man.signature`. The tool cannot sign or approve anything. The signed payload binds the entire report except those two fields, including the build and source digests, reservation, controller, first attempt, prior images and per-case measurements. Fleet checks layer order against the retained config and carries the compact signed records in the existing proof through preflight, publication and offline rollback. Preserve the 48,000-byte dispatch limit, 72-hour window starting with the first launch, artifact expiry and protected publication review. Keep the native-only historical proof path intact.
