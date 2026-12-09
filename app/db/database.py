import io
import json
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import openpyxl

from app.core.config import BASE_DIR, settings
from app.db.firebase_sync import fb_hydrate_sqlite, fb_is_enabled
from app.db.turso_adapter import TursoConnection

_REMOTE_DB_LOCK = threading.Lock()
_LAST_REMOTE_CHK_TS = 0.0


def _probe_remote_db_sig(remote_url: str) -> str:
    req = urllib.request.Request(remote_url, headers={"User-Agent": "PowerGridOS/3.0"}, method="HEAD")
    with urllib.request.urlopen(req, timeout=7.0) as resp:
        return f"{resp.headers.get('ETag', '')}|{resp.headers.get('Last-Modified', '')}|{resp.headers.get('Content-Length', '')}"


def _probe_firebase_db_ver() -> str:
    try:
        from app.db.firebase_sync import fb_get_json, fb_is_enabled
        if not fb_is_enabled():
            return ""
        meta = fb_get_json("sync_queue/db_meta", timeout=2.5)
        if isinstance(meta, dict):
            return str(meta.get("ver") or "").strip()
    except Exception:
        pass
    return ""


def _ensure_remote_db_downloaded(force: bool = False) -> bool:
    global _LAST_REMOTE_CHK_TS
    remote_url = os.getenv("REMOTE_DB_URL", "").strip()
    if not remote_url:
        return False

    db_exists = settings.DB_PATH.exists()
    now_ts = time.time()
    if db_exists and not force and (now_ts - _LAST_REMOTE_CHK_TS) < 30.0:
        return False

    with _REMOTE_DB_LOCK:
        now_ts = time.time()
        db_exists = settings.DB_PATH.exists()
        if db_exists and not force and (now_ts - _LAST_REMOTE_CHK_TS) < 30.0:
            return False
        _LAST_REMOTE_CHK_TS = now_ts

        meta_path = Path(str(settings.DB_PATH) + ".meta")
        cur_sig = meta_path.read_text(encoding="utf-8").strip() if meta_path.exists() else ""
        fb_ver = _probe_firebase_db_ver()
        remote_sig = ""
        if db_exists and not force:
            if fb_ver:
                if cur_sig.startswith(f"fb:{fb_ver}|") or cur_sig == f"fb:{fb_ver}":
                    return False
            else:
                try:
                    remote_sig = _probe_remote_db_sig(remote_url)
                except Exception:
                    return False
                if remote_sig and cur_sig == remote_sig:
                    return False

        settings.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_dl = Path(str(settings.DB_PATH) + ".dl")
        req = urllib.request.Request(remote_url, headers={"User-Agent": "PowerGridOS/3.0"})
        raw = None
        last_dl_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60.0) as resp:
                    if not remote_sig:
                        remote_sig = f"{resp.headers.get('ETag', '')}|{resp.headers.get('Last-Modified', '')}|{resp.headers.get('Content-Length', '')}"
                    raw = resp.read()
                break
            except Exception as exc_dl:
                last_dl_err = exc_dl
                code_err = getattr(exc_dl, "code", None)
                if attempt < 2 and (code_err in (404, 429, 500, 502, 503, 504) or code_err is None):
                    time.sleep(2.5)
                    continue
                raise
        if raw is None:
            if db_exists:
                return False
            raise last_dl_err or RuntimeError("Failed to download remote DB")
        if remote_url.split("?")[0].lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(raw)
        tmp_dl.write_bytes(raw)
        for suffix in ("-wal", "-shm"):
            side = Path(str(settings.DB_PATH) + suffix)
            if side.exists():
                try:
                    side.unlink()
                except OSError:
                    pass
        tmp_dl.replace(settings.DB_PATH)
        saved_sig = f"fb:{fb_ver}|{remote_sig}" if fb_ver else remote_sig
        if saved_sig:
            try:
                meta_path.write_text(saved_sig, encoding="utf-8")
            except OSError:
                pass
        return True


def reload_remote_db_now() -> bool:
    """Force-refresh cached remote DB on Cloud serverless instances."""
    global _LAST_REMOTE_CHK_TS
    _LAST_REMOTE_CHK_TS = 0.0
    changed = _ensure_remote_db_downloaded(force=True)
    if changed:
        conn = get_conn()
        try:
            if fb_is_enabled():
                fb_hydrate_sqlite(conn)
        finally:
            conn.close()
    return changed


_LAST_FB_REV_CHK_TS: float = 0.0
_LAST_SEEN_FB_REV: str = ""


