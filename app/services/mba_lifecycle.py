"""Comprehensive Transformer (MBA) Lifecycle & Operation History Service."""

from __future__ import annotations

import io
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.db.database import get_conn, log_audit
from app.services.capacity_execution import LOAN_TAG
from app.services.grid_math import est_day_s

_LC_OVERVIEW_CACHE: Optional[Dict[str, Any]] = None


def invalidate_lifecycle_cache() -> None:
    """Clear cached grid-wide MBA lifecycle overview."""
    global _LC_OVERVIEW_CACHE
    _LC_OVERVIEW_CACHE = None

EVENT_TYPE_LABELS: Dict[str, str] = {
    "su_co": "Sự cố MBA / Thiết bị",
    "thi_nghiem": "Thí nghiệm định kỳ / Đo cách điện",
    "bao_duong": "Bảo dưỡng / Vệ sinh / Siết lèo",
    "hoan_doi": "Hoán đổi / Nâng hạ công suất",
    "muon_may": "Mượn / Trả máy Công ty",
    "cap_nhat_ti": "Thay Biến dòng (TI) / Công tơ",
    "khac": "Ghi nhận vận hành khác",
}


def _eff_s(row_or_s: Any, sdm: Optional[float] = None, loai: str = "3 pha") -> float:
    if isinstance(row_or_s, dict):
        s = float(row_or_s.get("s_max") or 0)
        if s > 0:
            return s
        if (
            float(row_or_s.get("ia_max") or 0) >= 3.0
            or float(row_or_s.get("ib_max") or 0) >= 3.0
            or float(row_or_s.get("ic_max") or 0) >= 3.0
        ):
            return est_day_s(row_or_s, sdm, loai)
        return 0.0
    return float(row_or_s or 0)


def _sdm_for_date(versions: List[Dict[str, Any]], stat_date: str, fallback_sdm: float) -> float:
    """Resolve historical transformer kVA installed on stat_date using SCD Type 2 intervals."""
    for v in versions:
        ef = v.get("effective_from") or ""
        et = v.get("effective_to")
        if ef and stat_date < ef:
            continue
        if et and stat_date >= et:
            continue
        v_sdm = float(v.get("sdm") or 0)
        if v_sdm > 0:
            return v_sdm
    return fallback_sdm


def _days_between(start_str: str, end_str: Optional[str]) -> int:
    try:
        d1 = datetime.strptime(start_str[:10], "%Y-%m-%d")
        d2 = datetime.strptime(end_str[:10], "%Y-%m-%d") if end_str else datetime.now()
        return max(0, (d2 - d1).days)
    except ValueError:
        return 0


def _compute_health_score(
    days_ge_100: int,
    days_ge_80: int,
    is_loaned: bool,
    incident_count: int,
    total_days: int,
) -> int:
    score = 100.0
    if total_days > 0:
        score -= min(35.0, days_ge_100 * 2.5)
        score -= min(25.0, days_ge_80 * 0.4)
    score -= min(20.0, incident_count * 6.0)
    if is_loaned:
        score -= 10.0
    return max(0, min(100, int(round(score))))


