-- An old nonterminal row has no complete observation history. Leave it
-- unknown so the controller waits for explicit exit evidence on upgrade.
ALTER TABLE sim_platform.remote_pods
    ADD COLUMN requires_exit integer CHECK (requires_exit IN (0, 1));
