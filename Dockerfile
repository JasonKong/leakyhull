# shop-api: the leakyhull bookstore API.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.22 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
RUN uv sync --locked --no-dev

ARG LEAKYHULL_RELEASE=unknown
ENV LEAKYHULL_RELEASE=$LEAKYHULL_RELEASE

USER nobody
EXPOSE 8080
CMD ["sh", "-c", "python -m shop.migrate && exec uvicorn --factory shop.app:create_app --host 0.0.0.0 --port 8080"]
