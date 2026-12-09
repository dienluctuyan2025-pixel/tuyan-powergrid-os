import hashlib
import io
import json
import os
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import openpyxl
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.core.config import BASE_DIR, settings
from app.db.database import get_conn, init_db, log_audit, record_asset_version, refresh_master_from_source
from app.services.analytics_engine import DMT_478_TAN_CODES, analyze_and_save
from app.services.audit_engine import run_audit
from app.services.bronze_store import get_bronze_stats
from app.services.evn_auth import evn_auth
from app.services.evn_fetcher import evn_fetcher
from app.services.excel_exporter import (
    build_cspk_dispatch_excel_bytes,
    build_master_tba_excel_bytes,
    build_run_excel_bytes,
    build_warehouse_excel_bytes,
)
from app.services.master_sync import sync_master_from_evn
from app.services.scheduler import compute_smart_quick_range, get_scheduler_config, save_scheduler_config, start_scheduler, stop_scheduler
from app.services.warehouse_engine import (
    get_feeder_360_detail,
    get_tba_360_detail,
    get_warehouse_coverage,
    ingest_daily_warehouse,
    query_feeder_period,
    query_period_analytics,
    recompute_gold_from_bronze,
)

sync_state: Dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "progress": 0,
    "message": "Sẵn sàng đồng bộ tự động",
    "last_run_id": None,
}
_sync_lock = threading.Lock()


def _scheduler_trigger(on_complete: Callable[[bool, str], None]) -> bool:
    start_date, end_date = compute_smart_quick_range(max_gap_days=90)
    with _sync_lock:
        if sync_state["running"]:
            return False
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = f"Lịch tự động đang kéo liền mạch {start_date} → {end_date}..."
    t = threading.Thread(target=_run_pipeline_bg, args=(start_date, end_date, None, True, on_complete), daemon=True)
    t.start()
    return True


_STARTUP_ERROR: Optional[str] = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _STARTUP_ERROR
    try:
        init_db()
    except Exception as _exc:
        import traceback
        _STARTUP_ERROR = f"{repr(_exc)}\n{traceback.format_exc()}"
    try:
        conn_fix = get_conn()
        conn_fix.execute(
            "UPDATE sync_runs SET status='error', finished_at=?, summary_json=? WHERE status='running'",
            (datetime.now().isoformat(timespec="seconds"), json.dumps({"error": "Interrupted by crash or server restart"})),
        )
        conn_fix.commit()
        conn_fix.close()
        # Clear legacy 'triggered@' status so today's self-healing scheduler can run cleanly
        cur_sc = get_scheduler_config()
        if str(cur_sc.get("last_status") or "").startswith("triggered@"):
            cur_sc["last_run_date"] = None
            cur_sc["last_status"] = "waiting"
            save_scheduler_config(cur_sc)
    except Exception:
        pass
    is_serverless = bool(os.getenv("VERCEL") or os.getenv("DISABLE_SCHEDULER"))
    if not is_serverless:
        start_scheduler(_scheduler_trigger)
    try:
        yield
    finally:
        if not is_serverless:
            stop_scheduler()


app = FastAPI(title="EVN Tuy An - Siêu Web App", version="3.0.0", lifespan=lifespan)
from fastapi.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1000)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_ADMIN_PIN_SALT = "tuyan_pgos_2026"
_DEFAULT_PIN_HASH = "dd753a9963f5c02b0f6b197ad1f842b0f76d798a665ffefd228f819bab8e9d7e"
_READONLY_POST_ALLOW = {
    "/api/admin/unlock",
    "/api/admin/lock",
    "/api/warehouse/export-excel-filtered",
    "/api/capacity/simulate",
    "/api/capacity/lv-transfer-plan",
    "/api/capacity/lv-topology-preview",
    "/api/capacity/lv-scenario-detail",
    "/api/capacity/lv-export-docx",
    "/api/investment/evaluate",
    "/api/investment/export-excel",
    "/api/investment/export-docx",
    "/api/mv/export-excel",
}


def _expected_pin_hash() -> str:
    env_pin = (os.getenv("ADMIN_PIN") or "").strip()
    if env_pin:
        return hashlib.sha256(f"{_ADMIN_PIN_SALT}:{env_pin}".encode()).hexdigest()
    return _DEFAULT_PIN_HASH


def _expected_admin_token() -> str:
    return hashlib.sha256(f"token:{_expected_pin_hash()}".encode()).hexdigest()[:32]


def _is_public_readonly_env() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("READONLY_PUBLIC"))


def _is_admin_unlocked(request: Request) -> bool:
    if not _is_public_readonly_env():
        return True
    if request.cookies.get("pgos_admin") == _expected_admin_token():
        return True
    hdr_pin = (request.headers.get("X-Admin-Pin") or "").strip()
    if hdr_pin:
        return hashlib.sha256(f"{_ADMIN_PIN_SALT}:{hdr_pin}".encode()).hexdigest() == _expected_pin_hash()
    return False


@app.middleware("http")
async def public_readonly_guard(request: Request, call_next):
    if _is_public_readonly_env() and request.method in ("POST", "PUT", "DELETE", "PATCH"):
        path = request.url.path.rstrip("/") or "/"
        if path.startswith("/api/") and path not in _READONLY_POST_ALLOW and not _is_admin_unlocked(request):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "Chế độ Khách Chỉ Xem: Vui lòng bấm '🔒 Chế độ Xem' trên góc phải và nhập Mã PIN Quản trị để chỉnh sửa.",
                    "readonly_locked": True,
                },
            )
    return await call_next(request)


class AdminPinRequest(BaseModel):
    pin: str = ""


@app.get("/api/admin/status")
def get_admin_status(request: Request):
    return {
        "readonly_public": _is_public_readonly_env(),
        "unlocked": _is_admin_unlocked(request),
    }


@app.post("/api/admin/unlock")
def unlock_admin_mode(req: AdminPinRequest):
    pin = (req.pin or "").strip()
    if hashlib.sha256(f"{_ADMIN_PIN_SALT}:{pin}".encode()).hexdigest() != _expected_pin_hash():
        raise HTTPException(status_code=403, detail="Mã PIN Quản trị không đúng!")
    resp = JSONResponse({"success": True, "unlocked": True})
    resp.set_cookie(
        key="pgos_admin",
        value=_expected_admin_token(),
        max_age=43200,
        httponly=True,
        samesite="lax",
    )
    return resp


@app.post("/api/admin/lock")
def lock_admin_mode():
    resp = JSONResponse({"success": True, "unlocked": False})
    resp.delete_cookie("pgos_admin")
    return resp


class SyncRequest(BaseModel):
    start_date: str
    end_date: str
    limit_points: Optional[int] = None
    quick: bool = False


class BackfillRequest(BaseModel):
    days: int = 90
    limit_points: Optional[int] = None


class RecomputeRequest(BaseModel):
    start_date: str
    end_date: str


class SchedulerConfigRequest(BaseModel):
    enabled: bool = True
    hour: int = 6
    minute: int = 0


class TargetedSyncRequest(BaseModel):
    start_date: str
    end_date: str
    ma_diem_do: Optional[str] = None
    xt: Optional[str] = None
    auto_fill_gaps: bool = False


class AuditIgnoreRequest(BaseModel):
    ma_diem_do: str
    reason: str = ""


class RestoreBackupRequest(BaseModel):
    filename: str


class MasterTbaUpdate(BaseModel):
    ma_diem_do: Optional[str] = None
    ten_tba: Optional[str] = None
    ma_phu: Optional[str] = None
    xt: Optional[str] = None
    tai_san: Optional[str] = None
    sdm: Optional[float] = None
    hsn: Optional[float] = None
    has_bu_ha: Optional[bool] = None
    status: Optional[str] = "active"
    effective_from: Optional[str] = None
    reason: Optional[str] = None
    note: Optional[str] = None


class MasterTbaCreate(BaseModel):
    ma_diem_do: str
    ten_tba: str
    ma_phu: Optional[str] = ""
    xt: Optional[str] = ""
    tai_san: str = "Ngành điện"
    sdm: Optional[float] = None
    hsn: Optional[float] = 1.0
    has_bu_ha: bool = False
    effective_from: Optional[str] = None
    reason: Optional[str] = None
    note: Optional[str] = None


class MasterBulkUpdateRequest(BaseModel):
    row_ids: List[int]
    xt: Optional[str] = None
    tai_san: Optional[str] = None
    sdm: Optional[float] = None
    hsn: Optional[float] = None
    has_bu_ha: Optional[bool] = None
    status: Optional[str] = None
    effective_from: Optional[str] = None
    reason: Optional[str] = None


class FilteredExportRequest(BaseModel):
    start_date: str
    end_date: str
    codes: List[str]
    filter_summary: Optional[str] = None


@app.get("/")
def root():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health():
    if _STARTUP_ERROR:
        return JSONResponse(status_code=500, content={"status": "startup_error", "error": _STARTUP_ERROR})
    conn = get_conn()
    tba_cnt = conn.execute("SELECT COUNT(*) FROM master_tba").fetchone()[0]
    xt_cnt = conn.execute("SELECT COUNT(*) FROM master_xt_cspk").fetchone()[0]
    pending_fail = conn.execute("SELECT COUNT(*) FROM sync_failures WHERE status='pending'").fetchone()[0]
    latest_run = conn.execute("SELECT * FROM sync_runs WHERE status='completed' ORDER BY id DESC LIMIT 1").fetchone()
    latest_attempt = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return {
        "status": "ok",
        "version": "3.0.0",
        "ma_don_vi": settings.EVN_MA_DON_VI,
        "master_tba_count": tba_cnt,
        "master_xt_count": xt_cnt,
        "pending_failures": pending_fail,
        "remote_db_configured": bool(os.getenv("REMOTE_DB_URL", "").strip()),
        "firebase_rtdb_configured": bool(os.getenv("FIREBASE_RTDB_URL", "").strip()),
        "cloud_mode": bool(os.getenv("VERCEL") or os.getenv("DISABLE_SCHEDULER")),
        "latest_run": dict(latest_run) if latest_run else None,
        "latest_attempt": dict(latest_attempt) if latest_attempt else None,
    }


@app.get("/api/runs")
def list_runs():
    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, started_at, finished_at, start_date, end_date, status, summary_json "
            "FROM sync_runs WHERE status='completed' ORDER BY id DESC LIMIT 20"
        ).fetchall()
    ]
    conn.close()
    return {"items": rows}


