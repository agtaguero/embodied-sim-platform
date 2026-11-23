-- Earlier observations retain their audit value. A fresh live observation is required for a new grant.
ALTER TABLE observed_pods ADD COLUMN eligible_until timestamptz;
ALTER TABLE observed_pods ADD COLUMN currently_eligible boolean NOT NULL DEFAULT false;
