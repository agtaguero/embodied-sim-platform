-- Count one whole GPU Pod when each allowed profile fits by itself but
-- concurrent Pods would exceed the budget. Existing pools keep slot pricing.
ALTER TABLE sim_platform.execution_pools ADD COLUMN serial_gpu boolean NOT NULL DEFAULT false
    CHECK (NOT serial_gpu OR
           (id = 'gpu' AND active_capacity = 1 AND coalesce(cardinality(gpu_profile_digests), 0) > 0));