@app.post("/api/master/refresh")
def refresh_master():
    try:
        res = refresh_master_from_source(prefer_gsheet=True)
        log_audit("REFRESH_MASTER_SOURCE", "master_tba", res)
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/auth/test")
def test_sso_auth():
    try:
        token = evn_auth.get_token(force_refresh=True)
        dspm = evn_fetcher.fetch_catalog("DSPM")
        rf_all = evn_fetcher.fetch_catalog("RFSPIDER")
        spider = [x for x in rf_all if str(x.get("MaSoGcs") or "").upper() == "DAUNGUON"]
        return {
            "success": True,
            "token_length": len(token),
            "dspm_catalog_count": len(dspm),
            "spider_catalog_count": len(spider),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _update_sync(phase: str, progress: int, message: str, running: bool = True, run_id: Optional[int] = None) -> None:
    with _sync_lock:
        sync_state["running"] = running
        sync_state["phase"] = phase
        sync_state["progress"] = progress
        sync_state["message"] = message
        if run_id is not None:
            sync_state["last_run_id"] = run_id


def _record_fetch_failures(
    job_type: str,
    start_date: str,
    end_date: str,
    fail_map: Dict[str, Dict[str, str]],
    succeeded_codes: Dict[str, List[str]],
) -> int:
    now_iso = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    cur = conn.cursor()
    pending_added = 0
    for stream_type, errs in fail_map.items():
        for code, err_msg in errs.items():
            cur.execute(
                """
                INSERT INTO sync_failures (job_type, stream_type, ma_diem_do, start_date, end_date, error_msg, attempts, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, 'pending', ?)
                ON CONFLICT(stream_type, ma_diem_do, start_date, end_date) DO UPDATE SET
                    error_msg=excluded.error_msg,
                    attempts=sync_failures.attempts + 1,
                    status='pending',
                    updated_at=excluded.updated_at
                """,
                (job_type, stream_type, code, start_date, end_date, err_msg, now_iso),
            )
            pending_added += 1
    for stream_type, ok_codes in succeeded_codes.items():
        for code in ok_codes:
            cur.execute(
                "UPDATE sync_failures SET status='resolved', updated_at=? WHERE stream_type=? AND ma_diem_do=? AND start_date=? AND end_date=? AND status='pending'",
                (now_iso, stream_type, code, start_date, end_date),
            )
    conn.commit()
    conn.close()
    return pending_added


def _fetch_all_streams_concurrent(
    dspm_codes: List[str],
    a30_codes: List[str],
    spider_codes: List[str],
    start_dt: datetime,
    end_dt: datetime,
    base_pct: int,
    span_pct: int,
    label_prefix: str = "",
):
    """Pull DSPM TSVH, DSPM A30, and RF SPIDER concurrently and track exact stream failures."""
    total_reqs = max(1, len(dspm_codes) + len(a30_codes) + len(spider_codes))
    counts = {"op": 0, "a30": 0, "rf": 0}
    cnt_lock = threading.Lock()
    fail_op: Dict[str, str] = {}
    fail_a30: Dict[str, str] = {}
    fail_rf: Dict[str, str] = {}

    def bump(key: str, d: int, code: str) -> None:
        with cnt_lock:
            counts[key] = d
            done_all = counts["op"] + counts["a30"] + counts["rf"]
            pct = base_pct + int(span_pct * min(1.0, done_all / total_reqs))
            _update_sync(
                "fetching",
                pct,
                f"{label_prefix}Đang kéo song song 3 luồng: {done_all}/{total_reqs} điểm ({code})",
            )

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_op = pool.submit(
                evn_fetcher.fetch_dspm_operating,
                dspm_codes, start_dt, end_dt,
                lambda d, _t, c: bump("op", d, c), 8, fail_op,
            )
            f_a30 = pool.submit(
                evn_fetcher.fetch_dspm_a30,
                a30_codes, start_dt, end_dt,
                lambda d, _t, c: bump("a30", d, c), 8, fail_a30,
            )
            f_rf = pool.submit(
                evn_fetcher.fetch_spider_tsvh,
                spider_codes, start_dt, end_dt,
                lambda d, _t, c: bump("rf", d, c), 8, fail_rf,
            )
            res_op, res_a30, res_rf = f_op.result(), f_a30.result(), f_rf.result()
    finally:
        evn_fetcher.close_all_conns()

    ok_map = {
        "tsvh_dspm": [c for c in dspm_codes if c not in fail_op],
        "a30_dspm": [c for c in a30_codes if c not in fail_a30],
        "tsvh_rf": [c for c in spider_codes if c not in fail_rf],
    }
    fail_map = {"tsvh_dspm": fail_op, "a30_dspm": fail_a30, "tsvh_rf": fail_rf}
    return res_op, res_a30, res_rf, fail_map, ok_map


def _load_or_fetch_catalogs(use_cache: bool) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    conn = get_conn()
    d_row = conn.execute("SELECT fetched_at, data_json FROM evn_catalog_cache WHERE app_name='DSPM'").fetchone()
    s_row = conn.execute("SELECT fetched_at, data_json FROM evn_catalog_cache WHERE app_name='RF_DAUNGUON'").fetchone()
    conn.close()

    if use_cache and d_row and s_row:
        try:
            age_h = (datetime.now() - datetime.fromisoformat(d_row["fetched_at"])).total_seconds() / 3600.0
            if age_h < 24.0:
                return json.loads(d_row["data_json"]), json.loads(s_row["data_json"])
        except Exception:
            pass

    try:
        dspm_cat = evn_fetcher.fetch_catalog("DSPM")
        rf_all = evn_fetcher.fetch_catalog("RFSPIDER")
        spider_cat = [x for x in rf_all if str(x.get("MaSoGcs") or "").upper() == "DAUNGUON"]
        now_iso = datetime.now().isoformat(timespec="seconds")
        conn = get_conn()
        conn.execute("INSERT OR REPLACE INTO evn_catalog_cache VALUES ('DSPM', ?, ?)", (now_iso, json.dumps(dspm_cat, ensure_ascii=False)))
        conn.execute("INSERT OR REPLACE INTO evn_catalog_cache VALUES ('RF_DAUNGUON', ?, ?)", (now_iso, json.dumps(spider_cat, ensure_ascii=False)))
        conn.commit()
        conn.close()
        return dspm_cat, spider_cat
    except Exception:
        if d_row and s_row:
            return json.loads(d_row["data_json"]), json.loads(s_row["data_json"])
        raise


def _run_pipeline_bg(
    start_date: str,
    end_date: str,
    limit_points: Optional[int],
    quick: bool = False,
    on_finish: Optional[Callable[[bool, str], None]] = None,
) -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_runs (started_at, start_date, end_date, status) VALUES (?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), start_date, end_date, "running"),
    )
    run_id = cur.lastrowid
    conn.commit()
    conn.close()

    try:
        start_dt = datetime.strptime(start_date, "%Y-%m-%d").replace(hour=0, minute=0, second=0)
        end_dt = datetime.strptime(end_date, "%Y-%m-%d").replace(hour=23, minute=59, second=59)

        _update_sync("auth", 5, "Đang tự động đăng nhập EVN SSO (doxa2-id.cpc.vn)...", True, run_id)
        evn_auth.get_token(force_refresh=True)

        _update_sync("catalog", 12, "Đang nạp danh mục điểm đo (dùng Cache nhanh)..." if quick else "Đang tải danh mục điểm đo live từ EVN (DSPM & RFSPIDER ĐẦU NGUỒN)...")
        dspm_cat, spider_cat = _load_or_fetch_catalogs(use_cache=quick)

        dspm_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in dspm_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]
        spider_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in spider_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]

        conn_xt = get_conn()
        xt_codes = [r["ma_diem_do"] for r in conn_xt.execute("SELECT ma_diem_do FROM master_xt_cspk").fetchall()]
        conn_xt.close()

        if limit_points and limit_points > 0:
            dspm_codes = dspm_codes[:limit_points]
            spider_codes = spider_codes[:limit_points]
        a30_codes = list(dict.fromkeys(dspm_codes + xt_codes + list(DMT_478_TAN_CODES)))

        # Split ranges > 15 days into safe 15-day EVN API slices so multi-week gaps never time out
        chunks = []
        cur_s = start_dt
        while cur_s <= end_dt:
            cur_e = min(end_dt, (cur_s + timedelta(days=14)).replace(hour=23, minute=59, second=59))
            chunks.append((cur_s, cur_e))
            cur_s = (cur_e + timedelta(days=1)).replace(hour=0, minute=0, second=0)

        fail_cnt = 0
        total_wh_rows = 0
        total_feeder_rows = 0
        dspm_active: set = set()
        spider_active: set = set()
        last_op: Dict[str, List[Dict[str, Any]]] = {}
        last_a30: Dict[str, List[Dict[str, Any]]] = {}
        last_rf: Dict[str, List[Dict[str, Any]]] = {}

        slice_span = int(68 / max(1, len(chunks)))
        for idx, (cs, ce) in enumerate(chunks, start=1):
            base_pct = 18 + int(68 * (idx - 1) / max(1, len(chunks)))
            lbl = f"[Lát {idx}/{len(chunks)}: {cs.strftime('%d/%m')}→{ce.strftime('%d/%m')}] " if len(chunks) > 1 else ""
            _update_sync("fetching", base_pct, f"{lbl}Đang kéo song song 3 luồng EVN ({len(dspm_codes)} TSVH + {len(a30_codes)} A30 + {len(spider_codes)} RF)...")
            c_op, c_a30, c_rf, fail_map, ok_map = _fetch_all_streams_concurrent(
                dspm_codes, a30_codes, spider_codes, cs, ce, base_pct=base_pct, span_pct=max(5, slice_span - 2), label_prefix=lbl
            )

            # Self-healing inline retry pass for transient failures inside the same slice
            total_transient = sum(len(v) for v in fail_map.values())
            if 0 < total_transient <= 80:
                _update_sync("retry", min(88, base_pct + slice_span - 1), f"{lbl}Phát hiện {total_transient} luồng lỗi mạng — đang tự tải lại ngay...")
                r_op, r_a30, r_rf, r_fail, r_ok = _fetch_all_streams_concurrent(
                    list(fail_map["tsvh_dspm"].keys()),
                    list(fail_map["a30_dspm"].keys()),
                    list(fail_map["tsvh_rf"].keys()),
                    cs, ce, base_pct=min(88, base_pct + slice_span - 1), span_pct=2, label_prefix=f"{lbl}[Tự bù] ",
                )
                for k, v in r_op.items():
                    if v: c_op[k] = v
                for k, v in r_a30.items():
                    if v: c_a30[k] = v
                for k, v in r_rf.items():
                    if v: c_rf[k] = v
                for stream_k in ("tsvh_dspm", "a30_dspm", "tsvh_rf"):
                    ok_map[stream_k].extend(r_ok[stream_k])
                    fail_map[stream_k] = r_fail[stream_k]

            fail_cnt += _record_fetch_failures("quick" if quick else "sync", cs.strftime("%Y-%m-%d"), ce.strftime("%Y-%m-%d"), fail_map, ok_map)

            # Persist Bronze Parquet + Gold Daily Warehouse IMMEDIATELY per slice so data is never lost
            _update_sync("warehouse", min(92, base_pct + slice_span), f"{lbl}Đang lưu Bronze Parquet & Kho chuỗi thời gian...")
            sl_wh = ingest_daily_warehouse(dspm_cat, spider_cat, c_op, c_a30, c_rf, save_bronze=True)
            total_wh_rows += sl_wh.get("daily_rows", 0)
            total_feeder_rows += sl_wh.get("feeder_daily_rows", 0)

            dspm_active |= {k for k, v in c_op.items() if v} | {k for k, v in c_a30.items() if v}
            spider_active |= {k for k, v in c_rf.items() if v}
            last_op, last_a30, last_rf = c_op, c_a30, c_rf

        wh_stats = {"daily_rows": total_wh_rows, "feeder_daily_rows": total_feeder_rows}

        _update_sync("audit", 94, "Đang đối soát & tự động phân loại điểm đo mới (Auto-Classify)...")
        audit_res = run_audit(dspm_cat, spider_cat, dspm_active, spider_active)
        master_sync_res = sync_master_from_evn(dspm_cat, spider_cat)

        _update_sync("analyze", 97, "Đang tổng hợp báo cáo phiên & KPI Xuất tuyến...")
        stats = analyze_and_save(run_id, end_dt, dspm_cat, spider_cat, last_op, last_a30, last_rf)

        conn = get_conn()
        conn.execute(
            "INSERT INTO audit_reports (run_id, summary_json, details_json) VALUES (?, ?, ?)",
            (run_id, json.dumps(audit_res["summary"], ensure_ascii=False), json.dumps(audit_res["details"], ensure_ascii=False)),
        )
        conn.execute(
            "UPDATE sync_runs SET finished_at=?, status=?, summary_json=? WHERE id=?",
            (
                datetime.now().isoformat(timespec="seconds"),
                "completed",
                json.dumps({"audit": audit_res["summary"], "master_sync": master_sync_res, "warehouse": wh_stats, "failures": fail_cnt, **stats}, ensure_ascii=False),
                run_id,
            ),
        )
        conn.commit()
        conn.close()
        done_msg = f"Hoàn tất {start_date} → {end_date}! DSPM: {stats['dspm_processed']}, RF: {stats['rf_processed']}, Lỗi chờ bù: {fail_cnt}"
        _update_sync("completed", 100, done_msg, False, run_id)
        if on_finish:
            on_finish(True, done_msg)
    except Exception as e:
        try:
            conn_err = get_conn()
            conn_err.execute(
                "UPDATE sync_runs SET finished_at=?, status=?, summary_json=? WHERE id=?",
                (datetime.now().isoformat(timespec="seconds"), "error", json.dumps({"error": str(e)}), run_id),
            )
            conn_err.commit()
            conn_err.close()
        except Exception:
            pass
        _update_sync("error", 0, f"Lỗi: {e}", False, run_id)
        if on_finish:
            on_finish(False, str(e))


@app.post("/api/sync/start")
def start_sync(req: SyncRequest):
    if os.getenv("VERCEL") or os.getenv("DISABLE_SCHEDULER"):
        raise HTTPException(status_code=400, detail="Chế độ Cloud (Vercel) không có VPN nội bộ Doxa2/TTHT — việc đồng bộ mới chạy tự động trên máy đơn vị.")
    with _sync_lock:
        if sync_state["running"]:
            raise HTTPException(status_code=409, detail="Đang có tiến trình đồng bộ chạy")
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = "Đang khởi tạo pipeline đồng bộ..."
    t = threading.Thread(target=_run_pipeline_bg, args=(req.start_date, req.end_date, req.limit_points, req.quick), daemon=True)
    t.start()
    return {"started": True, "message": "Đã khởi chạy pipeline tự động"}


@app.post("/api/sync/smart-quick")
def start_smart_quick_sync():
    """Zero-gap quick sync bridging any missing days (up to 90d, auto-chunked in 15d slices) from warehouse max_d up to today."""
    if os.getenv("VERCEL") or os.getenv("DISABLE_SCHEDULER"):
        raise HTTPException(status_code=400, detail="Chế độ Cloud (Vercel) không có VPN nội bộ Doxa2/TTHT — việc đồng bộ mới chạy tự động trên máy đơn vị.")
    start_date, end_date = compute_smart_quick_range(max_gap_days=90)
    with _sync_lock:
        if sync_state["running"]:
            raise HTTPException(status_code=409, detail="Đang có tiến trình đồng bộ chạy")
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = f"Đang tự vá & cập nhật kho {start_date} → {end_date}..."
    t = threading.Thread(target=_run_pipeline_bg, args=(start_date, end_date, None, True), daemon=True)
    t.start()
    return {"started": True, "start_date": start_date, "end_date": end_date, "message": f"Đang đồng bộ {start_date} → {end_date}"}


@app.get("/api/sync/status")
def get_sync_status():
    return sync_state


