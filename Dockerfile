FROM ghcr.io/astral-sh/uv:0.10.12 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-build --no-cache
COPY sidecoo_subnet/ sidecoo_subnet/
COPY benchmarks/ benchmarks/
COPY evidence/ evidence/
COPY scripts/judge_replay.py scripts/judge_replay.py
RUN chmod 755 /app/scripts/judge_replay.py && ln -s /app/scripts/judge_replay.py /usr/local/bin/judge_replay
USER 65534:65534
CMD ["judge_replay"]
