# 医迹 Docker 镜像（第 11 步，可选；推荐方式仍是 scripts\start.ps1 直接在 Windows 上运行）。
# Ollama 留在宿主机上用 GPU，容器通过 host.docker.internal 访问；OCR 在容器里用 CPU。
FROM python:3.13-slim

# opencv-contrib-python（PaddleX 固定的 4.10.0.84，非 headless 版）需要 libGL / glib
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY app ./app
COPY scripts ./scripts
COPY data/*.csv ./data/

EXPOSE 8443
# 证书由 docker-compose 挂载到 /app/certs（scripts\make_cert.ps1 生成）
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443", \
     "--ssl-keyfile", "certs/key.pem", "--ssl-certfile", "certs/cert.pem"]
