# One container: the React dashboard is built, then FastAPI serves it together with the API.
# Works on Render (Docker runtime) and any other Docker host. Runs in demo mode with recorded
# BoC data (REPLAY) and the Jinius stub unless real credentials are set as environment variables.

FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.14-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    GUARD_HOST=0.0.0.0 GUARD_MODE=demo
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt tzdata
COPY guard/ guard/
COPY data/ data/
COPY --from=web /web/dist web/dist
# Render passes PORT; 8000 elsewhere.
EXPOSE 8000
CMD ["python", "-m", "guard.server"]
