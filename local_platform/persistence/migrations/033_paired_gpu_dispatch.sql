-- Price the two replicas of a dedicated one-card Pod as one physical device.
-- Keep the exclusive, CPU-peer and pre-profile accounting from migration 027.
CREATE OR REPLACE FUNCTION sim_platform.execution_pool_slots(spec text) RETURNS integer
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT CASE WHEN paired AND total > peer AND peer > 0 THEN 1
                ELSE greatest(1, (total > peer)::integer + (peer > 0)::integer) END
    FROM (SELECT coalesce((s #>> '{requirements,gpu_memory_mib}')::bigint,0) AS total,
                 coalesce((s #>> '{profile_snapshot,topology,policy_resources,gpu_memory_mib}')::bigint,
                          (s #>> '{profile_snapshot,topology,simulator_resources,gpu_memory_mib}')::bigint,0) AS peer,
                 s #>> '{profile_snapshot,schema}' = 'sim-platform-profile.v2'
                 AND s #>> '{profile_snapshot,gpu_class,sharing}' = 'paired-time-slicing'
                 AND s #>> '{profile_snapshot,gpu_class,resource_name}' = 'nvidia.com/gpu.shared' AS paired
          FROM (SELECT spec::jsonb AS s) document) quantities
$$;
