"""Capture choices shared by the API and the isolated native worker."""


def capture_mode(value):
    """Legacy boolean requests keep their preview-only meaning."""
    capture = value.get("capture", True)
    if type(capture) is not bool:
        raise ValueError("Capture must be a frozen boolean option")
    mode = value.get("capture_mode")
    if mode is None:
        return "preview" if capture else "none"
    if not isinstance(mode, str) or mode not in {"none", "preview", "video"}:
        raise ValueError("Capture mode must be none, preview, or video")
    if "capture" in value and capture != (mode != "none"):
        raise ValueError("Capture boolean and capture mode disagree")
    return mode
