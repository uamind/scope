"""KunKun 设备指纹与浏览器环境探测服务主程序 (FastAPI)。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from probe_service.config import DATA_DIR, STATIC_DIR
from probe_service.models import (
    CompareRequest,
    ExportRequest,
    ProbePayload,
    SampleSummary,
)
from probe_service.storage import (
    delete_sample_by_id,
    detect_os_and_browser,
    get_sample_by_id,
    get_stats,
    list_samples,
    save_probe_sample,
)
from probe_service.comparator import compare_sample_with_kunkun_simulation
from probe_service.exporter import export_samples_to_kunkun_format

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("probe_service")

app = FastAPI(
    title="KunKun Device Fingerprint Probe Service",
    description="高仿真度设备指纹探测与浏览器内核环境测试服务，服务于新增内嵌 Webview (微信/QQ/Soul/抖音等) 前置测试",
    version="1.0.0",
)

# 允许跨域（支持各种客户端内嵌及代理测试）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载静态资源
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _extract_client_ip(request: Request) -> str:
    """提取客户端真实 IP，兼容反向代理与长效代理。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    if request.client:
        return request.client.host
    return "127.0.0.1"


# --- 页面路由 ---

@app.get("/", summary="探针数据采集页面")
async def serve_index(request: Request) -> FileResponse:
    _record_navigation_headers(request)
    index_path = STATIC_DIR / "index.html"
    return FileResponse(index_path)


# 最近的页面导航请求头（用于观察内嵌 WebView 的 X-Requested-With、sec-ch-ua 等导航级请求头）
_NAVIGATION_HEADERS: list[dict[str, Any]] = []
_NAVIGATION_HEADERS_LIMIT = 50


def _record_navigation_headers(request: Request) -> None:
    entry = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "clientIp": _extract_client_ip(request),
        "url": str(request.url),
        "headers": [[k, v] for k, v in request.headers.items()],
    }
    _NAVIGATION_HEADERS.append(entry)
    del _NAVIGATION_HEADERS[:-_NAVIGATION_HEADERS_LIMIT]
    try:
        with (DATA_DIR / "navigation_headers.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("写入导航请求头日志失败")


@app.get("/api/probe/navigation-headers", summary="最近页面导航请求头")
async def list_navigation_headers() -> list[dict[str, Any]]:
    return list(reversed(_NAVIGATION_HEADERS))


@app.get("/dashboard", summary="探针样本控制看板")
async def serve_dashboard() -> FileResponse:
    dashboard_path = STATIC_DIR / "dashboard.html"
    return FileResponse(dashboard_path)


# --- API 接口 ---

@app.get("/api/probe/health", summary="健康检查接口")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "KunKun Device Fingerprint Probe Service"}


@app.post("/api/probe/collect", summary="客户端指纹全量上报")
async def collect_fingerprint(payload: ProbePayload, request: Request) -> dict[str, Any]:
    """接收真机探针采集并上报的 9 大层级指纹数据，持久化入库并提取核心标签。"""
    client_ip = _extract_client_ip(request)
    headers_dict = dict(request.headers.items())

    try:
        sample_id = save_probe_sample(
            payload=payload,
            client_ip=client_ip,
            http_headers=headers_dict,
        )

        ua = payload.navigator.get("userAgent") or headers_dict.get("user-agent", "")
        os_name, browser_name, app_detected = detect_os_and_browser(ua)

        # 结合 JSBridge 细化 appDetected
        host_bridges = payload.hostApp.get("bridges", {})
        if host_bridges.get("soulAppDetected") or payload.hostApp.get("hasSoulDevice"):
            app_detected = "Soul"
        elif host_bridges.get("wechatDetected"):
            app_detected = "WeChat"
        elif host_bridges.get("qqDetected"):
            app_detected = "QQ"
        elif host_bridges.get("douyinDetected"):
            app_detected = "Douyin"

        logger.info(
            "成功采集指纹样本: ID=%d, App=%s, OS=%s, IP=%s",
            sample_id, app_detected, os_name, client_ip
        )

        return {
            "success": True,
            "sampleId": sample_id,
            "appDetected": app_detected,
            "osName": os_name,
            "browserName": browser_name,
        }
    except Exception as exc:
        logger.exception("保存探针样本失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"保存样本失败: {exc}")


@app.get("/api/probe/samples", summary="分页与条件查询样本列表")
async def get_samples(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    app_filter: str | None = Query(default=None),
    os_filter: str | None = Query(default=None),
) -> dict[str, Any]:
    """查询样本精简列表，支持按宿主应用与系统筛选。"""
    samples, total = list_samples(
        limit=limit,
        offset=offset,
        app_filter=app_filter,
        os_filter=os_filter,
    )
    return {
        "samples": [s.model_dump() for s in samples],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/probe/samples/{sample_id}", summary="获取单条样本完整 Payload")
async def get_sample_detail(sample_id: int) -> dict[str, Any]:
    """获取单条采集数据的完整 9 层 JSON 结构。"""
    sample_data = get_sample_by_id(sample_id)
    if not sample_data:
        raise HTTPException(status_code=404, detail=f"样本 #{sample_id} 不存在")
    return sample_data


@app.delete("/api/probe/samples/{sample_id}", summary="删除指定的样本数据")
async def delete_sample(sample_id: int) -> dict[str, Any]:
    """物理删除某条样本记录。"""
    deleted = delete_sample_by_id(sample_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"样本 #{sample_id} 不存在或已被删除")
    return {"success": True, "sampleId": sample_id}


@app.get("/api/probe/stats", summary="统计概览指标")
async def get_probe_stats() -> dict[str, Any]:
    """返回样本总量、App 渠道分布及 OS 平台分布。"""
    return get_stats()


@app.post("/api/probe/compare", summary="KunKun 仿真指纹与真机样本对比诊断")
async def compare_probe_sample(req: CompareRequest) -> dict[str, Any]:
    """将采集的真机样本与 KunKun 仿真指纹生成引擎进行比对，输出逼真度得分与优化建议。"""
    try:
        return compare_sample_with_kunkun_simulation(
            sample_id=req.sampleId,
            kunkun_mode=req.kunkunMode,
        )
    except ValueError as val_err:
        raise HTTPException(status_code=404, detail=str(val_err))
    except Exception as exc:
        logger.exception("对比计算失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"对比计算异常: {exc}")


@app.post("/api/probe/export", summary="转换并导出为 KunKun 设备格式")
async def export_probe_samples(req: ExportRequest) -> dict[str, Any]:
    """将探针样本批量转换为 KunKun DeviceDataDecode.json 规范格式，并按需直接追加。"""
    try:
        result = export_samples_to_kunkun_format(
            sample_ids=req.sampleIds,
            target_mode=req.targetMode,
            append_to_file=req.appendToKunKun,
        )
        return result
    except Exception as exc:
        logger.exception("导出样本失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"导出失败: {exc}")
