"""Transformer capacity optimization, thermal aging, load transfer & swap planner."""
import io
import math
import re
import unicodedata
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from app.db.database import get_conn
from app.services.grid_math import est_day_s as _est_day_s
from app.services.warehouse_engine import _warehouse_cache_sig, query_feeder_period, query_period_analytics

_CAP_MEM_CACHE: Dict[Tuple[Any, ...], Dict[str, Any]] = {}

# Standard EVN transformer capacities (kVA) and TCVN 8525 / EVN reference losses (dP0 kW, dPk kW, CAPEX million VND)
STD_MBA_3P = [50.0, 75.0, 100.0, 160.0, 180.0, 250.0, 320.0, 400.0, 560.0, 630.0, 750.0, 1000.0]
STD_MBA_1P = [10.0, 15.0, 25.0, 30.0, 37.5, 50.0, 75.0, 100.0]

MBA_SPECS: Dict[float, Tuple[float, float, float]] = {
    10.0: (0.045, 0.22, 22.0),
    15.0: (0.060, 0.30, 28.0),
    25.0: (0.085, 0.45, 36.0),
    30.0: (0.095, 0.52, 42.0),
    37.5: (0.115, 0.62, 48.0),
    50.0: (0.145, 0.90, 68.0),
    75.0: (0.195, 1.30, 88.0),
    100.0: (0.240, 1.65, 108.0),
    160.0: (0.340, 2.35, 145.0),
    180.0: (0.370, 2.55, 160.0),
    250.0: (0.460, 3.25, 205.0),
    320.0: (0.550, 3.90, 250.0),
    400.0: (0.650, 4.60, 295.0),
    560.0: (0.840, 5.90, 385.0),
    630.0: (0.920, 6.50, 430.0),
    750.0: (1.080, 7.60, 510.0),
    1000.0: (1.350, 9.80, 660.0),
}

TI_RATIOS = [150, 200, 300, 400, 600, 800, 1000, 1200, 1500, 2000]
MCCB_STEPS = [100, 160, 250, 400, 630, 800, 1000, 1250, 1600]
DEFAULT_LOSS_PRICE_VND = 2100.0
SWAP_MOVE_COST_SAME_XT_M = 12.0
SWAP_MOVE_COST_DIFF_XT_M = 22.0
SPARE_INSTALL_COST_M = 8.0


def _norm_txt(s: str) -> str:
    txt = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"\s+", " ", txt).strip()


def _lookup_spec(sdm: Optional[float]) -> Tuple[float, float, float]:
    if not sdm or sdm <= 0:
        return (0.24, 1.65, 110.0)
    nearest = min(MBA_SPECS.keys(), key=lambda k: abs(k - sdm))
    return MBA_SPECS[nearest]


def _full_tba_name(item: Dict[str, Any], with_xt: bool = True) -> str:
    code_sub = str(item.get("tba_xt") or "").strip()
    name = str(item.get("ten_dstb") or item.get("ma_diem_do") or "").strip()
    base = f"{code_sub} {name}" if (code_sub and not name.lower().startswith(code_sub.lower())) else name
    if with_xt:
        xt = str(item.get("xt") or "—").strip()
        return f"{base} (XT {xt})"
    return base


def _rated_current(sdm: Optional[float], loai_mba: str) -> float:
    if not sdm or sdm <= 0:
        return 0.0
    if loai_mba == "1 pha":
        return round(sdm / 0.22, 1)
    return round(sdm / (math.sqrt(3) * 0.4), 1)


def _equipment_checklist(old_sdm: Optional[float], new_sdm: Optional[float], loai_mba: str) -> Dict[str, Any]:
    """Compute I_dm, TI ratio, MCCB/ACB, Icu & structural upgrade checklist."""
    i_old = _rated_current(old_sdm, loai_mba)
    i_new = _rated_current(new_sdm, loai_mba)
    ti_old = next((t for t in TI_RATIOS if t >= i_old * 1.15), TI_RATIOS[-1]) if i_old else 0
    ti_new = next((t for t in TI_RATIOS if t >= i_new * 1.15), TI_RATIOS[-1]) if i_new else 0
    mccb_new = next((m for m in MCCB_STEPS if m >= i_new * 1.10), MCCB_STEPS[-1]) if i_new else 0

    warnings: List[str] = []
    if loai_mba != "1 pha" and ti_new > ti_old:
        warnings.append(f"Nâng TI {ti_old}/5 → {ti_new}/5 & cập nhật HSN công tơ")
    if mccb_new:
        warnings.append(f"MCCB/ACB tổng ≥ {mccb_new}A" + (" (Kiểm tra Icu ngắn mạch)" if (new_sdm or 0) >= 400 else ""))
    if loai_mba != "1 pha" and (old_sdm or 0) <= 160 and (new_sdm or 0) >= 250:
        warnings.append("Kiểm tra cải tạo kết cấu Trạm Treo → Giàn 2 cột")
    if old_sdm and new_sdm and new_sdm >= old_sdm * 1.8:
        warnings.append("Kiểm tra dây chảy FCO trung áp & tiết diện cáp tổng hạ áp")
    return {
        "i_dm_old": i_old,
        "i_dm_new": i_new,
        "ti_old": f"{ti_old}/5" if ti_old else "—",
        "ti_new": f"{ti_new}/5" if ti_new else "—",
        "mccb_new": f"{mccb_new}A" if mccb_new else "—",
        "struct_upgrade": bool(loai_mba != "1 pha" and (old_sdm or 0) <= 160 and (new_sdm or 0) >= 250),
        "warnings": warnings,
    }


def _calc_annual_loss_kwh(sdm: Optional[float], k_rms: float) -> Tuple[float, float, float]:
    """Return (no_load_kwh, load_kwh, total_kwh) per year (8760h)."""
    dp0, dpk, _ = _lookup_spec(sdm)
    no_load = dp0 * 8760.0
    load = dpk * (max(0.0, k_rms) ** 2) * 8760.0
    return round(no_load, 0), round(load, 0), round(no_load + load, 0)


