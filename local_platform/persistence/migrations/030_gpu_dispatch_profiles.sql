-- NULL retains the behavior of existing installations until the first
-- profile-aware pool sizing. An empty array allows no GPU profiles.
ALTER TABLE sim_platform.execution_pools ADD COLUMN gpu_profile_digests text[]
    CHECK (gpu_profile_digests IS NULL OR
           (id = 'gpu' AND array_position(gpu_profile_digests, NULL) IS NULL));
