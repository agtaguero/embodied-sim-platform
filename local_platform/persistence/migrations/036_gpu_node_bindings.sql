-- Calibration selects whole nodes per profile after deducting the operator reserves.
-- NULL preserves legacy pool and in-flight attempt semantics until re-calibration.
ALTER TABLE sim_platform.execution_pools ADD COLUMN gpu_node_bindings jsonb
    CHECK (gpu_node_bindings IS NULL OR (id = 'gpu' AND jsonb_typeof(gpu_node_bindings) = 'object'));

-- A later sizing update must never expand a prepared attempt's eligible set.
ALTER TABLE sim_platform.task_attempts ADD COLUMN gpu_node_bindings jsonb
    CHECK (gpu_node_bindings IS NULL OR
           (jsonb_typeof(gpu_node_bindings) = 'object' AND gpu_node_bindings <> '{}'::jsonb));