def _calc_thermal_and_profile(
    daily_rows: List[Dict[str, Any]],
    sdm: Optional[float],
    loai_mba: str = "3 pha",
) -> Dict[str, Any]:
    """Compute IEEE C57.91 FAA, P95, P50, overload hours/kWh, and step-change from daily Silver rows."""
    if not daily_rows or not sdm or sdm <= 0:
        return {
            "p95_pct": 0.0, "p50_pct": 0.0, "k_rms": 0.35, "faa": 0.1,
            "ov80_hours": 0.0, "ov100_hours": 0.0, "overload_kwh": 0.0,
            "step_change": False, "hourly_kw": [0.0] * 24,
        }
    s_pcts: List[float] = []
    k_vals: List[float] = []
    v_samples: List[float] = []
    ov80_h = 0.0
    ov100_h = 0.0
    ov_kwh = 0.0
    hourly_sum = [0.0] * 24
    hourly_cnt = [0] * 24

    for r in daily_rows:
        smax = _est_day_s(r, sdm, loai_mba)
        pct = (smax / sdm) * 100.0 if sdm else 0.0
        if smax > 0:
            s_pcts.append(pct)
        ov80_h += (r.get("full_load_samples") or 0) * 0.5
        ov100_h += (r.get("overload_samples") or 0) * 0.5
        hp = r.get("hourly_s_json")
        if isinstance(hp, str) and hp.startswith("["):
            try:
                import json
                arr = json.loads(hp)
                for h_idx, val in enumerate(arr[:24]):
                    v = float(val or 0.0)
                    if v > 0:
                        hourly_sum[h_idx] += v
                        hourly_cnt[h_idx] += 1
                        k = v / sdm
                        k_vals.append(k)
                        amb = 24.0 if h_idx in (0, 1, 2, 3, 4, 5, 22, 23) else (36.0 if 11 <= h_idx <= 16 else 30.0)
                        theta_h = amb + 55.0 * (((5.0 * k * k + 1.0) / 6.0) ** 0.8) + 25.0 * (k ** 1.6)
                        v_samples.append(2.0 ** ((theta_h - 98.0) / 6.0))
                        if v > 0.8 * sdm:
                            ov_kwh += (v - 0.8 * sdm) * 0.9
            except Exception:
                pass

    s_sorted = sorted(s_pcts)
    n = len(s_sorted)
    p50 = round(s_sorted[n // 2], 1) if n else 0.0
    p95 = round(s_sorted[min(n - 1, int(math.floor(0.95 * (n - 1))))], 1) if n else 0.0
    k_rms = round(math.sqrt(sum(k * k for k in k_vals) / len(k_vals)), 3) if k_vals else round((p50 / 100.0) * 0.85, 3)
    faa = round(sum(v_samples) / len(v_samples), 2) if v_samples else 0.1
    hourly_kw = [round(hourly_sum[h] / hourly_cnt[h], 2) if hourly_cnt[h] else 0.0 for h in range(24)]

    step_change = False
    if len(s_pcts) >= 12:
        early_med = sorted(s_pcts[:6])[3]
        late_med = sorted(s_pcts[-6:])[3]
        if early_med > 5.0 and abs(late_med - early_med) / early_med >= 0.35:
            step_change = True

    return {
        "p95_pct": p95,
        "p50_pct": p50,
        "k_rms": k_rms,
        "faa": faa,
        "ov80_hours": round(ov80_h, 1),
        "ov100_hours": round(ov100_h, 1),
        "overload_kwh": round(ov_kwh, 0),
        "step_change": step_change,
        "hourly_kw": hourly_kw,
    }


def _load_daily_rows_map(conn, start_date: str, end_date: str) -> Dict[str, List[Dict[str, Any]]]:
    rows = conn.execute(
        """
        SELECT ma_diem_do, stat_date, s_max, va_max, vb_max, vc_max, ia_max, ib_max, ic_max,
               full_load_samples, overload_samples, hourly_s_json
        FROM tba_daily_stats
        WHERE stat_date >= ? AND stat_date <= ?
        ORDER BY stat_date ASC
        """,
        (start_date, end_date),
    ).fetchall()
    out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        out[r["ma_diem_do"]].append(dict(r))
    return out


def _load_all_time_peaks(conn, meta_map: Optional[Dict[str, Tuple[Optional[float], str]]] = None) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT ma_diem_do, s_max AS max_s,
               COALESCE(NULLIF(time_s_max, ''), NULLIF(time_i_max, ''), stat_date) AS ts
        FROM (
            SELECT ma_diem_do, s_max, time_s_max, time_i_max, stat_date,
                   ROW_NUMBER() OVER (PARTITION BY ma_diem_do ORDER BY s_max DESC, stat_date DESC) AS rn
            FROM tba_daily_stats
        )
        WHERE rn = 1
        """
    ).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    zero_codes: List[str] = []
    for r in rows:
        mx = float(r["max_s"] or 0.0)
        out[r["ma_diem_do"]] = {"all_time_smax": round(mx, 1), "all_time_ts": r["ts"] or ""}
        if mx <= 0.0:
            zero_codes.append(r["ma_diem_do"])
    if zero_codes:
        ph = ",".join("?" for _ in zero_codes)
        z_rows = conn.execute(
            f"""
            SELECT ma_diem_do, s_max, va_max, vb_max, vc_max, ia_max, ib_max, ic_max,
                   COALESCE(NULLIF(time_s_max, ''), NULLIF(time_i_max, ''), stat_date) AS ts
            FROM tba_daily_stats
            WHERE ma_diem_do IN ({ph}) AND (ia_max >= 3.0 OR ib_max >= 3.0 OR ic_max >= 3.0)
            """,
            zero_codes,
        ).fetchall()
        for zr in z_rows:
            code = zr["ma_diem_do"]
            sdm_v, loai_v = (meta_map or {}).get(code, (None, "3 pha"))
            est = _est_day_s(dict(zr), sdm_v, loai_v)
            if est > out[code]["all_time_smax"]:
                out[code]["all_time_smax"] = round(est, 1)
                out[code]["all_time_ts"] = zr["ts"] or ""
    return out


def _load_recent_sdm_changed_codes(conn, days: int = 30) -> set:
    rows = conn.execute(
        """
        SELECT DISTINCT ma_diem_do FROM master_asset_history
        WHERE effective_from >= date('now', ?)
        """,
        (f"-{days} days",),
    ).fetchall()
    return {r["ma_diem_do"] for r in rows}


def _load_adjacency_pairs(conn) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT id, ma_diem_do_a, ma_diem_do_b, note, created_at FROM tba_adjacency").fetchall()
    return [dict(r) for r in rows]


def _load_spare_mba(conn) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT id, sdm, phase_type, qty, note, updated_at FROM warehouse_spare_mba WHERE qty > 0 ORDER BY phase_type, sdm").fetchall()
    return [dict(r) for r in rows]


def _next_std_sdm(req_kva: float, loai_mba: str, target_pct: float = 0.75) -> float:
    ladder = STD_MBA_1P if loai_mba == "1 pha" else STD_MBA_3P
    needed = req_kva / target_pct
    for cap in ladder:
        if cap >= needed:
            return cap
    return ladder[-1]


def _optimal_outage_window(hourly_a: List[float], hourly_b: Optional[List[float]] = None) -> str:
    """Find contiguous 3-hour window with lowest combined load."""
    comb = [hourly_a[h] + (hourly_b[h] if hourly_b else 0.0) for h in range(24)]
    if sum(comb) <= 0:
        return "01h00–04h00 (hoặc 12h00–15h00)"
    best_h, best_val = 0, float("inf")
    for h in range(22):
        s = comb[h] + comb[h + 1] + comb[h + 2]
        if s < best_val:
            best_val = s
            best_h = h
    return f"{best_h:02d}h00–{best_h + 3:02d}h00"


def _weakest_phase(item: Dict[str, Any]) -> str:
    phases = [("A", item.get("ia_max") or 0.0), ("B", item.get("ib_max") or 0.0), ("C", item.get("ic_max") or 0.0)]
    ph, val = min(phases, key=lambda kv: kv[1])
    return f"Pha {ph} ({round(val, 1)}A)"


def _locality_match(a: Dict[str, Any], b: Dict[str, Any]) -> int:
    """Return locality closeness score: 2=same XT & address token, 1=same XT, 0=diff XT."""
    if a.get("xt") and a.get("xt") == b.get("xt"):
        da = _norm_txt(a.get("evn_dia_chi") or "")
        db = _norm_txt(b.get("evn_dia_chi") or "")
        if da and db:
            toks_a = set(w for w in da.split() if len(w) >= 3)
            toks_b = set(w for w in db.split() if len(w) >= 3)
            if len(toks_a & toks_b) >= 2:
                return 2
        return 1
    return 0


def _solve_min_cost_matching(cost_matrix: List[List[float]]) -> List[Tuple[int, int]]:
    """Optimal assignment using scipy linear_sum_assignment if available, else regret-based matching."""
    if not cost_matrix or not cost_matrix[0]:
        return []
    try:
        from scipy.optimize import linear_sum_assignment  # type: ignore
        import numpy as np  # type: ignore

        mat = np.array(cost_matrix, dtype=float)
        r_ind, c_ind = linear_sum_assignment(mat)
        return [(int(r), int(c)) for r, c in zip(r_ind, c_ind) if mat[r, c] < 1e8]
    except Exception:
        pairs: List[Tuple[int, int]] = []
        used_r, used_c = set(), set()
        flat = []
        for r, row in enumerate(cost_matrix):
            for c, val in enumerate(row):
                if val < 1e8:
                    flat.append((val, r, c))
        flat.sort()
        for val, r, c in flat:
            if r not in used_r and c not in used_c:
                used_r.add(r)
                used_c.add(c)
                pairs.append((r, c))
        return pairs


def _build_action_analysis(
    st: Dict[str, Any],
    act: Dict[str, Any],
    growth_pct: float,
    loss_price_vnd: float,
    partner: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build scientific justification (Reason, Method/Comparison, Expected Impact) for management approval."""
    req_kva = round(st["eff_smax"] * (1.0 + max(0.0, growth_pct) / 100.0), 1)
    p_at = st.get("p_at_smax") or st.get("p_max") or 0.0
    s_soft = round(p_at / 0.95, 1) if p_at > 0 else st["eff_smax"]
    s_soft_pct = round((s_soft / st["sdm"]) * 100, 1) if st.get("sdm") else st["eff_pct"]
    _, _, new_capex_m = _lookup_spec(act.get("new_sdm"))

    reason = (
        f"Trạm {_full_tba_name(st)} có công suất đỉnh = {st['eff_smax']} kVA ({st['eff_pct']}% công suất định mức {st['sdm']} kVA), "
        f"95% số ngày có tải đỉnh ≤ {st['p95_pct']}%, đã mang tải ≥80% trong {st['ov80_hours']} giờ; "
        f"hệ số lão hóa nhiệt cuộn dây = {st['faa']}; "
        f"đỉnh toàn lịch sử = {st['all_time_smax']} kVA ({st['all_time_pct']}%)."
    )

    soft_note = (
        f"Đã loại trừ giải pháp mềm: giả sử bù công suất phản kháng lên cosφ=0,95 thì tải vẫn còn {s_soft} kVA ({s_soft_pct}%), chưa về vùng an toàn <78%."
        if (p_at > 0 and s_soft_pct >= 78.0)
        else (
            f"Hệ số công suất hiện tại đã đạt {st.get('cosphi') or 0.9} (sau giả lập bù cosφ=0,95 còn {s_soft} kVA = {s_soft_pct}%), dư địa bù không đủ xử lý dứt điểm."
            if p_at > 0
            else "Phụ tải thực 3 pha tăng đều, không thể giải quyết chỉ bằng đảo pha."
        )
    )

    atype = act["type"]
    if atype == "swap_1_1" and partner:
        p_full = _full_tba_name(partner)
        method = (
            f"Công suất yêu cầu có dự phòng (+{growth_pct:.0f}%) = {st['eff_smax']} × {1+growth_pct/100:.2f} = {req_kva} kVA. "
            f"{soft_note} "
            f"Hệ thống ghép hoán đổi 1–1 với {p_full} ({partner['sdm']} kVA, đỉnh toàn lịch sử {partner['all_time_smax']} kVA = {partner['all_time_pct']}%): "
            f"(1) {_full_tba_name(st)} nhận máy {partner['sdm']} kVA → {req_kva}/{partner['sdm']} = {act['new_pct']}% (≤75% đạt chuẩn); "
            f"(2) {p_full} nhận máy {st['sdm']} kVA → kiểm tra đỉnh lịch sử {partner['all_time_smax']}/{st['sdm']} = {act['partner_new_pct']}% (≤75%, an toàn cả mùa nắng)."
        )
        impact = (
            f"Giảm tải từ {act['cur_pct']}% xuống {act['new_pct']}%; không cần cấp máy mới (tận dụng máy trên lưới); "
            f"giảm tổn thất điện năng 2 chiều khoảng {act['loss_save_kwh']:,.0f} kWh/năm."
        )
    elif atype == "spare_mba":
        method = (
            f"S yêu cầu (+{growth_pct:.0f}%) = {req_kva} kVA. {soft_note} "
            f"Ưu tiên lấy máy {act['new_sdm']} kVA sẵn có trong Kho dự phòng → tải sau thay = {req_kva}/{act['new_sdm']} = {act['new_pct']}% (≤75%); thu hồi máy {st['sdm']} kVA về kho."
        )
        impact = (
            f"Giảm tải từ {act['cur_pct']}% xuống {act['new_pct']}%; không cần mua máy mới; "
            f"giảm tổn thất khoảng {act['loss_save_kwh']:,.0f} kWh/năm; chỉ cắt điện 1 trạm trong khung giờ thấp tải {act['outage_window']}."
        )
    elif atype in ("load_transfer", "internal_split") and partner:
        p_full = _full_tba_name(partner)
        method = (
            f"S yêu cầu (+{growth_pct:.0f}%) = {req_kva} kVA. Đã xác nhận liên thông hạ áp với {p_full} ({partner['sdm']} kVA, đang {partner['eff_pct']}%, không bị thấp áp). "
            f"Cộng đồng thời 24 khung giờ (00h–23h) cho thấy tổng tải sau san tại trạm nhận đạt đỉnh {act['partner_new_pct']}% (≤75%), đấu ưu tiên vào {_weakest_phase(partner)}."
        )
        impact = (
            f"Giảm tải trạm nguồn từ {act['cur_pct']}% xuống {act['new_pct']}%, trạm nhận lên {act['partner_new_pct']}%; "
            f"không cần thay hay cẩu máy biến áp, chỉ thao tác chuyển lộ hạ áp."
        )
    else:
        method = (
            f"S yêu cầu (+{growth_pct:.0f}%) = {req_kva} kVA. {soft_note} "
            f"Không có trạm liên thông 0.4kV để san tải và không có máy kho/cặp hoán đổi phù hợp trên lưới, nên chọn cấp chuẩn kế tiếp {act['new_sdm']} kVA → {req_kva}/{act['new_sdm']} = {act['new_pct']}%."
        )
        impact = (
            f"Giảm tải từ {act['cur_pct']}% xuống {act['new_pct']}%; cần cấp máy mới {act['new_sdm']} kVA; "
            + (f"giảm tổn thất ~{act['loss_save_kwh']:,.0f} kWh/năm."
               if act["loss_save_kwh"] >= 0
               else f"tăng nhẹ tổn thất không tải ΔP₀ +{abs(act['loss_save_kwh']):,.0f} kWh/năm do tăng cấp công suất.")
        )

    _, _, st_loss_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
    new_sdm_v = act.get("new_sdm") or st["sdm"]
    _, _, st_loss_new = _calc_annual_loss_kwh(new_sdm_v, st["k_rms"] * ((st["sdm"] or new_sdm_v) / (new_sdm_v or 1)))
    p_loss_old, p_loss_new = None, None
    if partner and atype == "swap_1_1" and partner.get("sdm") and st.get("sdm"):
        _, _, p_loss_old = _calc_annual_loss_kwh(partner["sdm"], partner["k_rms"])
        _, _, p_loss_new = _calc_annual_loss_kwh(st["sdm"], partner["k_rms"] * (partner["sdm"] / st["sdm"]))

    structured = {
        "s_max": st["eff_smax"],
        "cur_pct": st["eff_pct"],
        "eff_ts": st.get("eff_ts") or "",
        "old_sdm": st["sdm"],
        "new_sdm": act.get("new_sdm"),
        "new_pct": act.get("new_pct"),
        "all_time_smax": st["all_time_smax"],
        "all_time_pct": st["all_time_pct"],
        "all_time_ts": st.get("all_time_ts") or "",
        "p95_pct": st["p95_pct"],
        "ov80_hours": st["ov80_hours"],
        "days_full_load": st.get("days_full_load") or 0,
        "days_total": st.get("days_total") or 0,
        "faa": st["faa"],
        "growth_pct": round(growth_pct, 0),
        "req_kva": req_kva,
        "s_soft_kva": s_soft,
        "s_soft_pct": s_soft_pct,
        "has_soft_calc": p_at > 0,
        "loss_save_kwh": act.get("loss_save_kwh", 0),
        "st_loss_old": st_loss_old,
        "st_loss_new": st_loss_new,
        "needs_new_mba": atype == "upgrade",
        "partner": {
            "name": _full_tba_name(partner) if partner else act.get("partner_name", ""),
            "old_sdm": partner["sdm"] if partner else act.get("partner_old_sdm"),
            "new_sdm": st["sdm"] if (partner and atype == "swap_1_1") else (partner["sdm"] if partner else None),
            "all_time_smax": partner["all_time_smax"] if partner else None,
            "all_time_pct": partner["all_time_pct"] if partner else None,
            "new_pct": act.get("partner_new_pct"),
            "loss_old": p_loss_old,
            "loss_new": p_loss_new,
        } if (partner or act.get("partner_name")) else None,
    }

    return {"reason": reason, "method": method, "impact": impact, "structured": structured}


def _build_ranked_alternatives(
    st: Dict[str, Any],
    donors: List[Dict[str, Any]],
    spare_list: List[Dict[str, Any]],
    growth_pct: float,
    loss_price_vnd: float,
    primary_partner_code: str = "",
    used_donor_codes: Optional[set] = None,
    limit: int = 5,
    secondary_donors: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Build Top N ranked swap/spare/upgrade alternatives for one station."""
    g_mult = 1.0 + max(0.0, growth_pct) / 100.0
    req_a = st["eff_smax"] * g_mult
    ph_a = "1 pha" if st["loai_mba"] == "1 pha" else "3 pha"
    used_set = used_donor_codes or set()
    alts: List[Dict[str, Any]] = []

    scored_swaps = []
    combined_pool = [(dn, False, 0.75) for dn in donors] + [(dn, True, 0.72) for dn in (secondary_donors or [])]
    for dn, is_sec, max_dn_ratio in combined_pool:
        if dn["ma_diem_do"] == st["ma_diem_do"] or dn["ma_diem_do"] == primary_partner_code:
            continue
        ph_b = "1 pha" if dn["loai_mba"] == "1 pha" else "3 pha"
        if ph_a != ph_b or (dn["sdm"] or 0) <= (st["sdm"] or 0):
            continue
        if req_a > 0.78 * dn["sdm"] or dn["all_time_smax"] > max_dn_ratio * st["sdm"]:
            continue
        loc = _locality_match(st, dn)
        _, _, l_a_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
        _, _, l_a_new = _calc_annual_loss_kwh(dn["sdm"], st["k_rms"] * ((st["sdm"] or dn["sdm"]) / dn["sdm"]))
        _, _, l_b_old = _calc_annual_loss_kwh(dn["sdm"], dn["k_rms"])
        _, _, l_b_new = _calc_annual_loss_kwh(st["sdm"], dn["k_rms"] * (dn["sdm"] / (st["sdm"] or 1)))
        l_save = round((l_a_old - l_a_new) + (l_b_old - l_b_new), 0)
        move_c = 0.0 if loc >= 1 else 6.0
        struct_pen = 8.0 if ((st["sdm"] or 0) <= 160 and dn["sdm"] >= 250) else 0.0
        busy_pen = 50.0 if dn["ma_diem_do"] in used_set else 0.0
        sec_pen = 18.0 if is_sec else 0.0
        tight_pen = 12.0 if req_a > 0.75 * dn["sdm"] else 0.0
        pump_pen = 30.0 if (dn["all_time_smax"] <= 1.0 or "bơm" in (dn.get("ten_dstb") or "").lower()) else 0.0
        neg_loss_pen = 15.0 if l_save < 0 else 0.0
        cost = -(l_save / 100.0) + move_c + struct_pen + busy_pen + sec_pen + tight_pen + pump_pen + neg_loss_pen - loc * 6.0
        scored_swaps.append((cost, loc, dn["ma_diem_do"] in used_set, is_sec, dn))

    scored_swaps.sort(key=lambda t: (t[0], -t[1], -(t[4]["sdm"] or 0)))
    for _, loc, is_busy, is_sec, dn in scored_swaps[:limit]:
        _, _, l_a_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
        _, _, l_a_new = _calc_annual_loss_kwh(dn["sdm"], st["k_rms"] * ((st["sdm"] or dn["sdm"]) / dn["sdm"]))
        _, _, l_b_old = _calc_annual_loss_kwh(dn["sdm"], dn["k_rms"])
        _, _, l_b_new = _calc_annual_loss_kwh(st["sdm"], dn["k_rms"] * (dn["sdm"] / (st["sdm"] or 1)))
        l_save = round((l_a_old - l_a_new) + (l_b_old - l_b_new), 0)
        loc_txt = "Cùng XT + địa bàn" if loc == 2 else ("Cùng XT" if loc == 1 else "Khác XT")
        sec_txt = " mở rộng" if is_sec else ""
        busy_txt = " [Đang ghép cho ca khác]" if is_busy else ""
        new_pct = round((req_a / dn["sdm"]) * 100, 1)
        p_new_pct = round((dn["all_time_smax"] / (st["sdm"] or 1)) * 100, 1)
        out_win = _optimal_outage_window(st["hourly_kw"], dn["hourly_kw"])
        chk = _equipment_checklist(st["sdm"], dn["sdm"], st["loai_mba"])
        alt_act = {
            "type": "swap_1_1", "old_sdm": st["sdm"], "new_sdm": dn["sdm"],
            "cur_pct": st["eff_pct"], "new_pct": new_pct, "partner_new_pct": p_new_pct,
            "loss_save_kwh": l_save, "outage_window": out_win,
        }
        alts.append({
            "kind": f"🔄 Hoán đổi{sec_txt} ({loc_txt}){busy_txt}",
            "target_code": dn["ma_diem_do"],
            "target_name": _full_tba_name(dn),
            "new_sdm": dn["sdm"],
            "new_pct": new_pct,
            "partner_new_pct": p_new_pct,
            "capex_m": 0.0,
            "loss_save_kwh": l_save,
            "outage_window": out_win,
            "checklist": chk["warnings"],
            "equipment": chk,
            "analysis": _build_action_analysis(st, alt_act, growth_pct, loss_price_vnd, partner=dn),
        })

    # Always include direct upgrade option for comparison
    up_sdm = _next_std_sdm(req_a, st["loai_mba"], 0.78)
    if up_sdm <= (st["sdm"] or 0):
        up_sdm = _next_std_sdm(req_a, st["loai_mba"], 0.65)
    _, _, capex_m = _lookup_spec(up_sdm)
    _, _, l_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
    _, _, l_new = _calc_annual_loss_kwh(up_sdm, st["k_rms"] * ((st["sdm"] or up_sdm) / up_sdm))
    up_l_save = round(l_old - l_new, 0)
    up_new_pct = round((req_a / up_sdm) * 100, 1)
    up_out_win = _optimal_outage_window(st["hourly_kw"])
    up_chk = _equipment_checklist(st["sdm"], up_sdm, st["loai_mba"])
    up_act = {
        "type": "upgrade", "old_sdm": st["sdm"], "new_sdm": up_sdm,
        "cur_pct": st["eff_pct"], "new_pct": up_new_pct, "partner_new_pct": None,
        "loss_save_kwh": up_l_save, "outage_window": up_out_win,
    }
    alts.append({
        "kind": "📈 Nâng công suất mới",
        "target_code": "",
        "target_name": f"Mua/Cấp máy mới {up_sdm} kVA",
        "new_sdm": up_sdm,
        "new_pct": up_new_pct,
        "partner_new_pct": None,
        "capex_m": capex_m,
        "loss_save_kwh": up_l_save,
        "outage_window": up_out_win,
        "checklist": up_chk["warnings"],
        "equipment": up_chk,
        "analysis": _build_action_analysis(st, up_act, growth_pct, loss_price_vnd),
    })
    return alts


def _build_scenario_plan(
    enriched: List[Dict[str, Any]],
    feeder_map: Dict[str, Dict[str, Any]],
    adj_set: set,
    spare_list: List[Dict[str, Any]],
    recent_changed: set,
    scenario: str,
    growth_pct: float,
    underload_max_pct: float,
    excluded_codes: set,
    loss_price_vnd: float,
) -> Dict[str, Any]:
    """Run 5-tier solver for one scenario ('zero_capex' | 'roi' | 'long_term')."""
    g_mult = 1.0 + max(0.0, growth_pct) / 100.0
    need_threshold = 75.0 if scenario == "long_term" else 80.0

    needs = [
        x for x in enriched
        if x["cap_class"] == "need_capacity"
        or (scenario == "long_term" and (x["cap_class"] == "peak_short" or (x["cap_class"] == "normal" and x["eff_pct"] >= 75.0 and x.get("trend_smax_pct", 0) > 0)))
    ]
    needs = [x for x in needs if x["ma_diem_do"] not in excluded_codes]
    needs.sort(key=lambda x: -x["cap_risk_score"])

    def _is_tdc_growing(x: Dict[str, Any]) -> bool:
        nm = (x.get("ten_dstb") or "").lower()
        return ("tđc" in nm or "tái định cư" in nm or "kdc" in nm) and (x.get("trend_smax_pct") or 0) > 25.0 and x["eff_pct"] >= 10.0

    donors = [
        x for x in enriched
        if x["cap_class"] == "underload_candidate"
        and x["eff_pct"] <= underload_max_pct
        and x["ma_diem_do"] not in excluded_codes
        and x["ma_diem_do"] not in recent_changed
        and not _is_tdc_growing(x)
        and (x.get("rem_overall_status") or "none") in ("none", "passed")
    ]

    actions: List[Dict[str, Any]] = []
    solved_codes = set()
    used_donor_codes = set()
    spare_pool: List[Dict[str, Any]] = []
    for sp in spare_list:
        for _ in range(int(sp["qty"] or 0)):
            spare_pool.append({"sdm": float(sp["sdm"]), "phase_type": sp["phase_type"], "used": False})

    # Tier 0: Internal 2-MBA split (same tba_xt, same XT, and matching base station name)
    from difflib import SequenceMatcher
    by_sub = defaultdict(list)
    for x in enriched:
        if x.get("tai_san") == "Ngành điện" and x.get("tba_xt"):
            by_sub[x["tba_xt"]].append(x)
    for st in needs:
        sub = st.get("tba_xt")
        if not sub or len(by_sub[sub]) < 2:
            continue
        partners = [
            p for p in by_sub[sub]
            if p["ma_diem_do"] != st["ma_diem_do"]
            and p.get("xt") == st.get("xt")
            and SequenceMatcher(None, _norm_txt(p.get("ten_dstb", "")), _norm_txt(st.get("ten_dstb", ""))).ratio() >= 0.72
            and p["eff_pct"] < 60.0 and (p.get("days_undervolt") or 0) == 0
        ]
        if partners:
            p = min(partners, key=lambda z: z["eff_pct"])
            req_kva = st["eff_smax"] * g_mult
            cut_kva = max(10.0, round(req_kva - 0.72 * st["sdm"], 1))
            if (p["eff_smax"] + cut_kva) <= 0.75 * (p["sdm"] or 1):
                solved_codes.add(st["ma_diem_do"])
                act_obj = {
                    "tier": 0, "type": "internal_split", "type_label": "🔄 San tải nội bộ 2 MBA",
                    "ma_diem_do": st["ma_diem_do"], "ten_dstb": st["ten_dstb"], "xt": st["xt"],
                    "he_thong": st["he_thong"], "loai_mba": st["loai_mba"], "old_sdm": st["sdm"],
                    "new_sdm": st["sdm"], "cur_pct": st["eff_pct"], "new_pct": round(((req_kva - cut_kva) / st["sdm"]) * 100, 1),
                    "partner_code": p["ma_diem_do"], "partner_name": p["ten_dstb"], "partner_old_sdm": p["sdm"],
                    "partner_new_pct": round(((p["eff_smax"] + cut_kva) / p["sdm"]) * 100, 1),
                    "capex_m": 0.0, "loss_save_kwh": 0.0, "loss_save_m": 0.0, "outage_count": 0,
                    "outage_window": _optimal_outage_window(st["hourly_kw"]),
                    "detail": f"Chuyển ~{cut_kva} kVA sang máy {p['ten_dstb']} cùng trạm ({_weakest_phase(p)})",
                    "checklist": [f"Chuyển lộ cáp hạ áp sang tủ máy {p['ten_dstb']} (~{cut_kva} kVA)"],
                    "risk_score": st["cap_risk_score"],
                }
                act_obj["analysis"] = _build_action_analysis(st, act_obj, growth_pct, loss_price_vnd, partner=p)
                actions.append(act_obj)

    # Tier 1: 24h Load Transfer to adjacent/same-XT underloaded TBA
    for st in needs:
        if st["ma_diem_do"] in solved_codes:
            continue
        req_kva = st["eff_smax"] * g_mult
        cut_kva = max(10.0, round(req_kva - 0.75 * (st["sdm"] or 1), 1))
        best_partner = None
        best_score = -1
        for p in enriched:
            if p["ma_diem_do"] == st["ma_diem_do"] or p.get("tai_san") != "Ngành điện" or not p.get("sdm"):
                continue
            if p["eff_pct"] >= 60.0 or (p.get("days_undervolt") or 0) > 0:
                continue
            is_adj = (st["ma_diem_do"], p["ma_diem_do"]) in adj_set or (p["ma_diem_do"], st["ma_diem_do"]) in adj_set
            if not is_adj:
                continue
            # Check 24h simultaneous hourly sum
            h_a = st["hourly_kw"]
            h_b = p["hourly_kw"]
            max_a = max(h_a) or st["eff_smax"] or 1.0
            ratio_cut = min(0.5, cut_kva / max_a)
            comb_max = max(h_b[h] + h_a[h] * ratio_cut for h in range(24)) if sum(h_b) > 0 else (p["eff_smax"] + cut_kva)
            if comb_max <= 0.75 * p["sdm"]:
                sc = 100 + int(75 - (comb_max / p["sdm"]) * 100)
                if sc > best_score:
                    best_score = sc
                    best_partner = (p, True, round((comb_max / p["sdm"]) * 100, 1))
        if best_partner:
            p, is_adj, p_new_pct = best_partner
            solved_codes.add(st["ma_diem_do"])
            act_obj = {
                "tier": 1, "type": "load_transfer",
                "type_label": "⚡ San tải 0.4kV (Đã xác nhận)",
                "ma_diem_do": st["ma_diem_do"], "ten_dstb": st["ten_dstb"], "xt": st["xt"],
                "he_thong": st["he_thong"], "loai_mba": st["loai_mba"], "old_sdm": st["sdm"],
                "new_sdm": st["sdm"], "cur_pct": st["eff_pct"],
                "new_pct": round(((req_kva - cut_kva) / st["sdm"]) * 100, 1),
                "partner_code": p["ma_diem_do"], "partner_name": p["ten_dstb"], "partner_old_sdm": p["sdm"],
                "partner_new_pct": p_new_pct, "capex_m": 0.0, "loss_save_kwh": 0.0, "loss_save_m": 0.0,
                "outage_count": 1, "outage_window": _optimal_outage_window(st["hourly_kw"], p["hourly_kw"]),
                "detail": f"San ~{cut_kva} kVA sang {p['ten_dstb']} ({p['sdm']} kVA → {p_new_pct}%) • Đấu vào {_weakest_phase(p)}",
                "checklist": [
                    "Đóng/chuyển cầu dao liên thông 0.4kV đã xác nhận",
                    f"Ưu tiên đấu sang {_weakest_phase(p)} của trạm nhận",
                ],
                "risk_score": st["cap_risk_score"],
            }
            act_obj["analysis"] = _build_action_analysis(st, act_obj, growth_pct, loss_price_vnd, partner=p)
            actions.append(act_obj)

    # Tier 2: Spare warehouse MBA
    for st in needs:
        if st["ma_diem_do"] in solved_codes:
            continue
        req_kva = st["eff_smax"] * g_mult
        ph_type = "1 pha" if st["loai_mba"] == "1 pha" else "3 pha"
        cands = [sp for sp in spare_pool if not sp["used"] and sp["phase_type"] == ph_type and req_kva <= 0.75 * sp["sdm"]]
        if cands:
            chosen = min(cands, key=lambda c: c["sdm"])
            chosen["used"] = True
            solved_codes.add(st["ma_diem_do"])
            new_sdm = chosen["sdm"]
            _, _, l_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
            _, _, l_new = _calc_annual_loss_kwh(new_sdm, st["k_rms"] * (st["sdm"] / new_sdm))
            l_save = round(l_old - l_new, 0)
            chk = _equipment_checklist(st["sdm"], new_sdm, st["loai_mba"])
            act_obj = {
                "tier": 2, "type": "spare_mba", "type_label": "📦 Lấy máy Kho dự phòng",
                "ma_diem_do": st["ma_diem_do"], "ten_dstb": st["ten_dstb"], "xt": st["xt"],
                "he_thong": st["he_thong"], "loai_mba": st["loai_mba"], "old_sdm": st["sdm"],
                "new_sdm": new_sdm, "cur_pct": st["eff_pct"], "new_pct": round((req_kva / new_sdm) * 100, 1),
                "partner_code": "KHO", "partner_name": f"Kho dự phòng ({new_sdm} kVA)", "partner_old_sdm": new_sdm,
                "partner_new_pct": None, "capex_m": 0.0, "loss_save_kwh": l_save,
                "loss_save_m": round(l_save * loss_price_vnd / 1e6, 2), "outage_count": 1,
                "outage_window": _optimal_outage_window(st["hourly_kw"]),
                "detail": f"Thay máy Kho {new_sdm} kVA (thu hồi máy {st['sdm']} kVA về kho)",
                "checklist": chk["warnings"], "equipment": chk, "risk_score": st["cap_risk_score"],
            }
            act_obj["analysis"] = _build_action_analysis(st, act_obj, growth_pct, loss_price_vnd)
            actions.append(act_obj)

    sec_donors = [
        x for x in enriched
        if x["cap_class"] == "normal"
        and underload_max_pct < x["eff_pct"] <= 55.0
        and (x.get("sdm") or 0) > 0
        and x["ma_diem_do"] not in excluded_codes
        and x["ma_diem_do"] not in recent_changed
        and (x.get("rem_overall_status") or "none") in ("none", "passed")
    ]

    def _run_swap_pass(cand_donors: List[Dict[str, Any]], max_dn_ratio: float, is_extended: bool, max_st_ratio: float = 0.75) -> None:
        rem_needs = [x for x in needs if x["ma_diem_do"] not in solved_codes]
        avail_donors = [d for d in cand_donors if d["ma_diem_do"] not in used_donor_codes]
        if not rem_needs or not avail_donors:
            return
        cost_mat: List[List[float]] = []
        for st in rem_needs:
            req_a = st["eff_smax"] * g_mult
            row_c: List[float] = []
            for dn in avail_donors:
                ph_a = "1 pha" if st["loai_mba"] == "1 pha" else "3 pha"
                ph_b = "1 pha" if dn["loai_mba"] == "1 pha" else "3 pha"
                if ph_a != ph_b or (dn["sdm"] or 0) <= (st["sdm"] or 0):
                    row_c.append(1e9)
                    continue
                if req_a > max_st_ratio * dn["sdm"] or dn["all_time_smax"] > max_dn_ratio * st["sdm"]:
                    row_c.append(1e9)
                    continue
                loc = _locality_match(st, dn)
                _, _, l_a_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
                _, _, l_a_new = _calc_annual_loss_kwh(dn["sdm"], st["k_rms"] * (st["sdm"] / dn["sdm"]))
                _, _, l_b_old = _calc_annual_loss_kwh(dn["sdm"], dn["k_rms"])
                _, _, l_b_new = _calc_annual_loss_kwh(st["sdm"], dn["k_rms"] * (dn["sdm"] / st["sdm"]))
                l_save = round((l_a_old - l_a_new) + (l_b_old - l_b_new), 0)
                move_c = 0.0 if loc >= 1 else 6.0
                struct_pen = 8.0 if (st["sdm"] <= 160 and dn["sdm"] >= 250) else 0.0
                pump_pen = 30.0 if (dn["all_time_smax"] <= 1.0 or "bơm" in (dn.get("ten_dstb") or "").lower()) else 0.0
                neg_loss_pen = 15.0 if l_save < 0 else 0.0
                outage_pen = ((st.get("p_giao_tong") or 0) + (dn.get("p_giao_tong") or 0)) / 100000.0
                row_c.append(-(l_save / 100.0) + move_c + struct_pen + pump_pen + neg_loss_pen + outage_pen - loc * 6.0)
            cost_mat.append(row_c)

        for r_i, c_j in _solve_min_cost_matching(cost_mat):
            st = rem_needs[r_i]
            dn = avail_donors[c_j]
            solved_codes.add(st["ma_diem_do"])
            used_donor_codes.add(dn["ma_diem_do"])
            req_a = st["eff_smax"] * g_mult
            _, _, l_a_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
            _, _, l_a_new = _calc_annual_loss_kwh(dn["sdm"], st["k_rms"] * (st["sdm"] / dn["sdm"]))
            _, _, l_b_old = _calc_annual_loss_kwh(dn["sdm"], dn["k_rms"])
            _, _, l_b_new = _calc_annual_loss_kwh(st["sdm"], dn["k_rms"] * (dn["sdm"] / st["sdm"]))
            l_save = round((l_a_old - l_a_new) + (l_b_old - l_b_new), 0)
            chk = _equipment_checklist(st["sdm"], dn["sdm"], st["loai_mba"])
            loc_txt = "Cùng XT" if _locality_match(st, dn) >= 1 else "Khác XT"
            ext_txt = " mở rộng" if is_extended else ""
            act_obj = {
                "tier": 3, "type": "swap_1_1", "type_label": f"🔄 Hoán đổi 1–1{ext_txt} ({loc_txt})",
                "ma_diem_do": st["ma_diem_do"], "ten_dstb": st["ten_dstb"], "xt": st["xt"],
                "he_thong": st["he_thong"], "loai_mba": st["loai_mba"], "old_sdm": st["sdm"],
                "new_sdm": dn["sdm"], "cur_pct": st["eff_pct"], "new_pct": round((req_a / dn["sdm"]) * 100, 1),
                "partner_code": dn["ma_diem_do"], "partner_name": _full_tba_name(dn), "partner_old_sdm": dn["sdm"],
                "partner_new_pct": round((dn["all_time_smax"] / st["sdm"]) * 100, 1),
                "capex_m": 0.0, "loss_save_kwh": l_save,
                "loss_save_m": round(l_save * loss_price_vnd / 1e6, 2), "outage_count": 2,
                "outage_window": _optimal_outage_window(st["hourly_kw"], dn["hourly_kw"]),
                "detail": f"Đổi {st['sdm']} kVA ↔ {_full_tba_name(dn)} ({dn['sdm']} kVA, Đỉnh lịch sử {dn['all_time_pct']}% → {round((dn['all_time_smax']/st['sdm'])*100,1)}%)",
                "checklist": chk["warnings"], "equipment": chk, "risk_score": st["cap_risk_score"],
            }
            act_obj["analysis"] = _build_action_analysis(st, act_obj, growth_pct, loss_price_vnd, partner=dn)
            actions.append(act_obj)

    # Tier 3A: Primary Global Min-Cost 1-1 Swaps (underloaded <= underload_max_pct, <= 75%)
    _run_swap_pass(donors, 0.75, False, 0.75)
    # Tier 3B: Extended 1-1 Swaps from lightly loaded stations (<= 55%, <= 75%) before any upgrade
    _run_swap_pass(sec_donors, 0.72, True, 0.75)
    # Tier 3C: Headroom-aligned 1-1 Swaps (<= 78%, matching Tier 4 threshold) so no upgrade is proposed while a swap exists
    _run_swap_pass(donors, 0.75, False, 0.78)
    _run_swap_pass(sec_donors, 0.72, True, 0.78)

    # Tier 4: Upgrade / New MBA (or Unresolved if zero_capex)
    for st in needs:
        if st["ma_diem_do"] in solved_codes:
            continue
        req_a = st["eff_smax"] * g_mult
        new_sdm = _next_std_sdm(req_a, st["loai_mba"], 0.78)
        if new_sdm <= (st["sdm"] or 0):
            new_sdm = _next_std_sdm(req_a, st["loai_mba"], 0.65)
        _, _, capex_m = _lookup_spec(new_sdm)
        _, _, l_old = _calc_annual_loss_kwh(st["sdm"], st["k_rms"])
        _, _, l_new = _calc_annual_loss_kwh(new_sdm, st["k_rms"] * ((st["sdm"] or new_sdm) / new_sdm))
        l_save = round(l_old - l_new, 0)
        chk = _equipment_checklist(st["sdm"], new_sdm, st["loai_mba"])
        f_info = feeder_map.get(st.get("xt") or "", {})
        if f_info and f_info.get("danh_gia") in ("Thiếu bù", "Dư bù"):
            chk["warnings"].append(f"Lưu ý đầu nguồn XT {st['xt']} đang {f_info.get('danh_gia')}")
        is_zero_unsolved = scenario == "zero_capex"
        act_obj = {
            "tier": 4, "type": "unsolved_zero_capex" if is_zero_unsolved else "upgrade",
            "type_label": "⏸ Chờ bổ sung máy" if is_zero_unsolved else "📈 Nâng công suất MBA",
            "ma_diem_do": st["ma_diem_do"], "ten_dstb": st["ten_dstb"], "xt": st["xt"],
            "he_thong": st["he_thong"], "loai_mba": st["loai_mba"], "old_sdm": st["sdm"],
            "new_sdm": new_sdm, "cur_pct": st["eff_pct"], "new_pct": round((req_a / new_sdm) * 100, 1),
            "partner_code": "", "partner_name": "Mua/Cấp máy mới" if not is_zero_unsolved else "Chưa đủ máy hoán đổi",
            "partner_old_sdm": None, "partner_new_pct": None,
            "capex_m": 0.0 if is_zero_unsolved else capex_m, "loss_save_kwh": 0.0 if is_zero_unsolved else l_save,
            "loss_save_m": 0.0 if is_zero_unsolved else round(l_save * loss_price_vnd / 1e6, 2),
            "outage_count": 0 if is_zero_unsolved else 1,
            "outage_window": _optimal_outage_window(st["hourly_kw"]),
            "detail": f"Nâng {st['sdm']} → {new_sdm} kVA (tải dự kiến {round((req_a/new_sdm)*100,1)}%)",
            "checklist": chk["warnings"], "equipment": chk, "risk_score": st["cap_risk_score"],
        }
        act_obj["analysis"] = _build_action_analysis(st, act_obj, growth_pct, loss_price_vnd)
        actions.append(act_obj)

    resolved_n = sum(1 for a in actions if a["type"] != "unsolved_zero_capex")
    st_by_code = {x["ma_diem_do"]: x for x in enriched}

    # Load GPS coordinates from ttht_tba_gis (if synced) for real swap/transfer distance
    gis_coords: Dict[str, Tuple[float, float]] = {}
    try:
        from app.services.ttht_sync import format_distance_label, haversine_km
        c_gis = get_conn()
        try:
            for gr in c_gis.execute("SELECT ma_diem_do, lat, lon FROM ttht_tba_gis WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall():
                gis_coords[gr["ma_diem_do"]] = (float(gr["lat"]), float(gr["lon"]))
        finally:
            c_gis.close()
    except Exception:
        format_distance_label = lambda km: ""  # type: ignore
        haversine_km = lambda a, b, c, d: 0.0  # type: ignore

    def _apply_dist(obj: Dict[str, Any], code_a: str) -> None:
        p_code = obj.get("partner_code") or ""
        if code_a in gis_coords and p_code in gis_coords:
            km = haversine_km(*gis_coords[code_a], *gis_coords[p_code])
            obj["distance_km"] = km
            obj["distance_label"] = format_distance_label(km)
        else:
            obj["distance_km"] = None
            obj["distance_label"] = ""

    for a in actions:
        _apply_dist(a, a["ma_diem_do"])
        st_obj = st_by_code.get(a["ma_diem_do"])
        if st_obj:
            a["rem_status"] = st_obj.get("rem_overall_status") or "none"
            a["alternatives"] = _build_ranked_alternatives(
                st_obj, donors, spare_list, growth_pct, loss_price_vnd, a.get("partner_code") or "", used_donor_codes, limit=5, secondary_donors=sec_donors
            )
            for alt in a["alternatives"]:
                _apply_dist(alt, a["ma_diem_do"])
    return {
        "scenario": scenario,
        "summary": {
            "total_needs": len(needs),
            "resolved": resolved_n,
            "swaps": sum(1 for a in actions if a["type"] in ("swap_1_1", "spare_mba")),
            "transfers": sum(1 for a in actions if a["type"] in ("load_transfer", "internal_split")),
            "upgrades": sum(1 for a in actions if a["type"] == "upgrade"),
            "capex_m": round(sum(a["capex_m"] for a in actions), 1),
            "loss_save_kwh": round(sum(a["loss_save_kwh"] for a in actions), 0),
            "loss_save_m": round(sum(a["loss_save_m"] for a in actions), 2),
            "outage_count": sum(a["outage_count"] for a in actions),
        },
        "actions": actions,
    }


def _build_underload_plan(
    enriched: List[Dict[str, Any]],
    active_actions: List[Dict[str, Any]],
    adj_set: set,
    spare_list: List[Dict[str, Any]],
    recent_changed: set,
    excluded_codes: set,
    growth_pct: float,
    underload_max_pct: float,
) -> Dict[str, Any]:
    """Comprehensive audit & optimization for 100% of underloaded Ngành điện TBAs (<= underload_max_pct),
    explicitly explaining the root cause for EVERY untreated station as well as every treated station."""
    g_mult = 1.0 + max(0.0, growth_pct) / 100.0
    swap_partner_map = {
        a["partner_code"]: a
        for a in active_actions
        if a.get("partner_code") and a["partner_code"] != "KHO"
    }
    by_code = {x["ma_diem_do"]: x for x in enriched}
    spare_counts: Dict[Tuple[float, str], int] = defaultdict(int)
    for sp in spare_list:
        spare_counts[(float(sp["sdm"]), sp["phase_type"])] += int(sp["qty"] or 0)
    # Subtract warehouse spares already consumed by Overload Tier 2
    for a in active_actions:
        if a.get("type") == "spare_mba" and a.get("new_sdm"):
            ph_a = "1 pha" if a.get("loai_mba") == "1 pha" else "3 pha"
            k_sp = (float(a["new_sdm"]), ph_a)
            if spare_counts[k_sp] > 0:
                spare_counts[k_sp] -= 1

    underloaded = sorted(
        [x for x in enriched if (x.get("sdm") or 0) > 0 and x["eff_pct"] <= underload_max_pct],
        key=lambda z: (-z["no_load_kwh_yr"], -(z.get("sdm") or 0), z["eff_pct"]),
    )

    items: List[Dict[str, Any]] = []
    reason_counts: Dict[str, int] = defaultdict(int)
    recovered_sizes: Dict[str, int] = defaultdict(int)
    downsize_cands: List[Dict[str, Any]] = []
    total_no_load_waste_kwh = 0.0
    total_save_kwh = 0.0
    swap_save_kwh = 0.0
    potential_save_kwh = 0.0

    for st in underloaded:
        code = st["ma_diem_do"]
        sdm = float(st["sdm"])
        ph_type = "1 pha" if st["loai_mba"] == "1 pha" else "3 pha"
        ratings = STD_MBA_1P if ph_type == "1 pha" else STD_MBA_3P
        no_old, load_old, tot_old = _calc_annual_loss_kwh(sdm, st["k_rms"])
        total_no_load_waste_kwh += no_old
        req_kva = round(st["all_time_smax"] * g_mult, 1)
        trend = round(st.get("trend_smax_pct") or 0.0, 1)
        comp = round(st.get("completeness_pct") if st.get("completeness_pct") is not None else 100.0, 1)
        days_tot = int(st.get("days_total") or 0)
        name_low = (st.get("ten_dstb") or "").lower()
        outage_win = _optimal_outage_window(st["hourly_kw"])

        base_metrics = {
            "s_max": st["eff_smax"],
            "cur_pct": st["eff_pct"],
            "eff_ts": st.get("eff_ts") or "",
            "all_time_smax": st["all_time_smax"],
            "all_time_pct": st["all_time_pct"],
            "all_time_ts": st.get("all_time_ts") or "",
            "p95_pct": st["p95_pct"],
            "trend_pct": trend,
            "completeness_pct": comp,
            "days_total": days_tot,
            "no_load_kwh_yr": no_old,
            "load_loss_kwh_yr": load_old,
            "total_loss_kwh_yr": tot_old,
            "req_kva": req_kva,
            "growth_pct": round(growth_pct, 0),
        }

        # 1. Already paired in Overload Swap Plan
        if code in swap_partner_map:
            act = swap_partner_map[code]
            new_sdm = float(act["old_sdm"])
            new_pct = act.get("partner_new_pct") or round((st["all_time_smax"] / new_sdm) * 100, 1)
            _, _, tot_new = _calc_annual_loss_kwh(new_sdm, st["k_rms"] * (sdm / new_sdm))
            save_kwh = round(max(0.0, tot_old - tot_new), 0)
            swap_save_kwh += float(act.get("loss_save_kwh") or save_kwh)
            chk = _equipment_checklist(sdm, new_sdm, st["loai_mba"])
            reason_counts["Đã khóa ghép Hoán đổi 1–1"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": new_sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": new_pct,
                "status_group": "treated", "action_type": "swap_from_overload",
                "action_label": "🔄 Đã khóa ghép Hoán đổi 1–1",
                "partner_code": act["ma_diem_do"], "partner_name": act["ten_dstb"],
                "target_name": f"Đổi 2 chiều với trạm quá tải {act['ten_dstb']} ({act['xt']})",
                "loss_save_kwh": save_kwh, "no_load_kwh_yr": no_old, "outage_window": act.get("outage_window") or outage_win,
                "checklist": chk["warnings"], "metrics": base_metrics,
                "diagnosis": f"Trạm đang vận hành ở mức {st['eff_pct']}% ({st['eff_smax']} kVA), đỉnh toàn lịch sử {st['all_time_smax']} kVA ({st['all_time_pct']}%), tổn thất không tải {no_old:,.0f} kWh/năm.",
                "reason_detail": f"Đã được khóa ghép hoán đổi 1–1 với trạm quá tải {act['ten_dstb']}: nhận máy {new_sdm} kVA về thay máy {sdm} kVA. Sau hoán đổi, tải đỉnh lịch sử đạt {new_pct}% (≤ 75% an toàn).",
                "impact_detail": f"Giải quyết đồng thời quá tải cho {act['ten_dstb']} và giảm tổn thất tại trạm này khoảng {save_kwh:,.0f} kWh/năm (đã gộp trong hiệu quả hoán đổi 2 chiều, không tính trùng).",
            })
            continue

        # 2. Untreated: Data hygiene / missing metering data
        if st["cap_class"] == "data_hygiene":
            reason_counts["Không xử lý — Thiếu dữ liệu đo đếm"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_data_hygiene",
                "action_label": "⚠️ Không xử lý — Thiếu dữ liệu đo đếm",
                "target_name": "Giữ nguyên chờ kiểm tra đo đếm",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Kiểm tra công tơ, biến dòng đo lường và đường truyền thu thập dữ liệu từ xa"],
                "metrics": base_metrics,
                "diagnosis": f"Độ đầy đủ dữ liệu chỉ đạt {comp}% ({days_tot} ngày có dữ liệu), đỉnh ghi nhận {st['eff_smax']} kVA ({st['eff_pct']}%).",
                "reason_detail": f"Dữ liệu đo đếm chưa đạt ngưỡng tin cậy tối thiểu 70% (hiện mới đạt {comp}%), có nguy cơ mất pha hoặc đứt kết nối công tơ. Không đủ cơ sở kỹ thuật để kết luận non tải thực tế.",
                "impact_detail": "Giữ nguyên máy biến áp hiện hữu để tránh rủi ro rút nhầm máy khi phụ tải thực bị che khuất bởi lỗi đo đếm; ưu tiên kiểm tra thiết bị đo.",
            })
            continue

        # 3. Untreated: Excluded / Recently changed / Fake unbalance / Temp switch
        if code in excluded_codes or code in recent_changed or st["cap_class"] in ("fake_unbalance", "temp_switch"):
            if code in excluded_codes:
                lbl, r_txt = "🚫 Không xử lý — Đã loại thủ công", "Trạm đang nằm trong danh sách loại trừ thủ công khỏi phương án tối ưu."
            elif code in recent_changed:
                lbl, r_txt = "🕒 Không xử lý — Mới thay máy gần đây", "Công suất định mức của trạm vừa được thay đổi trong 30 ngày gần nhất; giữ nguyên để theo dõi ổn định phụ tải."
            elif st["cap_class"] == "fake_unbalance":
                lbl, r_txt = "⚖️ Không xử lý — Lệch pha nặng (Cần đảo pha)", f"Tổng tải 3 pha chỉ {st['eff_pct']}% nhưng dòng lệch pha cao (dòng trung tính {st.get('io_pct', 0)}%), có pha mang tải cao cục bộ. Cần đảo pha cân bằng tải trước, không phải hạ cấp máy."
            else:
                lbl, r_txt = "🔀 Không xử lý — Nghi chuyển lưới tạm", "Phụ tải có dấu hiệu mang tải hộ hoặc chuyển lưới bất thường trong ngắn hạn; cần theo dõi thêm trước khi đổi máy."
            reason_counts[lbl] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_special",
                "action_label": lbl, "target_name": "Giữ nguyên công suất hiện hữu",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Theo dõi thêm hoặc xử lý cân bằng pha nếu lệch pha"], "metrics": base_metrics,
                "diagnosis": f"Công suất đỉnh {st['eff_smax']} kVA ({st['eff_pct']}%), đỉnh lịch sử {st['all_time_smax']} kVA ({st['all_time_pct']}%), tổn thất không tải {no_old:,.0f} kWh/năm.",
                "reason_detail": r_txt,
                "impact_detail": "Giữ nguyên công suất định mức hiện tại để đảm bảo an toàn vận hành.",
            })
            continue

        # 4. Pumping / Zero-or-ultra-low seasonal load (<= 5% or 'bơm') — NEVER remove/recover MBA
        if "bơm" in name_low or st["eff_pct"] <= 5.0 or st["all_time_pct"] <= 5.0:
            is_zero = st["all_time_smax"] <= 1.0
            if is_zero:
                reason_counts["Không xử lý — Tải 0% kéo dài (Kiểm tra hiện trường)"] += 1
                items.append({
                    "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                    "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                    "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                    "status_group": "untreated", "action_type": "keep_zero_load",
                    "action_label": "🔍 Không xử lý — Tải 0% kéo dài (Kiểm tra hiện trường)",
                    "target_name": "Giữ nguyên máy; kiểm tra hiện trường hoặc mở cầu dao không tải",
                    "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                    "checklist": ["Kiểm tra hiện trường xem phụ tải chưa đấu nối hay công tơ không ghi nhận", "Mở cầu dao phía cao áp nếu trạm chưa có hộ sử dụng để tránh tổn thất không tải"],
                    "metrics": base_metrics,
                    "diagnosis": f"Máy {sdm} kVA nhưng đỉnh toàn lịch sử chỉ {st['all_time_smax']} kVA ({st['all_time_pct']}%); tổn thất không tải ước tính {no_old:,.0f} kWh/năm.",
                    "reason_detail": f"Phụ tải ghi nhận bằng 0 suốt toàn bộ lịch sử ({st['all_time_smax']} kVA). Không thu hồi máy biến áp khỏi trạm; cần kiểm tra thực tế hiện trường (trạm dự án mới chưa có dân, trạm bơm ngừng vận hành hoặc lỗi đo đếm).",
                    "impact_detail": "Giữ nguyên máy biến áp tại trạm; nếu xác nhận chưa có nhu cầu sử dụng điện thì mở cầu dao cách ly để tránh chạy không tải.",
                })
                continue
            save_kwh = round(no_old * 0.75, 0)
            total_save_kwh += save_kwh
            reason_counts["Cắt không tải mùa vụ / Ngoài giờ bơm"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "treated", "action_type": "seasonal_cutoff",
                "action_label": "🔌 Cắt không tải mùa vụ / Ngoài giờ bơm",
                "target_name": "Giữ nguyên máy; mở cầu dao cách ly khi hết vụ bơm / thấp điểm",
                "loss_save_kwh": save_kwh, "no_load_kwh_yr": no_old, "outage_window": outage_win,
                "checklist": ["Kiểm tra lịch vận hành trạm bơm / hợp đồng mùa vụ", "Mở cầu dao phía cao áp khi ngừng vận hành dài ngày (không tháo dỡ máy)"],
                "metrics": base_metrics,
                "diagnosis": f"Máy {sdm} kVA nhưng đỉnh toàn lịch sử chỉ {st['all_time_smax']} kVA ({st['all_time_pct']}%); riêng tổn thất không tải đã tiêu tốn {no_old:,.0f} kWh/năm.",
                "reason_detail": f"Trạm phụ tải mùa vụ / trạm bơm ({st['eff_pct']}% công suất định mức), thời gian mang tải thực rất ngắn nhưng phải đóng điện không tải quanh năm gây lãng phí {no_old:,.0f} kWh/năm.",
                "impact_detail": f"Giữ nguyên máy tại trạm và mở cầu dao ngoài mùa vụ, tiết kiệm ước tính ~{save_kwh:,.0f} kWh/năm tổn thất không tải.",
            })
            continue

        # 6. Check Resettlement / Rapid-growth new area before downsizing
        if ("tđc" in name_low or "tái định cư" in name_low or "kdc" in name_low) and trend > 25.0 and st["eff_pct"] >= 12.0:
            reason_counts["Không xử lý — TĐC / Tăng tải nhanh"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_growing_tdc",
                "action_label": "🏗️ Không xử lý — Khu Tái định cư / Tăng tải nhanh",
                "target_name": "Giữ nguyên công suất đón phụ tải mới",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Theo dõi tốc độ tăng phụ tải hàng tháng tại khu vực Tái định cư / Khu dân cư mới"],
                "metrics": base_metrics,
                "diagnosis": f"Trạm đang ở mức {st['eff_pct']}% ({st['eff_smax']} kVA) nhưng xu hướng phụ tải tăng +{trend}%.",
                "reason_detail": f"Đây là trạm khu Tái định cư / Khu dân cư mới có tốc độ tăng trưởng phụ tải nhanh (+{trend}%). Nếu hạ cấp ngay sẽ sớm bị quá tải khi các hộ dân tiếp tục đấu nối.",
                "impact_detail": "Giữ nguyên công suất hiện hữu để đón tải ổn định, tránh phải thay máy 2 lần.",
            })
            continue

        # 7. Check Smaller Standard Rating Feasibility
        smaller_ratings = [r for r in ratings if r < sdm]
        if not smaller_ratings:
            reason_counts["Không xử lý — Đã là cấp nhỏ nhất"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_min_rating",
                "action_label": "🔒 Không xử lý — Đã là cấp nhỏ nhất",
                "target_name": f"Cấp chuẩn nhỏ nhất nhóm {ph_type} ({sdm} kVA)",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Duy trì vận hành, kiểm tra khả năng gom tải hạ áp nếu có trạm liền kề"],
                "metrics": base_metrics,
                "diagnosis": f"Trạm dùng máy {sdm} kVA ({ph_type}), tải {st['eff_pct']}%, tổn thất không tải {no_old:,.0f} kWh/năm.",
                "reason_detail": f"Công suất {sdm} kVA đã là bậc công suất chuẩn nhỏ nhất đối với máy {ph_type} trong danh mục thiết bị chuẩn, không có cấp máy nhỏ hơn để hạ.",
                "impact_detail": "Giữ nguyên máy hiện tại hoặc xem xét gom tải 0,4kV sang trạm lân cận nếu có đường dây liên thông.",
            })
            continue

        feasible_cands = [r for r in smaller_ratings if req_kva <= 0.75 * r]
        if not feasible_cands:
            prev_sdm = max(smaller_ratings)
            prev_pct = round((req_kva / prev_sdm) * 100, 1)
            reason_counts["Không xử lý — Đỉnh lịch sử & Dự phòng cao"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_peak_headroom",
                "action_label": "📈 Không xử lý — Đỉnh lịch sử & Dự phòng không cho phép hạ",
                "target_name": f"Hạ xuống {prev_sdm} kVA sẽ mang tải {prev_pct}% (> 75%)",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Giữ nguyên máy hiện hữu để đảm bảo dự phòng đỉnh lịch sử và tăng trưởng"],
                "metrics": base_metrics,
                "diagnosis": f"Kỳ này mang tải {st['eff_pct']}% ({st['eff_smax']} kVA), nhưng Đỉnh toàn lịch sử = {st['all_time_smax']} kVA ({st['all_time_pct']}%).",
                "reason_detail": f"Tính cả dự phòng tăng tải (+{growth_pct:.0f}%): Công suất yêu cầu = {st['all_time_smax']} × {g_mult:.2f} = {req_kva} kVA. Nếu hạ xuống cấp kế dưới gần nhất là {prev_sdm} kVA thì mức tải sẽ vọt lên {prev_pct}%, vượt ngưỡng an toàn cho phép 75%.",
                "impact_detail": "Không hạ cấp để đảm bảo an toàn cung cấp điện khi phụ tải đạt đỉnh lịch sử.",
            })
            continue

        # Best feasible smaller rating -> verify net energy loss savings
        best_cand = None
        for r in sorted(feasible_cands):
            no_new, load_new, tot_new = _calc_annual_loss_kwh(r, st["k_rms"] * (sdm / r))
            net_save = round(tot_old - tot_new, 0)
            if best_cand is None or net_save > best_cand[3]:
                best_cand = (r, no_new, load_new, net_save)
        cand_sdm, no_new, load_new, net_save = best_cand

        if net_save <= 0:
            reason_counts["Không xử lý — Hạ cấp không giảm tổn thất"] += 1
            no_diff = round(no_old - no_new, 0)
            load_diff = round(load_new - load_old, 0)
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": st["eff_pct"],
                "status_group": "untreated", "action_type": "keep_no_loss_gain",
                "action_label": "⚖️ Không xử lý — Hạ cấp không giảm tổn thất",
                "target_name": f"Nếu hạ xuống {cand_sdm} kVA sẽ chênh {net_save:,.0f} kWh/năm",
                "loss_save_kwh": 0.0, "no_load_kwh_yr": no_old, "outage_window": "Không cắt điện",
                "checklist": ["Giữ nguyên máy hiện tại vì tổng tổn thất đang tối ưu hơn phương án hạ cấp"],
                "metrics": base_metrics,
                "diagnosis": f"Tổn thất hiện tại gồm không tải {no_old:,.0f} kWh/năm và có tải {load_old:,.0f} kWh/năm (tổng {tot_old:,.0f} kWh/năm).",
                "reason_detail": f"Nếu hạ từ {sdm} xuống {cand_sdm} kVA, tổn thất không tải giảm được {no_diff:,.0f} kWh/năm nhưng tổn thất có tải lại tăng thêm {load_diff:,.0f} kWh/năm (do hệ số mang tải tăng bình phương), làm tổng tổn thất ròng tăng {abs(net_save):,.0f} kWh/năm.",
                "impact_detail": "Giữ nguyên công suất hiện hữu là tối ưu nhất về mặt tổn thất điện năng.",
            })
            continue

        # Collect Downsize Candidate for Closed-Loop Warehouse + Chain Resolution
        new_pct = round((req_kva / cand_sdm) * 100, 1)
        chk = _equipment_checklist(sdm, cand_sdm, st["loai_mba"])
        downsize_cands.append({
            "st": st, "code": code, "sdm": sdm, "ph_type": ph_type,
            "cand_sdm": cand_sdm, "new_pct": new_pct, "net_save": net_save,
            "no_old": no_old, "no_new": no_new, "req_kva": req_kva,
            "outage_win": outage_win, "chk": chk, "base_metrics": base_metrics,
        })

    # Closed-Loop Pass: resolve feasible downsizes using real remaining Kho + chained releases
    downsize_cands.sort(key=lambda c: (-c["net_save"], -c["sdm"]))
    resolved_downsize_codes = set()
    changed = True
    while changed:
        changed = False
        for c in downsize_cands:
            if c["code"] in resolved_downsize_codes:
                continue
            k_need = (c["cand_sdm"], c["ph_type"])
            if spare_counts.get(k_need, 0) > 0:
                spare_counts[k_need] -= 1
                spare_counts[(c["sdm"], c["ph_type"])] += 1
                resolved_downsize_codes.add(c["code"])
                changed = True

    for c in downsize_cands:
        st, code, sdm, ph_type = c["st"], c["code"], c["sdm"], c["ph_type"]
        cand_sdm, new_pct, net_save = c["cand_sdm"], c["new_pct"], c["net_save"]
        no_old, no_new, req_kva = c["no_old"], c["no_new"], c["req_kva"]
        is_feasible_now = code in resolved_downsize_codes
        if is_feasible_now:
            total_save_kwh += net_save
            recovered_sizes[f"{int(sdm) if sdm.is_integer() else sdm} kVA ({ph_type})"] += 1
            reason_counts["📉 Hạ cấp khả thi ngay (Có nguồn Kho/Tuần hoàn)"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": cand_sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": new_pct,
                "status_group": "treated", "action_type": "downsize",
                "action_label": "📉 Hạ cấp khả thi ngay (Có nguồn Kho/Tuần hoàn)",
                "target_name": f"Lấy máy {cand_sdm} kVA từ Kho / Tuần hoàn (nhả máy {sdm} kVA)",
                "loss_save_kwh": net_save, "no_load_kwh_yr": no_old, "outage_window": c["outage_win"],
                "checklist": c["chk"]["warnings"], "metrics": c["base_metrics"],
                "diagnosis": f"Máy {sdm} kVA chỉ mang tải {st['eff_pct']}% ({st['eff_smax']} kVA), đỉnh toàn lịch sử {st['all_time_smax']} kVA ({st['all_time_pct']}%), tổn thất không tải {no_old:,.0f} kWh/năm.",
                "reason_detail": f"Công suất yêu cầu (đỉnh lịch sử + dự phòng {growth_pct:.0f}%) = {req_kva} kVA. Hiện có sẵn máy {cand_sdm} kVA trong Kho hoặc từ chuỗi tuần hoàn trên lưới; đổi sang {cand_sdm} kVA cho tải dự kiến {new_pct}% (≤ 75%), giảm tổn thất không tải từ {no_old:,.0f} xuống {no_new:,.0f} kWh/năm.",
                "impact_detail": f"Thực hiện được ngay (không mua máy mới), tiết kiệm ròng {net_save:,.0f} kWh/năm và giải phóng 1 máy {sdm} kVA vào quỹ hoán đổi.",
            })
        else:
            potential_save_kwh += net_save
            reason_counts["♻️ Quỹ dự trữ hoán đổi (Chờ máy nhỏ)"] += 1
            items.append({
                "ma_diem_do": code, "ten_dstb": st["ten_dstb"], "xt": st["xt"], "he_thong": st["he_thong"],
                "loai_mba": st["loai_mba"], "old_sdm": sdm, "new_sdm": cand_sdm,
                "cur_pct": st["eff_pct"], "all_time_pct": st["all_time_pct"], "new_pct": new_pct,
                "status_group": "ready_pool", "action_type": "ready_pool",
                "action_label": "♻️ Quỹ dự trữ hoán đổi (Chờ máy nhỏ)",
                "target_name": f"Sẵn sàng đổi lấy máy {cand_sdm} kVA khi có ca đầy tải / nhập Kho",
                "loss_save_kwh": net_save, "no_load_kwh_yr": no_old, "outage_window": c["outage_win"],
                "checklist": c["chk"]["warnings"], "metrics": c["base_metrics"],
                "diagnosis": f"Máy {sdm} kVA chỉ mang tải {st['eff_pct']}% ({st['eff_smax']} kVA), đỉnh toàn lịch sử {st['all_time_smax']} kVA ({st['all_time_pct']}%), tổn thất không tải {no_old:,.0f} kWh/năm.",
                "reason_detail": f"Về mặt kỹ thuật có thể hạ xuống {cand_sdm} kVA (tải dự kiến {new_pct}% ≤ 75%, tiết kiệm tiềm năng {net_save:,.0f} kWh/năm). Tuy nhiên Kho dự phòng và vòng tuần hoàn hiện không còn máy {cand_sdm} kVA rảnh để đổi ngay.",
                "impact_detail": f"Đưa vào Quỹ dự trữ hoán đổi: ưu tiên ghép ngay khi phát sinh trạm mang tải cao đang dùng {cand_sdm} kVA hoặc khi Kho bổ sung máy {cand_sdm} kVA.",
            })

    # Build Grid-Wide Closed-Loop MBA Rating Balance
    grid_cnt: Dict[Tuple[str, float], int] = defaultdict(int)
    for x in enriched:
        if (x.get("sdm") or 0) > 0:
            ph_x = "1 pha" if x.get("loai_mba") == "1 pha" else "3 pha"
            grid_cnt[(ph_x, float(x["sdm"]))] += 1
    spare_init: Dict[Tuple[str, float], int] = defaultdict(int)
    for sp in spare_list:
        spare_init[(sp["phase_type"], float(sp["sdm"]))] += int(sp["qty"] or 0)
    ov_in: Dict[Tuple[str, float], int] = defaultdict(int)
    ov_out: Dict[Tuple[str, float], int] = defaultdict(int)
    for a in active_actions:
        ph_a = "1 pha" if a.get("loai_mba") == "1 pha" else "3 pha"
        if a.get("new_sdm") and a.get("old_sdm") and float(a["new_sdm"]) != float(a["old_sdm"]):
            ov_in[(ph_a, float(a["new_sdm"]))] += 1
            ov_out[(ph_a, float(a["old_sdm"]))] += 1
    ul_feas_in: Dict[Tuple[str, float], int] = defaultdict(int)
    ul_feas_out: Dict[Tuple[str, float], int] = defaultdict(int)
    ul_pot_in: Dict[Tuple[str, float], int] = defaultdict(int)
    ul_pot_out: Dict[Tuple[str, float], int] = defaultdict(int)
    for u in items:
        ph_u = "1 pha" if u.get("loai_mba") == "1 pha" else "3 pha"
        if u["action_type"] == "downsize":
            ul_feas_in[(ph_u, float(u["new_sdm"]))] += 1
            ul_feas_out[(ph_u, float(u["old_sdm"]))] += 1
        elif u["action_type"] == "ready_pool":
            ul_pot_in[(ph_u, float(u["new_sdm"]))] += 1
            ul_pot_out[(ph_u, float(u["old_sdm"]))] += 1

    all_bal_keys = sorted(
        set(grid_cnt) | set(spare_init) | set(ov_in) | set(ov_out) | set(ul_feas_in) | set(ul_feas_out) | set(ul_pot_in) | set(ul_pot_out),
        key=lambda k: (0 if k[0] == "3 pha" else 1, k[1]),
    )
    grid_balance = []
    for ph_k, sdm_k in all_bal_keys:
        g_n = grid_cnt[(ph_k, sdm_k)]
        sp_n = spare_init[(ph_k, sdm_k)]
        oi, oo = ov_in[(ph_k, sdm_k)], ov_out[(ph_k, sdm_k)]
        ufi, ufo = ul_feas_in[(ph_k, sdm_k)], ul_feas_out[(ph_k, sdm_k)]
        upi, upo = ul_pot_in[(ph_k, sdm_k)], ul_pot_out[(ph_k, sdm_k)]
        if g_n == 0 and sp_n == 0 and oi == 0 and ufi == 0 and upi == 0:
            continue
        net_now = sp_n + oo + ufo - oi - ufi
        net_all = net_now + upo - upi
        grid_balance.append({
            "phase_type": ph_k, "sdm": sdm_k, "grid_count": g_n, "spare_qty": sp_n,
            "ov_in": oi, "ov_out": oo, "ul_feas_in": ufi, "ul_feas_out": ufo,
            "ul_pot_in": upi, "ul_pot_out": upo, "net_now": net_now, "net_all": net_all,
        })

    for u in items:
        u["rem_status"] = (by_code.get(u["ma_diem_do"]) or {}).get("rem_overall_status") or "none"

    treated_n = sum(1 for x in items if x["status_group"] == "treated")
    ready_n = sum(1 for x in items if x["status_group"] == "ready_pool")
    untreated_n = sum(1 for x in items if x["status_group"] == "untreated")
    return {
        "summary": {
            "total": len(items),
            "treated": treated_n,
            "ready_pool": ready_n,
            "untreated": untreated_n,
            "total_no_load_waste_kwh": round(total_no_load_waste_kwh, 0),
            "total_save_kwh": round(total_save_kwh, 0),
            "swap_save_kwh": round(swap_save_kwh, 0),
            "potential_save_kwh": round(potential_save_kwh, 0),
            "reason_counts": dict(reason_counts),
            "recovered_sizes": dict(recovered_sizes),
        },
        "grid_balance": grid_balance,
        "items": items,
    }


def compute_capacity_plan(
    start_date: str,
    end_date: str,
    scope: str = "period",
    scenario: str = "roi",
    growth_pct: float = 15.0,
    underload_max_pct: float = 35.0,
    excluded_codes: Optional[List[str]] = None,
    loss_price_vnd: float = DEFAULT_LOSS_PRICE_VND,
) -> Dict[str, Any]:
    """Compute deep MBA load diagnostics, Pareto scenarios & optimal swap/transfer/upgrade plan."""
    excl_tup = tuple(sorted(excluded_codes or []))
    ck = ("cap", start_date, end_date, scope, scenario, round(growth_pct, 2), round(underload_max_pct, 2), excl_tup, round(loss_price_vnd, 1), _warehouse_cache_sig())
    if ck in _CAP_MEM_CACHE:
        return _CAP_MEM_CACHE[ck]

    eff_start, eff_end = start_date, end_date
    conn = get_conn()
    if scope == "all_time":
        rng = conn.execute("SELECT MIN(stat_date) mn, MAX(stat_date) mx FROM tba_daily_stats").fetchone()
        if rng and rng["mn"] and rng["mx"]:
            eff_start, eff_end = rng["mn"], rng["mx"]
    wh = query_period_analytics(eff_start, eff_end, view_mode="active")
    items = wh.get("items") or []
    meta_map = {it["ma_diem_do"]: (it.get("sdm"), it.get("loai_mba") or "3 pha") for it in items}
    daily_map = _load_daily_rows_map(conn, eff_start, eff_end)
    all_time_map = _load_all_time_peaks(conn, meta_map)
    recent_changed = _load_recent_sdm_changed_codes(conn, 30)
    adj_rows = _load_adjacency_pairs(conn)
    spare_list = _load_spare_mba(conn)
    conn.close()

    f_res = query_feeder_period(eff_start, eff_end)
    feeder_map = {f["xt"]: f for f in (f_res.get("items") or []) if f.get("xt")}
    adj_set = {(r["ma_diem_do_a"], r["ma_diem_do_b"]) for r in adj_rows}
    excl = set(excluded_codes or [])

    tier_counts = {"ge100": 0, "80_99": 0, "45_79": 0, "25_44": 0, "lt25": 0}
    class_counts: Dict[str, int] = defaultdict(int)
    enriched: List[Dict[str, Any]] = []
    customer_alerts: List[Dict[str, Any]] = []
    feeder_bal: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"xt": "", "count": 0, "sum_sdm": 0.0, "sum_smax": 0.0, "underload_cnt": 0, "high_cnt": 0})

    for it in items:
        code = it["ma_diem_do"]
        sdm = it.get("sdm")
        tai_san = it.get("tai_san") or ""
        at_raw = all_time_map.get(code, {"all_time_smax": it.get("s_max") or 0.0, "all_time_ts": it.get("time_s_max") or ""})
        at_smax_db = float(at_raw.get("all_time_smax") or 0.0)
        it_smax = float(it.get("s_max") or 0.0)
        at_smax = round(max(at_smax_db, it_smax), 1)
        at_ts = (at_raw.get("all_time_ts") or "") if at_smax_db >= it_smax else (it.get("time_s_max") or at_raw.get("all_time_ts") or "")
        at = {
            "all_time_smax": at_smax,
            "all_time_pct": round((at_smax / sdm) * 100.0, 1) if (sdm and sdm > 0) else 0.0,
            "all_time_ts": at_ts,
        }
        eff_smax = at["all_time_smax"] if scope == "all_time" else it_smax
        eff_ts = at["all_time_ts"] if scope == "all_time" else (it.get("time_s_max") or "")
        eff_pct = round((eff_smax / sdm) * 100.0, 1) if (sdm and sdm > 0) else 0.0
        prof = _calc_thermal_and_profile(daily_map.get(code, []), sdm, it.get("loai_mba") or "3 pha")

        # Customer / Source stations separated
        if tai_san != "Ngành điện":
            if tai_san == "Khách hàng" and eff_pct >= 80.0:
                customer_alerts.append({
                    "ma_diem_do": code, "ten_dstb": it.get("ten_dstb"), "xt": it.get("xt"),
                    "sdm": sdm, "eff_smax": eff_smax, "eff_pct": eff_pct, "cosphi": it.get("cosphi"),
                })
            continue

        # Load Tier Pyramid
        if eff_pct >= 100.0:
            tier_counts["ge100"] += 1
        elif eff_pct >= 80.0:
            tier_counts["80_99"] += 1
        elif eff_pct >= 45.0:
            tier_counts["45_79"] += 1
        elif eff_pct >= 25.0:
            tier_counts["25_44"] += 1
        else:
            tier_counts["lt25"] += 1

        # 7-Branch Classification
        p_at = it.get("p_at_smax") or it.get("p_max") or 0.0
        s_after_cspk_pct = ((p_at / 0.95) / sdm * 100.0) if (sdm and p_at > 0) else eff_pct
        comp_pct = it.get("completeness_pct") if it.get("completeness_pct") is not None else 100.0
        d_full = it.get("days_full_load") or 0
        d_tot = max(1, it.get("days_total") or 1)
        freq_full = (d_full / d_tot) * 100.0
        if not sdm or sdm <= 0 or comp_pct < 70.0:
            cap_class, cap_label = "data_hygiene", "⚠️ Thiếu dữ liệu / Chưa đủ công suất"
        elif eff_pct >= 80.0 and prof["p50_pct"] > 5.0 and (eff_pct / prof["p50_pct"]) >= 1.8 and d_full <= 2:
            cap_class, cap_label = "temp_switch", "🔀 Nghi mang tải hộ / Chuyển lưới tạm"
        elif it.get("single_phase_overload") and (eff_pct < 80.0 or (eff_pct < 92.0 and d_full <= 4)):
            cap_class, cap_label = "fake_unbalance", "⚖️ Đảo pha trước (Lệch pha nặng / Ít ngày ≥80%)"
        elif eff_pct >= 80.0 and (it.get("cosphi") or 1.0) < 0.89 and s_after_cspk_pct < 78.0:
            cap_class, cap_label = "fake_cspk", f"🔋 Quá tải giả do Thiếu bù (Sau bù còn {round(s_after_cspk_pct,1)}%)"
        elif eff_pct >= 80.0 and (d_full >= 5 or eff_pct >= 95.0 or prof["p95_pct"] >= 82.0):
            cap_class, cap_label = "need_capacity", "🔥 Quá tải thực / Lặp nhiều ngày — Cần xử lý công suất"
        elif eff_pct >= 80.0:
            cap_class, cap_label = "peak_short", "👀 Mới chớm 1–4 ngày ≥80% — Theo dõi (Dài hạn)"
        elif eff_pct <= underload_max_pct and (
            eff_pct <= 20.0
            or (it.get("trend_smax_pct") or 0) <= 15.0
            or (eff_pct * (1.0 + max(0.0, it.get("trend_smax_pct") or 0.0) / 100.0)) <= (underload_max_pct + 20.0)
        ):
            cap_class, cap_label = "underload_candidate", "♻️ Non tải bền vững (Nguồn hoán đổi)"
        else:
            cap_class, cap_label = "normal", "✅ Vận hành Tối ưu"

        class_counts[cap_class] += 1
        risk_sc = min(100, round(
            0.30 * min(100.0, eff_pct)
            + 0.25 * min(100.0, prof["p95_pct"])
            + 0.30 * min(100.0, freq_full * 1.2)
            + 0.15 * min(100.0, max(0.0, (it.get("trend_smax_pct") or 0.0) * 2.0))
        ))
        no_load_kwh, _, tot_loss_kwh = _calc_annual_loss_kwh(sdm, prof["k_rms"])
        idle_waste_m = round(no_load_kwh * loss_price_vnd / 1e6, 2) if eff_pct <= underload_max_pct else 0.0

        row_e = {
            **it, **prof,
            "ten_dstb": _full_tba_name(it, with_xt=False),
            "all_time_smax": at["all_time_smax"], "all_time_pct": at["all_time_pct"], "all_time_ts": at["all_time_ts"],
            "eff_smax": round(eff_smax, 1), "eff_pct": eff_pct, "eff_ts": eff_ts,
            "cap_class": cap_class, "cap_label": cap_label, "cap_risk_score": risk_sc,
            "no_load_kwh_yr": no_load_kwh, "total_loss_kwh_yr": tot_loss_kwh, "idle_waste_m": idle_waste_m,
            "excluded": code in excl,
        }
        enriched.append(row_e)

        xt = it.get("xt") or "Chưa gán XT"
        fb = feeder_bal[xt]
        fb["xt"] = xt
        fb["count"] += 1
        fb["sum_sdm"] += sdm or 0.0
        fb["sum_smax"] += eff_smax
        if sdm and sdm > 0 and eff_pct <= underload_max_pct:
            fb["underload_cnt"] += 1
        if eff_pct >= 80.0:
            fb["high_cnt"] += 1

    pareto = {
        sc: _build_scenario_plan(enriched, feeder_map, adj_set, spare_list, recent_changed, sc, growth_pct, underload_max_pct, excl, loss_price_vnd)
        for sc in ("zero_capex", "roi", "long_term")
    }
    active_plan = pareto.get(scenario) or pareto["roi"]
    underload_plan = _build_underload_plan(
        enriched, active_plan["actions"], adj_set, spare_list, recent_changed, excl, growth_pct, underload_max_pct
    )

    top_idle = sorted(
        [x for x in enriched if x["cap_class"] == "underload_candidate"],
        key=lambda z: -z["no_load_kwh_yr"],
    )[:25]
    ov_by_xt: Dict[str, int] = defaultdict(int)
    for a in active_plan["actions"]:
        if a.get("xt"):
            ov_by_xt[a["xt"]] += 1
    ul_ready_by_xt: Dict[str, int] = defaultdict(int)
    ul_swap_by_xt: Dict[str, int] = defaultdict(int)
    for u in underload_plan["items"]:
        xt_u = u.get("xt") or "Chưa gán XT"
        if u["status_group"] == "ready_pool":
            ul_ready_by_xt[xt_u] += 1
        elif u["action_type"] == "swap_from_overload":
            ul_swap_by_xt[xt_u] += 1

    feeder_balance = sorted(
        [{
            **v,
            "sum_sdm": round(v["sum_sdm"], 0),
            "sum_smax": round(v["sum_smax"], 1),
            "load_pct": round((v["sum_smax"] / v["sum_sdm"]) * 100, 1) if v["sum_sdm"] else 0.0,
            "swapped_cnt": ov_by_xt.get(v["xt"], 0) + ul_swap_by_xt.get(v["xt"], 0),
            "ready_pool_cnt": ul_ready_by_xt.get(v["xt"], 0),
            "feeder_role": (
                "📥 Tuyến căng tải (Cần nhận máy)" if v["high_cnt"] > v["underload_cnt"] and v["high_cnt"] > 0
                else ("📤 Tuyến dư công suất (Xuất nguồn)" if v["underload_cnt"] >= 3 and v["high_cnt"] == 0 else "⚖️ Cân bằng")
            ),
        } for v in feeder_bal.values()],
        key=lambda z: -z["load_pct"],
    )

    res = {
        "start_date": start_date, "end_date": end_date, "scope": scope, "scenario": scenario,
        "growth_pct": growth_pct, "underload_max_pct": underload_max_pct,
        "total_nd": len(enriched),
        "tier_counts": tier_counts,
        "class_counts": dict(class_counts),
        "pareto": {k: v["summary"] for k, v in pareto.items()},
        "actions": active_plan["actions"],
        "underload_plan": underload_plan,
        "top_idle": top_idle,
        "soft_fixes": [x for x in enriched if x["cap_class"] in ("fake_unbalance", "fake_cspk", "temp_switch")],
        "customer_alerts": customer_alerts,
        "feeder_balance": feeder_balance,
        "spare_mba": spare_list,
        "adjacency": adj_rows,
        "stations": [{"ma_diem_do": x["ma_diem_do"], "ten_dstb": x["ten_dstb"], "xt": x["xt"], "sdm": x["sdm"], "loai_mba": x["loai_mba"], "eff_pct": x["eff_pct"], "eff_smax": x["eff_smax"], "all_time_smax": x["all_time_smax"], "all_time_pct": x["all_time_pct"], "cap_class": x["cap_class"], "cap_label": x["cap_label"], "cap_risk_score": x["cap_risk_score"], "faa": x["faa"], "p95_pct": x["p95_pct"], "k_rms": x["k_rms"], "step_change": x["step_change"], "he_thong": x["he_thong"]} for x in enriched],
    }
    if len(_CAP_MEM_CACHE) > 24:
        _CAP_MEM_CACHE.clear()
    _CAP_MEM_CACHE[ck] = res
    return res


def simulate_manual_swap(
    start_date: str,
    end_date: str,
    code_a: str,
    code_b: Optional[str] = None,
    new_sdm_a: Optional[float] = None,
    growth_pct: float = 15.0,
    loss_price_vnd: float = DEFAULT_LOSS_PRICE_VND,
    scope: str = "period",
) -> Dict[str, Any]:
    """Manual Sandbox: simulate swapping A <-> B or upgrading A to new_sdm_a."""
    plan = compute_capacity_plan(start_date, end_date, scope=scope, growth_pct=growth_pct, loss_price_vnd=loss_price_vnd)
    st_map = {s["ma_diem_do"]: s for s in plan["stations"]}
    a = st_map.get(code_a)
    if not a:
        raise ValueError(f"Không tìm thấy trạm {code_a}")
    g_mult = 1.0 + max(0.0, growth_pct) / 100.0
    if code_b:
        b = st_map.get(code_b)
        if not b:
            raise ValueError(f"Không tìm thấy trạm {code_b}")
        if (a["loai_mba"] == "1 pha") != (b["loai_mba"] == "1 pha"):
            raise ValueError("Không thể hoán đổi MBA 1 pha với 3 pha!")
        a_new_pct = round(((a["eff_smax"] * g_mult) / b["sdm"]) * 100, 1) if b["sdm"] else 0.0
        b_new_pct = round(((b["all_time_smax"] / a["sdm"]) * 100), 1) if a["sdm"] else 0.0
        chk_a = _equipment_checklist(a["sdm"], b["sdm"], a["loai_mba"])
        chk_b = _equipment_checklist(b["sdm"], a["sdm"], b["loai_mba"])
        ka = a.get("k_rms") or 0.35
        kb = b.get("k_rms") or 0.35
        _, _, la_old = _calc_annual_loss_kwh(a["sdm"], ka)
        _, _, la_new = _calc_annual_loss_kwh(b["sdm"], ka * ((a["sdm"] or b["sdm"]) / (b["sdm"] or 1)))
        _, _, lb_old = _calc_annual_loss_kwh(b["sdm"], kb)
        _, _, lb_new = _calc_annual_loss_kwh(a["sdm"], kb * ((b["sdm"] or a["sdm"]) / (a["sdm"] or 1)))
        l_save = round((la_old - la_new) + (lb_old - lb_new), 0)
        return {
            "mode": "swap", "feasible": a_new_pct <= 78.0 and b_new_pct <= 78.0, "loss_save_kwh": l_save,
            "a": {**a, "new_sdm": b["sdm"], "new_pct": a_new_pct, "checklist": chk_a["warnings"]},
            "b": {**b, "new_sdm": a["sdm"], "new_pct": b_new_pct, "checklist": chk_b["warnings"]},
        }
    target_sdm = new_sdm_a or _next_std_sdm(a["eff_smax"] * g_mult, a["loai_mba"], 0.72)
    a_new_pct = round(((a["eff_smax"] * g_mult) / target_sdm) * 100, 1)
    chk_a = _equipment_checklist(a["sdm"], target_sdm, a["loai_mba"])
    ka = a.get("k_rms") or 0.35
    _, _, la_old = _calc_annual_loss_kwh(a["sdm"], ka)
    _, _, la_new = _calc_annual_loss_kwh(target_sdm, ka * ((a["sdm"] or target_sdm) / (target_sdm or 1)))
    return {
        "mode": "upgrade", "feasible": a_new_pct <= 78.0, "loss_save_kwh": round(la_old - la_new, 0),
        "a": {**a, "new_sdm": target_sdm, "new_pct": a_new_pct, "checklist": chk_a["warnings"]},
    }


def export_capacity_plan_excel(
    start_date: str,
    end_date: str,
    scope: str = "period",
    scenario: str = "roi",
    growth_pct: float = 15.0,
    underload_max_pct: float = 35.0,
    excluded_codes: Optional[List[str]] = None,
) -> bytes:
    """Export 5-sheet Excel workbook for Capacity Optimization Plan."""
    data = compute_capacity_plan(start_date, end_date, scope, scenario, growth_pct, underload_max_pct, excluded_codes)
    wb = openpyxl.Workbook()
    hdr_fill = PatternFill("solid", fgColor="164397")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)

    ws1 = wb.active
    ws1.title = "Tong_hop_Phuong_an"
    h1 = ["STT", "Phương án", "Mã Điểm đo", "Tên Trạm biến áp", "Xuất tuyến", "Công suất cũ (kVA)", "Công suất mới (kVA)", "% Tải hiện tại", "% Tải dự kiến", "Trạm đối ứng / Kho", "% Tải trạm đối ứng sau đổi", "Nguồn máy", "Giảm tổn thất (kWh/năm)", "Khung giờ cắt điện tối ưu", "Lý do & Hiện trạng", "Phương pháp Tính & Đối chiếu", "Hiệu quả Chống quá tải & Giảm tổn thất", "Lưu ý vật tư & thiết bị"]
    ws1.append(h1)
    for idx, c in enumerate(ws1[1], 1):
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for idx, a in enumerate(data["actions"], 1):
        an = a.get("analysis") or {}
        src_lbl = "Cấp máy mới" if a["type"] == "upgrade" else ("Máy kho dự phòng" if a["type"] == "spare_mba" else "Tận dụng trên lưới")
        ws1.append([
            idx, a["type_label"], a["ma_diem_do"], a["ten_dstb"], a["xt"], a["old_sdm"], a["new_sdm"],
            a["cur_pct"], a["new_pct"], a["partner_name"], a["partner_new_pct"], src_lbl,
            a["loss_save_kwh"], a["outage_window"], an.get("reason", ""), an.get("method", ""), an.get("impact", ""),
            "; ".join(a.get("checklist") or []),
        ])

    ws2 = wb.create_sheet("Phan_tich_Mang_tai")
    h2 = ["Mã Điểm đo", "Tên Trạm biến áp", "Xuất tuyến", "Loại máy", "Công suất (kVA)", "Công suất đỉnh hiệu dụng (kVA)", "% Tải", "Ngưỡng tải 95% số ngày (%)", "Đỉnh lịch sử %", "Lão hóa nhiệt", "Điểm ưu tiên", "Phân loại kỹ thuật"]
    ws2.append(h2)
    for c in ws2[1]:
        c.fill = hdr_fill
        c.font = hdr_font
    for s in sorted(data["stations"], key=lambda x: -x["cap_risk_score"]):
        ws2.append([s["ma_diem_do"], s["ten_dstb"], s["xt"], s["loai_mba"], s["sdm"], s["eff_smax"], s["eff_pct"], s["p95_pct"], s["all_time_pct"], s["faa"], s["cap_risk_score"], s["cap_label"]])

    ws3 = wb.create_sheet("Phuong_an_Du_phong")
    h3 = ["Mã Điểm đo", "Tên Trạm biến áp", "Công suất cũ (kVA)", "Thứ tự phương án", "Loại phương án", "Trạm đối ứng / Kho / Máy mới", "Công suất mới (kVA)", "% Tải hiện tại", "% Tải dự kiến", "% Tải đối ứng sau đổi", "Nguồn máy", "Giảm tổn thất (kWh/năm)", "Khung giờ cắt điện tối ưu", "Lý do & Hiện trạng", "Phương pháp Tính & Đối chiếu", "Hiệu quả Chống quá tải & Giảm tổn thất", "Lưu ý vật tư & thiết bị"]
    ws3.append(h3)
    for c in ws3[1]:
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for a in data["actions"]:
        for alt_i, alt in enumerate(a.get("alternatives") or [], 2):
            aan = alt.get("analysis") or {}
            alt_src = "Cấp máy mới" if (alt.get("capex_m") or 0) > 0 else "Tận dụng trên lưới"
            ws3.append([
                a["ma_diem_do"], a["ten_dstb"], a["old_sdm"], f"Phương án #{alt_i}", alt.get("kind", ""),
                alt.get("target_name", ""), alt.get("new_sdm"), a["cur_pct"], alt.get("new_pct"),
                alt.get("partner_new_pct"), alt_src, alt.get("loss_save_kwh", 0), alt.get("outage_window", ""),
                aan.get("reason", ""), aan.get("method", ""), aan.get("impact", ""),
                "; ".join(alt.get("checklist") or []),
            ])

    ws4 = wb.create_sheet("Toi_uu_Non_tai")
    h4 = ["STT", "Nhóm kết luận", "Phương án / Trạng thái", "Mã Điểm đo", "Tên Trạm biến áp", "Xuất tuyến", "Loại máy", "Công suất cũ (kVA)", "Công suất sau xử lý (kVA)", "% Tải kỳ này", "% Đỉnh lịch sử", "% Tải sau xử lý", "Tổn thất không tải/năm (kWh)", "Giảm tổn thất (kWh/năm)", "Đích xử lý / Giải pháp", "Chẩn đoán hiện trạng", "Nguyên nhân & Tính toán chi tiết", "Hiệu quả / Kết luận", "Khung giờ cắt điện", "Ghi chú thiết bị"]
    ws4.append(h4)
    for c in ws4[1]:
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for idx, u in enumerate((data.get("underload_plan") or {}).get("items") or [], 1):
        grp = "Có phương án xử lý" if u["status_group"] == "treated" else "Không xử lý (Giữ nguyên)"
        ws4.append([
            idx, grp, u["action_label"], u["ma_diem_do"], u["ten_dstb"], u["xt"], u["loai_mba"],
            u["old_sdm"], u["new_sdm"], u["cur_pct"], u["all_time_pct"], u["new_pct"],
            u["no_load_kwh_yr"], u["loss_save_kwh"], u["target_name"],
            u["diagnosis"], u["reason_detail"], u["impact_detail"], u["outage_window"],
            "; ".join(u.get("checklist") or []),
        ])

    ws5 = wb.create_sheet("Can_doi_Toan_luoi")
    h5 = ["Loại máy", "Cấp công suất (kVA)", "Số máy trên lưới", "Kho dự phòng hiện có", "Quá tải lấy vào", "Quá tải nhả ra", "Hạ cấp khả thi lấy vào", "Hạ cấp khả thi nhả ra", "Quỹ dự trữ cần", "Quỹ dự trữ nhả", "Cân đối sau PA khả thi", "Cân đối nếu hạ hết"]
    ws5.append(h5)
    for c in ws5[1]:
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    for b in (data.get("underload_plan") or {}).get("grid_balance") or []:
        ws5.append([
            b["phase_type"], b["sdm"], b["grid_count"], b["spare_qty"],
            b["ov_in"], b["ov_out"], b["ul_feas_in"], b["ul_feas_out"],
            b["ul_pot_in"], b["ul_pot_out"], b["net_now"], b["net_all"],
        ])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
