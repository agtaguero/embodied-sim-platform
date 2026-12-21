# The verified native-dependencies prefix ends after copying the sparse sources.
# Only the two editable metadata hooks see the builder packages on PYTHONPATH.
RUN --network=none --mount=type=bind,source=native-materials/backend,target=/opt/openpi-tools,ro \
    --mount=type=tmpfs,target=/tmp \
    /app/.runtimes/python/worker/bin/python3.11 -I -B -m pip --disable-pip-version-check install \
      --no-index --no-cache-dir --no-compile --no-deps --only-binary=:all: --require-hashes \
      --target=/tmp/backend --find-links=/opt/openpi-tools -r /opt/openpi-tools/requirements.txt \
 && PYTHONPATH=/tmp/backend PIP_NO_CACHE_DIR=1 python /opt/native-build/install_native.py --install-sources

FROM native-dependencies AS native-runtime
COPY --chmod=0444 native-materials/platform-root /app/.sim-platform-root
COPY config /app/config
COPY scripts /app/scripts
COPY contracts /app/contracts
COPY docs/validation /app/docs/validation
COPY local_platform /app/local_platform
USER 1000:1000
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HOME=/tmp XDG_CACHE_HOME=/tmp/cache MPLCONFIGDIR=/tmp/mpl
ENV HF_HOME=/tmp/hf HF_HUB_CACHE=/tmp/hub XLA_PYTHON_CLIENT_PREALLOCATE=false NUMBA_CACHE_DIR=/tmp/numba
RUN --network=none python -c 'import local_platform.cluster_pod.handlers' \
 && python /opt/native-build/install_native.py --verify-sources

FROM native-runtime AS openpi-candidate
RUN --network=none --mount=type=tmpfs,target=/tmp \
    /app/.runtimes/envs/policy-pi05/bin/python -I -B config/kubernetes/images/native_openpi.py policy-pi05
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.revision="${SOURCE_COMMIT}"
ENTRYPOINT ["python","-m","local_platform.cluster_pod"]

FROM native-runtime AS openpi-robocasa-candidate
RUN --network=none --mount=type=tmpfs,target=/tmp \
    /app/.runtimes/envs/policy-pi05-robocasa/bin/python -I -B config/kubernetes/images/native_openpi.py policy-pi05-robocasa
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.revision="${SOURCE_COMMIT}"
ENTRYPOINT ["python","-m","local_platform.cluster_pod"]
