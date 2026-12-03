"""Data Operations, Telemetry Quality, Backup/Restore & Audit Intelligence service."""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from app.core.config import settings
from app.db.database import get_conn, log_audit
from app.services.bronze_store import get_bronze_stats
from app.services.evn_auth import evn_auth
from app.services.evn_fetcher import evn_fetcher
from app.services.warehouse_engine import invalidate_warehouse_cache

BACKUP_DIR = settings.DATA_DIR / "backups"
MAX_BACKUPS = 5


def _norm_txt(v: Any) -> str:
    return unicodedata.normalize("NFC", " ".join(str(v or "").split()))


def _classify_failure_reason(err_msg: str) -> str:
    msg = (err_msg or "").lower()
    if any(k in msg for k in ("timeout", "timed out", "connection", "reset", "eof", "502", "503", "504")):
        return "Nghẽn mạng / Timeout Doxa2"
    if any(k in msg for k in ("401", "403", "token", "sso", "auth", "login", "unauthorized")):
        return "Hết phiên đăng nhập Doxa2"
    if any(k in msg for k in ("empty", "no data", "rỗng", "404")):
        return "Công tơ không trả dữ liệu"
    return "Lỗi khác / Định dạng"


def list_backups() -> List[Dict[str, Any]]:
    """List available SQLite database snapshots newest-first."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(BACKUP_DIR.glob("sieu_web_app_*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        items.append({
            "filename": p.name,
            "size_mb": round(st.st_size / (1024 * 1024), 2),
            "created_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        })
    return items


def create_db_backup(tag: str = "manual") -> Dict[str, Any]:
    """Create a consistent SQLite backup snapshot and rotate old files (keep MAX_BACKUPS)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_tag = "".join(c for c in (tag or "manual") if c.isalnum() or c in ("-", "_"))[:20] or "manual"
    dest = BACKUP_DIR / f"sieu_web_app_{safe_tag}_{ts}.db"

    src_conn = sqlite3.connect(str(settings.DB_PATH), timeout=30.0)
    dst_conn = sqlite3.connect(str(dest), timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    # Rotate old backups beyond MAX_BACKUPS
    all_bk = sorted(BACKUP_DIR.glob("sieu_web_app_*.db"), key=lambda x: x.stat().st_mtime, reverse=True)
    for old in all_bk[MAX_BACKUPS:]:
        try:
            old.unlink()
        except OSError:
            pass

    st = dest.stat()
    log_audit("DB_BACKUP", dest.name, {"tag": safe_tag, "size_mb": round(st.st_size / (1024 * 1024), 2)})
    return {"filename": dest.name, "size_mb": round(st.st_size / (1024 * 1024), 2), "backups": list_backups()}


def restore_db_backup(filename: str) -> Dict[str, Any]:
    """Restore SQLite database from a named backup snapshot safely."""
    clean_name = Path(filename or "").name
    src = BACKUP_DIR / clean_name
    if not clean_name.startswith("sieu_web_app_") or not clean_name.endswith(".db") or not src.exists():
        raise FileNotFoundError(f"Không tìm thấy bản sao lưu: {clean_name}")

    # Safety snapshot before restoring
    create_db_backup("pre_restore")

    src_conn = sqlite3.connect(str(src), timeout=30.0)
    dst_conn = sqlite3.connect(str(settings.DB_PATH), timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    invalidate_warehouse_cache()
    log_audit("DB_RESTORE", clean_name, {"restored_from": clean_name})
    return {"success": True, "restored_from": clean_name}


def run_system_self_check() -> Dict[str, Any]:
    """Run 5-point health self-test: SSO Auth, DSPM API, RF API, SQLite integrity, Disk space."""
    checks: List[Dict[str, Any]] = []

    # 1. SQLite PRAGMA quick_check
    t0 = time.perf_counter()
    try:
        conn = get_conn()
        res = conn.execute("PRAGMA quick_check").fetchone()
        conn.close()
        ok = bool(res and str(res[0]).lower() == "ok")
        checks.append({
            "name": "Toàn vẹn CSDL SQLite",
            "ok": ok,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "detail": f"PRAGMA quick_check: {res[0] if res else 'unknown'}",
        })
    except Exception as exc:
        checks.append({"name": "Toàn vẹn CSDL SQLite", "ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000), "detail": str(exc)})

    # 2. Disk & Bronze write check
    t1 = time.perf_counter()
    try:
        settings.BRONZE_DIR.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(str(settings.DATA_DIR))
        free_gb = round(usage.free / (1024 ** 3), 2)
        checks.append({
            "name": "Ổ đĩa & Quyền ghi Kho dữ liệu",
            "ok": free_gb >= 0.5,
            "latency_ms": round((time.perf_counter() - t1) * 1000),
            "detail": f"Còn trống {free_gb} GB",
        })
    except Exception as exc:
        checks.append({"name": "Ổ đĩa & Quyền ghi Kho dữ liệu", "ok": False, "latency_ms": round((time.perf_counter() - t1) * 1000), "detail": str(exc)})

    # 3. Doxa2 SSO Login
    sso_ok = False
    t2 = time.perf_counter()
    try:
        token = evn_auth.get_token(force_refresh=True)
        sso_ok = bool(token)
        checks.append({
            "name": "Đăng nhập tự động Doxa2 (SSO)",
            "ok": sso_ok,
            "latency_ms": round((time.perf_counter() - t2) * 1000),
            "detail": f"Phiên đăng nhập hợp lệ ({len(token)} ký tự)",
        })
    except Exception as exc:
        checks.append({"name": "Đăng nhập tự động Doxa2 (SSO)", "ok": False, "latency_ms": round((time.perf_counter() - t2) * 1000), "detail": str(exc)[:140]})

    # 4 & 5. DSPM & RF Catalog API probes
    for lbl, app_name in [("Cổng API DSPM", "DSPM"), ("Cổng API RF SPIDER", "RFSPIDER")]:
        ta = time.perf_counter()
        if not sso_ok:
            checks.append({"name": lbl, "ok": False, "latency_ms": 0, "detail": "Bỏ qua do chưa có phiên SSO"})
            continue
        try:
            items = evn_fetcher.fetch_catalog(app_name)
            checks.append({
                "name": lbl,
                "ok": True,
                "latency_ms": round((time.perf_counter() - ta) * 1000),
                "detail": f"Kết nối tốt ({len(items)} điểm đo)",
            })
        except Exception as exc:
            checks.append({"name": lbl, "ok": False, "latency_ms": round((time.perf_counter() - ta) * 1000), "detail": str(exc)[:120]})

    log_audit("SYSTEM_SELF_CHECK", "data_ops", {"passed": sum(1 for c in checks if c["ok"]), "total": len(checks)})
    return {"checked_at": datetime.now().isoformat(timespec="seconds"), "checks": checks}


def get_catalog_diff_preview() -> Dict[str, Any]:
    """Compare Doxa2 evn_catalog_cache against active master_tba to preview new/renamed/readdressed meters."""
    conn = get_conn()
    try:
        master_rows = [dict(r) for r in conn.execute("SELECT ma_diem_do, ten_tba, xt, sdm, status FROM master_tba").fetchall()]
        m_map = {str(r["ma_diem_do"] or "").strip(): r for r in master_rows if str(r["ma_diem_do"] or "").strip()}
        cat_rows = conn.execute("SELECT app_name, data_json, fetched_at FROM evn_catalog_cache").fetchall()
    finally:
        conn.close()

    new_in_doxa = []
    renamed = []
    seen = set()
    fetched_at = ""
    for app_name, dj, fat in cat_rows:
        if fat and fat > fetched_at:
            fetched_at = fat
        for item in json.loads(dj or "[]"):
            code = str(item.get("MA_DIEMDO") or item.get("MaDiemDo") or "").strip()
            if not code or code in seen:
                continue
            seen.add(code)
            ten_doxa = _norm_txt(item.get("TEN_DIEMDO") or item.get("TenDiemDo") or "")
            addr_doxa = _norm_txt(item.get("DIA_CHI") or item.get("DiaChi") or "")
            if code not in m_map:
                new_in_doxa.append({"ma_diem_do": code, "ten_doxa": ten_doxa, "dia_chi": addr_doxa, "he_thong": app_name})
            else:
                ten_m = _norm_txt(m_map[code].get("ten_tba") or "")
                if ten_doxa and ten_m and ten_doxa.lower() != ten_m.lower():
                    renamed.append({
                        "ma_diem_do": code,
                        "ten_master": ten_m,
                        "ten_doxa": ten_doxa,
                        "dia_chi": addr_doxa,
                        "he_thong": app_name,
                    })

    return {
        "fetched_at": fetched_at,
        "new_count": len(new_in_doxa),
        "renamed_count": len(renamed),
        "new_items": new_in_doxa[:100],
        "renamed_items": renamed[:150],
    }


def get_data_ops_overview(days: int = 45) -> Dict[str, Any]:
    """Return full Data Ops intelligence: calendar heatmap, telemetry quality, anomalies, backups, sync runs & digest."""
    days = max(7, min(180, int(days)))
    today = datetime.now().date()
    start_d = (today - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    end_d = today.strftime("%Y-%m-%d")

    conn = get_conn()
    try:
        # 1. Master inventory & duplicate/SCD2 checks
        master_all = [dict(r) for r in conn.execute("SELECT id, ma_diem_do, ma_phu, ten_tba, xt, tai_san, sdm, status FROM master_tba").fetchall()]
        active_master = [r for r in master_all if (r.get("status") or "active") == "active"]
        m_by_code = {str(r["ma_diem_do"]).strip(): r for r in active_master if str(r.get("ma_diem_do") or "").strip()}

        code_counts: Dict[str, List[str]] = {}
        phu_counts: Dict[str, List[str]] = {}
        for r in active_master:
            c = str(r.get("ma_diem_do") or "").strip()
            p = str(r.get("ma_phu") or "").strip()
            nm = str(r.get("ten_tba") or c or p)
            if c:
                code_counts.setdefault(c, []).append(nm)
            if p:
                phu_counts.setdefault(p, []).append(f"{nm} ({c or 'trống mã'})")

        duplicate_codes = [{"code": k, "count": len(v), "names": v} for k, v in code_counts.items() if len(v) > 1]
        duplicate_phu = [{"ma_phu": k, "count": len(v), "names": v} for k, v in phu_counts.items() if len(v) > 1]

        hist_codes = {r[0] for r in conn.execute("SELECT DISTINCT ma_diem_do FROM master_asset_history").fetchall()}
        scd2_missing = [
            {"ma_diem_do": c, "ten_tba": r.get("ten_tba") or "", "xt": r.get("xt") or "", "sdm": r.get("sdm")}
            for c, r in m_by_code.items() if c not in hist_codes
        ][:100]

        ignored_rows = [dict(r) for r in conn.execute("SELECT ma_diem_do, reason, updated_at FROM audit_ignored_codes ORDER BY updated_at DESC").fetchall()]
        ignored_map = {r["ma_diem_do"]: r for r in ignored_rows}

        # 2. Calendar coverage heatmap (per day)
        cal_rows = conn.execute(
            """
            SELECT stat_date,
                   COUNT(DISTINCT CASE WHEN he_thong='DSPM' THEN ma_diem_do END) AS dspm_cnt,
                   COUNT(DISTINCT CASE WHEN he_thong='RF' THEN ma_diem_do END) AS rf_cnt,
                   COUNT(DISTINCT CASE WHEN he_thong='DSPM' AND p_giao > 0 THEN ma_diem_do END) AS a30_cnt,
                   ROUND(AVG(CASE WHEN completeness_pct > 0 THEN completeness_pct END), 1) AS avg_comp
            FROM tba_daily_stats
            WHERE stat_date >= ? AND stat_date <= ?
            GROUP BY stat_date
            ORDER BY stat_date ASC
            """,
            (start_d, end_d),
        ).fetchall()
        cal_by_date = {r["stat_date"]: dict(r) for r in cal_rows}
        max_dspm = max([r["dspm_cnt"] for r in cal_by_date.values()] or [1])

        calendar = []
        gap_dates = []
        for i in range(days):
            d_str = (today - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
            info = cal_by_date.get(d_str, {"dspm_cnt": 0, "rf_cnt": 0, "a30_cnt": 0, "avg_comp": 0.0})
            d_cnt = info["dspm_cnt"] or 0
            r_cnt = info["rf_cnt"] or 0
            if d_cnt == 0 and r_cnt == 0:
                st = "miss"
                if i < days - 1:  # exclude today before sync
                    gap_dates.append(d_str)
            elif d_cnt < max_dspm * 0.8 or r_cnt == 0 or (info["avg_comp"] or 0) < 85:
                st = "warn"
                if i < days - 1:
                    gap_dates.append(d_str)
            else:
                st = "good"
            calendar.append({
                "date": d_str,
                "dspm_cnt": d_cnt,
                "rf_cnt": r_cnt,
                "a30_cnt": info["a30_cnt"] or 0,
                "avg_comp": info["avg_comp"] or 0.0,
                "status": st,
            })

        # 3. Dead meters (>= 3 days missing at tail of available window)
        max_date_row = conn.execute("SELECT MAX(stat_date) FROM tba_daily_stats").fetchone()
        latest_db_date = max_date_row[0] if max_date_row and max_date_row[0] else end_d
        last_seen_rows = conn.execute(
            "SELECT ma_diem_do, MAX(stat_date) AS last_d, COUNT(DISTINCT stat_date) AS active_days FROM tba_daily_stats GROUP BY ma_diem_do"
        ).fetchall()
        last_seen_map = {r["ma_diem_do"]: (r["last_d"], r["active_days"]) for r in last_seen_rows}

        ref_dt = datetime.strptime(latest_db_date, "%Y-%m-%d").date()
        dead_meters = []
        for c, m in m_by_code.items():
            if c in ignored_map:
                continue
            ls = last_seen_map.get(c)
            if not ls:
                dead_meters.append({
                    "ma_diem_do": c, "ten_tba": m.get("ten_tba") or "", "xt": m.get("xt") or "",
                    "last_date": "Chưa có dữ liệu", "days_missing": days,
                })
            else:
                last_d_str, _ = ls
                gap_d = (ref_dt - datetime.strptime(last_d_str, "%Y-%m-%d").date()).days
                if gap_d >= 3:
                    dead_meters.append({
                        "ma_diem_do": c, "ten_tba": m.get("ten_tba") or "", "xt": m.get("xt") or "",
                        "last_date": last_d_str, "days_missing": gap_d,
                    })
        dead_meters.sort(key=lambda x: -x["days_missing"])

        # 4. Data Quality & Integrity Anomalies (within last 14 days up to latest_db_date)
        q_start = (ref_dt - timedelta(days=13)).strftime("%Y-%m-%d")
        recent_stats = [
            dict(r)
            for r in conn.execute(
                """
                SELECT stat_date, he_thong, ma_diem_do, p_max, s_max, time_s_max, p_giao, p_kwh_est,
                       completeness_pct, spikes_filtered, total_samples
                FROM tba_daily_stats
                WHERE stat_date >= ? AND stat_date <= ?
                ORDER BY stat_date ASC
                """,
                (q_start, latest_db_date),
            ).fetchall()
        ]

        integrity_anomalies = []
        clock_drift_meters = []
        peak_sla_gaps = []
        by_code_series: Dict[str, List[Dict[str, Any]]] = {}
        total_spikes = 0
        comp_vals = []
        seen_integrity = set()
        seen_clock = set()
        seen_sla = set()

        for row in recent_stats:
            c = row["ma_diem_do"]
            by_code_series.setdefault(c, []).append(row)
            total_spikes += int(row.get("spikes_filtered") or 0)
            cp = row.get("completeness_pct") or 0.0
            if cp > 0:
                comp_vals.append(cp)

            m_info = m_by_code.get(c, {})
            ten = m_info.get("ten_tba") or c
            xt = m_info.get("xt") or ""

            # Cross-check TSVH vs A30 on DSPM
            if row["he_thong"] == "DSPM":
                pmax = row.get("p_max") or 0.0
                pg = row.get("p_giao") or 0.0
                pest = row.get("p_kwh_est") or 0.0
                if c not in seen_integrity:
                    if pmax > 5.0 and pg == 0.0:
                        seen_integrity.add(c)
                        integrity_anomalies.append({
                            "ma_diem_do": c, "ten_tba": ten, "xt": xt, "stat_date": row["stat_date"],
                            "kind": "Có Pmax nhưng P_giao = 0", "detail": f"Pmax={round(pmax,1)} kW, A30=0 kWh",
                        })
                    elif pg > 100.0 and pest > 50.0 and abs(pest - pg) / max(pg, 1.0) > 0.30:
                        seen_integrity.add(c)
                        diff_pct = round(((pest - pg) / pg) * 100.0, 1)
                        integrity_anomalies.append({
                            "ma_diem_do": c, "ten_tba": ten, "xt": xt, "stat_date": row["stat_date"],
                            "kind": "Lệch luồng TSVH ↔ A30 (>30%)", "detail": f"TSVH≈{round(pest,0)} vs A30={round(pg,0)} kWh ({diff_pct:+}%)",
                        })

            # Clock drift / future timestamp / odd 01h-04h peak
            ts_s = str(row.get("time_s_max") or "")
            if ts_s and c not in seen_clock:
                if ts_s[:10] > end_d:
                    seen_clock.add(c)
                    clock_drift_meters.append({"ma_diem_do": c, "ten_tba": ten, "xt": xt, "detail": f"Mốc thời gian vượt hiện tại ({ts_s})"})

            if 0 < cp < 85.0 and c not in seen_sla:
                seen_sla.add(c)
                peak_sla_gaps.append({"ma_diem_do": c, "ten_tba": ten, "xt": xt, "stat_date": row["stat_date"], "completeness_pct": cp})

        # Mid-month zero-drop detection
        mid_month_drops = []
        for c, seq in by_code_series.items():
            if len(seq) < 5:
                continue
            vals = [x.get("s_max") or 0.0 for x in seq]
            for idx in range(1, len(vals) - 1):
                if vals[idx - 1] >= 15.0 and vals[idx] == 0.0 and vals[idx + 1] >= 15.0:
                    m_info = m_by_code.get(c, {})
                    mid_month_drops.append({
                        "ma_diem_do": c, "ten_tba": m_info.get("ten_tba") or c, "xt": m_info.get("xt") or "",
                        "stat_date": seq[idx]["stat_date"], "detail": f"Đỉnh tải tụt về 0 ngày {seq[idx]['stat_date']} giữa các ngày có tải",
                    })
                    break

        # 5. Recent sync runs & failure root-cause breakdown
        sync_runs = []
        for r in conn.execute(
            "SELECT id, started_at, finished_at, start_date, end_date, status, summary_json FROM sync_runs ORDER BY id DESC LIMIT 12"
        ).fetchall():
            d = dict(r)
            sj = {}
            try:
                sj = json.loads(d.pop("summary_json") or "{}")
            except Exception:
                pass
            d["mode"] = sj.get("mode") or ("Tải nhanh" if sj.get("quick") else "Đồng bộ")
            d["total_points"] = sj.get("total_points") or sj.get("daily_rows") or sj.get("dspm_op_points")
            d["error_msg"] = sj.get("error") or ""
            sync_runs.append(d)
        fail_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT ma_diem_do, stream_type, start_date, end_date, attempts, status, error_msg FROM sync_failures WHERE status='pending'"
            ).fetchall()
        ]
        fail_breakdown: Dict[str, int] = {}
        for f in fail_rows:
            cat = _classify_failure_reason(f.get("error_msg") or "")
            fail_breakdown[cat] = fail_breakdown.get(cat, 0) + 1
    finally:
        conn.close()

    # 6. Storage stats & Digest
    bronze_stats = get_bronze_stats()
    db_size_mb = round(settings.DB_PATH.stat().st_size / (1024 * 1024), 2) if settings.DB_PATH.exists() else 0.0
    disk = shutil.disk_usage(str(settings.DATA_DIR))
    free_gb = round(disk.free / (1024 ** 3), 2)
    avg_comp = round(sum(comp_vals) / len(comp_vals), 1) if comp_vals else 0.0

    alert_count = len(fail_rows) + len(dead_meters) + len(duplicate_codes) + (1 if gap_dates else 0)
    digest = {
        "latest_date": latest_db_date,
        "active_master_count": len(active_master),
        "latest_dspm_cnt": cal_by_date.get(latest_db_date, {}).get("dspm_cnt", 0),
        "latest_rf_cnt": cal_by_date.get(latest_db_date, {}).get("rf_cnt", 0),
        "avg_completeness": avg_comp,
        "dead_count": len(dead_meters),
        "pending_failures": len(fail_rows),
        "gap_days_count": len(gap_dates),
    }

    return {
        "alert_count": alert_count,
        "digest": digest,
        "calendar": calendar,
        "gap_dates": gap_dates,
        "quality": {
            "avg_completeness": avg_comp,
            "total_spikes": total_spikes,
            "dead_meters": dead_meters[:100],
            "integrity_anomalies": integrity_anomalies[:100],
            "clock_drift_meters": clock_drift_meters[:50],
            "peak_sla_gaps": peak_sla_gaps[:100],
            "mid_month_drops": mid_month_drops[:50],
        },
        "master_checks": {
            "duplicate_codes": duplicate_codes,
            "duplicate_phu": duplicate_phu,
            "scd2_missing_count": len(scd2_missing),
            "scd2_missing": scd2_missing,
            "ignored_codes": ignored_rows,
        },
        "sync_runs": sync_runs,
        "failure_breakdown": [{"reason": k, "count": v} for k, v in fail_breakdown.items()],
        "storage": {
            "db_size_mb": db_size_mb,
            "bronze": bronze_stats,
            "free_gb": free_gb,
            "backups": list_backups(),
        },
    }
