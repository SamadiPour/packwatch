# Build from the repository root: docker build -f deploy/docker/Dockerfile -t packwatch .
FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-deps --wheel-dir /wheels .

FROM python:3.13-slim
RUN useradd --system --create-home --home-dir /data packwatch \
 && apt-get update && apt-get install -y --no-install-recommends bluez dbus && rm -rf /var/lib/apt/lists/*
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl bleak pyserial && rm -rf /wheels
ENV PACKWATCH_DATA=/data
VOLUME /data
EXPOSE 8080 1883
USER packwatch
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)" || exit 1
ENTRYPOINT ["packwatch"]
CMD ["-c", "/data/packwatch.toml", "run"]
