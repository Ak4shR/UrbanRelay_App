# ---- frontend (live mode: talks to the API on the same origin) ----
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
ENV VITE_MODE=live
RUN npx vite build

# ---- api ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    FRONTEND_DIST=/app/frontend/dist PORT=8000
WORKDIR /app
COPY pyproject.toml README.md ./
COPY urbanrelay ./urbanrelay
RUN pip install . && useradd --create-home --uid 1000 app
COPY --from=web /web/dist ./frontend/dist
COPY reports ./reports
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health')"
CMD ["sh", "-c", "uvicorn urbanrelay.api:app --host 0.0.0.0 --port ${PORT}"]
