FROM python:3.12-slim-bookworm

# opencv 运行时依赖：headless 轮子仍链接 libxcb/libGL/glib 等系统库。
# 显式使用 HTTPS，并固定 Bookworm，避免默认 slim 标签切到新 Debian 后软件源不稳定。
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
    libglib2.0-0 libgl1 libxcb1 libsm6 libxext6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先装依赖（利用层缓存：代码变动不重装依赖）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# HTML 转换使用本地 Chromium；构建期安装，运行期不需要外网
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
RUN python -m playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/*

# 应用代码
COPY app ./app

# 构建期加载一次 OCR 模型：预热 + 验证依赖链完整，坏镜像在 build 阶段就失败
RUN python -c "from app.core.ocr import get_engine; get_engine(); print('OCR 模型加载 OK')"

# 非 root 运行
RUN useradd -m appuser && mkdir -p /app/data/jobs && chown -R appuser:appuser /app/data
USER appuser

EXPOSE 8300

# OCR 为 CPU 密集型：单 worker（多 worker 会复制多份模型内存），同步接口走线程池并发
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8300"]
