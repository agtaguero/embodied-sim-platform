-- The global CPU/GPU pool caps and the digest allowlist still apply. A queued
-- request cannot reserve a slot belonging to a different physical GPU mode.
-- Older sizing snapshots only know the aggregate whole-device limit.
ALTER TABLE sim_platform.execution_pools
    ADD COLUMN exclusive_gpu_capacity integer,
    ADD COLUMN paired_gpu_capacity integer,
    ADD CONSTRAINT dedicated_gpu_capacity CHECK (
        (exclusive_gpu_capacity IS NULL AND paired_gpu_capacity IS NULL)
        OR (id = 'gpu' AND exclusive_gpu_capacity IS NOT NULL AND exclusive_gpu_capacity >= 0
                      AND paired_gpu_capacity IS NOT NULL AND paired_gpu_capacity >= 0)
    );