def get_conn() -> Any:
    global _LAST_FB_REV_CHK_TS, _LAST_SEEN_FB_REV
    turso_url = os.getenv("TURSO_DATABASE_URL", "").strip()
    turso_token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if turso_url and turso_token:
        return TursoConnection(turso_url, turso_token)
    remote_mode = bool(os.getenv("REMOTE_DB_URL", "").strip())
    just_downloaded = _ensure_remote_db_downloaded()
    conn = sqlite3.connect(settings.DB_PATH, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE;" if remote_mode else "PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    if just_downloaded and fb_is_enabled():
        fb_hydrate_sqlite(conn)
    elif os.getenv("VERCEL") and fb_is_enabled():
        import time as _t
        now_t = _t.time()
        if (now_t - _LAST_FB_REV_CHK_TS) >= 20.0:
            _LAST_FB_REV_CHK_TS = now_t
            try:
                from app.db.firebase_sync import fb_get_json
                meta = fb_get_json("ops_state/_meta/rev", timeout=3.0)
                cur_rev = str(meta.get("rev") or "") if isinstance(meta, dict) else ""
                if cur_rev and cur_rev != _LAST_SEEN_FB_REV:
                    fb_hydrate_sqlite(conn)
                    _LAST_SEEN_FB_REV = cur_rev
            except Exception:
                pass
    return conn


def init_db() -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS master_tba (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT,
            ten_tba TEXT,
            ma_phu TEXT,
            xt TEXT,
            tai_san TEXT,
            sdm REAL,
            source TEXT,
            status TEXT DEFAULT 'active',
            note TEXT,
            updated_at TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_master_tba_code ON master_tba(ma_diem_do);

        CREATE TABLE IF NOT EXISTS master_idm_mba (
            loai TEXT NOT NULL,
            sdm REAL NOT NULL,
            idm REAL NOT NULL,
            PRIMARY KEY (loai, sdm)
        );

        CREATE TABLE IF NOT EXISTS master_bu_ha (
            ma_diem_do TEXT PRIMARY KEY
        );

        CREATE TABLE IF NOT EXISTS master_xt_cspk (
            stt INTEGER,
            xt TEXT NOT NULL,
            ma_diem_do TEXT PRIMARY KEY
        );

        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            status TEXT NOT NULL,
            summary_json TEXT
        );

        CREATE TABLE IF NOT EXISTS tba_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            he_thong TEXT NOT NULL,
            ma_diem_do TEXT NOT NULL,
            ten_diem_do TEXT,
            ten_dstb TEXT,
            tba_xt TEXT,
            xt TEXT,
            tai_san TEXT,
            hsn REAL DEFAULT 1,
            loai_mba TEXT,
            sdm REAL,
            idm REAL,
            va_max REAL, vb_max REAL, vc_max REAL,
            va_min REAL, vb_min REAL, vc_min REAL,
            time_u_max TEXT,
            danh_gia_u TEXT,
            ia_max REAL, ib_max REAL, ic_max REAL,
            ia_tb REAL, ib_tb REAL, ic_tb REAL,
            time_i_max TEXT,
            qua_tai_cuon_day TEXT,
            p_max REAL, q_theo_pmax REAL, s_max REAL,
            time_s_max TEXT,
            mang_tai_pct REAL,
            danh_gia_smax TEXT,
            io_max REAL,
            io_pct REAL,
            ty_le_io_15 REAL,
            danh_gia_mcb TEXT,
            optimal_json TEXT,
            q_giao_tong REAL, q_nhan_tong REAL,
            p_giao_tong REAL, p_nhan_tong REAL,
            thieu_q_pct REAL, du_q_pct REAL,
            danh_gia_cspk TEXT,
            tinh_trang_cspk TEXT,
            vi_tri_bu TEXT,
            q_ngay_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tba_metrics_run ON tba_metrics(run_id, he_thong);

        CREATE TABLE IF NOT EXISTS cspk_xt_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            stt INTEGER,
            xt TEXT NOT NULL,
            ma_diem_do TEXT NOT NULL,
            ht_p_giao REAL, ht_p_nhan REAL, ht_q_giao REAL, ht_q_nhan REAL,
            ht_thieu_pct REAL, ht_du_pct REAL, ht_danh_gia TEXT,
            db_p_giao REAL, db_p_nhan REAL, db_q_giao REAL, db_q_nhan REAL,
            db_thieu_pct REAL, db_du_pct REAL, db_danh_gia TEXT,
            n1_p_giao REAL, n1_p_nhan REAL, n1_q_giao REAL, n1_q_nhan REAL,
            n1_thieu_pct REAL, n1_du_pct REAL, n1_danh_gia TEXT,
            n2_p_giao REAL, n2_p_nhan REAL, n2_q_giao REAL, n2_q_nhan REAL,
            n2_thieu_pct REAL, n2_du_pct REAL, n2_danh_gia TEXT
        );

        CREATE TABLE IF NOT EXISTS audit_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            summary_json TEXT NOT NULL,
            details_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tba_daily_stats (
            stat_date TEXT NOT NULL,
            he_thong TEXT NOT NULL,
            ma_diem_do TEXT NOT NULL,
            va_max REAL DEFAULT 0, vb_max REAL DEFAULT 0, vc_max REAL DEFAULT 0,
            va_min REAL DEFAULT 0, vb_min REAL DEFAULT 0, vc_min REAL DEFAULT 0,
            time_u_max TEXT,
            ia_max REAL DEFAULT 0, ib_max REAL DEFAULT 0, ic_max REAL DEFAULT 0,
            sum_ia REAL DEFAULT 0, sum_ib REAL DEFAULT 0, sum_ic REAL DEFAULT 0, cnt_i INTEGER DEFAULT 0,
            time_i_max TEXT,
            p_max REAL DEFAULT 0, q_at_pmax REAL DEFAULT 0, s_max REAL DEFAULT 0,
            time_s_max TEXT,
            io_max REAL DEFAULT 0, io_pct_at_max REAL DEFAULT 0,
            valid_i3_cnt INTEGER DEFAULT 0, over15_cnt INTEGER DEFAULT 0,
            overload_samples INTEGER DEFAULT 0, full_load_samples INTEGER DEFAULT 0,
            overvolt_samples INTEGER DEFAULT 0, total_samples INTEGER DEFAULT 0,
            p_giao REAL DEFAULT 0, p_nhan REAL DEFAULT 0,
            q_giao REAL DEFAULT 0, q_nhan REAL DEFAULT 0,
            spikes_filtered INTEGER DEFAULT 0,
            hourly_s_json TEXT,
            PRIMARY KEY (stat_date, he_thong, ma_diem_do)
        );
        CREATE INDEX IF NOT EXISTS idx_daily_code_date ON tba_daily_stats(ma_diem_do, stat_date);
        CREATE INDEX IF NOT EXISTS idx_daily_date_ht ON tba_daily_stats(stat_date, he_thong);

        CREATE TABLE IF NOT EXISTS feeder_daily_stats (
            stat_date TEXT NOT NULL,
            xt TEXT NOT NULL,
            ma_diem_do TEXT NOT NULL,
            p_giao REAL DEFAULT 0,
            p_nhan REAL DEFAULT 0,
            q_giao REAL DEFAULT 0,
            q_nhan REAL DEFAULT 0,
            PRIMARY KEY (stat_date, ma_diem_do)
        );
        CREATE INDEX IF NOT EXISTS idx_feeder_daily_date ON feeder_daily_stats(stat_date);

        CREATE TABLE IF NOT EXISTS evn_catalog_cache (
            app_name TEXT PRIMARY KEY,
            fetched_at TEXT NOT NULL,
            data_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS master_asset_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT NOT NULL,
            ten_tba TEXT,
            ma_phu TEXT,
            xt TEXT,
            tai_san TEXT,
            sdm REAL,
            hsn REAL DEFAULT 1,
            effective_from TEXT NOT NULL,
            effective_to TEXT,
            reason TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_asset_hist_code ON master_asset_history(ma_diem_do, effective_from);

        CREATE TABLE IF NOT EXISTS sync_failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_type TEXT NOT NULL,
            stream_type TEXT NOT NULL,
            ma_diem_do TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            error_msg TEXT,
            attempts INTEGER DEFAULT 1,
            status TEXT DEFAULT 'pending',
            updated_at TEXT NOT NULL,
            UNIQUE(stream_type, ma_diem_do, start_date, end_date)
        );
        CREATE INDEX IF NOT EXISTS idx_sync_fail_status ON sync_failures(status);

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            actor TEXT DEFAULT 'local_admin',
            action TEXT NOT NULL,
            target_id TEXT,
            details_json TEXT
        );

        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS cspk_tba_actions (
            ma_diem_do TEXT PRIMARY KEY,
            workflow_status TEXT NOT NULL DEFAULT 'Chưa xử lý',
            cap_config TEXT,
            action_note TEXT,
            action_date TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_ignored_codes (
            ma_diem_do TEXT PRIMARY KEY,
            reason TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tba_remediations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT NOT NULL,
            issue_category TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'resolved',
            resolved_date TEXT DEFAULT '',
            planned_date TEXT DEFAULT '',
            action_taken TEXT DEFAULT '',
            target_ma_diem_do TEXT DEFAULT '',
            new_sdm REAL,
            executor TEXT DEFAULT '',
            note TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(ma_diem_do, issue_category)
        );
        CREATE INDEX IF NOT EXISTS idx_rem_code ON tba_remediations(ma_diem_do);

        CREATE TABLE IF NOT EXISTS tba_remediation_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT NOT NULL,
            issue_category TEXT NOT NULL,
            status TEXT NOT NULL,
            resolved_date TEXT DEFAULT '',
            planned_date TEXT DEFAULT '',
            action_taken TEXT DEFAULT '',
            target_ma_diem_do TEXT DEFAULT '',
            new_sdm REAL,
            executor TEXT DEFAULT '',
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_rem_hist_code ON tba_remediation_history(ma_diem_do, created_at);

        CREATE TABLE IF NOT EXISTS tba_adjacency (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do_a TEXT NOT NULL,
            ma_diem_do_b TEXT NOT NULL,
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(ma_diem_do_a, ma_diem_do_b)
        );

        CREATE TABLE IF NOT EXISTS warehouse_spare_mba (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sdm REAL NOT NULL,
            phase_type TEXT NOT NULL DEFAULT '3 pha',
            qty INTEGER NOT NULL DEFAULT 0,
            note TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(sdm, phase_type)
        );

        CREATE TABLE IF NOT EXISTS mba_operation_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT NOT NULL,
            event_date TEXT NOT NULL,
            event_time TEXT DEFAULT '',
            event_type TEXT NOT NULL DEFAULT 'khac',
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            oil_temp_c REAL,
            insulation_mohm REAL,
            tap_position TEXT DEFAULT '',
            serial_number TEXT DEFAULT '',
            manufacturer_year TEXT DEFAULT '',
            executor TEXT DEFAULT '',
            partner_code TEXT DEFAULT '',
            old_sdm REAL,
            new_sdm REAL,
            loan_source TEXT DEFAULT '',
            orig_mba_location TEXT DEFAULT '',
            root_cause TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mba_op_logs_code_date ON mba_operation_logs(ma_diem_do, event_date DESC, id DESC);

        CREATE TABLE IF NOT EXISTS mba_asset_specs (
            ma_diem_do TEXT PRIMARY KEY,
            serial_number TEXT DEFAULT '',
            asset_code_tscd TEXT DEFAULT '',
            manufacturer TEXT DEFAULT '',
            mfg_year TEXT DEFAULT '',
            mba_status TEXT DEFAULT 'normal',
            loan_source TEXT DEFAULT '',
            orig_mba_location TEXT DEFAULT 'Tại trạm',
            ti_ratio TEXT DEFAULT '',
            mccb_amp REAL,
            cap_kvar REAL,
            ground_ohm REAL,
            tap_position TEXT DEFAULT '',
            last_test_date TEXT DEFAULT '',
            test_cycle_months INTEGER DEFAULT 36,
            last_maint_date TEXT DEFAULT '',
            special_flag TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ttht_tba_gis (
            ma_diem_do TEXT PRIMARY KEY,
            ttht_ma_tram TEXT DEFAULT '',
            ttht_ten_tram TEXT DEFAULT '',
            tram_type TEXT DEFAULT '',
            xuattuyen TEXT DEFAULT '',
            ma_duongday TEXT DEFAULT '',
            ten_duongday TEXT DEFAULT '',
            so_cot TEXT DEFAULT '',
            lat REAL,
            lon REAL,
            loai_cot TEXT DEFAULT '',
            chieu_cao TEXT DEFAULT '',
            nha_san_xuat TEXT DEFAULT '',
            thiet_bi_json TEXT DEFAULT '[]',
            lk_cot_truoc TEXT DEFAULT '',
            lk_cot_sau TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ttht_all_substations (
            ttht_ma_tram TEXT PRIMARY KEY,
            ttht_ten_tram TEXT DEFAULT '',
            tram_type TEXT DEFAULT '',
            xuattuyen TEXT DEFAULT '',
            so_cot TEXT DEFAULT '',
            lat REAL,
            lon REAL,
            matched_ma_diem_do TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ttht_station_mapping (
            ttht_ma_tram TEXT PRIMARY KEY,
            ma_diem_do TEXT NOT NULL,
            source TEXT DEFAULT 'manual',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS lv_saved_plans (
            ma_diem_do TEXT PRIMARY KEY,
            scenario_rank INTEGER DEFAULT 1,
            priority_tier INTEGER DEFAULT 1,
            summary_text TEXT DEFAULT '',
            scenario_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'approved',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ttht_lines (
            ma_duongday TEXT PRIMARY KEY,
            ma_xuattuyen TEXT DEFAULT '',
            ma_tramnguon TEXT DEFAULT '',
            ten_duongday TEXT DEFAULT '',
            hieu_dien_the TEXT DEFAULT '',
            ma_duongday_cha TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ttht_lv_poles (
            ma_diem_do TEXT NOT NULL,
            ttht_ma_tram TEXT DEFAULT '',
            so_cot TEXT NOT NULL,
            feeder TEXT DEFAULT '',
            lat REAL,
            lon REAL,
            lk_next TEXT DEFAULT '',
            lk_prev TEXT DEFAULT '',
            lk_type TEXT DEFAULT 'P',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, so_cot)
        );

        CREATE TABLE IF NOT EXISTS ttht_lv_pole_loads (
            ma_diem_do TEXT NOT NULL,
            so_cot TEXT NOT NULL,
            cust_1p INTEGER DEFAULT 0,
            cust_3p INTEGER DEFAULT 0,
            cust_sxkd INTEGER DEFAULT 0,
            load_weight REAL DEFAULT 0.0,
            ma_lo TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, so_cot)
        );

        CREATE TABLE IF NOT EXISTS ttht_lv_customers (
            ma_diem_do TEXT NOT NULL,
            ma_ddo TEXT NOT NULL,
            ma_khang TEXT DEFAULT '',
            ten_khang TEXT DEFAULT '',
            so_cot TEXT DEFAULT '',
            so_pha INTEGER DEFAULT 1,
            loai_cto TEXT DEFAULT '',
            gia_dien TEXT DEFAULT '',
            ma_lo TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, ma_ddo)
        );

        CREATE TABLE IF NOT EXISTS lv_customer_loads (
            ma_diem_do TEXT NOT NULL,
            ma_ddo TEXT NOT NULL,
            so_cot TEXT DEFAULT '',
            start_date TEXT DEFAULT '',
            end_date TEXT DEFAULT '',
            kwh_period REAL DEFAULT 0.0,
            p_avg_kw REAL DEFAULT 0.0,
            p_max_kw REAL DEFAULT 0.0,
            is_actual INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, ma_ddo)
        );

        CREATE TABLE IF NOT EXISTS lv_bm2_feeder_wires (
            ttht_ma_tram TEXT NOT NULL,
            feeder TEXT NOT NULL,
            wire_type TEXT NOT NULL,
            raw_wire_type TEXT DEFAULT '',
            length_km REAL DEFAULT 0.0,
            station_name TEXT DEFAULT '',
            source_file TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ttht_ma_tram, feeder)
        );

        CREATE TABLE IF NOT EXISTS lv_span_wire_overrides (
            ma_diem_do TEXT NOT NULL,
            pole_from TEXT NOT NULL,
            pole_to TEXT NOT NULL,
            wire_type TEXT NOT NULL,
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, pole_from, pole_to)
        );

        CREATE TABLE IF NOT EXISTS lv_feeder_vdrop_obs (
            ma_diem_do TEXT NOT NULL,
            feeder TEXT NOT NULL,
            vdrop_peak_pct REAL DEFAULT 0.0,
            vdrop_sample_v REAL DEFAULT 0.0,
            tba_kw_at_sample REAL DEFAULT 0.0,
            sample_pole TEXT DEFAULT '',
            sample_count INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, feeder)
        );

        CREATE TABLE IF NOT EXISTS lv_pole_vdrop_obs (
            ma_diem_do TEXT NOT NULL,
            feeder TEXT NOT NULL,
            so_cot TEXT NOT NULL,
            vdrop_peak_pct REAL DEFAULT 0.0,
            vdrop_sample_v REAL DEFAULT 0.0,
            tba_kw_at_sample REAL DEFAULT 0.0,
            sample_count INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, feeder, so_cot)
        );

        CREATE TABLE IF NOT EXISTS lv_doxa_sync_log (
            ma_diem_do TEXT PRIMARY KEY,
            sync_ver INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT '',
            actual_count INTEGER DEFAULT 0,
            pole_vdrop_count INTEGER DEFAULT 0,
            feeder_vdrop_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'ok'
        );

        CREATE TABLE IF NOT EXISTS lv_cad_span_wires (
            ma_diem_do TEXT NOT NULL,
            u_pole TEXT NOT NULL,
            v_pole TEXT NOT NULL,
            feeder TEXT DEFAULT '',
            wire_type TEXT NOT NULL,
            raw_wire TEXT DEFAULT '',
            is_2wire INTEGER DEFAULT 0,
            is_av INTEGER DEFAULT 0,
            origin TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, u_pole, v_pole)
        );

        CREATE TABLE IF NOT EXISTS lv_wire_triangulation (
            ma_diem_do TEXT NOT NULL,
            feeder TEXT NOT NULL,
            grade TEXT DEFAULT '',
            recommended_wire TEXT DEFAULT '',
            cad_trunk_wire TEXT DEFAULT '',
            has_scl_done INTEGER DEFAULT 0,
            scl_wires TEXT DEFAULT '',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (ma_diem_do, feeder)
        );
        """
    )
    # Remove accidental empty root sqlite file if present
    orphan_db = BASE_DIR / "sieu_web_app.db"
    if orphan_db.exists() and orphan_db != settings.DB_PATH and orphan_db.stat().st_size == 0:
        try:
            orphan_db.unlink()
        except OSError:
            pass

    # Migrate missing columns safely for existing DBs
    cols = [r[1] for r in cur.execute("PRAGMA table_info(cspk_xt_metrics)").fetchall()]
    if "stt" not in cols:
        cur.execute("ALTER TABLE cspk_xt_metrics ADD COLUMN stt INTEGER")
    tba_cols = [r[1] for r in cur.execute("PRAGMA table_info(master_tba)").fetchall()]
    for col_name, col_def in [
        ("source", "TEXT"),
        ("status", "TEXT DEFAULT 'active'"),
        ("note", "TEXT"),
        ("updated_at", "TEXT"),
        ("hsn", "REAL DEFAULT 1.0"),
        ("verified_flags", "TEXT DEFAULT ''"),
        ("doi_tuong", "TEXT DEFAULT ''"),
        ("dia_diem", "TEXT DEFAULT ''"),
        ("udm_kv", "TEXT DEFAULT ''"),
    ]:
        if col_name not in tba_cols:
            cur.execute(f"ALTER TABLE master_tba ADD COLUMN {col_name} {col_def}")
    op_cols = [r[1] for r in cur.execute("PRAGMA table_info(mba_operation_logs)").fetchall()]
    for col_name, col_def in [
        ("partner_code", "TEXT DEFAULT ''"),
        ("old_sdm", "REAL"),
        ("new_sdm", "REAL"),
        ("loan_source", "TEXT DEFAULT ''"),
        ("orig_mba_location", "TEXT DEFAULT ''"),
        ("root_cause", "TEXT DEFAULT ''"),
    ]:
        if col_name not in op_cols:
            cur.execute(f"ALTER TABLE mba_operation_logs ADD COLUMN {col_name} {col_def}")
    daily_cols = [r[1] for r in cur.execute("PRAGMA table_info(tba_daily_stats)").fetchall()]
    for col_name, col_def in [
        ("undervolt_samples", "INTEGER DEFAULT 0"),
        ("severe_overvolt_samples", "INTEGER DEFAULT 0"),
        ("p_kwh_est", "REAL DEFAULT 0"),
        ("io_real_cnt", "INTEGER DEFAULT 0"),
        ("io_over15_real", "INTEGER DEFAULT 0"),
        ("io_pct_sim_max", "REAL DEFAULT 0"),
        ("sensor_fault_cnt", "INTEGER DEFAULT 0"),
        ("completeness_pct", "REAL DEFAULT 0"),
        ("simultaneous_io_max", "REAL DEFAULT 0"),
        ("simultaneous_io_pct_max", "REAL DEFAULT 0"),
        ("time_io_max", "TEXT"),
        ("ia_at_iomax", "REAL DEFAULT 0"),
        ("ib_at_iomax", "REAL DEFAULT 0"),
        ("ic_at_iomax", "REAL DEFAULT 0"),
        ("cspk_bronze_json", "TEXT DEFAULT ''"),
    ]:
        if col_name not in daily_cols:
            cur.execute(f"ALTER TABLE tba_daily_stats ADD COLUMN {col_name} {col_def}")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS lv_topology_overrides (
            ma_diem_do TEXT PRIMARY KEY,
            override_json TEXT DEFAULT '{}',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
        """
    )
    conn.commit()

    # Ensure multi-unit / standard transformer ratings exist in master_idm_mba
    for s_val, i_val in [(200.0, 288.7), (315.0, 454.7), (500.0, 721.7), (1120.0, 1616.6)]:
        cur.execute("INSERT OR IGNORE INTO master_idm_mba (sdm, idm) VALUES (?, ?)", (s_val, i_val))
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS lv_topology_overrides (
            ma_diem_do TEXT PRIMARY KEY,
            override_json TEXT DEFAULT '{}',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
        """
    )
    conn.commit()

    need_seed = (
        cur.execute("SELECT COUNT(*) FROM master_tba").fetchone()[0] == 0
        or cur.execute("SELECT COUNT(*) FROM master_xt_cspk").fetchone()[0] == 0
    )
    conn.close()
    if need_seed:
        refresh_master_from_source(prefer_gsheet=False)
    seed_asset_history_if_empty()


def seed_asset_history_if_empty() -> None:
    """Seed initial SCD Type 2 baseline records from current master_tba if empty."""
    conn = get_conn()
    cnt = conn.execute("SELECT COUNT(*) FROM master_asset_history").fetchone()[0]
    if cnt == 0:
        now = datetime.now().isoformat(timespec="seconds")
        rows = conn.execute(
            "SELECT ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm FROM master_tba WHERE ma_diem_do IS NOT NULL AND ma_diem_do != ''"
        ).fetchall()
        conn.executemany(
            """
            INSERT INTO master_asset_history (
                ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, effective_from, effective_to, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1.0, '2025-01-01', NULL, 'Khởi tạo baseline SCD Type 2', ?)
            """,
            [(r["ma_diem_do"], r["ten_tba"], r["ma_phu"], r["xt"], r["tai_san"], r["sdm"], now) for r in rows],
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lv_topology_overrides (
            ma_diem_do TEXT PRIMARY KEY,
            override_json TEXT DEFAULT '{}',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
        """
    )
    conn.commit()
    conn.close()