def _resolve_run_id(run_id: Optional[int]) -> Optional[int]:
    if run_id is not None:
        return run_id
    conn = get_conn()
    row = conn.execute("SELECT id FROM sync_runs WHERE status='completed' ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return row["id"] if row else None


@app.get("/api/dashboard/tba")
def dashboard_tba(
    run_id: Optional[int] = Query(None),
    he_thong: Optional[str] = Query(None),
    xt: Optional[str] = Query(None),
    tai_san: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
):
    rid = _resolve_run_id(run_id)
    if not rid:
        return {"run_id": None, "items": [], "count": 0}
    conn = get_conn()
    run_meta = conn.execute("SELECT id, start_date, end_date, finished_at FROM sync_runs WHERE id = ?", (rid,)).fetchone()
    sql = "SELECT * FROM tba_metrics WHERE run_id = ?"
    params: List[Any] = [rid]
    if he_thong:
        sql += " AND he_thong = ?"
        params.append(he_thong)
    if xt:
        sql += " AND xt = ?"
        params.append(xt)
    if tai_san:
        sql += " AND tai_san = ?"
        params.append(tai_san)
    if search:
        sql += " AND (ma_diem_do LIKE ? OR ten_dstb LIKE ? OR ten_diem_do LIKE ? OR tba_xt LIKE ?)"
        pat = f"%{search}%"
        params.extend([pat, pat, pat, pat])
    sql += " ORDER BY mang_tai_pct DESC NULLS LAST, ma_diem_do"
    rows = []
    for r in conn.execute(sql, params).fetchall():
        item = dict(r)
        if item.get("optimal_json"):
            item["optimal"] = json.loads(item["optimal_json"])
        if item.get("q_ngay_json"):
            item["q_ngay"] = json.loads(item["q_ngay_json"])
        rows.append(item)
    conn.close()
    return {"run_id": rid, "run_meta": dict(run_meta) if run_meta else None, "count": len(rows), "items": rows}


@app.get("/api/dashboard/cspk-xt")
def dashboard_cspk_xt(run_id: Optional[int] = Query(None)):
    rid = _resolve_run_id(run_id)
    if not rid:
        return {"run_id": None, "items": []}
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM cspk_xt_metrics WHERE run_id = ? ORDER BY id", (rid,)).fetchall()]
    conn.close()
    return {"run_id": rid, "items": rows}


@app.get("/api/audit/latest")
def audit_latest(run_id: Optional[int] = Query(None)):
    rid = _resolve_run_id(run_id)
    if not rid:
        return {"run_id": None, "summary": {}, "details": {}}
    conn = get_conn()
    row = conn.execute("SELECT * FROM audit_reports WHERE run_id = ? ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
    conn.close()
    if not row:
        return {"run_id": rid, "summary": {}, "details": {}}
    return {
        "run_id": rid,
        "summary": json.loads(row["summary_json"]),
        "details": json.loads(row["details_json"]),
    }


@app.get("/api/audit/logs")
def get_audit_logs(limit: int = Query(100, ge=1, le=500)):
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    conn.close()
    return {"items": rows}


@app.get("/api/export/excel")
def export_excel_report(run_id: Optional[int] = Query(None)):
    rid = _resolve_run_id(run_id)
    if not rid:
        raise HTTPException(status_code=404, detail="Chưa có dữ liệu đồng bộ để xuất Excel")
    buf = build_run_excel_bytes(rid)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=BaoCao_VanHanh_Run{rid}.xlsx"},
    )


def _sync_bu_ha(conn, code: str, has_bu_ha: Optional[bool]) -> None:
    c = (code or "").strip()
    if not c or has_bu_ha is None:
        return
    if has_bu_ha:
        conn.execute("INSERT OR IGNORE INTO master_bu_ha (ma_diem_do) VALUES (?)", (c,))
    else:
        conn.execute("DELETE FROM master_bu_ha WHERE ma_diem_do=?", (c,))


@app.get("/api/master/tba")
def get_master_tba(
    status: Optional[str] = Query(None),
    tai_san: Optional[str] = Query(None),
    xt: Optional[str] = Query(None),
    missing_only: bool = Query(False),
    empty_code: bool = Query(False),
    name_mismatch: bool = False,
    sdm_suspect: bool = False,
    not_in_evn: bool = False,
    sdnl_diff: bool = False,
    audit_filter: Optional[str] = None,
    search: Optional[str] = Query(None),
):
    from app.services.master_sync import _extract_codes
    from app.services.sdnl_parser import get_cached_sdnl_catalog, match_sdnl_for_row, normalize_vn
    import unicodedata

    conn = get_conn()
    bu_set = {r["ma_diem_do"] for r in conn.execute("SELECT ma_diem_do FROM master_bu_ha").fetchall()}
    smax_map = {r[0]: float(r[1] or 0.0) for r in conn.execute("SELECT ma_diem_do, MAX(s_max) FROM tba_daily_stats GROUP BY ma_diem_do").fetchall()}
    evn_map = {}
    for _, dj in conn.execute("SELECT app_name, data_json FROM evn_catalog_cache").fetchall():
        try:
            for item in json.loads(dj or "[]"):
                c = (item.get("MaDiemDo") or "").strip()
                if c:
                    evn_map[c] = item
        except Exception:
            pass

    sdnl_cat = get_cached_sdnl_catalog()
    sdnl_items = sdnl_cat.get("items") or []

    raw_rows = [dict(r) for r in conn.execute("SELECT * FROM master_tba ORDER BY CASE status WHEN 'auto_new' THEN 0 WHEN 'inactive_on_evn' THEN 1 ELSE 2 END, id DESC").fetchall()]
    auto_new_by_norm = {}
    for r in raw_rows:
        if r.get("status") == "auto_new" and (r.get("ma_diem_do") or "").strip():
            nk = normalize_vn(r.get("ten_tba") or "")
            if nk:
                auto_new_by_norm.setdefault(nk, r)

    all_rows = []
    for d in raw_rows:
        code = (d.get("ma_diem_do") or "").strip()
        d["has_bu_ha"] = bool(code and code in bu_set)
        d["hsn"] = d.get("hsn") or 1.0
        ev = evn_map.get(code)
        d["evn_found"] = bool(ev)
        d["evn_ten"] = unicodedata.normalize("NFC", " ".join((ev.get("TenDiemDo") or "").split())) if ev else ""
        d["evn_dia_chi"] = (ev.get("DiaChi") or "").strip() if ev else ""
        d["evn_hsn"] = float(ev.get("HSN")) if (ev and ev.get("HSN") is not None) else None
        d["evn_tchat"] = (ev.get("TchatDdo") or "").strip().upper() if ev else ""
        ev_mp, ev_clean = _extract_codes(d["evn_ten"], d.get("tai_san") == "Đầu nguồn") if d["evn_ten"] else ("", "")
        d["evn_ma_phu"] = ev_mp
        d["evn_clean_name"] = ev_clean
        cur_ten = unicodedata.normalize("NFC", " ".join((d.get("ten_tba") or "").split()))
        vflags = {f.strip() for f in (d.get("verified_flags") or "").split(",") if f.strip()}
        d["name_verified"] = "name_ok" in vflags
        d["sdm_verified"] = "sdm_ok" in vflags
        d["sdnl_verified"] = "sdnl_ok" in vflags
        d["name_mismatch"] = bool(not d["name_verified"] and ev and d["evn_ten"] and cur_ten and cur_ten.lower() not in d["evn_ten"].lower())
        d["tai_san_mismatch"] = bool(
            ev and d["evn_tchat"] and (
                (d["evn_tchat"] == "CC" and d.get("tai_san") != "Ngành điện")
                or (d["evn_tchat"] in ("CD", "KH") and d.get("tai_san") == "Ngành điện")
            )
        )
        sdm_val = float(d["sdm"]) if d.get("sdm") else 0.0
        hsn_cmp = d["evn_hsn"] if d["evn_hsn"] is not None else float(d["hsn"])
        d["sdm_hsn_suspect"] = bool(
            not d["sdm_verified"]
            and d["evn_found"]
            and d.get("tai_san") != "Đầu nguồn"
            and sdm_val > 0
            and ((sdm_val <= 100 and hsn_cmp >= 80) or (sdm_val >= 250 and hsn_cmp <= 30))
        )

        sdnl_rec = match_sdnl_for_row(d, ev_clean, ev_mp, sdnl_items, sdnl_cat) if (d["evn_found"] and d.get("tai_san") != "Đầu nguồn") else None
        d["sdnl_found"] = bool(sdnl_rec)
        d["sdnl_t_code"] = sdnl_rec["t_code"] if sdnl_rec else ""
        d["sdnl_ten"] = sdnl_rec["ten"] if sdnl_rec else ""
        d["sdnl_sdm"] = sdnl_rec["sdm"] if sdnl_rec else None
        d["sdnl_xt"] = sdnl_rec["xt"] if sdnl_rec else ""
        d["sdnl_score"] = sdnl_rec["match_score"] if sdnl_rec else 0.0
        d["real_s_max"] = round(smax_map.get(code, 0.0), 1)
        d["sdm_mismatch_sdnl"] = bool(not d["sdnl_verified"] and sdnl_rec and sdnl_rec.get("sdm") and sdm_val > 0 and float(sdnl_rec["sdm"]) != sdm_val)
        d["xt_mismatch_sdnl"] = bool(not d["sdnl_verified"] and sdnl_rec and sdnl_rec.get("xt") and (d.get("xt") or "").strip() and sdnl_rec["xt"] != (d.get("xt") or "").strip())
        d["sdnl_diff"] = bool(d["sdm_mismatch_sdnl"] or d["xt_mismatch_sdnl"])

        hint = ""
        if d["sdm_mismatch_sdnl"] and sdnl_rec and sdnl_rec.get("sdm"):
            s_sdnl = float(sdnl_rec["sdm"])
            if d["real_s_max"] > sdm_val * 1.15 and d["real_s_max"] <= s_sdnl * 1.15:
                hint = f"Ưu tiên SĐNL {int(s_sdnl)}kVA (khớp tải thực {d['real_s_max']}kVA)"
            elif sdm_val <= 100 and hsn_cmp >= 80 and s_sdnl >= 160:
                hint = f"Ưu tiên SĐNL {int(s_sdnl)}kVA (khớp HSN {int(hsn_cmp)})"
            elif d["real_s_max"] > s_sdnl * 1.25 and d["real_s_max"] <= sdm_val * 1.1:
                hint = f"Ưu tiên Master {int(sdm_val)}kVA (tải thực {d['real_s_max']}kVA)"
            else:
                hint = "Đối chiếu thực tế tại trạm"
        d["consensus_hint"] = hint

        is_missing = bool(not code or (d.get("tai_san") != "Đầu nguồn" and (not d.get("xt") or not d.get("sdm"))))
        is_sdm_xt_diff = bool(d["sdnl_diff"] or d["sdm_hsn_suspect"])
        d["audit_missing"] = is_missing
        d["audit_sdm_xt"] = is_sdm_xt_diff
        d["is_not_in_evn"] = bool(code and not d["evn_found"])

        merge_cand = auto_new_by_norm.get(normalize_vn(cur_ten)) if (not code and cur_ten) else None
        d["merge_code"] = merge_cand["ma_diem_do"] if merge_cand else ""

        prop_ten, prop_mp, prop_xt, prop_sdm = "", "", "", None
        prop_label = ""
        verify_flag = ""
        if d["is_not_in_evn"]:
            d["audit_kind"] = "not_in_evn"
        elif is_sdm_xt_diff:
            d["audit_kind"] = "sdm_xt_diff"
            if d["sdnl_diff"] and sdnl_rec:
                prop_sdm = sdnl_rec.get("sdm") if d["sdm_mismatch_sdnl"] else None
                prop_xt = sdnl_rec.get("xt") if d["xt_mismatch_sdnl"] else ""
                parts = []
                if prop_sdm:
                    parts.append(f"{int(prop_sdm)}kVA")
                if prop_xt:
                    parts.append(prop_xt)
                prop_label = f"SĐNL đề xuất: {' • '.join(parts)}" + (f" ({hint})" if hint else "")
                verify_flag = "sdnl_ok"
            else:
                prop_label = f"Nghi lệch Sđm ({int(sdm_val)}kVA vs HSN {int(hsn_cmp)})"
                verify_flag = "sdm_ok"
        elif d["name_mismatch"]:
            d["audit_kind"] = "name_diff"
            prop_ten = ev_clean or d["evn_ten"]
            prop_mp = ev_mp
            sdnl_note = f" | SĐNL: {d['sdnl_ten']}" if d["sdnl_ten"] else ""
            prop_label = f"EVN: {d['evn_ten']}{sdnl_note}"
            verify_flag = "name_ok"
        elif is_missing:
            d["audit_kind"] = "missing"
            if not code and d["merge_code"]:
                prop_label = f"Trùng tên Doxa2 mới: {d['merge_code']}"
            elif sdnl_rec and (sdnl_rec.get("sdm") or sdnl_rec.get("xt")):
                prop_sdm = sdnl_rec.get("sdm") if not d.get("sdm") else None
                prop_xt = sdnl_rec.get("xt") if not d.get("xt") else ""
                if prop_sdm or prop_xt:
                    prop_label = f"Điền theo SĐNL: {int(prop_sdm) if prop_sdm else ''}kVA {prop_xt}".strip()
        else:
            d["audit_kind"] = "ok"

        d["proposed_ten"] = prop_ten
        d["proposed_mp"] = prop_mp
        d["proposed_xt"] = prop_xt
        d["proposed_sdm"] = prop_sdm
        d["proposed_label"] = prop_label
        d["verify_flag"] = verify_flag
        all_rows.append(d)
    xt_opts = [r[0] for r in conn.execute("SELECT DISTINCT xt FROM master_tba WHERE xt IS NOT NULL AND xt != '' ORDER BY xt").fetchall()]
    sdm_opts = [r[0] for r in conn.execute("SELECT DISTINCT sdm FROM master_idm_mba ORDER BY sdm").fetchall()]
    conn.close()

    counts = {
        "total": len(all_rows),
        "auto_new": sum(1 for r in all_rows if r.get("status") == "auto_new"),
        "inactive_on_evn": sum(1 for r in all_rows if r.get("status") == "inactive_on_evn"),
        "missing_info": sum(
            1 for r in all_rows
            if r.get("tai_san") != "Đầu nguồn" and (not r.get("xt") or not r.get("sdm"))
        ),
        "empty_code": sum(1 for r in all_rows if not (r.get("ma_diem_do") or "").strip()),
        "name_mismatch": sum(1 for r in all_rows if r.get("name_mismatch")),
        "sdm_suspect": sum(1 for r in all_rows if r.get("sdm_hsn_suspect")),
        "not_in_evn": sum(1 for r in all_rows if r.get("is_not_in_evn")),
        "sdnl_diff": sum(1 for r in all_rows if r.get("sdnl_diff")),
        "audit_missing": sum(1 for r in all_rows if r.get("audit_missing")),
        "audit_name": sum(1 for r in all_rows if r.get("name_mismatch")),
        "audit_sdm_xt": sum(1 for r in all_rows if r.get("audit_sdm_xt")),
        "audit_tai_san": sum(1 for r in all_rows if r.get("tai_san_mismatch")),
    }

    filtered = []
    q = (search or "").strip().lower()
    for r in all_rows:
        if status and r.get("status") != status:
            continue
        if tai_san and r.get("tai_san") != tai_san:
            continue
        if xt and r.get("xt") != xt:
            continue
        if missing_only and (r.get("tai_san") == "Đầu nguồn" or (r.get("xt") and r.get("sdm"))):
            continue
        if empty_code and (r.get("ma_diem_do") or "").strip():
            continue
        if name_mismatch and not r.get("name_mismatch"):
            continue
        if sdm_suspect and not r.get("sdm_hsn_suspect"):
            continue
        if not_in_evn and not r.get("is_not_in_evn"):
            continue
        if sdnl_diff and not r.get("sdnl_diff"):
            continue
        if audit_filter == "missing" and not r.get("audit_missing"):
            continue
        if audit_filter == "empty_code" and (r.get("ma_diem_do") or "").strip():
            continue
        if audit_filter == "name_diff" and not r.get("name_mismatch"):
            continue
        if audit_filter == "sdm_xt_diff" and not r.get("audit_sdm_xt"):
            continue
        if audit_filter == "not_in_evn" and not r.get("is_not_in_evn"):
            continue
        if audit_filter == "tai_san_diff" and not r.get("tai_san_mismatch"):
            continue
        if q and q not in f"{r.get('ma_diem_do','')} {r.get('ten_tba','')} {r.get('evn_ten','')} {r.get('sdnl_ten','')} {r.get('ma_phu','')} {r.get('xt','')}".lower():
            continue
        filtered.append(r)

    return {"counts": counts, "xt_options": xt_opts, "sdm_options": sdm_opts, "items": filtered}


@app.get("/api/master/history/{ma_diem_do}")
def get_master_asset_history(ma_diem_do: str):
    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM master_asset_history WHERE ma_diem_do=? ORDER BY effective_from DESC, id DESC",
            (ma_diem_do,),
        ).fetchall()
    ]
    conn.close()
    return {"ma_diem_do": ma_diem_do, "items": rows}


