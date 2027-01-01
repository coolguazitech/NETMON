"""
Network Dashboard - FastAPI Application Entry Point.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import traceback
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
from typing import Any, AsyncGenerator

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError

import re

from app.core.config import settings
from app.db.base import close_db, init_db

# 從 URL 路徑中提取 maintenance_id（用於日誌關聯）
_MAINTENANCE_ID_RE = re.compile(r"/maintenance/([^/]+)")


def _extract_maintenance_id(path: str) -> str | None:
    """嘗試從 API 路徑中提取 maintenance_id。"""
    m = _MAINTENANCE_ID_RE.search(path)
    return m.group(1) if m else None
from app.fetchers.registry import setup_fetchers
from app.parsers.registry import auto_discover_parsers
from app.services.scheduler import get_scheduler_service, setup_scheduled_jobs

# Configure logging
logging.basicConfig(
    level=logging.INFO if settings.app_debug else logging.WARNING,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def check_jwt_secret() -> None:
    """正式環境的簽章密鑰不合格就不啟動：用預設值的話，任何人都能自己簽一張管理員憑證。"""
    from app.services.auth_service import jwt_secret_problem

    problem = jwt_secret_problem()
    if problem is None:
        return
    if settings.app_env.strip().lower() == "production":
        raise RuntimeError(
            f"{problem}。請在 .env 設定 JWT_SECRET（至少 32 個字元的隨機字串，"
            "例如用 openssl rand -hex 32 產生）後再啟動。"
        )
    logger.warning("%s — 只能在開發環境這樣用", problem)


def check_not_mock_in_production() -> None:
    """正式環境不可以開模擬模式：畫面上的驗收結果會全部是假資料，而且看不出來。"""
    if settings.snmp_mock and settings.app_env.strip().lower() == "production":
        raise RuntimeError(
            "APP_ENV=production 同時 SNMP_MOCK=true：模擬模式的資料是假的，不能用在正式環境。"
            "請把 .env 的 SNMP_MOCK 改成 false 後再啟動。"
        )


def warn_about_default_database_password() -> None:
    """正式環境還在用範例裡的資料庫密碼：不擋啟動（改密碼要連資料庫一起改），但要講。"""
    if settings.app_env.strip().lower() == "production" and settings.db_password in ("", "admin"):
        logger.warning("資料庫密碼還是範例值，請換成強密碼（資料庫和 .env 的 DB_PASSWORD 都要改）")


def setup_file_logging() -> None:
    """另外寫一份到檔案（會輪替）：容器重啟後還在，診斷報告會讀它的最後一段。

    檔案這份固定記到 INFO，不受 APP_DEBUG 影響；目錄不能寫就算了，不影響啟動。
    """
    from logging.handlers import RotatingFileHandler

    from app.services.diagnostics import log_file

    path = log_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=10_000_000, backupCount=5, encoding="utf-8")
    except OSError as exc:
        logger.warning("File logging disabled: %s", exc)
        return
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    app_logger = logging.getLogger("app")
    if not any(isinstance(h, RotatingFileHandler) for h in app_logger.handlers):
        app_logger.addHandler(handler)
        app_logger.setLevel(logging.INFO)


def load_fetcher_config() -> dict[str, Any]:
    """
    Load fetcher and task configuration from YAML file.

    讀取 config/scheduler.yaml，回傳兩部分：
    - fetchers: {name: {source, endpoint, interval}} — 用於 ConfiguredFetcher
    - jobs: [{name, interval}] — 所有排程任務（fetchers + tasks 合併）

    Returns:
        dict with 'fetchers' and 'jobs' keys.
    """
    config_path = Path("config/scheduler.yaml")
    if not config_path.exists():
        logger.warning("scheduler.yaml not found, no jobs will be scheduled")
        return {"fetchers": {}, "jobs": []}

    with open(config_path, encoding="utf-8") as f:
        config = yaml.safe_load(f)

    if not config:
        return {"fetchers": {}, "jobs": []}

    default_interval = settings.collection_interval_seconds
    fetchers: dict[str, dict[str, Any]] = {}
    jobs: list[dict[str, Any]] = []

    # Parse fetchers section
    for name, fc in (config.get("fetchers") or {}).items():
        if not fc:
            fc = {}
        if not fc.get("enabled", True):
            logger.info(f"Skipping disabled fetcher: {name}")
            continue

        fetchers[name] = {
            "source": fc.get("source", ""),
        }
        # scheduled: false → 只註冊 fetcher，不排程（例如設備身分探測，
        # 由採集流程在需要時才呼叫）
        if not fc.get("scheduled", True):
            continue
        jobs.append({
            "name": name,
            "interval": fc.get("interval", default_interval),
            "source": fc.get("source", ""),
        })

    # Parse tasks section
    for name, tc in (config.get("tasks") or {}).items():
        if not tc:
            tc = {}
        if not tc.get("enabled", True):
            logger.info(f"Skipping disabled task: {name}")
            continue

        jobs.append({
            "name": name,
            "interval": tc.get("interval", default_interval),
        })

    return {"fetchers": fetchers, "jobs": jobs}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    Application lifespan management.

    Startup: Initialize database, discover parsers, start scheduler.
    Shutdown: Stop scheduler, close database connections.
    """
    # Startup
    setup_file_logging()
    logger.info("Starting application...")
    check_jwt_secret()
    check_not_mock_in_production()
    warn_about_default_database_password()
    await init_db()

    # Ensure root account exists (first boot)
    from app.services.auth_service import AuthService
    await AuthService.create_root_if_not_exists()

    auto_discover_parsers()

    # Load fetcher config from YAML
    fetcher_config = load_fetcher_config()
    setup_fetchers(
        fetcher_configs=fetcher_config.get("fetchers"),
    )

    # Threshold overrides: per-maintenance, loaded lazily on first access

    # 上次行程留下的「執行中」探索紀錄不會再動了，標記為中斷
    from app.services.discovery import mark_interrupted_runs
    try:
        stale = await mark_interrupted_runs()
        if stale:
            logger.info("Marked %d stale discovery runs as interrupted", stale)
    except Exception as e:
        logger.warning("Could not mark stale discovery runs: %s", e)

    # 介面上存過的 AI 連線設定（沒存過就照 .env）
    from app.db.base import get_session_context
    from app.services import ai_settings
    try:
        async with get_session_context() as session:
            await ai_settings.load(session)
    except Exception as e:
        logger.warning("Could not load AI settings, using .env: %s", e)

    # 模擬模式：上次切到「維修前 / 維修後」哪一邊
    if settings.snmp_mock:
        from app.api.endpoints import mock_settings
        try:
            async with get_session_context() as session:
                await mock_settings.load(session)
        except Exception as e:
            logger.warning("Could not load mock phase: %s", e)

    # 上次行程沒處理完的 AI 解析工作，接著做（沒設定 AI 時不做任何事）
    from app.services import ai_parse
    ai_parse.ensure_running()

    # 定時工作一律啟動（Ping、自動撈取、客戶端狀態都靠它），沒有開關，
    # 也不靠設定檔才啟動
    await setup_scheduled_jobs(fetcher_config.get("jobs", []))
    logger.info("Scheduler started")

    # 一個專案幾千個客戶端，一次請求會產生幾十萬個物件；預設每 700 個就掃一次垃圾，
    # 大半的 CPU 會花在反覆掃同一批還在用的物件上。啟動時載入的東西不會再變，不用再掃
    import gc

    gc.collect()
    gc.freeze()
    gc.set_threshold(20000, 20, 50)

    yield

    # Shutdown
    logger.info("Shutting down application...")
    get_scheduler_service().stop()
    # 還開著的 SSH 連線先登出，不留 session 在設備上
    from app.fetchers.ssh import ssh_pool
    await ssh_pool.close_all()
    await close_db()


