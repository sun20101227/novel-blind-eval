FROM python:3.12-slim
WORKDIR /app
COPY . /app
ENV HOST=0.0.0.0 PORT=8000 STORAGE_BACKEND=drive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SECRETS_FILE=/run/novel-blind-eval-secrets/credentials.json UPDATES_DIR=/opt/novel-blind-eval-releases
RUN useradd --system --uid 10001 novel-blind-eval && mkdir -p /run/novel-blind-eval-secrets /opt/novel-blind-eval-releases && chown -R novel-blind-eval:novel-blind-eval /run/novel-blind-eval-secrets /opt/novel-blind-eval-releases
USER novel-blind-eval
EXPOSE 8000
VOLUME ["/run/novel-blind-eval-secrets", "/opt/novel-blind-eval-releases"]
CMD ["python", "-B", "launcher.py"]