def get_mba_lifecycle_overview(force_refresh: bool = False) -> Dict[str, Any]:
    """Return grid-wide KPI summary and per-transformer lifecycle overview (cached & SQL-aggregated)."""
    global _LC_OVERVIEW_CACHE
    if not force_refresh and _LC_OVERVIEW_CACHE is not None:
        return _LC_OVERVIEW_CACHE

    conn = get_conn()
    try:
        stations = [
            dict(r)
            for r in conn.execute(
                "SELECT id, ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, note, updated_at "
                "FROM master_tba WHERE status='active' ORDER BY ten_tba, ma_diem_do"
            ).fetchall()
        ]
        sdm_map = {s["ma_diem_do"]: float(s.get("sdm") or 0) for s in stations}
        loai_map = {s["ma_diem_do"]: ("1 pha" if 0 < float(s.get("sdm") or 0) <= 37.5 else "3 pha") for s in stations}

        # Asset version counts & current version start date
        hist_rows = conn.execute(
            "SELECT ma_diem_do, sdm, effective_from, effective_to, reason "
            "FROM master_asset_history ORDER BY ma_diem_do, id ASC"
        ).fetchall()
        hist_by_code: Dict[str, List[Dict[str, Any]]] = {}
        for r in hist_rows:
            hist_by_code.setdefault(r["ma_diem_do"], []).append(dict(r))

        # Fast tuple-based scan of tba_daily_stats using canonical est_day_s + SCD2 historical sdm
        stat_cur = conn.execute(
            "SELECT ma_diem_do, stat_date, s_max, va_max, vb_max, vc_max, ia_max, ib_max, ic_max, time_s_max, time_i_max "
            "FROM tba_daily_stats"
        )
        peak_map: Dict[str, Dict[str, Any]] = {}
        for code, dt, s_max, va_m, vb_m, vc_m, ia_m, ib_m, ic_m, t_smax, t_imax in stat_cur:
            cur_sdm = sdm_map.get(code, 0.0)
            day_sdm = _sdm_for_date(hist_by_code.get(code, []), dt, cur_sdm)
            loai = loai_map.get(code, "3 pha")
            if s_max and s_max > 0:
                s_val = float(s_max)
            elif (ia_m or 0) >= 3.0 or (ib_m or 0) >= 3.0 or (ic_m or 0) >= 3.0:
                s_val = est_day_s(
                    {"s_max": s_max, "va_max": va_m, "vb_max": vb_m, "vc_max": vc_m, "ia_max": ia_m, "ib_max": ib_m, "ic_max": ic_m},
                    day_sdm,
                    loai,
                )
            else:
                s_val = 0.0
            pct_day = (s_val / day_sdm * 100.0) if day_sdm > 0 else 0.0
            pct_cur = (s_val / cur_sdm * 100.0) if cur_sdm > 0 else 0.0
            agg = peak_map.get(code)
            if agg is None:
                agg = {"peak_kva": 0.0, "peak_pct": 0.0, "peak_date": "", "peak_time": "", "d80": 0, "d100": 0, "total": 0}
                peak_map[code] = agg
            agg["total"] += 1
            if s_val > agg["peak_kva"]:
                agg["peak_kva"] = s_val
                agg["peak_pct"] = pct_cur
                agg["peak_date"] = dt
                agg["peak_time"] = t_smax or t_imax or ""
            if pct_day >= 80.0:
                agg["d80"] += 1
            if pct_day >= 100.0:
                agg["d100"] += 1

        # Active remediation tickets from Tab 1-7
        active_rem_rows = conn.execute(
            "SELECT ma_diem_do, issue_category, status, resolved_date, planned_date, action_taken "
            "FROM tba_remediations ORDER BY updated_at DESC"
        ).fetchall()
        active_rem_by_code: Dict[str, List[Dict[str, Any]]] = {}
        for r in active_rem_rows:
            active_rem_by_code.setdefault(r["ma_diem_do"], []).append(dict(r))

        # Remediation history counts
        rem_rows = conn.execute(
            "SELECT ma_diem_do, COUNT(*) AS cnt, MAX(created_at) AS last_at "
            "FROM tba_remediation_history GROUP BY ma_diem_do"
        ).fetchall()
        rem_by_code = {r["ma_diem_do"]: dict(r) for r in rem_rows}

        # Operation logs summary
        op_rows = conn.execute(
            "SELECT ma_diem_do, event_date, event_type, title, serial_number, tap_position "
            "FROM mba_operation_logs ORDER BY event_date DESC, id DESC"
        ).fetchall()
        op_by_code: Dict[str, List[Dict[str, Any]]] = {}
        for r in op_rows:
            op_by_code.setdefault(r["ma_diem_do"], []).append(dict(r))

        specs_by_code: Dict[str, Dict[str, Any]] = {}
        try:
            for r in conn.execute("SELECT * FROM mba_asset_specs").fetchall():
                specs_by_code[r["ma_diem_do"]] = dict(r)
        except Exception:
            pass

        gis_by_code: Dict[str, Dict[str, Any]] = {}
        try:
            for r in conn.execute("SELECT * FROM ttht_tba_gis").fetchall():
                gis_by_code[r["ma_diem_do"]] = dict(r)
        except Exception:
            pass

        today_str = datetime.now().strftime("%Y-%m-%d")
        items: List[Dict[str, Any]] = []
        nganh_dien_cnt = 0
        khach_hang_cnt = 0
        loaned_cnt = 0
        swapped_cnt = 0
        high_risk_cnt = 0
        test_overdue_cnt = 0
        special_flag_cnt = 0
        total_versions = 0
        total_op_logs = len(op_rows)

        for st in stations:
            code = st["ma_diem_do"]
            sdm = float(st.get("sdm") or 0)
            tai_san = st.get("tai_san") or "Ngành điện"
            if "khách" in tai_san.lower():
                khach_hang_cnt += 1
            else:
                nganh_dien_cnt += 1

            sp = specs_by_code.get(code, {})
            note_txt = st.get("note") or ""
            mba_status = sp.get("mba_status") or "normal"
            is_loaned = (LOAN_TAG in note_txt) or (mba_status == "loaned")
            if is_loaned:
                loaned_cnt += 1

            special_flag = sp.get("special_flag") or ""
            if special_flag:
                special_flag_cnt += 1

            last_test = sp.get("last_test_date") or ""
            cycle_m = int(sp.get("test_cycle_months") or 36)
            next_test_date = ""
            test_overdue = False
            if last_test:
                try:
                    dt_t = datetime.strptime(last_test[:10], "%Y-%m-%d")
                    nxt = dt_t + timedelta(days=cycle_m * 30)
                    next_test_date = nxt.strftime("%Y-%m-%d")
                    test_overdue = next_test_date <= today_str
                    if test_overdue:
                        test_overdue_cnt += 1
                except ValueError:
                    pass

            versions = hist_by_code.get(code, [])
            v_cnt = len(versions)
            total_versions += v_cnt
            if v_cnt > 1:
                swapped_cnt += 1
            cur_ver = versions[-1] if versions else None
            cur_installed = cur_ver["effective_from"] if cur_ver else ""
            days_in_service = _days_between(cur_installed, None) if cur_installed else 0

            agg = peak_map.get(code) or {"peak_kva": 0.0, "peak_pct": 0.0, "peak_date": "", "peak_time": "", "d80": 0, "d100": 0, "total": 0}
            peak_kva = agg["peak_kva"]
            peak_pct = agg["peak_pct"]
            peak_date = agg["peak_date"]
            peak_time = agg["peak_time"]
            days_ge_80 = agg["d80"]
            days_ge_100 = agg["d100"]
            total_stat_days = agg["total"]

            op_list = op_by_code.get(code, [])
            incident_cnt = sum(1 for o in op_list if o["event_type"] == "su_co")
            rem_info = rem_by_code.get(code, {})
            rem_cnt = int(rem_info.get("cnt") or 0)

            health_score = _compute_health_score(days_ge_100, days_ge_80, is_loaned, incident_cnt, total_stat_days)
            if health_score < 70:
                high_risk_cnt += 1

            latest_op = op_list[0] if op_list else None
            serial_no = sp.get("serial_number") or next((o["serial_number"] for o in op_list if o.get("serial_number")), "")
            tap_pos = sp.get("tap_position") or next((o["tap_position"] for o in op_list if o.get("tap_position")), "")
            act_rems = active_rem_by_code.get(code, [])
            rem_status = act_rems[0]["status"] if act_rems else ""
            g_info = gis_by_code.get(code, {})

            items.append(
                {
                    "ma_diem_do": code,
                    "ten_tba": st.get("ten_tba") or code,
                    "xt": st.get("xt") or "",
                    "tai_san": tai_san,
                    "sdm": sdm,
                    "hsn": float(st.get("hsn") or 1.0),
                    "lat": g_info.get("lat"),
                    "lon": g_info.get("lon"),
                    "so_cot": g_info.get("so_cot") or "",
                    "ten_duongday": g_info.get("ten_duongday") or "",
                    "is_loaned": is_loaned,
                    "mba_status": mba_status,
                    "loan_source": sp.get("loan_source") or "",
                    "orig_mba_location": sp.get("orig_mba_location") or "",
                    "special_flag": special_flag,
                    "asset_code_tscd": sp.get("asset_code_tscd") or "",
                    "manufacturer": sp.get("manufacturer") or "",
                    "mfg_year": sp.get("mfg_year") or "",
                    "next_test_date": next_test_date,
                    "test_overdue": test_overdue,
                    "rem_status": rem_status,
                    "version_count": v_cnt,
                    "current_installed_date": cur_installed,
                    "days_in_service": days_in_service,
                    "hist_peak_kva": round(peak_kva, 1),
                    "hist_peak_pct": round(peak_pct, 1),
                    "hist_peak_date": peak_date,
                    "hist_peak_time": peak_time,
                    "days_ge_80": days_ge_80,
                    "days_ge_100": days_ge_100,
                    "total_stat_days": total_stat_days,
                    "remediation_count": rem_cnt,
                    "op_log_count": len(op_list),
                    "incident_count": incident_cnt,
                    "health_score": health_score,
                    "serial_number": serial_no,
                    "tap_position": tap_pos,
                    "last_event_date": latest_op["event_date"] if latest_op else (cur_installed or ""),
                    "last_event_title": latest_op["title"] if latest_op else (cur_ver["reason"] if cur_ver else "Đang vận hành"),
                }
            )

        result = {
            "summary": {
                "total_stations": len(items),
                "nganh_dien_count": nganh_dien_cnt,
                "khach_hang_count": khach_hang_cnt,
                "loaned_count": loaned_cnt,
                "swapped_upgraded_count": swapped_cnt,
                "total_asset_versions": total_versions,
                "total_op_logs": total_op_logs,
                "high_risk_count": high_risk_cnt,
                "test_overdue_count": test_overdue_cnt,
                "special_flag_count": special_flag_cnt,
            },
            "items": items,
        }
        _LC_OVERVIEW_CACHE = result
        return result
    finally:
        conn.close()


