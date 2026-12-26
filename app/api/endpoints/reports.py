"""驗收報告匯出：HTML 報告、設備驗收 CSV。"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import check_maintenance_access, get_current_user
from app.core.timezone import get_app_timezone
from app.db.base import get_async_session
from app.services import report_service
from app.services.system_log import audit

router = APIRouter(prefix="/reports", tags=["Reports"])


def _filename(prefix: str, maintenance_id: str, extension: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", maintenance_id)
    stamp = datetime.now(get_app_timezone()).strftime("%Y%m%d_%H%M")
    return f"{prefix}_{safe_id}_{stamp}.{extension}"


@router.get("/maintenance/{maintenance_id}/export", response_class=HTMLResponse)
async def export_report_html(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> HTMLResponse:
    """驗收報告（HTML，可以直接列印）。"""
    check_maintenance_access(user, maintenance_id)
    name = _filename("acceptance_report", maintenance_id, "html")
    content = await report_service.html_report(session, maintenance_id)
    await audit(user, "產生驗收報告", maintenance_id=maintenance_id, module="reports")
    return HTMLResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/maintenance/{maintenance_id}/devices-csv")
async def export_devices_csv(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """設備驗收：每台設備每個項目一列。"""
    check_maintenance_access(user, maintenance_id)
    output = io.StringIO()
    csv.writer(output).writerows(
        await report_service.device_table(session, maintenance_id)
    )
    name = _filename("device_acceptance", maintenance_id, "csv")
    await audit(user, "匯出設備驗收 CSV", maintenance_id=maintenance_id, module="reports")
    return Response(
        content="﻿" + output.getvalue(),  # BOM：Excel 才會當成 UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
