# =============================================================================
# 基礎映像檔：Python 3.11 + Node.js 18 + 依賴套件
# 平台：linux/amd64 (x86_64)
#
# 建構指令：
#   docker buildx build --platform linux/amd64 \
#       -f docker/base/Dockerfile \
#       -t <帳號>/netmon-base:<版本> \
#       --load .
# =============================================================================

# 目標平台參數
ARG TARGETPLATFORM=linux/amd64

# -----------------------------------------------------------------------------
# Stage 1: Node.js 建構前端
# -----------------------------------------------------------------------------
FROM --platform=$TARGETPLATFORM node:18-bookworm-slim AS frontend-builder

WORKDIR /app/frontend

# 複製 package.json 先安裝依賴（利用 Docker 快取）
COPY frontend/package*.json ./

# 安裝所有 npm 依賴（包含 devDependencies，vite 是建構工具）
RUN npm ci && \
    npm cache clean --force

# 複製前端原始碼並建構
COPY frontend/ ./
RUN npm run build

# -----------------------------------------------------------------------------
# Stage 2: Python 依賴安裝
# -----------------------------------------------------------------------------
FROM --platform=$TARGETPLATFORM python:3.11-slim-trixie AS python-deps

# 設定環境變數
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 安裝編譯依賴（包含 bcrypt 需要的 libffi）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    default-libmysqlclient-dev \
    libpq-dev \
    libffi-dev \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 複製依賴定義檔
COPY pyproject.toml ./

# 建立虛擬環境並安裝依賴
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN pip install --upgrade pip && \
    # 升級 setuptools 到最新版本以修復 vendored 依賴的 CVE
    pip install --upgrade "setuptools>=75.0.0" "wheel>=0.46.2" && \
    pip install . && \
    # 升級有 CVE 的套件到修復版本
    pip install --upgrade "jaraco.context>=6.1.0" "wheel>=0.46.2" \
        "pyasn1>=0.6.3" && \
    # 驗證關鍵模組安裝成功
    python -c "import bcrypt; import jwt; print('bcrypt and jwt OK')"

# -----------------------------------------------------------------------------
# Stage 3: 最終基礎映像檔
# -----------------------------------------------------------------------------
FROM --platform=$TARGETPLATFORM python:3.11-slim-trixie AS final

# 標籤資訊
LABEL maintainer="network-dashboard@example.com" \
      version="2.3.0" \
      description="Network Dashboard Base Image - Python 3.11 + Dependencies"

# 設定環境變數
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    APP_HOME=/app \
    USE_MOCK=false \
    PATH="/opt/venv/bin:$PATH"

# 安裝執行時期必要的系統函式庫（僅 runtime，不含 dev）
RUN apt-get update && \
    # 升級所有套件以修復 CVE（Debian trixie 有更新的安全補丁）
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
    # MySQL/MariaDB client runtime library
    libmariadb3 \
    # PostgreSQL client runtime library
    libpq5 \
    # 其他必要工具
    curl \
    tini \
    make \
    # SNMP 除錯工具（snmpwalk / snmpget，公司環境無法 apt-get）
    snmp \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean \
    # 建立非 root 使用者
    && groupadd --gid 1000 appgroup \
    && useradd --uid 1000 --gid appgroup --shell /bin/bash --create-home appuser

# 從 python-deps 階段複製虛擬環境
COPY --from=python-deps /opt/venv /opt/venv

# 清除 base image 自帶的有 CVE 的系統 wheel（venv 裡已有安全版本）
RUN pip install --no-cache-dir --upgrade "wheel>=0.46.2" "pyasn1>=0.6.3" && \
    # 執行時不會再裝套件：venv 裡的 pip 也拿掉（它內含一份舊的 setuptools 元件，有 CVE）
    rm -rf /opt/venv/lib/python3.11/site-packages/pip \
           /opt/venv/lib/python3.11/site-packages/pip-*.dist-info \
           /opt/venv/bin/pip /opt/venv/bin/pip3 /opt/venv/bin/pip3.11 && \
    # base image 自帶的打包工具（pip / setuptools / wheel）版本舊、有 CVE，
    # 執行時用的是 venv 裡的那一份，這一份用不到：整個拿掉
    rm -rf /usr/local/lib/python3.11/site-packages/pip \
           /usr/local/lib/python3.11/site-packages/pip-*.dist-info \
           /usr/local/lib/python3.11/site-packages/setuptools \
           /usr/local/lib/python3.11/site-packages/setuptools-*.dist-info \
           /usr/local/lib/python3.11/site-packages/pkg_resources \
           /usr/local/lib/python3.11/site-packages/_distutils_hack \
           /usr/local/lib/python3.11/site-packages/distutils-precedence.pth \
           /usr/local/lib/python3.11/site-packages/wheel \
           /usr/local/lib/python3.11/site-packages/wheel-*.dist-info \
           /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.11 \
           /usr/local/bin/wheel \
           /usr/local/lib/python3.11/ensurepip/_bundled \
           /usr/lib/python3/dist-packages/wheel*

WORKDIR $APP_HOME

# 複製應用程式核心檔案
# 整個 app/ 一起複製：逐一列出子目錄的話，目錄增減時這裡很容易漏改
# （__pycache__ 等由 .dockerignore 排除）
COPY --chown=appuser:appgroup app/ app/

# 複製設定檔
COPY --chown=appuser:appgroup config/ config/

# 複製 Alembic 遷移檔
COPY --chown=appuser:appgroup alembic.ini ./
COPY --chown=appuser:appgroup alembic/ alembic/

# 複製測試資料（Mock 模式 & CSV 匯入範本）
COPY --chown=appuser:appgroup test_data/ test_data/

# 複製 Parser 驗證腳本 + Makefile（容器內 make fetch / parse）
COPY --chown=appuser:appgroup scripts/ scripts/
COPY --chown=appuser:appgroup Makefile ./

# 從前端建構階段複製靜態檔案
COPY --from=frontend-builder --chown=appuser:appgroup /app/frontend/dist /app/static

# 建立必要目錄
RUN mkdir -p /app/logs /app/data && \
    chown -R appuser:appgroup /app

# 複製啟動腳本
COPY --chown=appuser:appgroup docker/base/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# 這個 image 是哪一版（/health 和診斷報告會顯示）
ARG APP_VERSION=unknown
ENV APP_VERSION=${APP_VERSION}

# 切換到非 root 使用者
USER appuser

# 驗證關鍵模組可正常載入
RUN python -c "\
from app.core.config import settings; \
from app.fetchers.registry import FetcherRegistry; \
from app.parsers.registry import parser_registry; \
import app.main; \
print('All modules loaded successfully')"

# 健康檢查
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# 暴露埠號
EXPOSE 8000

# 使用 tini 作為 init 程序，透過 entrypoint.sh 自動跑 alembic migrate
ENTRYPOINT ["/usr/bin/tini", "--", "/app/entrypoint.sh"]

# 啟動指令
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
