"""``python -m local_platform.cluster_pod``: run one fenced Kubernetes attempt."""
from local_platform.cluster_execution.worker import main
from local_platform.cluster_pod.handlers import HANDLERS, run_handler

if __name__ == "__main__":
    from local_platform.libero_execution.paired import SimulatorClient

    raise SystemExit(main(HANDLERS, run_handler, simulator_factory=SimulatorClient))
