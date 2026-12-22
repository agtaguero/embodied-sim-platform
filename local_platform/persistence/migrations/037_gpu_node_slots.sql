-- A calibrated profile may fit several nodes. Pool-wide credits alone
-- cannot protect per-node CPU, memory, scratch or Pod reservations.
-- Keep active attempts and their frozen identity sets intact. A pool
-- with bindings but no per-node budget must be sized again before use.
ALTER TABLE sim_platform.execution_pools ADD COLUMN gpu_node_slots jsonb
    CHECK (gpu_node_slots IS NULL OR
           (id = 'gpu' AND gpu_node_bindings IS NOT NULL AND jsonb_typeof(gpu_node_slots) = 'object'));
