"""Run the registered Simpler evaluator on the GPU assigned to the simulator."""

from local_platform.cluster_execution.pod import child_environment as pod_environment
from local_platform.execution_capacity.gpu import child_environment
from local_platform.libero_execution.paired import Simulator, main
from local_platform.native.environment import allowed_environment
from local_platform.native.runtime_tools import native_tools
from .preflight import inspect_matching_simulator


class SimplerSimulator(Simulator):
    runtime = "simpler"

    def attest(self):
        evidence = super().attest()
        self.gpu = evidence["cuda_visible_uuids"][0]
        return evidence

    def inspect(self):
        return inspect_matching_simulator(self.project, self.project)

    def worker_environment(self, ffmpeg):
        if native_tools(self.project, self.runtime)["ffmpeg"] != ffmpeg:
            raise ValueError("Simpler recorder differs from its frozen runtime")
        slots = self.topology["simulator_resources"]["cpu_slots"]
        env = child_environment(self.gpu, allowed_environment(), cpu_slots=slots)
        env.update(HOME="/tmp", XDG_CACHE_HOME="/tmp/cache", PYTHONPATH=str(self.project))
        return pod_environment(env)


if __name__ == "__main__":
    main(SimplerSimulator)
