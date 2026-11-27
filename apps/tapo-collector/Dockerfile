# Multiarch upstream manifest pinned; CI selects Linux amd64.
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c AS build
WORKDIR /build
COPY pyproject.toml uv.lock requirements.lock ./
COPY src ./src
# tapo wheel contains the native Rust extension; fail rather than compile at boot.
RUN pip wheel --require-hashes --only-binary=:all: --wheel-dir=/wheels -r requirements.lock && pip wheel --no-deps --wheel-dir=/wheels .

FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c
LABEL org.opencontainers.image.source="https://github.com/gustav2811/home-server"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Africa/Johannesburg COLLECTOR_DATABASE=/data/collector.sqlite3
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels tapo-collector==0.1.0 && rm -rf /wheels && groupadd --gid 10001 collector && useradd --uid 10001 --gid collector --no-create-home collector && mkdir /data && chown collector:collector /data
COPY ops/backup.py /opt/ops/backup.py
USER 10001:10001
WORKDIR /data
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=3 CMD ["collector", "healthcheck"]
ENTRYPOINT ["collector"]
CMD ["run", "--config", "/etc/home-collector/config.json"]
