# Only the shared native runtime and the reviewed policy inputs are staged.
FROM native-runtime AS octo-candidate
# Orbax reads the checkpoint owner's name via etils before restoring any tensors.
USER root
RUN --network=none getent group 1000 >/dev/null || groupadd -g 1000 simworker
RUN --network=none getent passwd 1000 >/dev/null || useradd -N -M -l -u 1000 -g 1000 -d /tmp -s /bin/false simworker
USER 1000:1000
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HOME=/tmp XDG_CACHE_HOME=/tmp/cache MPLCONFIGDIR=/tmp/mpl
ENV HF_HOME=/tmp/hf HF_HUB_CACHE=/tmp/hub XLA_PYTHON_CLIENT_PREALLOCATE=false
RUN --network=none --mount=type=tmpfs,target=/tmp \
    python -B -c 'from pathlib import Path; from local_platform.simpler_execution.preflight import inspect_interpreter; root = Path.cwd(); inspect_interpreter(root, "policy-octo", (root / ".runtimes/sources/policy-octo-source",))' \
 && /app/.runtimes/envs/policy-octo/bin/python -I -B config/kubernetes/images/native_octo.py
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.revision="${SOURCE_COMMIT}"
ENTRYPOINT ["python","-m","local_platform.cluster_pod"]
