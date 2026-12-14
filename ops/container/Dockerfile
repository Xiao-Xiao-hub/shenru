FROM openeuler/python:3.13.4-oe2403sp4@sha256:07dbd704151f29ffe7aef09772f7d974e94d5aad1572a015d7809a680db3000d AS base
WORKDIR /app
RUN dnf -y --disablerepo='*' --enablerepo=OS --setopt=install_weak_deps=False install mesa-libGL libSM libXrender glib2 libgomp && dnf clean all
ADD --checksum=sha256:2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf /opt/fonts/form.otf
ADD --checksum=sha256:6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2 https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/LICENSE /opt/fonts/LICENSE
ENV SHENRU_FORM_FONT=/opt/fonts/form.otf SHENRU_EMBED_CACHE=/models SHENRU_EMBED_OFFLINE=1 HF_HUB_OFFLINE=1 \
    PYTHONPATH=/app PYTHONUTF8=1 PYTHONUNBUFFERED=1
FROM base AS build
RUN python -m pip install --no-cache-dir uv==0.13.7
COPY pyproject.toml uv.lock ./
COPY data/seed/ data/seed/
COPY shenru/ shenru/
RUN uv sync --locked --no-editable --extra dev --extra nexent --extra ocr --extra embed --python "$(command -v python)"
ENV PATH="/app/.venv/bin:${PATH}"
COPY eval/*.py eval/
COPY data/raw/ data/raw/
RUN test -s data/raw/penalties/manifest.jsonl && test -s data/raw/reports/manifest.jsonl && \
    mkdir -p /state && python -m shenru.build --db /state/shenru.db && python -m shenru.demo --db /state/shenru.db
FROM base
COPY --from=build /app /app
COPY --from=build /state /state
COPY tests/ tests/
COPY data/eval/ data/eval/
COPY eval/e2_dev_ids.txt eval/
COPY ops/nexent/*.py ops/nexent/
COPY nexent/prompts/shenru-main.md nexent/prompts/
COPY ops/container/*.py ops/container/
RUN mkdir -p eval/results data/jobs
ARG SOURCE_REVISION
ENV SHENRU_SOURCE_REVISION=$SOURCE_REVISION PATH="/app/.venv/bin:${PATH}" PYTHONHASHSEED=0 \
    SHENRU_EMBED_MODEL_PATH=/models/models--Qdrant--bge-small-zh-v1.5/snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59
EXPOSE 8900 8901 8902 8903
CMD ["python", "-m", "shenru.mcp.server", "--db", "/state/shenru.db", "--host", "0.0.0.0", "--base-port", "8901", "--materials", "data/jobs", "--viewer-base", "http://127.0.0.1:8900"]