def get_mba_lifecycle_detail(ma_diem_do: str) -> Dict[str, Any]:
    """Return full 360-degree dossier and unified timeline for a single transformer station."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo MBA")

    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
        if not row:
            raise ValueError(f"Không tìm thấy trạm {code}")
        st = dict(row)
        sdm_now = float(st.get("sdm") or 0)
        loai = "1 pha" if 0 < sdm_now <= 37.5 else "3 pha"
        note_txt = st.get("note") or ""
        is_loaned = LOAN_TAG in note_txt

        versions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM master_asset_history WHERE ma_diem_do=? ORDER BY id ASC", (code,)
            ).fetchall()
        ]
        stats = [
            dict(r)
            for r in conn.execute(
                "SELECT stat_date, s_max, va_max, vb_max, vc_max, ia_max, ib_max, ic_max, "
                "time_s_max, time_i_max, overload_samples, full_load_samples, total_samples "
                "FROM tba_daily_stats WHERE ma_diem_do=? ORDER BY stat_date ASC",
                (code,),
            ).fetchall()
        ]
        rems = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM tba_remediation_history WHERE ma_diem_do=? ORDER BY id DESC", (code,)
            ).fetchall()
        ]
        op_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mba_operation_logs WHERE ma_diem_do=? ORDER BY event_date DESC, id DESC", (code,)
            ).fetchall()
        ]
        audits = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM audit_logs WHERE target_id=? OR target_id LIKE ? ORDER BY id DESC LIMIT 40",
                (code, f"{code}:%"),
            ).fetchall()
        ]

        # Enrich each asset version with days_active and peak kVA during its interval
        enriched_versions: List[Dict[str, Any]] = []
        for v in versions:
            eff_from = v.get("effective_from") or ""
            eff_to = v.get("effective_to")
            v_sdm = float(v.get("sdm") or 0)
            days_active = _days_between(eff_from, eff_to)
            v_peak_kva = 0.0
            v_days = 0
            for sr in stats:
                dt = sr["stat_date"]
                if eff_from and dt < eff_from:
                    continue
                if eff_to and dt >= eff_to:
                    continue
                v_days += 1
                s_val = _eff_s(sr, v_sdm or sdm_now, loai)
                if s_val > v_peak_kva:
                    v_peak_kva = s_val
            enriched_versions.append(
                {
                    **v,
                    "days_active": days_active,
                    "stat_days": v_days,
                    "peak_kva": round(v_peak_kva, 1),
                    "peak_pct": round((v_peak_kva / v_sdm * 100.0), 1) if v_sdm > 0 else 0.0,
                }
            )

        # Stats summary + 30d peak + Before/After latest swap comparison
        cutoff_30d = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        hist_peak_kva = 0.0
        hist_peak_pct = 0.0
        hist_peak_date = ""
        hist_peak_time = ""
        peak_30d_pct = 0.0
        days_ge_80 = 0
        days_ge_100 = 0
        for sr in stats:
            day_sdm = _sdm_for_date(versions, sr["stat_date"], sdm_now)
            s_val = _eff_s(sr, day_sdm, loai)
            pct_day = (s_val / day_sdm * 100.0) if day_sdm > 0 else 0.0
            pct_cur = (s_val / sdm_now * 100.0) if sdm_now > 0 else 0.0
            if s_val > hist_peak_kva:
                hist_peak_kva = s_val
                hist_peak_pct = pct_cur
                hist_peak_date = sr["stat_date"]
                hist_peak_time = sr.get("time_s_max") or sr.get("time_i_max") or ""
            if sr["stat_date"] >= cutoff_30d and pct_cur > peak_30d_pct:
                peak_30d_pct = pct_cur
            if pct_day >= 80.0:
                days_ge_80 += 1
            if pct_day >= 100.0:
                days_ge_100 += 1

        before_after: Optional[Dict[str, Any]] = None
        if len(enriched_versions) >= 2:
            cur_v = enriched_versions[-1]
            prev_v = enriched_versions[-2]
            eff = cur_v.get("effective_from") or ""
            prev_sdm = float(prev_v.get("sdm") or sdm_now)
            b_vals = [
                (_eff_s(sr, prev_sdm, loai) / prev_sdm * 100.0)
                for sr in stats
                if eff and sr["stat_date"] < eff and prev_sdm > 0
            ]
            a_vals = [
                (_eff_s(sr, sdm_now, loai) / sdm_now * 100.0)
                for sr in stats
                if eff and sr["stat_date"] >= eff and sdm_now > 0
            ]
            if b_vals or a_vals:
                before_after = {
                    "swap_date": eff,
                    "old_sdm": prev_sdm,
                    "new_sdm": sdm_now,
                    "before_days": len(b_vals),
                    "before_avg_pct": round(sum(b_vals) / len(b_vals), 1) if b_vals else None,
                    "before_peak_pct": round(max(b_vals), 1) if b_vals else None,
                    "after_days": len(a_vals),
                    "after_avg_pct": round(sum(a_vals) / len(a_vals), 1) if a_vals else None,
                    "after_peak_pct": round(max(a_vals), 1) if a_vals else None,
                }

        # Unified timeline across 4 sources
        timeline: List[Dict[str, Any]] = []
        for v in enriched_versions:
            timeline.append(
                {
                    "source_group": "asset",
                    "badge": "Đời máy MBA",
                    "date": v.get("effective_from") or (v.get("created_at") or "")[:10],
                    "time": "",
                    "title": f"MBA {int(float(v.get('sdm') or 0))} kVA (HSN {float(v.get('hsn') or 1.0):g})",
                    "detail": v.get("reason") or "Cập nhật thông số MBA",
                    "meta": f"Hiệu lực: {v.get('effective_from')} → {v.get('effective_to') or 'Hiện tại'} ({v['days_active']} ngày) • Đỉnh giai đoạn: {v['peak_kva']} kVA ({v['peak_pct']}%)",
                    "log_id": None,
                }
            )
        for r in rems:
            r_dt = (r.get("resolved_date") or r.get("planned_date") or r.get("created_at") or "")[:10]
            timeline.append(
                {
                    "source_group": "remediation",
                    "badge": "Báo Tổ & Xử lý",
                    "date": r_dt,
                    "time": (r.get("created_at") or "")[11:16],
                    "title": f"[{r.get('status')}] {r.get('action_taken') or r.get('issue_category')}",
                    "detail": r.get("note") or "",
                    "meta": f"Phân loại: {r.get('issue_category')}" + (f" • Trạm đối ứng: {r['target_ma_diem_do']}" if r.get("target_ma_diem_do") else ""),
                    "log_id": None,
                }
            )
        for o in op_logs:
            specs = []
            if o.get("serial_number"):
                specs.append(f"Số chế tạo: {o['serial_number']}")
            if o.get("tap_position"):
                specs.append(f"Nấc phân áp: {o['tap_position']}")
            if o.get("partner_code"):
                specs.append(f"Đối ứng: {o['partner_code']}")
            if o.get("old_sdm") and o.get("new_sdm"):
                specs.append(f"Công suất: {int(o['old_sdm'])} → {int(o['new_sdm'])} kVA")
            if o.get("loan_source"):
                specs.append(f"Nguồn mượn: {o['loan_source']}")
            if o.get("orig_mba_location"):
                specs.append(f"Máy gốc: {o['orig_mba_location']}")
            if o.get("root_cause"):
                specs.append(f"Nguyên nhân: {o['root_cause']}")
            if o.get("oil_temp_c") is not None:
                specs.append(f"Nhiệt độ dầu: {o['oil_temp_c']}°C")
            if o.get("insulation_mohm") is not None:
                specs.append(f"Cách điện: {o['insulation_mohm']} MΩ")
            if o.get("executor"):
                specs.append(f"Thực hiện: {o['executor']}")
            timeline.append(
                {
                    "source_group": "operation",
                    "badge": EVENT_TYPE_LABELS.get(o.get("event_type") or "khac", "Nhật ký vận hành"),
                    "event_type": o.get("event_type"),
                    "date": o.get("event_date") or "",
                    "time": o.get("event_time") or "",
                    "title": o.get("title") or "",
                    "detail": o.get("description") or "",
                    "meta": " • ".join(specs),
                    "log_id": o["id"],
                }
            )
        for a in audits:
            if a.get("action") in ("CONFIRM_EXECUTION", "UPDATE_MASTER_TBA"):
                timeline.append(
                    {
                        "source_group": "audit",
                        "badge": "Nhật ký Hệ thống",
                        "date": (a.get("created_at") or "")[:10],
                        "time": (a.get("created_at") or "")[11:16],
                        "title": a["action"],
                        "detail": a.get("details_json") or "",
                        "meta": f"Người thực hiện: {a.get('actor') or 'local_admin'}",
                        "log_id": None,
                    }
                )

        timeline.sort(key=lambda x: (x.get("date") or "", x.get("time") or ""), reverse=True)
        incident_cnt = sum(1 for o in op_logs if o["event_type"] == "su_co")
        health_score = _compute_health_score(days_ge_100, days_ge_80, is_loaned, incident_cnt, len(stats))

        sp_row = None
        try:
            sp_row = conn.execute("SELECT * FROM mba_asset_specs WHERE ma_diem_do=?", (code,)).fetchone()
        except Exception:
            sp_row = None
        specs_dict = dict(sp_row) if sp_row else {
            "ma_diem_do": code,
            "serial_number": "",
            "asset_code_tscd": "",
            "manufacturer": "",
            "mfg_year": "",
            "mba_status": "loaned" if is_loaned else "normal",
            "loan_source": "",
            "orig_mba_location": "Tại trạm",
            "ti_ratio": "",
            "mccb_amp": None,
            "cap_kvar": None,
            "ground_ohm": None,
            "tap_position": "",
            "last_test_date": "",
            "test_cycle_months": 36,
            "last_maint_date": "",
            "special_flag": "",
        }
        if specs_dict.get("mba_status") == "loaned":
            is_loaned = True

        # 2-way reciprocal links across operation logs and remediation tickets
        partner_links: List[Dict[str, Any]] = []
        try:
            ma_phu = (st.get("ma_phu") or "").strip()
            link_rows = conn.execute(
                """
                SELECT l.ma_diem_do, m.ten_tba, l.event_date, l.event_type, l.title, l.partner_code, l.loan_source
                FROM mba_operation_logs l
                LEFT JOIN master_tba m ON m.ma_diem_do = l.ma_diem_do
                WHERE (l.ma_diem_do = ? AND COALESCE(l.partner_code, '') != '')
                   OR l.partner_code = ?
                   OR (? != '' AND UPPER(l.partner_code) = UPPER(?))
                ORDER BY l.event_date DESC, l.id DESC LIMIT 20
                """,
                (code, code, ma_phu, ma_phu),
            ).fetchall()
            for lr in link_rows:
                partner_links.append(dict(lr))
        except Exception:
            pass

        latest_serial = specs_dict.get("serial_number") or next((o["serial_number"] for o in op_logs if o.get("serial_number")), "")
        latest_mfg = specs_dict.get("mfg_year") or next((o["manufacturer_year"] for o in op_logs if o.get("manufacturer_year")), "")
        latest_tap = specs_dict.get("tap_position") or next((o["tap_position"] for o in op_logs if o.get("tap_position")), "")

        gis_dict: Dict[str, Any] = {}
        try:
            g_row = conn.execute("SELECT * FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
            if g_row:
                import json as _json
                gis_dict = dict(g_row)
                try:
                    gis_dict["thiet_bi"] = _json.loads(gis_dict.get("thiet_bi_json") or "[]")
                except Exception:
                    gis_dict["thiet_bi"] = []
        except Exception:
            pass

        return {
            "station": {
                **st,
                "is_loaned": is_loaned,
                "serial_number": latest_serial,
                "manufacturer_year": latest_mfg,
                "tap_position": latest_tap,
            },
            "specs": specs_dict,
            "gis": gis_dict,
            "partner_links": partner_links,
            "stats_summary": {
                "hist_peak_kva": round(hist_peak_kva, 1),
                "hist_peak_pct": round(hist_peak_pct, 1),
                "hist_peak_date": hist_peak_date,
                "hist_peak_time": hist_peak_time,
                "peak_30d_pct": round(peak_30d_pct, 1),
                "days_ge_80": days_ge_80,
                "days_ge_100": days_ge_100,
                "total_stat_days": len(stats),
                "health_score": health_score,
            },
            "asset_versions": list(reversed(enriched_versions)),
            "before_after_swap": before_after,
            "timeline": timeline,
        }
    finally:
        conn.close()


def add_mba_operation_log(
    ma_diem_do: str,
    event_date: str,
    event_type: str,
    title: str,
    event_time: str = "",
    description: str = "",
    oil_temp_c: Optional[float] = None,
    insulation_mohm: Optional[float] = None,
    tap_position: str = "",
    serial_number: str = "",
    manufacturer_year: str = "",
    executor: str = "",
    partner_code: str = "",
    old_sdm: Optional[float] = None,
    new_sdm: Optional[float] = None,
    loan_source: str = "",
    orig_mba_location: str = "",
    root_cause: str = "",
) -> Dict[str, Any]:
    """Insert a field operation/maintenance/testing/incident log entry for a transformer."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo MBA")
    if event_type not in EVENT_TYPE_LABELS:
        raise ValueError(f"Loại nhật ký không hợp lệ: {event_type}")
    try:
        datetime.strptime((event_date or "").strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Ngày sự kiện không đúng định dạng YYYY-MM-DD") from exc
    if not (title or "").strip():
        raise ValueError("Vui lòng nhập tiêu đề sự kiện")

    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        cur = conn.execute(
            """
            INSERT INTO mba_operation_logs (
                ma_diem_do, event_date, event_time, event_type, title, description,
                oil_temp_c, insulation_mohm, tap_position, serial_number, manufacturer_year, executor,
                partner_code, old_sdm, new_sdm, loan_source, orig_mba_location, root_cause, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                event_date.strip(),
                (event_time or "").strip(),
                event_type,
                title.strip(),
                (description or "").strip(),
                oil_temp_c,
                insulation_mohm,
                (tap_position or "").strip(),
                (serial_number or "").strip(),
                (manufacturer_year or "").strip(),
                (executor or "").strip(),
                (partner_code or "").strip(),
                old_sdm,
                new_sdm,
                (loan_source or "").strip(),
                (orig_mba_location or "").strip(),
                (root_cause or "").strip(),
                now,
            ),
        )
        new_id = cur.lastrowid
        log_audit("MBA_OPERATION_LOG_ADD", code, {"id": new_id, "event_type": event_type, "title": title.strip()}, conn=conn)
        conn.commit()
        invalidate_lifecycle_cache()
        return {"success": True, "id": new_id}
    finally:
        conn.close()


def delete_mba_operation_log(log_id: int) -> Dict[str, Any]:
    """Delete a manual MBA operation log entry."""
    conn = get_conn()
    try:
        row = conn.execute("SELECT ma_diem_do, title FROM mba_operation_logs WHERE id=?", (log_id,)).fetchone()
        if not row:
            raise ValueError(f"Không tìm thấy nhật ký #{log_id}")
        conn.execute("DELETE FROM mba_operation_logs WHERE id=?", (log_id,))
        log_audit("MBA_OPERATION_LOG_DEL", row["ma_diem_do"], {"id": log_id, "title": row["title"]}, conn=conn)
        conn.commit()
        invalidate_lifecycle_cache()
        return {"success": True}
    finally:
        conn.close()


def export_mba_lifecycle_excel() -> bytes:
    """Export comprehensive 3-sheet Excel workbook of all MBA lifecycles and logs."""
    overview = get_mba_lifecycle_overview()
    conn = get_conn()
    try:
        versions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM master_asset_history ORDER BY ma_diem_do, id DESC"
            ).fetchall()
        ]
        op_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mba_operation_logs ORDER BY event_date DESC, id DESC"
            ).fetchall()
        ]
    finally:
        conn.close()

    wb = Workbook()
    hdr_fill = PatternFill("solid", fgColor="164397")
    hdr_font = Font(bold=True, color="FFFFFF")

    ws1 = wb.active
    ws1.title = "1. Tổng hợp Lý lịch MBA"
    h1 = [
        "Mã điểm đo", "Tên TBA", "Xuất tuyến", "Tài sản", "Sđm (kVA)", "HSN",
        "Đang mượn máy CTy", "Số đời máy", "Ngày lắp máy hiện tại", "Số ngày vận hành",
        "Đỉnh lịch sử (kVA)", "Đỉnh lịch sử (%)", "Ngày giờ đạt đỉnh",
        "Số ngày ≥80%", "Số ngày ≥100%", "Số lần xử lý", "Số nhật ký vận hành", "Điểm sức khỏe"
    ]
    ws1.append(h1)
    for c in ws1[1]:
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for it in overview["items"]:
        ws1.append([
            it["ma_diem_do"], it["ten_tba"], it["xt"], it["tai_san"], it["sdm"], it["hsn"],
            "Có" if it["is_loaned"] else "Không", it["version_count"], it["current_installed_date"],
            it["days_in_service"], it["hist_peak_kva"], it["hist_peak_pct"],
            f"{it['hist_peak_date']} {it['hist_peak_time']}".strip(),
            it["days_ge_80"], it["days_ge_100"], it["remediation_count"], it["op_log_count"], it["health_score"],
        ])

    ws2 = wb.create_sheet("2. Lịch sử Đời máy (SCD2)")
    h2 = ["Mã điểm đo", "Tên TBA", "Xuất tuyến", "Tài sản", "Sđm (kVA)", "HSN", "Hiệu lực từ", "Hiệu lực đến", "Lý do thay đổi"]
    ws2.append(h2)
    for c in ws2[1]:
        c.fill = hdr_fill
        c.font = hdr_font
    for v in versions:
        ws2.append([
            v["ma_diem_do"], v["ten_tba"], v["xt"], v["tai_san"], v["sdm"], v["hsn"],
            v["effective_from"], v["effective_to"] or "Hiện tại", v["reason"],
        ])

    ws3 = wb.create_sheet("3. Nhật ký Vận hành")
    h3 = ["Mã điểm đo", "Ngày", "Giờ", "Loại sự kiện", "Tiêu đề", "Số chế tạo", "Nấc phân áp", "Nhiệt độ dầu (°C)", "Cách điện (MΩ)", "Người thực hiện", "Mô tả"]
    ws3.append(h3)
    for c in ws3[1]:
        c.fill = hdr_fill
        c.font = hdr_font
    for o in op_logs:
        ws3.append([
            o["ma_diem_do"], o["event_date"], o["event_time"],
            EVENT_TYPE_LABELS.get(o["event_type"], o["event_type"]),
            o["title"], o["serial_number"], o["tap_position"],
            o["oil_temp_c"], o["insulation_mohm"], o["executor"], o["description"],
        ])

    for ws in (ws1, ws2, ws3):
        for col in ws.columns:
            max_len = max((len(str(cell.value or "")) for cell in col), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(42, max(12, max_len + 3))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def upsert_mba_asset_specs(ma_diem_do: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Save or update physical/technical asset specifications and testing cycle for one MBA."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo MBA")
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO mba_asset_specs (
                ma_diem_do, serial_number, asset_code_tscd, manufacturer, mfg_year,
                mba_status, loan_source, orig_mba_location, ti_ratio, mccb_amp, cap_kvar, ground_ohm,
                tap_position, last_test_date, test_cycle_months, last_maint_date, special_flag, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ma_diem_do) DO UPDATE SET
                serial_number=excluded.serial_number,
                asset_code_tscd=excluded.asset_code_tscd,
                manufacturer=excluded.manufacturer,
                mfg_year=excluded.mfg_year,
                mba_status=excluded.mba_status,
                loan_source=excluded.loan_source,
                orig_mba_location=excluded.orig_mba_location,
                ti_ratio=excluded.ti_ratio,
                mccb_amp=excluded.mccb_amp,
                cap_kvar=excluded.cap_kvar,
                ground_ohm=excluded.ground_ohm,
                tap_position=excluded.tap_position,
                last_test_date=excluded.last_test_date,
                test_cycle_months=excluded.test_cycle_months,
                last_maint_date=excluded.last_maint_date,
                special_flag=excluded.special_flag,
                updated_at=excluded.updated_at
            """,
            (
                code,
                (data.get("serial_number") or "").strip(),
                (data.get("asset_code_tscd") or "").strip(),
                (data.get("manufacturer") or "").strip(),
                (data.get("mfg_year") or "").strip(),
                (data.get("mba_status") or "normal").strip(),
                (data.get("loan_source") or "").strip(),
                (data.get("orig_mba_location") or "Tại trạm").strip(),
                (data.get("ti_ratio") or "").strip(),
                data.get("mccb_amp"),
                data.get("cap_kvar"),
                data.get("ground_ohm"),
                (data.get("tap_position") or "").strip(),
                (data.get("last_test_date") or "").strip(),
                int(data.get("test_cycle_months") or 36),
                (data.get("last_maint_date") or "").strip(),
                (data.get("special_flag") or "").strip(),
                now,
            ),
        )
        log_audit("MBA_SPECS_UPSERT", code, {"mba_status": data.get("mba_status"), "serial_number": data.get("serial_number")}, conn=conn)
        conn.commit()
        invalidate_lifecycle_cache()
        return {"success": True, "ma_diem_do": code}
    finally:
        conn.close()


def _extract_sheet_note_fields(txt: str, sub_map: Dict[str, str]) -> Dict[str, Any]:
    """Parse structured operational metadata from a raw Ghi chú string without writing to DB."""
    import re

    low = txt.lower()
    # Event classification
    if any(w in low for w in ("mượn", "xí nghiệp", "chảy dầu", "rỉ dầu", "ko đạt", "không đạt")):
        group = "loan_repair"
        event_type = "muon_may" if "mượn" in low else "su_co"
    elif "hoán" in low:
        group = "swap"
        event_type = "hoan_doi"
    elif any(w in low for w in ("cô lập", "thanh lý", "bán trung thế", "mặt trời", "chưa tiếp nhận")):
        group = "special_status"
        event_type = "su_co" if ("cô lập" in low or "thanh lý" in low) else "khac"
    elif any(w in low for w in ("đtxd", "ncs", "đđ", "cấp mới")):
        group = "dtxd_ncs"
        event_type = "hoan_doi" if ("ncs" in low or "lên" in low) else "khac"
    else:
        group = "date_only"
        event_type = "khac"

    # Extract partner code (T.637 / T940 / T.935)
    partner_hint = ""
    partner_code = ""
    m_partner = re.search(r"\bT\.?\s*(\d{2,4})\b", txt, flags=re.IGNORECASE)
    if m_partner:
        t_num = m_partner.group(1)
        partner_hint = f"T.{t_num}"
        partner_code = sub_map.get(f"T.{t_num}") or sub_map.get(f"T{t_num}") or partner_hint

    # Extract old -> new kVA (e.g. 75k lên 400k, 250-->320, 10k lên 160kVA)
    old_sdm: Optional[float] = None
    new_sdm: Optional[float] = None
    m_cap = re.search(r"(\d+(?:[.,]\d+)?)\s*k?(?:va)?\s*(?:lên|-->|->|→)\s*(\d+(?:[.,]\d+)?)\s*k?(?:va)?", low)
    if m_cap:
        old_sdm = float(m_cap.group(1).replace(",", "."))
        new_sdm = float(m_cap.group(2).replace(",", "."))

    # Loan source & original MBA location
    loan_source = ""
    if "mượn" in low:
        if "đxu" in low:
            loan_source = "ĐXU"
        elif "công ty" in low:
            loan_source = "Công ty"
        elif "đtxd" in low:
            loan_source = "Máy dư ĐTXD"
        elif partner_code:
            loan_source = f"Trạm khác ({partner_code})"
        else:
            loan_source = "Công ty / Đơn vị ngoài"

    orig_mba_location = ""
    if "xí nghiệp" in low or "scl" in low:
        orig_mba_location = "Xí nghiệp sửa chữa (SCL)"
    elif "sân cơ quan" in low or "kho" in low:
        orig_mba_location = "Sân cơ quan / Kho ĐL"

    # Root cause
    root_causes = []
    if "chảy dầu" in low:
        root_causes.append("Chảy dầu")
    if "rỉ dầu" in low:
        root_causes.append("Rỉ dầu cọc sứ")
    if "ko đạt" in low or "không đạt" in low:
        root_causes.append("Thí nghiệm định kỳ không đạt")
    if "thanh lý" in low:
        root_causes.append("Thanh lý")
    if "cô lập" in low:
        root_causes.append("Cô lập")
    root_cause = ", ".join(root_causes)

    # Special flag
    special_flag = ""
    if "mặt trời" in low:
        special_flag = "Mặt trời"
    elif "bán trung thế" in low:
        special_flag = "Bán trung thế"
    elif "cô lập" in low:
        special_flag = "Cô lập"
    elif "thanh lý" in low:
        special_flag = "Thanh lý"
    elif "chưa tiếp nhận" in low:
        special_flag = "Chưa tiếp nhận bàn giao"

    # Event date / year
    ev_date = datetime.now().strftime("%Y-%m-%d")
    mfg_year = ""
    m_iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", txt)
    m_dmy = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", txt)
    m_my = re.search(r"\bT(\d{1,2})/(20\d{2})\b", txt, flags=re.IGNORECASE)
    m_yr = re.search(r"\b(20\d{2})\b", txt)
    if m_iso:
        ev_date = f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    elif m_dmy:
        d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            ev_date = f"{y:04d}-{m:02d}-{d:02d}"
    elif m_my:
        m, y = int(m_my.group(1)), int(m_my.group(2))
        if 1 <= m <= 12:
            ev_date = f"{y:04d}-{m:02d}-01"
    elif m_yr:
        ev_date = f"{int(m_yr.group(1)):04d}-01-01"
        if "đtxd" in low:
            mfg_year = m_yr.group(1)

    return {
        "group": group,
        "event_type": event_type,
        "event_date": ev_date,
        "partner_hint": partner_hint,
        "partner_code": partner_code,
        "old_sdm": old_sdm,
        "new_sdm": new_sdm,
        "loan_source": loan_source,
        "orig_mba_location": orig_mba_location,
        "root_cause": root_cause,
        "special_flag": special_flag,
        "mfg_year": mfg_year,
    }


def preview_sheet_notes() -> Dict[str, Any]:
    """Read-only dry-run preview of ONLY the 'Ghi chú' column from Google Sheet DU LIEU TBA."""
    import urllib.request
    from openpyxl import load_workbook
    from app.core.config import settings

    url = f"https://docs.google.com/spreadsheets/d/{settings.TARGET_SHEET_ID}/export?format=xlsx"
    data = urllib.request.urlopen(url, timeout=25).read()
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    if "DU LIEU TBA" not in wb.sheetnames:
        raise ValueError("Không tìm thấy sheet 'DU LIEU TBA' trong Google Sheet")

    conn = get_conn()
    try:
        active_rows = conn.execute(
            "SELECT ma_diem_do, ten_tba, ma_phu FROM master_tba WHERE status='active'"
        ).fetchall()
        active_map = {r["ma_diem_do"]: dict(r) for r in active_rows}
        sub_map: Dict[str, str] = {}
        for r in active_rows:
            mp = (r["ma_phu"] or "").strip().upper()
            if mp:
                sub_map[mp] = r["ma_diem_do"]
                sub_map[mp.replace(".", "")] = r["ma_diem_do"]
        existing_logs = set(
            (r["ma_diem_do"], r["title"])
            for r in conn.execute("SELECT ma_diem_do, title FROM mba_operation_logs").fetchall()
        )
    finally:
        conn.close()

    ws = wb["DU LIEU TBA"]
    preview_items: List[Dict[str, Any]] = []
    counts = {"loan_repair": 0, "swap": 0, "dtxd_ncs": 0, "special_status": 0, "date_only": 0, "unmatched_code": 0}

    for idx, r in enumerate(ws.iter_rows(values_only=True)):
        if idx < 3 or len(r) <= 14:
            continue
        val = r[14]
        if val is None:
            continue
        txt = val.strftime("%Y-%m-%d") if isinstance(val, datetime) else str(val).strip()
        if not txt or txt in ("`", "-", "—", "None"):
            continue
        code = str(r[1] or "").strip()
        name = str(r[2] or "").strip()
        parsed = _extract_sheet_note_fields(txt, sub_map)
        matched = bool(code and code in active_map)
        group = parsed["group"] if matched else "unmatched_code"
        counts[group] += 1
        already = (code, txt) in existing_logs if matched else False
        preview_items.append(
            {
                "row_idx": idx + 1,
                "ma_diem_do": code,
                "ten_tba": active_map[code]["ten_tba"] if matched else name,
                "matched": matched,
                "already_exists": already,
                "selected": matched and not already,
                "group": group,
                "title": txt,
                **{k: v for k, v in parsed.items() if k != "group"},
            }
        )

    return {"total": len(preview_items), "counts": counts, "items": preview_items}


def commit_sheet_notes(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Save only user-approved sheet note items into mba_operation_logs and mba_asset_specs."""
    if not items:
        return {"success": True, "inserted_logs": 0, "updated_specs": 0}
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    inserted_logs = 0
    updated_specs = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing_logs = set(
            (r["ma_diem_do"], r["title"])
            for r in conn.execute("SELECT ma_diem_do, title FROM mba_operation_logs").fetchall()
        )
        for it in items:
            code = (it.get("ma_diem_do") or "").strip()
            title = (it.get("title") or "").strip()
            if not code or not title:
                continue
            ev_type = it.get("event_type") or "khac"
            if ev_type not in EVENT_TYPE_LABELS:
                ev_type = "khac"
            ev_date = (it.get("event_date") or datetime.now().strftime("%Y-%m-%d"))[:10]

            if (code, title) not in existing_logs:
                conn.execute(
                    """
                    INSERT INTO mba_operation_logs (
                        ma_diem_do, event_date, event_time, event_type, title, description,
                        manufacturer_year, executor, partner_code, old_sdm, new_sdm,
                        loan_source, orig_mba_location, root_cause, created_at
                    ) VALUES (?, ?, '', ?, ?, 'Duyệt nhập từ cột Ghi chú', ?, 'Duyệt thủ công', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code,
                        ev_date,
                        ev_type,
                        title,
                        (it.get("mfg_year") or "").strip(),
                        (it.get("partner_code") or "").strip(),
                        it.get("old_sdm"),
                        it.get("new_sdm"),
                        (it.get("loan_source") or "").strip(),
                        (it.get("orig_mba_location") or "").strip(),
                        (it.get("root_cause") or "").strip(),
                        now,
                    ),
                )
                existing_logs.add((code, title))
                inserted_logs += 1

            # Update mba_asset_specs selectively if structured status/specs are present
            loan_src = (it.get("loan_source") or "").strip()
            orig_loc = (it.get("orig_mba_location") or "").strip()
            spec_flag = (it.get("special_flag") or "").strip()
            mfg_yr = (it.get("mfg_year") or "").strip()
            mba_st = "loaned" if loan_src else ("repairing" if orig_loc == "Xí nghiệp sửa chữa (SCL)" else "")
            if loan_src or orig_loc or spec_flag or mfg_yr or mba_st:
                cur_sp = conn.execute("SELECT * FROM mba_asset_specs WHERE ma_diem_do=?", (code,)).fetchone()
                if cur_sp:
                    d_sp = dict(cur_sp)
                    conn.execute(
                        """
                        UPDATE mba_asset_specs
                        SET loan_source=?, orig_mba_location=?, special_flag=?, mfg_year=?, mba_status=?, updated_at=?
                        WHERE ma_diem_do=?
                        """,
                        (
                            loan_src or d_sp.get("loan_source") or "",
                            orig_loc or d_sp.get("orig_mba_location") or "Tại trạm",
                            spec_flag or d_sp.get("special_flag") or "",
                            mfg_yr or d_sp.get("mfg_year") or "",
                            mba_st or d_sp.get("mba_status") or "normal",
                            now,
                            code,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO mba_asset_specs (
                            ma_diem_do, mfg_year, mba_status, loan_source, orig_mba_location, special_flag, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (code, mfg_yr, mba_st or "normal", loan_src, orig_loc or "Tại trạm", spec_flag, now),
                    )
                updated_specs += 1

        log_audit("COMMIT_SHEET_NOTES", "mba_operation_logs", {"inserted_logs": inserted_logs, "updated_specs": updated_specs}, conn=conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    invalidate_lifecycle_cache()
    return {"success": True, "inserted_logs": inserted_logs, "updated_specs": updated_specs}


def _parse_sheet_note_event(raw_note: Any) -> Optional[Dict[str, str]]:
    """Classify and normalize a non-empty Ghi chú cell from DU LIEU TBA."""
    if raw_note is None:
        return None
    if isinstance(raw_note, datetime):
        dt_str = raw_note.strftime("%Y-%m-%d")
        return {"event_date": dt_str, "event_type": "khac", "title": f"Mốc vận hành ghi nhận trên Sheet ({dt_str})"}
    txt = str(raw_note).strip()
    if not txt or txt in ("`", "-", "—", "None"):
        return None
    low = txt.lower()
    if "hoán" in low or "ncs" in low or "nâng" in low or "cấp mới" in low:
        ev_type = "hoan_doi"
    elif "mượn" in low:
        ev_type = "muon_may"
    elif "thanh lý" in low or "sự cố" in low:
        ev_type = "su_co"
    else:
        ev_type = "khac"

    # Try extracting a date like dd/mm/yyyy or yyyy
    import re
    ev_date = datetime.now().strftime("%Y-%m-%d")
    m_full = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    m_yr = re.search(r"\b(20\d{2})\b", txt)
    if m_full:
        d, m, y = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            ev_date = f"{y:04d}-{m:02d}-{d:02d}"
    elif m_yr:
        ev_date = f"{int(m_yr.group(1)):04d}-01-01"
    return {"event_date": ev_date, "event_type": ev_type, "title": txt}


def enrich_master_from_google_sheet() -> Dict[str, Any]:
    """Enrich master_tba (doi_tuong, dia_diem, udm_kv, note) & mba_operation_logs from Google Sheet DU LIEU TBA without overwriting SCD2 sdm/hsn."""
    import urllib.request
    from openpyxl import load_workbook
    from app.core.config import settings

    url = f"https://docs.google.com/spreadsheets/d/{settings.TARGET_SHEET_ID}/export?format=xlsx"
    data = urllib.request.urlopen(url, timeout=25).read()
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    if "DU LIEU TBA" not in wb.sheetnames:
        raise ValueError("Không tìm thấy sheet 'DU LIEU TBA' trong Google Sheet")

    ws = wb["DU LIEU TBA"]
    conn = get_conn()
    updated_meta = 0
    added_logs = 0
    now = datetime.now().isoformat(timespec="seconds")
    try:
        existing = {
            r["ma_diem_do"]: dict(r)
            for r in conn.execute("SELECT id, ma_diem_do, note FROM master_tba").fetchall()
        }
        existing_logs = set(
            (r["ma_diem_do"], r["title"])
            for r in conn.execute("SELECT ma_diem_do, title FROM mba_operation_logs").fetchall()
        )

        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx < 3 or len(row) < 3:
                continue
            code = str(row[1]).strip() if row[1] is not None else ""
            if not code or code not in existing:
                continue
            doi_tuong = str(row[7]).strip() if len(row) > 7 and row[7] is not None else ""
            dia_diem = str(row[12]).strip() if len(row) > 12 and row[12] is not None else ""
            udm_kv = str(row[13]).strip() if len(row) > 13 and row[13] is not None else ""
            parsed = _parse_sheet_note_event(row[14] if len(row) > 14 else None)

            cur_note = (existing[code].get("note") or "").strip()
            new_note = cur_note
            if parsed and parsed["title"] not in cur_note:
                new_note = f"{cur_note} | {parsed['title']}".strip(" |") if cur_note else parsed["title"]

            conn.execute(
                "UPDATE master_tba SET doi_tuong=?, dia_diem=?, udm_kv=?, note=? WHERE id=?",
                (doi_tuong, dia_diem, udm_kv, new_note, existing[code]["id"]),
            )
            updated_meta += 1

            if parsed and (code, parsed["title"]) not in existing_logs:
                conn.execute(
                    """
                    INSERT INTO mba_operation_logs (
                        ma_diem_do, event_date, event_time, event_type, title, description, executor, created_at
                    ) VALUES (?, ?, '', ?, ?, 'Đồng bộ tự động từ cột Ghi chú sheet DU LIEU TBA', 'Google Sheet DU LIEU TBA', ?)
                    """,
                    (code, parsed["event_date"], parsed["event_type"], parsed["title"], now),
                )
                existing_logs.add((code, parsed["title"]))
                added_logs += 1

        log_audit("SYNC_LIFECYCLE_FROM_SHEET", "DU LIEU TBA", {"updated_meta": updated_meta, "added_logs": added_logs}, conn=conn)
        conn.commit()
    finally:
        conn.close()

    invalidate_lifecycle_cache()
    return {"success": True, "updated_stations": updated_meta, "added_logs": added_logs}
