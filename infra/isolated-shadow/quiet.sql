BEGIN READ ONLY;
SELECT value AS native_schema FROM public.config WHERE key = 'version';
SELECT
 (SELECT count(*) FROM public.persistence_requests
   WHERE state IN ('queued','deferred','running','recovering') OR recovery IS NOT NULL) AS writes,
 (SELECT count(*) FROM public.persistence_effects
   WHERE state IN ('queued','running') OR recovery IS NOT NULL
     OR (state='failed' AND kind IN ('git','embedding') AND NOT (data ? 'settled')
         AND data @> '{"parked":[{"error_code":"withdrawal_mirror_failed"}]}'::jsonb)) AS effects,
 (SELECT count(*) FROM public.persistence_topology_changes
   WHERE state='recovering' OR recovery IS NOT NULL) AS topology,
 (SELECT count(*) FROM public.persistence_worktree_refreshes
   WHERE state NOT IN ('completed','aborted')) AS refreshes,
 (SELECT count(*) FROM public.persistence_worktrees WHERE state <> 'active') AS inactive,
 (SELECT count(*) FROM public.page_projection_jobs) AS projections;
ROLLBACK;
