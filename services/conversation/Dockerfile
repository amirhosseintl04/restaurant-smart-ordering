FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY . .
RUN uv sync --locked --no-dev --package conversation-service
RUN useradd --system --uid 10001 app
USER app
WORKDIR /app/services/conversation
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn conversation_service.api.app:app --host 0.0.0.0 --port 8000"]
