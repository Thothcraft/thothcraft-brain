FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates espeak-ng ffmpeg libopus0 libgomp1 tesseract-ocr tesseract-ocr-eng openssh-client \
    && rm -rf /var/lib/apt/lists/*
COPY deploy/edge/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
# Keep openJiuwen's dependency graph separate from the serving API.
RUN python -m venv /opt/jiuwen && /opt/jiuwen/bin/pip install --no-cache-dir openjiuwen==0.1.23.post1
RUN useradd --system --uid 10001 --create-home thothcraft && install -d -o thothcraft -g thothcraft /data
COPY server/ ./server/
COPY aiagent/ ./aiagent/
USER thothcraft
EXPOSE 8000
CMD ["uvicorn", "server.edge:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
