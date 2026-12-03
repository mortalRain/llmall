FROM docker.io/library/python@sha256:59f6892d5620527923071f2ae8c374f90a9208728b70ff6e72e80d75ae2dc8ff AS wheels
COPY infra/worker-container/requirements-linux-amd64.lock /opt/requirements.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -I -m pip --isolated install --index-url https://pypi.org/simple --disable-pip-version-check --no-cache-dir \
       --require-hashes --only-binary=:all: -r /opt/requirements.lock \
    && /opt/venv/bin/python -I -m pip check

FROM docker.io/library/python@sha256:59f6892d5620527923071f2ae8c374f90a9208728b70ff6e72e80d75ae2dc8ff
ENV MERCHANT_MODEL_MODE=mock LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
COPY --from=wheels /opt/venv /opt/venv
COPY merchant_slice/__init__.py merchant_slice/container_worker.py merchant_slice/worker.py \
     merchant_slice/reasoning.py merchant_slice/question_scope.py merchant_slice/model_provider.py \
     /opt/venv/lib/python3.14/site-packages/merchant_slice/
WORKDIR /opt/worker
USER 65532:65532
ENTRYPOINT ["/opt/venv/bin/python","-I","-B","-u","-m","merchant_slice.container_worker"]
