"""ROBOCASA renderer checks using the shared fixed software EGL binding."""
from .software_egl import ENVIRONMENT as ENVIRONMENT, identity as identity, configure as configure


def inspect_current(env, device):
    from OpenGL import GL
    context = env.sim._render_context_offscreen
    if context is None:
        raise ValueError("RoboCasa software rendering context is unavailable")
    context.gl_ctx.make_current()
    result = dict(device)
    result["native_pending_gl_error_before_query"] = int(GL.glGetError())
    for name, enum in (("renderer", GL.GL_RENDERER), ("vendor", GL.GL_VENDOR), ("version", GL.GL_VERSION)):
        value = GL.glGetString(enum)
        if not value:
            raise ValueError("Actual RoboCasa renderer identity is unavailable")
        result[name] = value.decode("ascii")
    if "llvmpipe" not in result["renderer"].lower() or result["vendor"] != "Mesa":
        raise ValueError("Actual RoboCasa renderer is not the pinned Mesa llvmpipe binding")
    if int(GL.glGetError()) != 0:
        raise ValueError("RoboCasa renderer identity query failed")
    result["physics"] = "MuJoCo CPU"
    result["rendering"] = "Mesa llvmpipe software"
    return result
