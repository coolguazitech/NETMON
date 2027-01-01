# =============================================================================
# App 映像檔：Python 3.11（Alpine）+ 依賴套件 + 建好的前端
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
FROM --platform=$TARGETPLATFORM python:3.11-alpine AS python-deps

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 編譯工具只留在這個階段：多數套件有現成的 wheel，沒有的才會用到
RUN apk add --no-cache build-base libffi-dev openssl-dev cargo

WORKDIR /app

COPY pyproject.toml ./

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN pip install --upgrade pip && \
    pip install --upgrade "setuptools>=75.0.0" "wheel>=0.46.2" && \
    pip install . && \
    pip install --upgrade "jaraco.context>=6.1.0" "wheel>=0.46.2" \
        "pyasn1>=0.6.3" && \
    python -c "import bcrypt; import jwt; print('bcrypt and jwt OK')" && \
    # 執行時不會再裝套件：venv 裡的 pip 拿掉（它內含一份舊的 setuptools 元件）
    rm -rf /opt/venv/lib/python3.11/site-packages/pip \
           /opt/venv/lib/python3.11/site-packages/pip-*.dist-info \
           /opt/venv/bin/pip /opt/venv/bin/pip3 /opt/venv/bin/pip3.11

# -----------------------------------------------------------------------------
# Stage 3: 最終映像檔
#
# 基底用 Alpine：系統套件少，掃描時不會帶出一長串「還沒有修補版」的項目。
# -----------------------------------------------------------------------------
FROM --platform=$TARGETPLATFORM python:3.11-alpine AS final

LABEL description="NETMON - Python 3.11 + dependencies"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    APP_HOME=/app \
    USE_MOCK=false \
    # 容器的系統時區固定 UTC（畫面顯示用的時區由 TIMEZONE 設定決定）
    TZ=UTC \
    PATH="/opt/venv/bin:$PATH"

RUN apk upgrade --no-cache && \
    apk add --no-cache \
    # init 程序
    tini \
    # 蒐集用的 snmpget / snmpbulkwalk
    net-snmp-tools \
    # scripts/ 與 Makefile 會用到
    bash \
    make \
    # 編譯過的 Python 套件需要
    libgcc \
    libstdc++ \
    && mkdir -p /etc/snmp \
    # 不載入 MIB：輸出一律是數字 OID 與原始值，解析才一致
    && printf 'mibs :\n' > /etc/snmp/snmp.conf \
    && addgroup -g 1000 appgroup \
    && adduser -u 1000 -G appgroup -s /bin/bash -D appuser \
    # base image 自帶的打包工具執行時用不到（用的是 venv 那一份）：整個拿掉
    && rm -rf /usr/local/lib/python3.11/site-packages/pip \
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
           /usr/local/lib/python3.11/ensurepip/_bundled

COPY --from=python-deps /opt/venv /opt/venv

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
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=5).status == 200 else 1)" || exit 1

# 暴露埠號
EXPOSE 8000

# 使用 tini 作為 init 程序，透過 entrypoint.sh 自動跑 alembic migrate
ENTRYPOINT ["/sbin/tini", "--", "/app/entrypoint.sh"]

# 啟動指令
# 閒置連線留 75 秒（預設 5 秒）：前面的 Ingress／負載平衡器會重複用同一條連線，
# 這邊先關掉的話，它下一個請求剛好送到已關的連線上，使用者就會看到 502
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-keep-alive", "75"]
