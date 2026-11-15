"""LIBERO renderer checks using the shared fixed software EGL binding."""
from .software_egl import ENVIRONMENT as ENVIRONMENT, identity as identity, configure as configure


def inspect_current(env, device):
    from OpenGL import GL
    context = env.sim._render_context_offscreen
    if context is None:
        raise ValueError("LIBERO software rendering context is unavailable")
    context.gl_ctx.make_current()
    result = dict(device)
    for name, enum in (("renderer", GL.GL_RENDERER), ("vendor", GL.GL_VENDOR), ("version", GL.GL_VERSION)):
        value = GL.glGetString(enum)
        if not value:
            raise ValueError("Actual LIBERO renderer identity is unavailable")
        result[name] = value.decode("ascii")
    if "llvmpipe" not in result["renderer"].lower() or result["vendor"] != "Mesa":
        raise ValueError("Actual LIBERO renderer is not the pinned Mesa llvmpipe binding")
    result["physics"] = "MuJoCo CPU"
    result["rendering"] = "Mesa llvmpipe software"
    return result