def record_asset_version(
    conn: sqlite3.Connection,
    ma_diem_do: str,
    ten_tba: str,
    ma_phu: str,
    xt: str,
    tai_san: str,
    sdm: Optional[float],
    effective_from: Optional[str] = None,
    reason: str = "Cập nhật thông số Master TBA",
    hsn: float = 1.0,
    force_new: bool = False,
) -> None:
    """Close previous open SCD Type 2 interval and open a new effective version when asset attributes change."""
    if not ma_diem_do:
        return
    eff = effective_from or datetime.now().strftime("%Y-%m-%d")
    now = datetime.now().isoformat(timespec="seconds")
    cur_open = conn.execute(
        "SELECT id, xt, ma_phu, tai_san, sdm, hsn, effective_from FROM master_asset_history "
        "WHERE ma_diem_do=? AND effective_to IS NULL ORDER BY id DESC LIMIT 1",
        (ma_diem_do,),
    ).fetchone()
    if cur_open:
        same = (
            not force_new
            and (cur_open["xt"] or "") == (xt or "")
            and (cur_open["ma_phu"] or "") == (ma_phu or "")
            and (cur_open["tai_san"] or "") == (tai_san or "")
            and cur_open["sdm"] == sdm
            and float(cur_open["hsn"] or 1.0) == float(hsn or 1.0)
        )
        if same:
            return
        if cur_open["effective_from"] == eff:
            conn.execute(
                "UPDATE master_asset_history SET ten_tba=?, ma_phu=?, xt=?, tai_san=?, sdm=?, hsn=?, reason=?, created_at=? WHERE id=?",
                (ten_tba, ma_phu, xt, tai_san, sdm, hsn, reason, now, cur_open["id"]),
            )
            return
        conn.execute("UPDATE master_asset_history SET effective_to=? WHERE id=?", (eff, cur_open["id"]))

    conn.execute(
        """
        INSERT INTO master_asset_history (
            ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, effective_from, effective_to, reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
        """,
        (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, eff, reason, now),
    )


