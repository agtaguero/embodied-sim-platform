"""Match registration metadata without loading proofs or granting admission."""


def registered_profile(configuration, model):
    key = model.get("cluster_profile_id")
    if model.get("status") != "READY" or not isinstance(key, str) or not key:
        return None
    profile = configuration.profiles.get(key)
    if (profile is None or model.get("cluster_profile_sha256") != profile.sha256
            or model.get("cluster_image_digest") != profile.image):
        return None
    return profile
