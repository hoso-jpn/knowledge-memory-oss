# knowledge-memory behind mcpo (MCP -> OpenAPI proxy), installed only from a local wheelhouse.
#
# Build context: a directory that holds `wheelhouse/` (see docs/offline-install.md). Every RUN
# step works without a network, so the image can be built with `docker build --network none`.
# The base image itself must already be present on the build host (`docker pull` or `docker load`).
ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

COPY wheelhouse /tmp/wheelhouse
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-index \
        --find-links /tmp/wheelhouse 'knowledge-memory[mcp]' mcpo \
    && rm -rf /tmp/wheelhouse \
    && useradd --create-home --uid 10001 km \
    && mkdir -p /data/vault /data/state \
    && chown km /data/state

USER km
WORKDIR /home/km
EXPOSE 8000

# km-mcp stays read-only and its vault, index and scope are fixed here, at container start.
# mcpo adds HTTP in front of it: set MCPO_API_KEY and publish the port on localhost only.
ENTRYPOINT ["mcpo", "--host", "0.0.0.0", "--port", "8000", "--"]
CMD ["km-mcp", "--vault", "/data/vault", "--db", "/data/state/index.sqlite3", "--scope", "personal"]