def static_file(static_dir: Path, path: str) -> Path | None:
    """網址對應到 static 目錄裡的哪個檔案；跑到目錄外面的一律不給。"""
    root = static_dir.resolve()
    try:
        candidate = (root / path).resolve()
        inside = candidate != root and candidate.is_relative_to(root)
        return candidate if inside and candidate.is_file() else None
    except (OSError, ValueError):  # 名稱太長、含 NUL…
        return None


_TITLE_TAG = re.compile(r"<title>.*?</title>", re.S)
_TITLE_META = re.compile(r'(<meta name="app-title" content=")[^"]*(")')
_VERSION_META = re.compile(r'(<meta name="app-version" content=")[^"]*(")')
_PROJECT_VERSION = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)


def index_page(static_dir: Path) -> HTMLResponse:
    """前端的進入頁，產品名稱換成 .env 的 APP_NAME（程式碼裡不寫死名稱）。"""
    title = html.escape(settings.app_name.strip() or "NETMON", quote=True)
    try:
        page = (static_dir / "index.html").read_text(encoding="utf-8")
    except OSError:
        return HTMLResponse("前端檔案不完整（找不到進入頁），請重新部署。", status_code=503)
    page = _TITLE_TAG.sub(lambda _: f"<title>{title}</title>", page, count=1)
    page = _TITLE_META.sub(lambda m: m.group(1) + title + m.group(2), page, count=1)
    # 版本號也一起送：畫面上（登入頁、右上角選單）看得到現在跑的是哪一版
    version = app_version()
    shown = "" if version == "unknown" else html.escape(version, quote=True)
    page = _VERSION_META.sub(lambda m: m.group(1) + shown + m.group(2), page, count=1)
    # 進入頁不快取：換版後瀏覽器才會拿到新的檔名
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


