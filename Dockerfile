FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=45610 \
    WEBUI_HOST=0.0.0.0 \
    WEBUI_PORT=45611

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /data

EXPOSE 45610 45611

VOLUME ["/data"]

CMD ["python", "-m", "app.main"]