def log_audit(
    action: str,
    target_id: str = "",
    details: Optional[dict] = None,
    actor: str = "local_admin",
    conn: Optional[sqlite3.Connection] = None,
) -> None:
    own = conn is None
    c = conn or get_conn()
    c.execute(
        "INSERT INTO audit_logs (created_at, actor, action, target_id, details_json) VALUES (?, ?, ?, ?, ?)",
        (
            datetime.now().isoformat(timespec="seconds"),
            actor,
            action,
            target_id,
            json.dumps(details or {}, ensure_ascii=False),
        ),
    )
    if own:
        c.commit()
        c.close()


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def refresh_master_from_source(prefer_gsheet: bool = True) -> dict:
    """Load master tables (DU LIEU TBA, IđmMBA, VI TRI BU HA, KẾT QUẢ CSPK) from live Google Sheet or local TỔNG HỢP.xlsx."""
    wb = None
    source_name = "local"
    if prefer_gsheet and settings.TARGET_SHEET_ID:
        try:
            url = f"https://docs.google.com/spreadsheets/d/{settings.TARGET_SHEET_ID}/export?format=xlsx"
            raw = urllib.request.urlopen(url, timeout=30).read()
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            source_name = "google_sheet"
        except Exception:
            wb = None

    if wb is None:
        if not settings.LEGACY_TONG_HOP_PATH.exists():
            return {"source": "none", "tba": 0, "xt": 0}
        wb = openpyxl.load_workbook(settings.LEGACY_TONG_HOP_PATH, read_only=True, data_only=True)
        source_name = "local_excel"

    conn = get_conn()
    cur = conn.cursor()

    # 1. DU LIEU TBA
    tba_rows = []
    if "DU LIEU TBA" in wb.sheetnames:
        ws = wb["DU LIEU TBA"]
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx < 3:
                continue
            code = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
            ten = str(row[2]).strip() if len(row) > 2 and row[2] is not None else ""
            if not code and not ten:
                continue
            ma_phu = str(row[4]).strip() if len(row) > 4 and row[4] is not None else ""
            xt = str(row[6]).strip() if len(row) > 6 and row[6] is not None else ""
            nd_kva = _to_float(row[8]) if len(row) > 8 else None
            ts_col = str(row[9]).strip() if len(row) > 9 and row[9] is not None else ""
            kh_kva = _to_float(row[10]) if len(row) > 10 else None
            tong_cs = _to_float(row[11]) if len(row) > 11 else None
            sdm = tong_cs or nd_kva or kh_kva
            if ts_col:
                tai_san = ts_col
            elif nd_kva and nd_kva > 0:
                tai_san = "Ngành điện"
            elif kh_kva and kh_kva > 0:
                tai_san = "Khách hàng"
            else:
                tai_san = "Khác"
            tba_rows.append((code, ten, ma_phu, xt, tai_san, sdm, None))
        if tba_rows:
            cur.execute("DELETE FROM master_tba")
            cur.executemany(
                "INSERT INTO master_tba (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, raw_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                tba_rows,
            )

    # 2. IđmMBA
    if "IđmMBA" in wb.sheetnames:
        ws = wb["IđmMBA"]
        idm_rows = []
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx < 2:
                continue
            s3 = _to_float(row[0]) if len(row) > 0 else None
            i3 = _to_float(row[1]) if len(row) > 1 else None
            if s3 and i3:
                idm_rows.append(("3 pha", s3, i3))
            s1 = _to_float(row[2]) if len(row) > 2 else None
            i1 = _to_float(row[3]) if len(row) > 3 else None
            if s1 and i1:
                idm_rows.append(("1 pha", s1, i1))
        if idm_rows:
            cur.execute("DELETE FROM master_idm_mba")
            cur.executemany("INSERT OR IGNORE INTO master_idm_mba (loai, sdm, idm) VALUES (?, ?, ?)", idm_rows)

    # 3. VI TRI BU HA
    if "VI TRI BU HA" in wb.sheetnames:
        ws = wb["VI TRI BU HA"]
        bu_rows = set()
        for row in ws.iter_rows(values_only=True):
            if len(row) > 3 and row[3]:
                code = str(row[3]).strip()
                if code and code.upper().startswith(("PC", "CT")):
                    bu_rows.add((code,))
        if bu_rows:
            cur.execute("DELETE FROM master_bu_ha")
            cur.executemany("INSERT OR IGNORE INTO master_bu_ha (ma_diem_do) VALUES (?)", list(bu_rows))

    # 4. KẾT QUẢ CSPK (danh sách xuất tuyến chuẩn)
    xt_rows = []
    if "KẾT QUẢ CSPK" in wb.sheetnames:
        ws = wb["KẾT QUẢ CSPK"]
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx == 0:
                continue
            xt_name = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
            code = str(row[2]).strip() if len(row) > 2 and row[2] is not None else ""
            if not code or not xt_name:
                continue
            stt_val = int(row[0]) if len(row) > 0 and isinstance(row[0], (int, float)) else None
            xt_rows.append((stt_val, xt_name, code))
        if xt_rows:
            cur.execute("DELETE FROM master_xt_cspk")
            cur.executemany("INSERT OR IGNORE INTO master_xt_cspk (stt, xt, ma_diem_do) VALUES (?, ?, ?)", xt_rows)

    wb.close()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS lv_topology_overrides (
            ma_diem_do TEXT PRIMARY KEY,
            override_json TEXT DEFAULT '{}',
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
        """
    )
    conn.commit()
    conn.close()
    return {"source": source_name, "tba": len(tba_rows), "xt": len(xt_rows)}