def app_version() -> str:
    """查不到版本不可以讓健康檢查失敗（容器會被當成壞掉）。"""
    version = os.getenv("APP_VERSION")
    if version:
        return version
    try:
        return pkg_version("network-dashboard")
    except PackageNotFoundError:
        pass
    # 沒有安裝成套件（直接從原始碼跑）：看專案檔寫的版本
    try:
        found = _PROJECT_VERSION.search(
            (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        )
    except OSError:
        found = None
    return found.group(1) if found else "unknown"


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title=settings.app_name,
        description="網路設備專案監控 Dashboard API",
        version="0.3.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    # 前端和 API 是同一個位址，不需要開放跨來源；真的需要時用 CORS_ORIGINS 列出來
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    from app.core.shared import ForgetOnWrite

    app.add_middleware(ForgetOnWrite)

    # Global exception handler for database integrity errors
    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(request: Request, exc: IntegrityError) -> JSONResponse:
        """
        Handle database integrity errors (e.g., unique constraint violations).

        Convert IntegrityError to user-friendly 400 Bad Request response.
        """
        error_msg = str(exc.orig) if exc.orig else str(exc)

        # Parse common constraint violation patterns
        if "Duplicate entry" in error_msg or "UNIQUE constraint" in error_msg:
            detail = "資料重複：該記錄已存在"
        elif "foreign key constraint" in error_msg.lower():
            detail = "關聯錯誤：引用的資料不存在"
        else:
            detail = f"資料庫約束錯誤：{error_msg}"

        logger.warning(f"IntegrityError on {request.url}: {error_msg}")

        # 寫入 SystemLog
        from app.services.system_log import write_log, format_error_detail
        await write_log(
            level="WARNING",
            source="api",
            summary=f"資料互相衝突，沒有存進去：{request.method} {request.url.path}",
            detail=format_error_detail(
                exc=exc,
                context={
                    "請求": f"{request.method} {request.url.path}",
                    "約束": error_msg,
                    "客戶端": request.client.host if request.client else "unknown",
                },
            ),
            module="database",
            maintenance_id=_extract_maintenance_id(str(request.url.path)),
            request_path=str(request.url.path),
            request_method=request.method,
            status_code=400,
            ip_address=request.client.host if request.client else None,
        )

        return JSONResponse(
            status_code=400,
            content={"detail": detail},
        )

    # Global exception handler for uncaught exceptions
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """
        攔截所有未處理的 500 錯誤，寫入 SystemLog。
        """
        logger.error(
            "Unhandled exception on %s %s: %s",
            request.method, request.url.path, exc,
            exc_info=exc,
        )

        from app.services.system_log import write_log, format_error_detail
        await write_log(
            level="ERROR",
            source="api",
            summary=f"程式錯誤（{type(exc).__name__}）：{request.method} {request.url.path}",
            detail=format_error_detail(
                exc=exc,
                context={
                    "請求": f"{request.method} {request.url.path}",
                    "客戶端": request.client.host if request.client else "unknown",
                },
            ),
            module="api",
            maintenance_id=_extract_maintenance_id(str(request.url.path)),
            request_path=str(request.url.path),
            request_method=request.method,
            status_code=500,
            ip_address=request.client.host if request.client else None,
        )

        return JSONResponse(
            status_code=500,
            content={"detail": "內部伺服器錯誤"},
        )

    # API endpoints
    from app.api.endpoints import ai_settings as ai_settings_api
    from app.api.endpoints import mock_settings as mock_settings_api
    from app.api.endpoints import assistant as assistant_api
    from app.api.endpoints import (
        auth,
        cases,
        clients,
        contacts,
        dashboard,
        inventory,
        maintenance,
        reports,
        switches,
        system_logs,
        users,
    )

    prefix = settings.api_prefix
    app.include_router(auth.router, prefix=prefix, tags=["Auth"])
    app.include_router(maintenance.router, prefix=prefix, tags=["Maintenance"])
    app.include_router(inventory.router, prefix=f"{prefix}/inventory", tags=["Inventory"])
    app.include_router(dashboard.router, prefix=f"{prefix}/dashboard", tags=["Dashboard"])
    app.include_router(contacts.router, prefix=prefix, tags=["Contacts"])
    app.include_router(cases.router, prefix=prefix, tags=["Cases"])
    app.include_router(clients.router, prefix=prefix, tags=["Clients"])
    app.include_router(reports.router, prefix=prefix, tags=["Reports"])
    app.include_router(switches.router, prefix=prefix, tags=["Switches"])
    app.include_router(system_logs.router, prefix=prefix, tags=["System Logs"])
    app.include_router(users.router, prefix=prefix, tags=["Users"])
    app.include_router(ai_settings_api.router, prefix=prefix, tags=["Settings"])
    app.include_router(mock_settings_api.router, prefix=prefix, tags=["Settings"])
    app.include_router(assistant_api.router, prefix=prefix, tags=["Assistant"])

    # Health check endpoint
    @app.get("/health")
    async def health_check() -> Any:
        """Health check endpoint：資料庫連不上就回 503，不是一律 ok。"""
        from sqlalchemy import text

        from app.db.base import get_session_context

        scheduler = get_scheduler_service()
        body = {
            "status": "ok",
            "version": app_version(),
            "scheduler_running": scheduler.is_running(),
            "scheduled_jobs": len(scheduler.get_jobs()),
            # 定時工作上一次動起來是幾秒前；一直沒動過是 None
            "scheduler_idle_seconds": scheduler.idle_seconds(),
        }
        try:
            async with get_session_context() as session:
                await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=5)
        except Exception:
            body["status"] = "database unavailable"
            return JSONResponse(status_code=503, content=body)
        return body

    # Mount static files (for production - built frontend)
    # 靜態檔案路徑：Docker 內為 /app/static，本地開發為 frontend/dist
    static_paths = [
        Path("/app/static"),           # Docker 容器內
        Path("static"),                # 本地 static 目錄
        Path("frontend/dist"),         # 本地開發 build 後
    ]

    static_dir = None
    for path in static_paths:
        if path.exists() and path.is_dir():
            static_dir = path
            break

    if static_dir:
        # Serve static assets (js, css, images) - only if assets dir exists
        assets_dir = static_dir / "assets"
        if assets_dir.exists() and assets_dir.is_dir():
            app.mount(
                "/assets",
                StaticFiles(directory=assets_dir),
                name="assets",
            )

        # Serve index.html for root and SPA routes
        @app.get("/")
        async def serve_root() -> HTMLResponse:
            """Serve frontend index.html."""
            return index_page(static_dir)

        # Catch-all for SPA routing (must be after API routes)
        @app.get("/{path:path}")
        async def serve_spa(path: str) -> Any:
            """Serve index.html for SPA client-side routing."""
            # 如果是 API 或已知路徑，返回 404
            if path.startswith("api/") or path == "health":
                raise HTTPException(status_code=404, detail="Not found")

            # 檢查是否為靜態檔案。路徑裡的 .. 或開頭的 / 會跑到 static 外面去，
            # 一律只認解析後仍在 static 目錄裡的檔案。
            file_path = static_file(static_dir, path)
            if file_path is not None:
                return FileResponse(file_path)

            # 否則返回 index.html (SPA routing)
            return index_page(static_dir)

        logger.info(f"Static files mounted from: {static_dir}")
    else:
        logger.warning(
            "No static directory found. Frontend will not be served. "
            "Run 'npm run build' in frontend/ or use Docker image."
        )

    return app


# Create app instance
app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.app_debug,
    )
