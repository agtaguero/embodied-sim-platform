"""World-frame translational commands for the verified Panda push runtime."""
from PIL import Image


class KeyboardController:
    def __init__(self, runtime):
        self.runtime = runtime
        mj = runtime.mj
        if runtime.model.ncam:
            self.camera = 0
        else:
            # Match the sampler's overview camera when the saved model has no camera.
            self.camera = mj.MjvCamera()
            mj.mjv_defaultCamera(self.camera)
            self.camera.lookat[:] = [.35, 0., .2]
            self.camera.distance, self.camera.azimuth, self.camera.elevation = 1.8, 135., -30.
        self.renderer = mj.Renderer(runtime.model, height=240, width=320)

    def image(self):
        self.renderer.update_scene(self.runtime.data, camera=self.camera)
        return Image.fromarray(self.renderer.render())

    def advance(self, velocity=None):
        runtime = self.runtime
        np = runtime.np
        q = runtime.data.ctrl[runtime.actuators].copy()
        # Integrate from the last limited servo setpoint. Gravity deflects the
        # measured TCP, and unreachable targets must not accumulate between keys.
        scratch = runtime.scratch
        scratch.qpos[:] = runtime.data.qpos
        scratch.qpos[runtime.qadr] = q
        runtime.mj.mj_kinematics(runtime.model, scratch)
        target = runtime.tcp(scratch)
        joints = q
        if velocity is not None:
            target = target + np.asarray(velocity) * runtime.dt
            reference = runtime.ik(target, q)
            joints = np.clip(q + np.clip(reference-q, -.06, .06), runtime.limits[:, 0], runtime.limits[:, 1])
        # From the first write onward, failure cannot be retried as an input error.
        try:
            runtime._command(joints)
            contact = False
            for _ in range(runtime.p['control_substeps']):
                runtime._step(1)
                contact |= runtime.contacts()['robot_object']
            return target, contact
        except Exception as exc:
            raise RuntimeError('Native control failed after writing the arm command: ' + str(exc)) from exc

    def close(self):
        self.renderer.close()
