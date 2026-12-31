# Docker 部署预留（本机当前未安装 Docker，此文件未在本机验证）
# 构建：在项目根目录执行 docker build -f deploy/Dockerfile -t nsbot .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONUTF8=1 UV_COMPILE_BYTECODE=1
WORKDIR /app

RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev

# Playwright Chromium 及系统依赖
RUN uv run playwright install --with-deps chromium

COPY config ./config
VOLUME ["/app/data"]
EXPOSE 8765

# 容器内提供控制台时将 ui.host 设置为 0.0.0.0，仅向可信代理开放端口。
# 运行时传入 NSBOT_UI_PASSWORD，挂载 /app/data。
# 论坛登录通过在宿主机运行 nsbot import-cookies 导入 Cookie，无需图形界面。
CMD ["uv", "run", "nsbot", "run", "--no-browser"]
