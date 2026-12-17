# Assess an upstream runtime

Use this before promising an AIO image or changing an existing integration. For a feasibility request, the deliverable can be a [runtime brief](../assets/runtime-brief.md) with a bounded experiment. Creating a public repo is a separate action.

## 1. Establish the exact product

Find the upstream project's canonical repository, installation docs, tags, release notes, Dockerfiles, Compose or Helm definitions, build lockfiles, configuration schema, migration code and support policy. Inspect a specific stable release. Record links at the reviewed commit and distinguish upstream claims from measurements. Check packaging and redistribution terms for code, images, icons, bundled models and data. Flag uncertainty for owner review.

- Resolve the actual stable product line. Distinguish a repository rename, fork, beta, rolling build and stable API change. Verify the upstream tag against its peeled commit. Capture the source archive checksum or image index and CPU-specific manifests. A mutable tag or repository name alone cannot reproduce a build.
- Trace the minimum supported runtime, database major, CPU instructions, native extensions, GPU dependencies and libc. Inspect each build, service and auxiliary image. Cross-building one stage cannot establish that every dependency runs on another CPU.
- Identify the upstream upgrade ladder. Document breaking settings, mandatory intermediate versions, schema rewrites, credential changes, provider deprecations and data conversion tools.

## 2. Trace the running system

Start with a real user operation. Follow it from the WebUI, API or client through authentication, request handling, background workers and storage. For every Compose service or process fill this table. Omit optional services only after demonstrating the resulting feature set.

| Dependency | Record | Evidence to obtain |
| --- | --- | --- |
| Primary process | Entrypoint, arguments, user, working directory, PID behavior, health and readiness | Bounded boot, authenticated operation, graceful stop and restart |
| Worker, queue or cache | Job ordering, delivery semantics, concurrency, persistent queues, shutdown and replay | Enqueue a job, stop mid-work, recover and verify the durable result |
| Database or index | Storage format, major version, migration owner, extension support, locks and consistency boundaries | Seed previous data, migrate a copy, interrupt, restore into empty storage and read it |
| Network dependency | Internal listener vs user port, TLS, DNS, provider URL, proxy assumptions and failure policy | Check unreachable, expired and invalid settings without logging credentials |
| Credentials | Required, optional or generated, precedence, file ownership, rotation and recovery | Leave values absent, supply explicit values, recreate and confirm old identities survive |
| Large files or models | Download source, checksum, cache, required space and network cost | Measure cold and warm startup, disconnected restart and constrained storage |

Map internal addresses carefully. A Compose service name can disappear inside one container. Loopback addresses the container itself. A model server on another host needs a real reachable endpoint. Keep internal databases and management endpoints private. Identify any upstream need for privileged mode, the Docker socket, device access or a shared writable host tree. Challenge the dependency before exposing it.

## 3. Decide the package shape

- **Existing upstream image plus wrapper** works when the architecture, base, licensing, filesystem, service command and upgrade path are compatible. Inspect inherited `USER`, `ENTRYPOINT`, `CMD`, volumes and health checks. Preserve the upstream initialization obligations.
- **Reproducible source build** fits an unsuitable image or a project shipping only source. Pin the source, lock dependencies, verify native builds and document patch ownership. Keep the runtime free of build credentials.
- **One AIO with optional integrations** fits services with a common lifecycle and coherent backup. Use upstream configuration where possible. Add wrappers only for a demonstrated gap such as safe bootstrapping, state discovery or translating an old setting.
- **Several packages or external services** can fit genuinely independent deployment, separate GPU scheduling, clustering or incompatible upgrades. A new component requires its own image identity, supported platforms, checks and publishing policy. Explain what a new user would need outside the container.
- **Hold** if a mandatory dependency cannot be distributed, isolated, upgraded or restored safely. Give a specific test or design change that would resolve the concern. Do not claim an untested platform.

For AI apps inspect the upstream provider registry and current configuration precedence. Test a supported native local endpoint with synthetic input, and a failure when the endpoint or model is missing. Check token requirements, URL paths, output dimensions, indexing compatibility, background workers and spend. Avoid a paid or remote fallback without approval. Preserve legacy provider, source and vector identities on existing datasets. A successful HTTP health check cannot establish retrieval quality.

## 4. Run the smallest useful proof

Use an isolated environment with no customer data or publisher credentials. Keep services unexposed or on loopback. Pin the candidate and use explicit test volumes. Do not connect a build to a production database, Docker socket or host network merely to make it pass.

1. Measure cold start through a useful request, check error handling and confirm the process user and service readiness. Repeat with a nondefault host port.
2. Create a recognizable synthetic record. Restart, recreate from the same mappings, authenticate again and read it. Add another record. Change a setting and verify that the intended source of truth wins.
3. For a stateful app, restore a consistent backup to a new target. If joining an existing channel, test the prior public images with isolated copies and a deliberate interruption. Preserve the original.
4. Record CPU model and architecture, memory limit and observed peak, disk growth, startup time, concurrent operations, throughput or latency and failures. Test a representative workload and any constrained case separately. Distinguish a measured peak from a minimum requirement.
5. Report observations, gaps and the cheapest next proof. A first boot can justify starting a wrapper. It cannot justify publication.

Proceed to [new app creation](new-app.md) or [existing app upgrades](xml-and-upgrades.md) according to the request.
