# context-flow HTTP server image.
#
# Serves the read/index API (query nodes, list sessions, index old sessions). It reads
# the host's Claude Code transcripts (mounted read-only at /transcripts) and writes the
# node database to a volume at /data. Real-time capture via the Stop hook stays on the
# host — Claude Code invokes that hook directly and cannot run inside this container.

FROM python:3.12-slim

WORKDIR /app

# Install dependencies first for better layer caching.
COPY pyproject.toml README.md ./
COPY context_flow ./context_flow
RUN pip install --no-cache-dir .

# Container-internal locations (overridable via compose / env).
ENV CONTEXT_FLOW_HOME=/data \
    CONTEXT_FLOW_DB=/data/graph.db \
    CONTEXT_FLOW_PROJECTS_DIR=/transcripts \
    CONTEXT_FLOW_HOST=0.0.0.0 \
    CONTEXT_FLOW_PORT=8765

EXPOSE 8765
CMD ["python", "-m", "context_flow.entrypoints.http_api"]