@app.post("/api/master/sync-evn")
def sync_master_evn_now():
    try:
        evn_auth.get_token()
        dspm_cat = evn_fetcher.fetch_catalog("DSPM")
        rf_all = evn_fetcher.fetch_catalog("RFSPIDER")
        spider_cat = [x for x in rf_all if str(x.get("MaSoGcs") or "").upper() == "DAUNGUON"]
        res = sync_master_from_evn(dspm_cat, spider_cat)
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/master/tba")
def create_master_tba(body: MasterTbaCreate):
    code = (body.ma_diem_do or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Mã điểm đo không được để trống")
    conn = get_conn()
    cur = conn.cursor()
    dup = cur.execute("SELECT id FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
    if dup:
        conn.close()
        raise HTTPException(status_code=409, detail=f"Mã điểm đo {code} đã tồn tại trong DU LIEU TBA")
    now = datetime.now().isoformat(timespec="seconds")
    hsn_val = float(body.hsn or 1.0)
    note_val = body.note or "Thêm thủ công trên Siêu Web App"
    cur.execute(
        """
        INSERT INTO master_tba (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, source, status, note, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'MANUAL', 'active', ?, ?)
        """,
        (code, body.ten_tba.strip(), (body.ma_phu or "").strip(), (body.xt or "").strip(), body.tai_san, body.sdm, hsn_val, note_val, now),
    )
    row_id = cur.lastrowid
    _sync_bu_ha(conn, code, body.has_bu_ha)
    record_asset_version(
        conn,
        code,
        body.ten_tba.strip(),
        (body.ma_phu or "").strip(),
        (body.xt or "").strip(),
        body.tai_san,
        body.sdm,
        effective_from=body.effective_from,
        reason=body.reason or "Thêm trạm thủ công trên Web (SCD Type 2)",
        hsn=hsn_val,
    )
    log_audit(
        "CREATE_MASTER_TBA",
        code,
        {"ten_tba": body.ten_tba, "xt": body.xt, "sdm": body.sdm, "tai_san": body.tai_san, "hsn": hsn_val, "has_bu_ha": body.has_bu_ha},
        conn=conn,
    )
    conn.commit()
    conn.close()
    return {"success": True, "id": row_id, "ma_diem_do": code}


@app.put("/api/master/tba/{row_id}")
def update_master_tba(row_id: int, body: MasterTbaUpdate):
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM master_tba WHERE id=?", (row_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy trạm")
    old_data = dict(row)
    code = (body.ma_diem_do if body.ma_diem_do is not None else old_data.get("ma_diem_do") or "").strip()
    if code:
        dup = cur.execute("SELECT id FROM master_tba WHERE ma_diem_do=? AND id!=?", (code, row_id)).fetchone()
        if dup:
            conn.close()
            raise HTTPException(status_code=409, detail=f"Mã điểm đo {code} đã thuộc về trạm khác (ID {dup['id']})")
    ten = unicodedata.normalize("NFC", " ".join((body.ten_tba if body.ten_tba is not None else (old_data.get("ten_tba") or "")).split()))
    mp = body.ma_phu if body.ma_phu is not None else (old_data.get("ma_phu") or "")
    xt_val = body.xt if body.xt is not None else (old_data.get("xt") or "")
    ts_val = body.tai_san if body.tai_san is not None else (old_data.get("tai_san") or "Ngành điện")
    hsn_val = float(body.hsn if body.hsn is not None else (old_data.get("hsn") or 1.0))
    note_val = body.note if body.note is not None else "Đã duyệt / chỉnh sửa thủ công trên Web"
    vflags = {f.strip() for f in (old_data.get("verified_flags") or "").split(",") if f.strip()}
    if ten != (old_data.get("ten_tba") or "").strip():
        vflags.discard("name_ok")
    if body.sdm != old_data.get("sdm"):
        vflags.discard("sdm_ok")
        vflags.discard("sdnl_ok")
    if xt_val != (old_data.get("xt") or "").strip():
        vflags.discard("sdnl_ok")
    cur.execute(
        """
        UPDATE master_tba
        SET ma_diem_do=?, ten_tba=?, ma_phu=?, xt=?, tai_san=?, sdm=?, hsn=?, status=?, note=?, verified_flags=?, updated_at=?
        WHERE id=?
        """,
        (code, ten, mp, xt_val, ts_val, body.sdm, hsn_val, body.status or "active", note_val, ",".join(sorted(vflags)), datetime.now().isoformat(timespec="seconds"), row_id),
    )
    _sync_bu_ha(conn, code, body.has_bu_ha)
    if code:
        record_asset_version(
            conn,
            code,
            ten,
            mp,
            xt_val,
            ts_val,
            body.sdm,
            effective_from=body.effective_from,
            reason=body.reason or "Điều chỉnh thủ công trên Web (SCD Type 2)",
            hsn=hsn_val,
        )
    log_audit(
        "UPDATE_MASTER_TBA",
        code or str(row_id),
        {"before": {"xt": old_data.get("xt"), "sdm": old_data.get("sdm"), "tai_san": old_data.get("tai_san")}, "after": {"ma_diem_do": code, "xt": xt_val, "sdm": body.sdm, "tai_san": ts_val, "hsn": hsn_val, "has_bu_ha": body.has_bu_ha}},
        conn=conn,
    )
    conn.commit()
    conn.close()
    return {"success": True, "id": row_id}


class MasterVerifyRequest(BaseModel):
    flag: str


class MasterBulkEvnNamesRequest(BaseModel):
    row_ids: List[int]


@app.post("/api/master/tba/{row_id}/verify")
def verify_master_tba_flag(row_id: int, body: MasterVerifyRequest):
    if body.flag not in ("name_ok", "sdm_ok", "sdnl_ok"):
        raise HTTPException(status_code=400, detail="Cờ xác nhận không hợp lệ")
    conn = get_conn()
    row = conn.execute("SELECT ma_diem_do, verified_flags FROM master_tba WHERE id=?", (row_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy trạm")
    flags = {f.strip() for f in (row["verified_flags"] or "").split(",") if f.strip()}
    flags.add(body.flag)
    new_flags = ",".join(sorted(flags))
    conn.execute("UPDATE master_tba SET verified_flags=?, updated_at=? WHERE id=?", (new_flags, datetime.now().isoformat(timespec="seconds"), row_id))
    log_audit("VERIFY_MASTER_TBA", row["ma_diem_do"] or str(row_id), {"flag": body.flag, "verified_flags": new_flags}, conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "id": row_id, "verified_flags": new_flags}


@app.post("/api/master/tba/bulk-evn-names")
def bulk_apply_evn_names(body: MasterBulkEvnNamesRequest):
    from app.services.master_sync import _extract_codes

    if not body.row_ids:
        return {"success": True, "updated": 0}
    conn = get_conn()
    evn_map = {}
    for _, dj in conn.execute("SELECT app_name, data_json FROM evn_catalog_cache").fetchall():
        try:
            for item in json.loads(dj or "[]"):
                c = (item.get("MaDiemDo") or "").strip()
                if c:
                    evn_map[c] = item
        except Exception:
            pass
    updated = 0
    now_str = datetime.now().isoformat(timespec="seconds")
    for rid in body.row_ids:
        row = conn.execute("SELECT * FROM master_tba WHERE id=?", (rid,)).fetchone()
        if not row:
            continue
        code = (row["ma_diem_do"] or "").strip()
        ev = evn_map.get(code)
        if not ev or not ev.get("TenDiemDo"):
            continue
        ev_mp, ev_clean = _extract_codes(ev["TenDiemDo"], row["tai_san"] == "Đầu nguồn")
        new_mp = (row["ma_phu"] or "").strip() or ev_mp
        conn.execute(
            "UPDATE master_tba SET ten_tba=?, ma_phu=?, note=?, updated_at=? WHERE id=?",
            (ev_clean, new_mp, "Đồng bộ Tên TBA theo Doxa2", now_str, rid),
        )
        updated += 1
    log_audit("BULK_EVN_NAMES", f"{updated} TBA", {"row_ids": body.row_ids}, conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "updated": updated}


@app.post("/api/master/tba/bulk-update")
def bulk_update_master_tba(body: MasterBulkUpdateRequest):
    if not body.row_ids:
        raise HTTPException(status_code=400, detail="Chưa chọn trạm nào để cập nhật")
    conn = get_conn()
    cur = conn.cursor()
    now = datetime.now().isoformat(timespec="seconds")
    updated = 0
    for rid in body.row_ids:
        row = cur.execute("SELECT * FROM master_tba WHERE id=?", (rid,)).fetchone()
        if not row:
            continue
        old = dict(row)
        code = (old.get("ma_diem_do") or "").strip()
        ten = old.get("ten_tba") or ""
        mp = old.get("ma_phu") or ""
        xt_val = body.xt if (body.xt is not None and body.xt != "") else (old.get("xt") or "")
        ts_val = body.tai_san if (body.tai_san is not None and body.tai_san != "") else (old.get("tai_san") or "Ngành điện")
        sdm_val = body.sdm if body.sdm is not None else old.get("sdm")
        hsn_val = float(body.hsn if body.hsn is not None else (old.get("hsn") or 1.0))
        st_val = body.status if (body.status is not None and body.status != "") else (old.get("status") or "active")
        cur.execute(
            "UPDATE master_tba SET xt=?, tai_san=?, sdm=?, hsn=?, status=?, note=?, updated_at=? WHERE id=?",
            (xt_val, ts_val, sdm_val, hsn_val, st_val, "Cập nhật hàng loạt trên Web", now, rid),
        )
        _sync_bu_ha(conn, code, body.has_bu_ha)
        if code:
            record_asset_version(
                conn, code, ten, mp, xt_val, ts_val, sdm_val,
                effective_from=body.effective_from,
                reason=body.reason or "Cập nhật hàng loạt trên Web",
                hsn=hsn_val,
            )
        updated += 1
    log_audit("BULK_UPDATE_MASTER_TBA", f"{updated} TBA", {"row_ids_count": len(body.row_ids), "xt": body.xt, "tai_san": body.tai_san, "sdm": body.sdm, "has_bu_ha": body.has_bu_ha}, conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "updated": updated}


@app.post("/api/master/import-excel")
async def import_master_tba_excel(request: Request):
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="File Excel rỗng")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Không đọc được file .xlsx: {e}")

    ws = wb["DU LIEU TBA"] if "DU LIEU TBA" in wb.sheetnames else wb.active
    rows_iter = ws.iter_rows(values_only=True)
    try:
        headers = [str(h or "").strip().lower() for h in next(rows_iter)]
    except StopIteration:
        raise HTTPException(status_code=400, detail="Sheet Excel không có dòng tiêu đề")

    def _col(names):
        for n in names:
            for idx, h in enumerate(headers):
                if h == n or n in h:
                    return idx
        return -1

    c_id = _col(["id"])
    c_code = _col(["madiemdo", "mã đđ", "ma_diem_do", "mã điểm đo"])
    c_ten = _col(["tên trạm biến áp", "ten_tba", "tên tba", "tên đstb"])
    c_mp = _col(["mã phụ", "ma_phu", "t.xxx"])
    c_xt = _col(["xt", "xuất tuyến"])
    c_ts = _col(["tài sản", "tai_san"])
    c_sdm = _col(["tổng cs", "sđm", "sdm"])
    c_hsn = _col(["hsn"])
    c_bu = _col(["dàn bù", "bu ha"])
    c_st = _col(["trạng thái", "status"])
    c_vf = _col(["đã xác nhận", "verified_flags"])
    c_note = _col(["ghi chú", "note"])

    if c_code < 0 and c_id < 0:
        raise HTTPException(status_code=400, detail="File Excel thiếu cột MADIEMDO hoặc ID")

    conn = get_conn()
    cur = conn.cursor()
    now = datetime.now().isoformat(timespec="seconds")
    updated = inserted = 0
    for row in rows_iter:
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        rid = int(row[c_id]) if (c_id >= 0 and row[c_id] is not None and str(row[c_id]).strip().isdigit()) else None
        code = str(row[c_code] or "").strip() if c_code >= 0 else ""
        ten = str(row[c_ten] or "").strip() if c_ten >= 0 else ""
        mp = str(row[c_mp] or "").strip() if c_mp >= 0 else ""
        xt_val = str(row[c_xt] or "").strip() if c_xt >= 0 else ""
        ts_val = str(row[c_ts] or "").strip() if c_ts >= 0 else "Ngành điện"
        sdm_raw = row[c_sdm] if c_sdm >= 0 else None
        sdm_val = float(sdm_raw) if (sdm_raw is not None and str(sdm_raw).strip() != "") else None
        hsn_raw = row[c_hsn] if c_hsn >= 0 else None
        hsn_val = float(hsn_raw) if (hsn_raw is not None and str(hsn_raw).strip() != "") else 1.0
        bu_raw = str(row[c_bu] or "").strip().lower() if c_bu >= 0 else ""
        has_bu = True if bu_raw in ("có", "co", "1", "true", "x") else (False if bu_raw in ("không", "khong", "0", "false") else None)
        st_val = str(row[c_st] or "").strip() if c_st >= 0 else ""
        vf_val = str(row[c_vf] or "").strip() if c_vf >= 0 else None
        note_val = str(row[c_note] or "Nhập từ Excel DU LIEU TBA").strip() if c_note >= 0 else "Nhập từ Excel DU LIEU TBA"

        existing = None
        if rid is not None:
            existing = cur.execute("SELECT id, status, verified_flags FROM master_tba WHERE id=?", (rid,)).fetchone()
        if existing is None and code:
            existing = cur.execute("SELECT id, status, verified_flags FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()

        if existing:
            keep_st = st_val or (existing["status"] or "active")
            keep_vf = vf_val if vf_val is not None else (existing["verified_flags"] or "")
            cur.execute(
                "UPDATE master_tba SET ma_diem_do=?, ten_tba=?, ma_phu=?, xt=?, tai_san=?, sdm=?, hsn=?, status=?, note=?, verified_flags=?, updated_at=? WHERE id=?",
                (code, ten, mp, xt_val, ts_val or "Ngành điện", sdm_val, hsn_val, keep_st, note_val, keep_vf, now, existing["id"]),
            )
            updated += 1
        elif code or ten:
            cur.execute(
                "INSERT INTO master_tba (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, source, status, note, verified_flags, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'EXCEL_IMPORT', ?, ?, ?, ?)",
                (code, ten, mp, xt_val, ts_val or "Ngành điện", sdm_val, hsn_val, st_val or "active", note_val, vf_val or "", now),
            )
            inserted += 1

        _sync_bu_ha(conn, code, has_bu)
        if code:
            record_asset_version(conn, code, ten, mp, xt_val, ts_val or "Ngành điện", sdm_val, reason="Cập nhật hàng loạt từ Excel", hsn=hsn_val)

    log_audit("IMPORT_MASTER_EXCEL", f"{updated + inserted} TBA", {"updated": updated, "inserted": inserted}, conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "updated": updated, "inserted": inserted}


@app.delete("/api/master/tba/{row_id}")
def delete_master_tba(row_id: int):
    conn = get_conn()
    row = conn.execute("SELECT ma_diem_do, ten_tba FROM master_tba WHERE id=?", (row_id,)).fetchone()
    conn.execute("DELETE FROM master_tba WHERE id=?", (row_id,))
    if row:
        code = (row["ma_diem_do"] or "").strip()
        if code and not conn.execute("SELECT 1 FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone():
            conn.execute("DELETE FROM master_bu_ha WHERE ma_diem_do=?", (code,))
        log_audit("DELETE_MASTER_TBA", code or str(row_id), {"ten_tba": row["ten_tba"]}, conn=conn)
    conn.commit()
    conn.close()
    return {"success": True}


@app.get("/api/master/export-tba")
def export_master_tba_excel():
    buf = build_master_tba_excel_bytes()
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=DU_LIEU_TBA_Chuan.xlsx"},
    )


_sync_abort_event = threading.Event()


def _run_backfill_bg(days: int, limit_points: Optional[int]) -> None:
    try:
        _sync_abort_event.clear()
        if days >= 90:
            try:
                from app.services.data_ops_service import create_db_backup
                create_db_backup(f"pre_backfill_{days}d")
            except Exception:
                pass
        _update_sync("auth", 3, f"Đang đăng nhập Doxa2 để tải bù {days} ngày lịch sử...")
        evn_auth.get_token(force_refresh=True)
        dspm_cat = evn_fetcher.fetch_catalog("DSPM")
        rf_all = evn_fetcher.fetch_catalog("RFSPIDER")
        spider_cat = [x for x in rf_all if str(x.get("MaSoGcs") or "").upper() == "DAUNGUON"]
        sync_master_from_evn(dspm_cat, spider_cat)

        conn_xt = get_conn()
        xt_codes = [r["ma_diem_do"] for r in conn_xt.execute("SELECT ma_diem_do FROM master_xt_cspk").fetchall()]
        conn_xt.close()

        dspm_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in dspm_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]
        spider_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in spider_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]
        if limit_points and limit_points > 0:
            dspm_codes = dspm_codes[:limit_points]
            spider_codes = spider_codes[:limit_points]
        a30_codes = list(dict.fromkeys(dspm_codes + xt_codes + list(DMT_478_TAN_CODES)))

        end_cursor = datetime.now().replace(hour=23, minute=59, second=59) - timedelta(days=1)
        start_limit = (end_cursor - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0)
        chunk_days = 15
        chunks = []
        cur_end = end_cursor
        while cur_end >= start_limit:
            cur_start = max(start_limit, (cur_end - timedelta(days=chunk_days - 1)).replace(hour=0, minute=0, second=0))
            chunks.append((cur_start, cur_end))
            cur_end = cur_start - timedelta(days=1)

        total_saved = 0
        total_fails = 0
        slice_span = int(90 / max(1, len(chunks)))
        for idx, (cs, ce) in enumerate(chunks, start=1):
            if _sync_abort_event.is_set():
                _update_sync("aborted", int(5 + 90 * (idx - 1) / max(1, len(chunks))), f"Đã dừng an toàn tại đợt {idx - 1}/{len(chunks)} (đã lưu {total_saved} bản ghi).", False)
                return
            base_pct = 5 + int(90 * (idx - 1) / max(1, len(chunks)))
            lbl = f"[Đợt {idx}/{len(chunks)}: {cs.strftime('%d/%m')}→{ce.strftime('%d/%m')}] "
            _update_sync("backfill", base_pct, f"{lbl}Đang kéo song song...")
            d_op, d_a30, s_tsvh, fail_map, ok_map = _fetch_all_streams_concurrent(
                dspm_codes, a30_codes, spider_codes, cs, ce, base_pct=base_pct, span_pct=max(5, slice_span - 2), label_prefix=lbl
            )
            total_fails += _record_fetch_failures("backfill", cs.strftime("%Y-%m-%d"), ce.strftime("%Y-%m-%d"), fail_map, ok_map)
            res = ingest_daily_warehouse(dspm_cat, spider_cat, d_op, d_a30, s_tsvh, save_bronze=True)
            total_saved += res["daily_rows"]

        _update_sync("completed", 100, f"Nạp bù hoàn tất! Đã lưu {total_saved} bản ghi ngày (+ Bronze Parquet), Lỗi chờ bù: {total_fails}.", False)
    except Exception as e:
        _update_sync("error", 0, f"Lỗi nạp bù: {e}", False)


def _run_retry_failures_bg() -> None:
    try:
        conn = get_conn()
        pending = [dict(r) for r in conn.execute("SELECT * FROM sync_failures WHERE status='pending' ORDER BY id ASC").fetchall()]
        conn.close()
        if not pending:
            _update_sync("completed", 100, "Không có công tơ lỗi nào cần bù!", False)
            return

        _update_sync("auth", 10, f"Đang đăng nhập EVN để thử lại {len(pending)} lượt công tơ lỗi...")
        evn_auth.get_token(force_refresh=True)
        dspm_cat, spider_cat = _load_or_fetch_catalogs(use_cache=True)

        groups: Dict[tuple[str, str], Dict[str, List[str]]] = {}
        for f in pending:
            g = groups.setdefault((f["start_date"], f["end_date"]), {"tsvh_dspm": [], "a30_dspm": [], "tsvh_rf": []})
            if f["stream_type"] in g:
                g[f["stream_type"]].append(f["ma_diem_do"])

        recovered = 0
        remaining = 0
        for idx, ((sd, ed), streams) in enumerate(groups.items(), start=1):
            s_dt = datetime.strptime(sd, "%Y-%m-%d").replace(hour=0, minute=0, second=0)
            e_dt = datetime.strptime(ed, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            _update_sync("retry", 15 + int(75 * idx / max(1, len(groups))), f"Đang bù nhóm {sd} → {ed}...")
            d_op, d_a30, s_tsvh, fail_map, ok_map = _fetch_all_streams_concurrent(
                streams["tsvh_dspm"], streams["a30_dspm"], streams["tsvh_rf"], s_dt, e_dt,
                base_pct=20, span_pct=65, label_prefix=f"[Retry {sd}] ",
            )
            ingest_daily_warehouse(dspm_cat, spider_cat, d_op, d_a30, s_tsvh, save_bronze=True)
            remaining += _record_fetch_failures("retry", sd, ed, fail_map, ok_map)
            recovered += sum(len(v) for v in ok_map.values())

        log_audit("RETRY_FAILURES", f"{recovered}_ok", {"recovered": recovered, "still_pending": remaining})
        _update_sync("completed", 100, f"Thử lại xong: khôi phục {recovered} luồng, còn chờ bù: {remaining}.", False)
    except Exception as e:
        _update_sync("error", 0, f"Lỗi khi bù: {e}", False)


@app.get("/api/warehouse/coverage")
def warehouse_coverage(response: Response):
    from app.db.firebase_sync import fb_get_json, fb_is_enabled
    from app.services.lv_doxa_loader import CURRENT_LV_SYNC_VER
    response.headers["Cache-Control"] = "no-store, max-age=0"
    cov = get_warehouse_coverage()
    conn = get_conn()
    lv_doxa_last_at = None
    lv_missing_tbas = []
    lv_cust_total = 0
    lv_cust_actual = 0
    lv_synced_tbas = 0
    try:
        gis_cnt = conn.execute("SELECT COUNT(*) FROM ttht_tba_gis").fetchone()[0]
        pole_tbas = conn.execute("SELECT COUNT(DISTINCT ma_diem_do) FROM ttht_lv_poles").fetchone()[0]
        row_dx = conn.execute("SELECT COUNT(DISTINCT ma_diem_do), MAX(updated_at), COUNT(*) FROM lv_customer_loads WHERE is_actual=1").fetchone()
        doxa_tbas = row_dx[0] if row_dx else 0
        lv_cust_actual = int(row_dx[2] or 0) if row_dx else 0
        row_sync = conn.execute(
            """
            SELECT COUNT(DISTINCT p.ma_diem_do), MAX(s.updated_at)
            FROM ttht_lv_poles p
            JOIN lv_doxa_sync_log s ON s.ma_diem_do = p.ma_diem_do
            WHERE s.sync_ver >= ?
            """,
            (CURRENT_LV_SYNC_VER,),
        ).fetchone()
        lv_synced_tbas = int(row_sync[0] or 0) if row_sync else 0
        lv_doxa_last_at = (row_sync[1] if row_sync and row_sync[1] else None) or (row_dx[1] if row_dx else None)
        try:
            lv_cust_total = int(conn.execute("SELECT COUNT(*) FROM ttht_lv_customers").fetchone()[0] or 0)
        except Exception:
            lv_cust_total = lv_cust_actual
        if pole_tbas > lv_synced_tbas:
            miss_rows = conn.execute(
                """
                SELECT DISTINCT p.ma_diem_do, COALESCE(m.ten_tba, p.ma_diem_do) AS ten_tba
                FROM ttht_lv_poles p
                LEFT JOIN master_tba m ON m.ma_diem_do = p.ma_diem_do
                WHERE NOT EXISTS (
                    SELECT 1 FROM lv_doxa_sync_log s WHERE s.ma_diem_do = p.ma_diem_do AND s.sync_ver >= ?
                )
                LIMIT 20
                """,
                (CURRENT_LV_SYNC_VER,),
            ).fetchall()
            lv_missing_tbas = [{"ma_diem_do": r[0], "ten_tba": r[1]} for r in miss_rows]
        row_ls = conn.execute("SELECT value_json FROM app_settings WHERE key='ttht_last_sync'").fetchone()
        ttht_last = row_ls[0] if row_ls else None
    except Exception:
        gis_cnt = pole_tbas = doxa_tbas = lv_synced_tbas = 0
        ttht_last = None
    finally:
        conn.close()
    hb = None
    if fb_is_enabled():
        try:
            hb = fb_get_json("sync_queue/worker_heartbeat")
        except Exception:
            hb = None
    cov.update({
        "ttht_gis_count": int(gis_cnt or 0),
        "ttht_last_sync": ttht_last,
        "lv_pole_tbas": int(pole_tbas or 0),
        "lv_doxa_tbas": int(doxa_tbas or 0),
        "lv_synced_tbas": int(lv_synced_tbas or 0),
        "lv_doxa_last_at": lv_doxa_last_at,
        "lv_cust_total": lv_cust_total,
        "lv_cust_actual": lv_cust_actual,
        "lv_missing_tbas": lv_missing_tbas,
        "worker_heartbeat": hb,
    })
    return cov


@app.get("/api/warehouse/bronze-stats")
def warehouse_bronze_stats():
    return get_bronze_stats()


@app.post("/api/warehouse/recompute")
def warehouse_recompute(req: RecomputeRequest):
    from app.services.data_ops_service import create_db_backup
    try:
        create_db_backup("pre_recompute")
    except Exception:
        pass
    res = recompute_gold_from_bronze(req.start_date, req.end_date)
    log_audit("RECOMPUTE_FROM_BRONZE", f"{req.start_date}..{req.end_date}", res)
    return res


@app.get("/api/warehouse/failures")
def list_sync_failures():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM sync_failures ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 200").fetchall()]
    cnt = conn.execute("SELECT COUNT(*) FROM sync_failures WHERE status='pending'").fetchone()[0]
    conn.close()
    return {"pending_count": cnt, "items": rows}


@app.post("/api/warehouse/retry-failures")
def retry_sync_failures():
    with _sync_lock:
        if sync_state["running"]:
            raise HTTPException(status_code=409, detail="Đang có tiến trình đồng bộ khác chạy")
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = "Đang chuẩn bị thử lại các mã công tơ lỗi..."
    t = threading.Thread(target=_run_retry_failures_bg, daemon=True)
    t.start()
    return {"started": True}


@app.get("/api/scheduler/status")
def scheduler_status():
    return get_scheduler_config()


@app.put("/api/scheduler/config")
def update_scheduler(req: SchedulerConfigRequest):
    cur = get_scheduler_config()
    cur["enabled"] = req.enabled
    cur["hour"] = req.hour
    cur["minute"] = req.minute
    saved = save_scheduler_config(cur)
    log_audit("UPDATE_SCHEDULER", "daily_scheduler", saved)
    return saved


@app.get("/api/warehouse/analytics")
def warehouse_analytics(
    start_date: str = Query(...),
    end_date: str = Query(...),
    he_thong: Optional[str] = Query(None),
    xt: Optional[str] = Query(None),
    tai_san: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    view_mode: str = Query("active"),
):
    return query_period_analytics(start_date, end_date, he_thong, xt, tai_san, search, view_mode=view_mode)


@app.get("/api/warehouse/feeder-analytics")
def warehouse_feeder_analytics(start_date: str = Query(...), end_date: str = Query(...), view_mode: str = Query("active")):
    return query_feeder_period(start_date, end_date, view_mode=view_mode)


class RemediationUpsertRequest(BaseModel):
    ma_diem_do: str
    issue_category: str
    issue_categories: List[str] = []
    status: str = "resolved"
    resolved_date: str = ""
    planned_date: str = ""
    action_taken: str = ""
    target_ma_diem_do: str = ""
    new_sdm: Optional[float] = None
    note: str = ""


@app.put("/api/remediations")
def api_upsert_remediation(body: RemediationUpsertRequest):
    from app.services.remediation_service import upsert_remediation
    cats = [c.strip() for c in (body.issue_categories or []) if c and c.strip()]
    if not cats:
        cats = [body.issue_category]
    try:
        from app.db.firebase_sync import fb_put_record
        res = None
        for cat in cats:
            res = upsert_remediation(
                body.ma_diem_do, cat, body.status, body.resolved_date, body.planned_date,
                body.action_taken, body.target_ma_diem_do, body.new_sdm, "", body.note,
            )
            fb_put_record("tba_remediations", f"{body.ma_diem_do}__{cat}", {
                "ma_diem_do": body.ma_diem_do, "issue_category": cat, "status": body.status,
                "resolved_date": body.resolved_date, "planned_date": body.planned_date,
                "action_taken": body.action_taken or "", "target_ma_diem_do": body.target_ma_diem_do,
                "new_sdm": body.new_sdm, "note": body.note or "",
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            })
        from app.services.capacity_planner import _CAP_MEM_CACHE
        _CAP_MEM_CACHE.clear()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.delete("/api/remediations/{ma_diem_do}/{issue_category}")
def api_delete_remediation(ma_diem_do: str, issue_category: str):
    from app.services.remediation_service import delete_remediation
    from app.services.capacity_planner import _CAP_MEM_CACHE
    from app.db.firebase_sync import fb_delete_record
    res = delete_remediation(ma_diem_do, issue_category)
    fb_delete_record("tba_remediations", f"{ma_diem_do}__{issue_category}")
    _CAP_MEM_CACHE.clear()
    return res


@app.get("/api/remediations/history/{ma_diem_do}")
def api_remediation_history(ma_diem_do: str):
    from app.services.remediation_service import get_remediation_history
    return {"items": get_remediation_history(ma_diem_do)}


class CspkTbaActionRequest(BaseModel):
    ma_diem_do: str
    workflow_status: str = "Chưa xử lý"
    cap_config: str = ""
    action_note: str = ""
    action_date: str = ""


@app.put("/api/warehouse/tba-cspk-action")
def upsert_tba_cspk_action(body: CspkTbaActionRequest):
    code = (body.ma_diem_do or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Thiếu mã điểm đo")
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    conn.execute(
        """
        INSERT OR REPLACE INTO cspk_tba_actions (ma_diem_do, workflow_status, cap_config, action_note, action_date, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (code, body.workflow_status.strip() or "Chưa xử lý", body.cap_config.strip(), body.action_note.strip(), body.action_date.strip(), now),
    )
    log_audit("CSPK_TBA_ACTION", code, {"status": body.workflow_status, "cap_config": body.cap_config}, conn=conn)
    conn.commit()
    conn.close()
    from app.db.firebase_sync import fb_put_record
    fb_put_record("cspk_tba_actions", code, {
        "ma_diem_do": code,
        "workflow_status": body.workflow_status.strip() or "Chưa xử lý",
        "cap_config": body.cap_config.strip(),
        "action_note": body.action_note.strip(),
        "action_date": body.action_date.strip(),
        "updated_at": now,
    })
    from app.services.warehouse_engine import invalidate_warehouse_cache
    invalidate_warehouse_cache()
    return {"success": True, "ma_diem_do": code, "workflow_status": body.workflow_status}


@app.get("/api/warehouse/tba-360")
def warehouse_tba_360(
    he_thong: str = Query(...),
    ma_diem_do: str = Query(...),
    start_date: str = Query(...),
    end_date: str = Query(...),
):
    return get_tba_360_detail(he_thong, ma_diem_do, start_date, end_date)


@app.get("/api/warehouse/feeder-360")
def warehouse_feeder_360(xt: str = Query(...), start_date: str = Query(...), end_date: str = Query(...)):
    return get_feeder_360_detail(xt, start_date, end_date)


@app.post("/api/warehouse/backfill")
def start_backfill(req: BackfillRequest):
    with _sync_lock:
        if sync_state["running"]:
            raise HTTPException(status_code=409, detail="Đang có tiến trình đồng bộ/nạp bù chạy")
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = f"Chuẩn bị nạp bù {req.days} ngày lịch sử..."
    t = threading.Thread(target=_run_backfill_bg, args=(req.days, req.limit_points), daemon=True)
    t.start()
    return {"started": True}


@app.get("/api/warehouse/export-excel")
def export_warehouse_excel(start_date: str = Query(...), end_date: str = Query(...)):
    buf = build_warehouse_excel_bytes(start_date, end_date)
    if buf is None:
        raise HTTPException(status_code=404, detail="Chưa có dữ liệu kho trong khung thời gian này")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=BaoCao_Kho_{start_date}_to_{end_date}.xlsx"},
    )


@app.get("/api/warehouse/export-cspk-dispatch")
def export_cspk_dispatch_excel(start_date: str = Query(...), end_date: str = Query(...)):
    buf = build_cspk_dispatch_excel_bytes(start_date, end_date)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=Phieu_Dieu_Do_CSPK_{start_date}_to_{end_date}.xlsx"},
    )


@app.post("/api/warehouse/export-excel-filtered")
def export_warehouse_excel_filtered(req: FilteredExportRequest):
    buf = build_warehouse_excel_bytes(
        req.start_date,
        req.end_date,
        filter_codes=req.codes,
        filter_summary=req.filter_summary,
    )
    if buf is None:
        raise HTTPException(status_code=404, detail="Không có dữ liệu phù hợp bộ lọc để xuất")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=BaoCao_Loc_{req.start_date}_to_{req.end_date}.xlsx"},
    )


def _run_targeted_sync_bg(req: TargetedSyncRequest) -> None:
    try:
        _sync_abort_event.clear()
        _update_sync("auth", 5, "Đang đăng nhập Doxa2 để tải dữ liệu theo phạm vi chọn...")
        evn_auth.get_token(force_refresh=True)
        dspm_cat, spider_cat = _load_or_fetch_catalogs(use_cache=True)

        conn = get_conn()
        xt_codes = [r["ma_diem_do"] for r in conn.execute("SELECT ma_diem_do FROM master_xt_cspk").fetchall()]
        if req.ma_diem_do:
            target = req.ma_diem_do.strip()
            d_codes = [target]
            a_codes = [target]
            s_codes = [target] if any(str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() == target for x in spider_cat) else []
        elif req.xt:
            xt_val = req.xt.strip()
            m_codes = [
                r["ma_diem_do"]
                for r in conn.execute("SELECT ma_diem_do FROM master_tba WHERE xt=? AND status='active' AND ma_diem_do!=''", (xt_val,)).fetchall()
            ]
            d_codes = m_codes
            a_codes = list(dict.fromkeys(m_codes + xt_codes))
            s_codes = [c for c in m_codes if any(str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() == c for x in spider_cat)]
        else:
            d_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in dspm_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]
            s_codes = [str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip() for x in spider_cat if (x.get("MA_DIEMDO") or x.get("MaDiemDo"))]
            a_codes = list(dict.fromkeys(d_codes + xt_codes + list(DMT_478_TAN_CODES)))
        conn.close()

        if req.auto_fill_gaps:
            from app.services.data_ops_service import get_data_ops_overview
            gaps = get_data_ops_overview(days=45).get("gap_dates", [])
            if not gaps:
                _update_sync("completed", 100, "Không phát hiện ngày nào bị thiếu dữ liệu trong 45 ngày gần nhất!", False)
                return
            date_windows = [(datetime.strptime(d, "%Y-%m-%d"), datetime.strptime(d, "%Y-%m-%d").replace(hour=23, minute=59, second=59)) for d in gaps]
        else:
            s_dt = datetime.strptime(req.start_date, "%Y-%m-%d").replace(hour=0, minute=0, second=0)
            e_dt = datetime.strptime(req.end_date, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            date_windows = []
            cur_e = e_dt
            while cur_e >= s_dt:
                cur_s = max(s_dt, (cur_e - timedelta(days=14)).replace(hour=0, minute=0, second=0))
                date_windows.append((cur_s, cur_e))
                cur_e = cur_s - timedelta(days=1)

        total_saved = 0
        total_fails = 0
        for idx, (cs, ce) in enumerate(date_windows, start=1):
            if _sync_abort_event.is_set():
                _update_sync("aborted", int(5 + 90 * (idx - 1) / max(1, len(date_windows))), f"Đã dừng an toàn tại đợt {idx - 1}/{len(date_windows)}.", False)
                return
            base_pct = 8 + int(85 * (idx - 1) / max(1, len(date_windows)))
            lbl = f"[{cs.strftime('%d/%m')}→{ce.strftime('%d/%m')}] "
            d_op, d_a30, s_tsvh, fail_map, ok_map = _fetch_all_streams_concurrent(
                d_codes, a_codes, s_codes, cs, ce, base_pct=base_pct, span_pct=max(5, int(85 / max(1, len(date_windows)))), label_prefix=lbl
            )
            total_fails += _record_fetch_failures("targeted_sync", cs.strftime("%Y-%m-%d"), ce.strftime("%Y-%m-%d"), fail_map, ok_map)
            res = ingest_daily_warehouse(dspm_cat, spider_cat, d_op, d_a30, s_tsvh, save_bronze=True)
            total_saved += res["daily_rows"]

        log_audit("TARGETED_SYNC", req.ma_diem_do or req.xt or ("auto_gaps" if req.auto_fill_gaps else f"{req.start_date}..{req.end_date}"), {"saved": total_saved, "fails": total_fails})
        _update_sync("completed", 100, f"Đồng bộ phạm vi hoàn tất! Đã lưu {total_saved} bản ghi ngày, lỗi: {total_fails}.", False)
    except Exception as e:
        _update_sync("error", 0, f"Lỗi đồng bộ phạm vi: {e}", False)


@app.post("/api/warehouse/sync-range")
def warehouse_sync_range(req: TargetedSyncRequest):
    with _sync_lock:
        if sync_state["running"]:
            raise HTTPException(status_code=409, detail="Đang có tiến trình đồng bộ khác chạy")
        sync_state["running"] = True
        sync_state["phase"] = "starting"
        sync_state["progress"] = 1
        sync_state["message"] = "Đang chuẩn bị đồng bộ theo phạm vi..."
    t = threading.Thread(target=_run_targeted_sync_bg, args=(req,), daemon=True)
    t.start()
    return {"started": True}


@app.post("/api/sync/abort")
def abort_sync():
    _sync_abort_event.set()
    return {"aborting": True}


@app.get("/api/data-ops/overview")
def data_ops_overview(days: int = Query(45, ge=7, le=180)):
    from app.services.data_ops_service import get_data_ops_overview
    return get_data_ops_overview(days=days)


@app.post("/api/data-ops/self-check")
def data_ops_self_check():
    from app.services.data_ops_service import run_system_self_check
    return run_system_self_check()


@app.post("/api/data-ops/backup")
def data_ops_backup():
    from app.services.data_ops_service import create_db_backup
    return create_db_backup("manual")


@app.post("/api/data-ops/restore")
def data_ops_restore(req: RestoreBackupRequest):
    from app.services.data_ops_service import restore_db_backup
    try:
        return restore_db_backup(req.filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.put("/api/data-ops/audit-ignore")
def data_ops_audit_ignore(req: AuditIgnoreRequest):
    code = req.ma_diem_do.strip()
    if not code:
        raise HTTPException(status_code=400, detail="Thiếu mã điểm đo")
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO audit_ignored_codes (ma_diem_do, reason, updated_at) VALUES (?, ?, ?)",
        (code, req.reason.strip() or "Tạm ngừng / Đã xác nhận", now),
    )
    log_audit("AUDIT_IGNORE_CODE", code, {"reason": req.reason})
    conn.commit()
    conn.close()
    return {"success": True, "ma_diem_do": code}


@app.delete("/api/data-ops/audit-ignore/{code}")
def data_ops_audit_unignore(code: str):
    conn = get_conn()
    conn.execute("DELETE FROM audit_ignored_codes WHERE ma_diem_do=?", (code.strip(),))
    log_audit("AUDIT_UNIGNORE_CODE", code.strip(), {})
    conn.commit()
    conn.close()
    return {"success": True}


@app.get("/api/data-ops/catalog-diff")
def data_ops_catalog_diff():
    from app.services.data_ops_service import get_catalog_diff_preview
    return get_catalog_diff_preview()


@app.get("/api/data-ops/export-audit")
def data_ops_export_audit():
    import csv
    import io
    from app.services.data_ops_service import get_data_ops_overview

    ov = get_data_ops_overview(days=45)
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["Nhóm kiểm toán", "Mã điểm đo", "Tên Trạm biến áp", "Xuất tuyến", "Ngày / Mức độ", "Chi tiết"])
    for x in ov["quality"]["dead_meters"]:
        w.writerow(["Mất tín hiệu >=3 ngày", x["ma_diem_do"], x["ten_tba"], x["xt"], x["last_date"], f"Thiếu {x['days_missing']} ngày"])
    for x in ov["quality"]["integrity_anomalies"]:
        w.writerow([x["kind"], x["ma_diem_do"], x["ten_tba"], x["xt"], x["stat_date"], x["detail"]])
    for x in ov["quality"]["clock_drift_meters"]:
        w.writerow(["Lệch giờ công tơ", x["ma_diem_do"], x["ten_tba"], x["xt"], "", x["detail"]])
    for x in ov["quality"]["peak_sla_gaps"]:
        w.writerow(["Thiếu mẫu (<85%)", x["ma_diem_do"], x["ten_tba"], x["xt"], x["stat_date"], f"{x['completeness_pct']}% mẫu"])
    for x in ov["master_checks"]["duplicate_codes"]:
        w.writerow(["Trùng Mã điểm đo", x["code"], " / ".join(x["names"]), "", f"{x['count']} dòng", "Kiểm tra lại DU LIEU TBA"])
    data_bytes = io.BytesIO(buf.getvalue().encode("utf-8"))
    return StreamingResponse(
        data_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=KiemToan_DoXa_{datetime.now().strftime('%Y%m%d')}.csv"},
    )


class CapacitySimulateRequest(BaseModel):
    start_date: str
    end_date: str
    code_a: str
    code_b: Optional[str] = None
    new_sdm_a: Optional[float] = None
    growth_pct: float = 15.0
    scope: str = "period"


class SpareMbaRequest(BaseModel):
    sdm: float
    phase_type: str = "3 pha"
    qty: int = 1
    note: str = ""


class AdjacencyRequest(BaseModel):
    ma_diem_do_a: str
    ma_diem_do_b: str
    note: str = ""


@app.get("/api/capacity/plan")
def api_capacity_plan(
    start_date: str = Query(...),
    end_date: str = Query(...),
    scope: str = Query("period"),
    scenario: str = Query("roi"),
    growth_pct: float = Query(15.0, ge=0.0, le=30.0),
    underload_max_pct: float = Query(35.0, ge=15.0, le=55.0),
    excluded: str = Query(""),
):
    from app.services.capacity_planner import compute_capacity_plan
    excl = [c.strip() for c in excluded.split(",") if c.strip()]
    return compute_capacity_plan(start_date, end_date, scope, scenario, growth_pct, underload_max_pct, excl)


@app.post("/api/capacity/simulate")
def api_capacity_simulate(body: CapacitySimulateRequest):
    from app.services.capacity_planner import simulate_manual_swap
    try:
        return simulate_manual_swap(body.start_date, body.end_date, body.code_a, body.code_b, body.new_sdm_a, body.growth_pct, scope=body.scope)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.put("/api/capacity/spare-mba")
def api_upsert_spare_mba(body: SpareMbaRequest):
    from app.services.capacity_planner import _CAP_MEM_CACHE
    conn = get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if body.qty <= 0:
        conn.execute("DELETE FROM warehouse_spare_mba WHERE sdm=? AND phase_type=?", (body.sdm, body.phase_type))
    else:
        conn.execute(
            """
            INSERT INTO warehouse_spare_mba(sdm, phase_type, qty, note, updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(sdm, phase_type) DO UPDATE SET qty=excluded.qty, note=excluded.note, updated_at=excluded.updated_at
            """,
            (body.sdm, body.phase_type, body.qty, body.note.strip(), now),
        )
    conn.commit()
    conn.close()
    _CAP_MEM_CACHE.clear()
    return {"success": True}


@app.put("/api/capacity/adjacency")
def api_add_adjacency(body: AdjacencyRequest):
    from app.services.capacity_planner import _CAP_MEM_CACHE
    a, b = sorted([body.ma_diem_do_a.strip(), body.ma_diem_do_b.strip()])
    if not a or not b or a == b:
        raise HTTPException(status_code=400, detail="Vui lòng chọn 2 TBA khác nhau.")
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO tba_adjacency(ma_diem_do_a, ma_diem_do_b, note, created_at) VALUES(?,?,?,?)",
        (a, b, body.note.strip(), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    conn.close()
    _CAP_MEM_CACHE.clear()
    return {"success": True}


@app.delete("/api/capacity/adjacency/{adj_id}")
def api_delete_adjacency(adj_id: int):
    from app.services.capacity_planner import _CAP_MEM_CACHE
    conn = get_conn()
    conn.execute("DELETE FROM tba_adjacency WHERE id=?", (adj_id,))
    conn.commit()
    conn.close()
    _CAP_MEM_CACHE.clear()
    return {"success": True}


@app.get("/api/capacity/export-excel")
def api_export_capacity_excel(
    start_date: str = Query(...),
    end_date: str = Query(...),
    scope: str = Query("period"),
    scenario: str = Query("roi"),
    growth_pct: float = Query(15.0),
    underload_max_pct: float = Query(35.0),
    excluded: str = Query(""),
):
    import io
    from app.services.capacity_planner import export_capacity_plan_excel
    excl = [c.strip() for c in excluded.split(",") if c.strip()]
    content = export_capacity_plan_excel(start_date, end_date, scope, scenario, growth_pct, underload_max_pct, excl)
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=PhuongAn_ToiUu_MBA_{datetime.now().strftime('%Y%m%d')}.xlsx"},
    )


class ConfirmExecutionRequest(BaseModel):
    execution_type: str
    ma_diem_do_a: str
    new_sdm_a: float
    effective_from: str
    new_hsn_a: Optional[float] = None
    ma_diem_do_b: str = ""
    new_sdm_b: Optional[float] = None
    new_hsn_b: Optional[float] = None
    deduct_warehouse: bool = False
    return_old_to_warehouse: bool = False
    old_mba_usable: bool = True
    remediation_status: str = "passed"
    note: str = ""


@app.get("/api/capacity/execution-context")
def api_capacity_execution_context(ma_diem_do_a: str = Query(""), ma_diem_do_b: str = Query("")):
    from app.services.capacity_execution import get_execution_context
    return get_execution_context(ma_diem_do_a, ma_diem_do_b)


@app.post("/api/capacity/confirm-execution")
def api_capacity_confirm_execution(body: ConfirmExecutionRequest):
    from app.services.capacity_execution import confirm_capacity_execution
    try:
        return confirm_capacity_execution(
            execution_type=body.execution_type,
            ma_diem_do_a=body.ma_diem_do_a,
            new_sdm_a=body.new_sdm_a,
            effective_from=body.effective_from,
            new_hsn_a=body.new_hsn_a,
            ma_diem_do_b=body.ma_diem_do_b,
            new_sdm_b=body.new_sdm_b,
            new_hsn_b=body.new_hsn_b,
            deduct_warehouse=body.deduct_warehouse,
            return_old_to_warehouse=body.return_old_to_warehouse,
            old_mba_usable=body.old_mba_usable,
            remediation_status=body.remediation_status,
            note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
class MbaOperationLogRequest(BaseModel):
    event_date: str
    event_type: str = "khac"
    title: str
    event_time: str = ""
    description: str = ""
    oil_temp_c: Optional[float] = None
    insulation_mohm: Optional[float] = None
    tap_position: str = ""
    serial_number: str = ""
    manufacturer_year: str = ""
    executor: str = ""
    partner_code: str = ""
    old_sdm: Optional[float] = None
    new_sdm: Optional[float] = None
    loan_source: str = ""
    orig_mba_location: str = ""
    root_cause: str = ""


class MbaAssetSpecsRequest(BaseModel):
    serial_number: str = ""
    asset_code_tscd: str = ""
    manufacturer: str = ""
    mfg_year: str = ""
    mba_status: str = "normal"
    loan_source: str = ""
    orig_mba_location: str = "Tại trạm"
    ti_ratio: str = ""
    mccb_amp: Optional[float] = None
    cap_kvar: Optional[float] = None
    ground_ohm: Optional[float] = None
    tap_position: str = ""
    last_test_date: str = ""
    test_cycle_months: int = 36
    last_maint_date: str = ""
    special_flag: str = ""


class CommitSheetNotesRequest(BaseModel):
    items: List[Dict[str, Any]]


@app.get("/api/mba/lifecycle/overview")
def api_mba_lifecycle_overview():
    from app.services.mba_lifecycle import get_mba_lifecycle_overview
    return get_mba_lifecycle_overview()


@app.get("/api/mba/lifecycle/preview-sheet-notes")
def api_mba_lifecycle_preview_sheet_notes():
    from app.services.mba_lifecycle import preview_sheet_notes
    try:
        return preview_sheet_notes()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/mba/lifecycle/commit-sheet-notes")
def api_mba_lifecycle_commit_sheet_notes(body: CommitSheetNotesRequest):
    from app.services.mba_lifecycle import commit_sheet_notes
    try:
        return commit_sheet_notes(body.items)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mba/lifecycle/export-excel")
def api_mba_lifecycle_export_excel():
    import io
    from app.services.mba_lifecycle import export_mba_lifecycle_excel
    content = export_mba_lifecycle_excel()
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=HoSo_LichSu_MBA_{datetime.now().strftime('%Y%m%d')}.xlsx"},
    )


@app.get("/api/mba/lifecycle/{ma_diem_do}")
def api_mba_lifecycle_detail(ma_diem_do: str):
    from app.services.mba_lifecycle import get_mba_lifecycle_detail
    try:
        return get_mba_lifecycle_detail(ma_diem_do)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.put("/api/mba/lifecycle/{ma_diem_do}/specs")
def api_mba_lifecycle_upsert_specs(ma_diem_do: str, body: MbaAssetSpecsRequest):
    from app.services.mba_lifecycle import upsert_mba_asset_specs
    try:
        return upsert_mba_asset_specs(ma_diem_do, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.post("/api/mba/lifecycle/{ma_diem_do}/logs")
def api_mba_lifecycle_add_log(ma_diem_do: str, body: MbaOperationLogRequest):
    from app.services.mba_lifecycle import add_mba_operation_log
    try:
        return add_mba_operation_log(
            ma_diem_do=ma_diem_do,
            event_date=body.event_date,
            event_type=body.event_type,
            title=body.title,
            event_time=body.event_time,
            description=body.description,
            oil_temp_c=body.oil_temp_c,
            insulation_mohm=body.insulation_mohm,
            tap_position=body.tap_position,
            serial_number=body.serial_number,
            manufacturer_year=body.manufacturer_year,
            executor=body.executor,
            partner_code=body.partner_code,
            old_sdm=body.old_sdm,
            new_sdm=body.new_sdm,
            loan_source=body.loan_source,
            orig_mba_location=body.orig_mba_location,
            root_cause=body.root_cause,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.delete("/api/mba/lifecycle/logs/{log_id}")
def api_mba_lifecycle_delete_log(log_id: int):
    from app.services.mba_lifecycle import delete_mba_operation_log
    try:
        return delete_mba_operation_log(log_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


class TthtCookieRequest(BaseModel):
    cookie: str


@app.get("/api/ttht/status")
def api_ttht_status():
    from app.services.ttht_sync import get_ttht_status
    return get_ttht_status()


@app.post("/api/ttht/cookie")
def api_ttht_save_cookie(body: TthtCookieRequest):
    from app.services.ttht_sync import TthtAuthError, save_ttht_cookie
    try:
        return save_ttht_cookie(body.cookie)
    except (ValueError, TthtAuthError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/ttht/auto-login")
def api_ttht_auto_login():
    from app.services.ttht_sync import TthtAuthError, interactive_ttht_login
    try:
        return interactive_ttht_login(timeout_sec=180)
    except (ValueError, TthtAuthError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/ttht/cookie-callback")
def api_ttht_cookie_callback(c: str = Query("")):
    from fastapi.responses import HTMLResponse
    from app.services.ttht_sync import save_ttht_cookie
    try:
        res = save_ttht_cookie(c)
        user = (res.get("user") or {}).get("username") or ""
        fc = res.get("feeder_count") or 0
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;padding:24px;text-align:center'>"
            f"<h2 style='color:#047857'>✅ Đã lưu Cookie TTHT thành công!</h2>"
            f"<p>Tài khoản: <b>{user}</b> • Đã xác thực <b>{fc}</b> xuất tuyến.</p>"
            f"<p style='color:#64748b'>Tab này sẽ tự đóng sau 1.5 giây...</p>"
            f"<script>setTimeout(()=>window.close(),1500)</script></body></html>"
        )
    except Exception as exc:
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;padding:24px;text-align:center'>"
            f"<h2 style='color:#be123c'>❌ Lỗi lưu Cookie TTHT</h2><p>{exc}</p></body></html>",
            status_code=400,
        )


@app.post("/api/ttht/sync")
def api_ttht_sync(madviqly: str = Query("PC08EE")):
    from app.services.ttht_sync import TthtAuthError, sync_ttht_grid
    try:
        return sync_ttht_grid(madviqly=madviqly)
    except TthtAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


class LvTransferRequest(BaseModel):
    ma_diem_do: str
    mode: str = "relief"
    radius_m: float = 1000.0
    target_load_pct: float = 85.0
    wire_type: str = "ABC70"
    branch_wire: str = "ABC50"
    feeder_wires: Optional[Dict[str, str]] = None
    span_wires: Optional[List[Dict[str, str]]] = None
    start_date: str = ""
    end_date: str = ""
    extra_topo_override: Optional[Dict[str, Any]] = None
    extra_topo_overrides_by_station: Optional[Dict[str, Dict[str, Any]]] = None


def _parse_extra_span_wires(items: Optional[List[Dict[str, str]]]) -> Dict[Any, str]:
    out: Dict[Any, str] = {}
    for it in items or []:
        u = (it.get("from") or "").strip().upper()
        v = (it.get("to") or "").strip().upper()
        wt = (it.get("wire_type") or "").strip().upper()
        if u and v and wt:
            out[(u, v)] = wt
    return out


@app.get("/api/capacity/lv-stations")
def api_capacity_lv_stations(start_date: str = Query(""), end_date: str = Query("")):
    from app.services.lv_transfer import get_lv_stations_list
    return {"items": get_lv_stations_list(start_date, end_date)}


@app.post("/api/capacity/lv-sync-doxa2/{ma_diem_do}")
def api_capacity_lv_sync_doxa2(
    ma_diem_do: str,
    start_date: str = Query(""),
    end_date: str = Query(""),
    madviqly: str = Query("PC08EE"),
):
    from app.services.lv_doxa_loader import sync_lv_with_doxa2
    from app.services.ttht_sync import TthtAuthError
    try:
        return sync_lv_with_doxa2(ma_diem_do, start_date=start_date, end_date=end_date, madviqly=madviqly)
    except TthtAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.post("/api/capacity/lv-sync/{ma_diem_do}")
def api_capacity_lv_sync(ma_diem_do: str, madviqly: str = Query("PC08EE")):
    from app.services.lv_transfer import sync_lv_topology_for_station
    from app.services.ttht_sync import TthtAuthError
    try:
        return sync_lv_topology_for_station(ma_diem_do, madviqly=madviqly)
    except TthtAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )
@app.post("/api/capacity/lv-transfer-plan")
def api_capacity_lv_transfer_plan(body: LvTransferRequest):
    from app.services.lv_transfer import analyze_lv_transfer
    try:
        return analyze_lv_transfer(
            ma_diem_do=body.ma_diem_do,
            mode=body.mode,
            radius_m=body.radius_m,
            target_load_pct=body.target_load_pct,
            wire_type=body.wire_type,
            branch_wire=body.branch_wire,
            feeder_wires=body.feeder_wires,
            start_date=body.start_date,
            end_date=body.end_date,
            extra_span_overrides=_parse_extra_span_wires(body.span_wires),
            extra_topo_override=body.extra_topo_override,
            extra_topo_overrides_by_station=body.extra_topo_overrides_by_station,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


class LvScenarioDetailRequest(BaseModel):
    ma_diem_do: str
    mode: str = "relief"
    radius_m: float = 1000.0
    target_load_pct: float = 80.0
    wire_type: str = "ABC70"
    branch_wire: str = "ABC50"
    feeder_wires: Dict[str, str] = {}
    span_wires: Optional[List[Dict[str, str]]] = None
    start_date: str = ""
    end_date: str = ""
    scenario_index: Optional[int] = None
    cuts: List[Dict[str, Any]] = []
    extra_topo_override: Optional[Dict[str, Any]] = None
    extra_topo_overrides_by_station: Optional[Dict[str, Dict[str, Any]]] = None


@app.post("/api/capacity/lv-scenario-detail")
def api_capacity_lv_scenario_detail(body: LvScenarioDetailRequest):
    from app.services.lv_transfer import evaluate_lv_scenario_detail
    try:
        return evaluate_lv_scenario_detail(
            ma_diem_do=body.ma_diem_do,
            cuts=body.cuts,
            scenario_index=body.scenario_index,
            mode=body.mode,
            radius_m=body.radius_m,
            target_load_pct=body.target_load_pct,
            wire_type=body.wire_type,
            branch_wire=body.branch_wire,
            feeder_wires=body.feeder_wires,
            start_date=body.start_date,
            end_date=body.end_date,
            extra_span_overrides=_parse_extra_span_wires(body.span_wires),
            extra_topo_override=body.extra_topo_override,
            extra_topo_overrides_by_station=body.extra_topo_overrides_by_station,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


_INV_SCREEN_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}


@app.get("/api/investment/screen")
def api_investment_screen(
    load_limit_pct: float = Query(80.0),
    radius_limit_m: float = Query(600.0),
    vdrop_limit_pct: float = Query(5.0),
    refresh: bool = Query(False),
):
    import time as _t
    from app.services.lv_investment_planner import screen_all_stations_for_investment

    now_t = _t.time()
    if (
        not refresh
        and _INV_SCREEN_CACHE.get("data") is not None
        and (now_t - float(_INV_SCREEN_CACHE.get("ts") or 0.0)) < 300.0
        and load_limit_pct == 80.0
        and radius_limit_m == 600.0
        and vdrop_limit_pct == 5.0
    ):
        return _INV_SCREEN_CACHE["data"]
    data = screen_all_stations_for_investment(
        load_limit_pct=load_limit_pct,
        radius_limit_m=radius_limit_m,
        vdrop_limit_pct=vdrop_limit_pct,
    )
    if load_limit_pct == 80.0 and radius_limit_m == 600.0 and vdrop_limit_pct == 5.0:
        _INV_SCREEN_CACHE["ts"] = now_t
        _INV_SCREEN_CACHE["data"] = data
    return data


class LvInvestmentEvalRequest(BaseModel):
    ma_diem_do: str
    new_tba_kva: Optional[int] = None
    split_pole: Optional[str] = None
    reconductor_wire: str = "ABC95_70"
    load_growth_pct: float = 5.0
    financial_params: Optional[Dict[str, Any]] = None


@app.post("/api/investment/evaluate")
def api_investment_evaluate(body: LvInvestmentEvalRequest):
    from app.services.lv_investment_planner import evaluate_tba_investment
    try:
        return evaluate_tba_investment(
            ma_diem_do=body.ma_diem_do,
            new_tba_kva=body.new_tba_kva,
            split_pole=body.split_pole,
            reconductor_wire=body.reconductor_wire,
            load_growth_pct=body.load_growth_pct,
            financial_params=body.financial_params,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


@app.post("/api/investment/export-excel")
def api_investment_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse

    scr = api_investment_screen(load_limit_pct=80.0, radius_limit_m=600.0, vdrop_limit_pct=5.0, refresh=False)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "SangLoc_DTXD_04kV"
    ws.append([
        "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Loại", "Smax (kVA)", "Pmax (kW)",
        "Tải (%)", "Bán kính max (m)", "Sụt áp max (%)", "Chiều dài ĐZHA (km)",
        "Số KH", "Đầu nguồn năm (kWh)", "Thương phẩm năm (kWh)", "TTĐN lưới BFS (kWh/năm)",
        "Đề xuất xử lý", "Điểm ưu tiên",
    ])
    for st in scr.get("stations") or []:
        ws.append([
            st["ma_diem_do"], st["ten_tba"], st["xt"], st["sdm_kva"],
            "1P" if st["is_1p"] else "3P", st["s_max_kva"], st["p_max_kw"],
            st["load_pct"], st["max_radius_m"], st["max_vdrop_pct"], st["total_lv_km"],
            st["cust_count"], st["tba_kwh_yr"], st["cust_kwh_yr"], st["bfs_loss_kwh_yr"],
            st["recommended_action"], st["priority_score"],
        ])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Quy_Hoach_DTXD_04kV_TuyAn.xlsx"'},
    )


@app.post("/api/investment/export-docx")
def api_investment_export_docx(body: LvInvestmentEvalRequest):
    from fastapi.responses import Response
    from app.services.lv_investment_planner import build_lv_investment_docx_bytes, evaluate_tba_investment

    try:
        ev = evaluate_tba_investment(
            ma_diem_do=body.ma_diem_do,
            new_tba_kva=body.new_tba_kva,
            split_pole=body.split_pole,
            reconductor_wire=body.reconductor_wire,
            load_growth_pct=body.load_growth_pct,
            financial_params=body.financial_params,
        )
        doc_bytes = build_lv_investment_docx_bytes(ev)
        safe_code = "".join(ch if ch.isalnum() else "_" for ch in body.ma_diem_do)
        return Response(
            content=doc_bytes,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="ThamDinh_DTXD_04kV_{safe_code}.docx"'},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


@app.post("/api/capacity/lv-export-docx")
def api_capacity_lv_export_docx(body: LvScenarioDetailRequest):
    from fastapi.responses import Response
    from app.services.lv_transfer import build_lv_scenario_docx_bytes, evaluate_lv_scenario_detail
    try:
        detail = evaluate_lv_scenario_detail(
            ma_diem_do=body.ma_diem_do,
            cuts=body.cuts,
            scenario_index=body.scenario_index,
            mode=body.mode,
            radius_m=body.radius_m,
            target_load_pct=body.target_load_pct,
            wire_type=body.wire_type,
            branch_wire=body.branch_wire,
            feeder_wires=body.feeder_wires,
            start_date=body.start_date,
            end_date=body.end_date,
            extra_span_overrides=_parse_extra_span_wires(body.span_wires),
            extra_topo_override=body.extra_topo_override,
            extra_topo_overrides_by_station=body.extra_topo_overrides_by_station,
        )
        docx_bytes = build_lv_scenario_docx_bytes(detail)
        fname = f"Bao_cao_San_tai_{body.ma_diem_do}.docx"
        return Response(
            content=docx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


class TthtBindStationRequest(BaseModel):
    ttht_ma_tram: str
    ma_diem_do: str
    note: str = ""


@app.post("/api/capacity/ttht-bind-station")
def api_capacity_ttht_bind_station(body: TthtBindStationRequest):
    from app.services.ttht_sync import bind_ttht_station_mapping
    try:
        return bind_ttht_station_mapping(body.ttht_ma_tram, body.ma_diem_do, body.note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


@app.post("/api/capacity/ttht-auto-match")
def api_capacity_ttht_auto_match(madviqly: str = "PC08EE", use_khang: bool = True):
    from app.services.ttht_sync import auto_match_spublic_substations
    return auto_match_spublic_substations(madviqly=madviqly, use_khang=use_khang)


@app.post("/api/capacity/ttht-presync-highload")
def api_capacity_ttht_presync_highload(min_load_pct: float = 80.0, radius_m: float = 1000.0):
    from app.services.lv_transfer import get_lv_stations_list, sync_lv_topology_for_station, haversine_km
    stations = get_lv_stations_list()
    high_codes = [s["ma_diem_do"] for s in stations if float(s.get("cur_pct") or 0) >= min_load_pct]
    conn = get_conn()
    try:
        gis_rows = {
            r["ma_diem_do"]: (float(r["lat"]), float(r["lon"]))
            for r in conn.execute("SELECT ma_diem_do, lat, lon FROM ttht_tba_gis WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall()
        }
        already = {r[0] for r in conn.execute("SELECT DISTINCT ma_diem_do FROM ttht_lv_poles").fetchall()}
    finally:
        conn.close()
    targets: set[str] = set(high_codes)
    for hc in high_codes:
        if hc in gis_rows:
            la, lo = gis_rows[hc]
            for oc, (lb, lob) in gis_rows.items():
                if haversine_km(la, lo, lb, lob) * 1000.0 <= radius_m:
                    targets.add(oc)
    to_sync = [c for c in sorted(targets) if c not in already]
    synced = 0
    errors = 0
    for tc in to_sync:
        try:
            sync_lv_topology_for_station(tc)
            synced += 1
        except Exception:
            errors += 1
    return {"high_load_stations": len(high_codes), "total_targets": len(targets), "already_cached": len(targets) - len(to_sync), "synced": synced, "errors": errors}


class LvSavePlanRequest(BaseModel):
    ma_diem_do: str
    scenario_rank: int = 1
    priority_tier: int = 1
    summary_text: str = ""
    scenario_json: str = "{}"
    note: str = ""


@app.post("/api/capacity/lv-save-plan")
def api_capacity_lv_save_plan(body: LvSavePlanRequest):
    from datetime import datetime
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO lv_saved_plans (ma_diem_do, scenario_rank, priority_tier, summary_text, scenario_json, status, note, updated_at)
            VALUES (?, ?, ?, ?, ?, 'approved', ?, ?)
            ON CONFLICT(ma_diem_do) DO UPDATE SET
                scenario_rank=excluded.scenario_rank, priority_tier=excluded.priority_tier,
                summary_text=excluded.summary_text, scenario_json=excluded.scenario_json,
                status='approved', note=excluded.note, updated_at=excluded.updated_at
            """,
            (body.ma_diem_do, body.scenario_rank, body.priority_tier, body.summary_text, body.scenario_json, body.note, now),
        )
        conn.commit()
        from app.db.firebase_sync import fb_put_record
        fb_put_record("lv_saved_plans", body.ma_diem_do, {
            "ma_diem_do": body.ma_diem_do, "scenario_rank": body.scenario_rank,
            "priority_tier": body.priority_tier, "summary_text": body.summary_text,
            "scenario_json": body.scenario_json, "status": "approved",
            "note": body.note, "updated_at": now,
        })
        return {"success": True, "ma_diem_do": body.ma_diem_do, "updated_at": now}
    finally:
        conn.close()


@app.get("/api/capacity/lv-saved-plan/{ma_diem_do}")
def api_capacity_lv_saved_plan(ma_diem_do: str):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM lv_saved_plans WHERE ma_diem_do=?", (ma_diem_do,)).fetchone()
        return dict(row) if row else {"ma_diem_do": ma_diem_do, "status": None}
    finally:
        conn.close()


@app.delete("/api/capacity/lv-saved-plan/{ma_diem_do}")
def api_capacity_lv_delete_saved_plan(ma_diem_do: str):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM lv_saved_plans WHERE ma_diem_do=?", (ma_diem_do,))
        conn.commit()
        from app.db.firebase_sync import fb_delete_record
        fb_delete_record("lv_saved_plans", ma_diem_do)
        return {"success": True, "ma_diem_do": ma_diem_do}
    finally:
        conn.close()


@app.get("/api/ops/ledger")
def api_ops_ledger():
    from app.services.ops_ledger import get_operational_ledger

    conn = get_conn()
    try:
        return get_operational_ledger(conn)
    finally:
        conn.close()


class LvSpanWireRequest(BaseModel):
    ma_diem_do: str
    pole_from: str
    pole_to: str
    wire_type: str
    note: str = ""


@app.post("/api/capacity/lv-span-wire")
def api_capacity_lv_span_wire(body: LvSpanWireRequest):
    from app.services.lv_conductor_resolver import save_span_wire_override
    try:
        return save_span_wire_override(
            ma_diem_do=body.ma_diem_do,
            pole_from=body.pole_from,
            pole_to=body.pole_to,
            wire_type=body.wire_type,
            note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


class LvSpanWireBatchRequest(BaseModel):
    ma_diem_do: str
    spans: List[Dict[str, str]] = []
    wire_type: str = ""
    note: str = ""
    reset_all: bool = False


@app.post("/api/capacity/lv-span-wire-batch")
def api_capacity_lv_span_wire_batch(body: LvSpanWireBatchRequest):
    from app.services.lv_conductor_resolver import save_span_wire_overrides_batch
    from app.services.lv_investment_planner import invalidate_lv_investment_cache
    from app.services.lv_repair_engine import refresh_lv_diagnostic_index
    try:
        pairs = [(s.get("from", ""), s.get("to", "")) for s in (body.spans or [])]
        res = save_span_wire_overrides_batch(
            ma_diem_do=body.ma_diem_do,
            spans=pairs,
            wire_type=body.wire_type,
            note=body.note,
            reset_all=body.reset_all,
        )
        c_idx = get_conn()
        try:
            refresh_lv_diagnostic_index(c_idx, body.ma_diem_do, commit=True)
        finally:
            c_idx.close()
        invalidate_lv_investment_cache(body.ma_diem_do)
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/mv/screen")
def api_mv_screen():
    from app.services.mv_investment_planner import load_mv_snapshot
    snap = load_mv_snapshot()
    return {
        "v19_summary": snap.get("v19_summary"),
        "lv_gap_analysis": snap.get("lv_gap_analysis"),
        "mv_screening": snap.get("mv_screening"),
    }


@app.get("/api/mv/feeder/{xt}")
def api_mv_feeder_detail(xt: str):
    from app.services.mv_investment_planner import get_mv_feeder_detail
    try:
        return get_mv_feeder_detail(xt)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/mv/export-excel")
def api_mv_export_excel():
    import io
    import openpyxl
    from fastapi.responses import StreamingResponse
    from app.services.mv_investment_planner import load_mv_snapshot

    snap = load_mv_snapshot()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PowerFlow_10_XT_22kV"
    ws.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "Q đỉnh (kVAr)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ (kW)", "Số đoạn dây nhỏ"])
    for f in (snap.get("mv_screening") or {}).get("feeders") or []:
        ws.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["q_peak_kvar"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"]])

    ws2 = wb.create_sheet("DeXuat_BoSung_04kV_Thieu_v19")
    ws2.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
    lv_gap = snap.get("lv_gap_analysis") or {}
    for s in (lv_gap.get("missing_urgent_top15") or []):
        ws2.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
    for s in (lv_gap.get("missing_plan_top15") or []):
        ws2.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx"'},
    )


@app.post("/api/capacity/lv-import-bm2")
def api_capacity_lv_import_bm2(xlsx_path: str = ""):
    from app.services.lv_conductor_resolver import DEFAULT_BM2_XLSX_PATH, import_bm2_feeder_wires
    try:
        return import_bm2_feeder_wires(xlsx_path.strip() or DEFAULT_BM2_XLSX_PATH)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class CloudSyncRequest(BaseModel):
    mode: str = "all"  # "doxa2" | "ttht" | "all"
    requested_by: str = "web"


@app.post("/api/cloud/request-sync")
def api_cloud_request_sync(req: CloudSyncRequest):
    from datetime import datetime
    from app.db.firebase_sync import fb_get_json, fb_is_enabled, fb_put_json

    if not fb_is_enabled():
        raise HTTPException(status_code=400, detail="Chưa cấu hình Firebase RTDB để chuyển tiếp lệnh đồng bộ")
    mode = (req.mode or "all").strip().lower()
    if mode not in ("doxa2", "ttht", "all"):
        mode = "all"
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "id": f"sync_{int(datetime.now().timestamp())}",
        "mode": mode,
        "status": "pending",
        "message": f"Đã gửi lệnh đồng bộ ({mode.upper()}) về máy chính có VPN...",
        "requested_at": now_iso,
        "updated_at": now_iso,
        "requested_by": req.requested_by or "web",
    }
    ok = fb_put_json("sync_queue/latest", payload)
    hb = fb_get_json("sync_queue/worker_heartbeat") or {}
    if not ok:
        raise HTTPException(status_code=502, detail="Không thể ghi lệnh đồng bộ lên Firebase RTDB")
    return {"ok": True, "job": payload, "worker_heartbeat": hb}


@app.get("/api/cloud/sync-status")
def api_cloud_sync_status():
    from app.db.firebase_sync import fb_get_json, fb_is_enabled

    if not fb_is_enabled():
        return {"enabled": False, "job": None, "worker_heartbeat": None}
    return {
        "enabled": True,
        "job": fb_get_json("sync_queue/latest"),
        "worker_heartbeat": fb_get_json("sync_queue/worker_heartbeat"),
    }


@app.post("/api/cloud/worker-heartbeat")
def api_cloud_worker_heartbeat(payload: Dict[str, Any]):
    from app.db.firebase_sync import fb_is_enabled, fb_put_json
    if not fb_is_enabled():
        return {"ok": False}
    return {"ok": fb_put_json("sync_queue/worker_heartbeat", payload)}


@app.post("/api/cloud/worker-job")
def api_cloud_worker_job(payload: Dict[str, Any]):
    from app.db.firebase_sync import fb_is_enabled, fb_put_json
    if not fb_is_enabled():
        return {"ok": False}
    return {"ok": fb_put_json("sync_queue/latest", payload)}


@app.post("/api/cloud/reload-db")
async def api_cloud_reload_db(request: Request):
    from datetime import datetime
    from app.db.database import reload_remote_db_now
    from app.db.firebase_sync import fb_is_enabled, fb_put_json
    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}
    db_ver = str(body.get("db_ver") or int(datetime.now().timestamp())).strip()
    if fb_is_enabled():
        fb_put_json("sync_queue/db_meta", {
            "ver": db_ver,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
    ok = reload_remote_db_now()
    return {"ok": True, "reloaded": ok, "db_ver": db_ver}


class LvTopologyOverrideRequest(BaseModel):
    ma_diem_do: str
    root_pole: str = ""
    pole_feeders: Dict[str, str] = {}
    connect_edges: List[List[str]] = []
    note: str = ""


@app.post("/api/capacity/lv-topology-override")
def api_save_lv_topology_override(req: LvTopologyOverrideRequest):
    from datetime import datetime
    from app.db.firebase_sync import fb_put_json, fb_put_record
    from app.services.lv_investment_planner import invalidate_lv_investment_cache
    from app.services.lv_repair_engine import ensure_repair_tables, parse_topo_override, refresh_lv_diagnostic_index

    code = (req.ma_diem_do or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Thiếu ma_diem_do")
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = get_conn()
        try:
            ensure_repair_tables(conn)
            old_row = conn.execute("SELECT override_json FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
            merged_ov = parse_topo_override(old_row["override_json"]) if (old_row and old_row["override_json"]) else parse_topo_override({})
            merged_ov["root_pole"] = (req.root_pole or "").strip().upper()
            merged_ov["pole_feeders"] = {str(k).strip().upper(): str(v).strip().upper() for k, v in (req.pole_feeders or {}).items() if str(k).strip() and str(v).strip()}
            merged_ov["connect_edges"] = [[str(p[0]).strip().upper(), str(p[1]).strip().upper()] for p in (req.connect_edges or []) if isinstance(p, list) and len(p) == 2 and p[0] and p[1]]
            merged_ov["version"] = int(merged_ov.get("version") or 0) + 1
            ov_obj = {k: v for k, v in merged_ov.items() if not k.startswith("_")}
            ov_json = json.dumps(ov_obj, ensure_ascii=False)
            conn.execute(
                "INSERT OR REPLACE INTO lv_topology_overrides (ma_diem_do, override_json, note, updated_at) VALUES (?, ?, ?, ?)",
                (code, ov_json, req.note or "", now_iso),
            )
            refresh_lv_diagnostic_index(conn, code, commit=False)
            try:
                log_audit("LV_TOPOLOGY_OVERRIDE", code, ov_obj, conn=conn)
            except Exception:
                pass
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi lưu DB đính chính Topo: {exc}")
    fb_ok = fb_put_record("lv_topology_overrides", code, {
        "ma_diem_do": code,
        "override_json": ov_json,
        "note": req.note or "",
        "updated_at": now_iso,
    })
    fb_put_json("ops_state/_meta/rev", {"rev": now_iso, "last_code": code})
    invalidate_lv_investment_cache(code)
    return {"ok": True, "ma_diem_do": code, "override": ov_obj, "synced_firebase": fb_ok, "updated_at": now_iso}


@app.delete("/api/capacity/lv-topology-override/{ma_diem_do}")
def api_delete_lv_topology_override(ma_diem_do: str):
    from datetime import datetime
    from app.db.firebase_sync import fb_delete_record, fb_put_json
    from app.services.lv_investment_planner import invalidate_lv_investment_cache
    from app.services.lv_repair_engine import ensure_repair_tables, refresh_lv_diagnostic_index
    code = (ma_diem_do or "").strip()
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = get_conn()
        try:
            ensure_repair_tables(conn)
            conn.execute("DELETE FROM lv_topology_overrides WHERE ma_diem_do=?", (code,))
            refresh_lv_diagnostic_index(conn, code, commit=False)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi xóa DB đính chính Topo: {exc}")
    fb_ok = fb_delete_record("lv_topology_overrides", code)
    fb_put_json("ops_state/_meta/rev", {"rev": now_iso, "last_code": code})
    invalidate_lv_investment_cache(code)
    return {"ok": True, "ma_diem_do": code, "synced_firebase": fb_ok}


class LvTopologyPreviewRequest(BaseModel):
    ma_diem_do: str
    scope: str = "single_tree"
    topo_override: Optional[Dict[str, Any]] = None
    span_wire_overrides: Optional[List[Dict[str, str]]] = None
    neighbor_code: Optional[str] = None
    neighbor_topo_override: Optional[Dict[str, Any]] = None


class LvRepairCommitRequest(BaseModel):
    ma_diem_do: str
    expected_version: Optional[int] = None
    topo_override: Optional[Dict[str, Any]] = None
    span_wire_overrides: Optional[List[Dict[str, str]]] = None
    note: str = ""


class LvRepairRollbackRequest(BaseModel):
    ma_diem_do: str
    rev_id: int


@app.get("/api/capacity/lv-repair-queue")
def api_lv_repair_queue(filter: str = "all"):
    from app.services.lv_repair_engine import get_lv_repair_queue
    return get_lv_repair_queue(filter_key=filter)


@app.get("/api/capacity/lv-repair-revisions/{ma_diem_do}")
def api_lv_repair_revisions(ma_diem_do: str):
    from app.services.lv_repair_engine import ensure_repair_tables
    code = (ma_diem_do or "").strip()
    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT rev_id, ma_diem_do, version, author, note, created_at FROM lv_topology_revisions WHERE ma_diem_do=? ORDER BY rev_id DESC LIMIT 10",
                (code,),
            ).fetchall()
        ]
    finally:
        conn.close()
    return {"ma_diem_do": code, "revisions": rows}


@app.post("/api/capacity/lv-topology-preview")
def api_lv_topology_preview(body: LvTopologyPreviewRequest):
    from app.services.lv_repair_engine import preview_lv_repair
    ov = body.topo_override or {}
    if len(body.span_wire_overrides or []) > 500 or sum(len(ov.get(k) or []) if isinstance(ov.get(k), (list, dict)) else 0 for k in ("added_poles", "connect_edges", "remove_edges", "open_switches", "pole_coords", "pole_feeders", "customer_pole_map")) > 800:
        raise HTTPException(status_code=422, detail="Bản nháp vượt quá kích thước cho phép trong 1 phiên mô phỏng.")
    try:
        res = preview_lv_repair(
            ma_diem_do=body.ma_diem_do,
            scope=body.scope,
            topo_override=body.topo_override,
            span_wire_overrides=body.span_wire_overrides,
            neighbor_code=body.neighbor_code,
            neighbor_topo_override=body.neighbor_topo_override,
        )
        if not res["ok"] and not (res.get("ma_diem_do") or "").strip():
            return JSONResponse(status_code=422, content=res)
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/capacity/lv-repair-commit")
def api_lv_repair_commit(body: LvRepairCommitRequest):
    from app.services.lv_repair_engine import commit_lv_repair
    status_code, payload = commit_lv_repair(
        ma_diem_do=body.ma_diem_do,
        expected_version=body.expected_version,
        topo_override=body.topo_override,
        span_wire_overrides=body.span_wire_overrides,
        note=body.note,
    )
    if status_code >= 400:
        return JSONResponse(status_code=status_code, content=payload)
    return payload


@app.post("/api/capacity/lv-repair-rollback")
def api_lv_repair_rollback(body: LvRepairRollbackRequest):
    from app.services.lv_repair_engine import rollback_lv_repair
    status_code, payload = rollback_lv_repair(body.ma_diem_do, body.rev_id)
    if status_code >= 400:
        return JSONResponse(status_code=status_code, content=payload)
    return payload


@app.post("/api/capacity/lv-repair-resync-fb/{ma_diem_do}")
def api_lv_repair_resync_fb(ma_diem_do: str):
    from datetime import datetime
    from app.services.lv_conductor_resolver import _sync_span_wires_firebase
    from app.services.lv_repair_engine import _sync_fb_override_and_revisions, ensure_repair_tables
    code = (ma_diem_do or "").strip()
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        row = conn.execute("SELECT override_json, note, updated_at FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
        ov_json = row["override_json"] if row else None
        note = (row["note"] if row else "") or ""
        ts = (row["updated_at"] if row else now_iso) or now_iso
        _sync_span_wires_firebase(conn, code)
        fb_ok = _sync_fb_override_and_revisions(conn, code, ov_json, note, ts)
    finally:
        conn.close()
    return {"ok": fb_ok, "ma_diem_do": code, "synced_firebase": fb_ok}


@app.get("/api/capacity/ttht-substations")
def api_ttht_substations():
    conn = get_conn()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen, so_cot, lat, lon, matched_ma_diem_do "
                "FROM ttht_all_substations ORDER BY matched_ma_diem_do IS NULL DESC, ttht_ten_tram"
            ).fetchall()
        ]
    finally:
        conn.close()
    return {"items": rows}
