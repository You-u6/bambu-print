# 拓竹局域网控制面板
# 基础镜像同时支持 linux/amd64（x86_64）和 linux/arm64。
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai \
    CONFIG_PATH=/app/config/config.json \
    DATA_DIR=/app/data

# ffmpeg 用于 X1 系列 322 端口 RTSPS 摄像头转 JPEG；
# tzdata 用于容器内正确显示北京时间。
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg tzdata ca-certificates \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
# 默认走清华 PyPI 镜像，国内 NAS 构建时不容易超时；需要时可 build --build-arg 覆盖。
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
RUN pip install --upgrade pip -i "$PIP_INDEX_URL" \
    && pip install -r requirements.txt -i "$PIP_INDEX_URL"

COPY app ./app
COPY static ./static
COPY config/config.example.json ./config/config.example.json

RUN mkdir -p /app/data/logs /app/data/uploads /app/data/thumbnails /app/config

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# 必须单进程运行：MQTT 连接、摄像头代理和任务进度保存在本进程内存中。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
