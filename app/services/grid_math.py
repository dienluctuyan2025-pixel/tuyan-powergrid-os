import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn

# 3 Solar Rooftop (ĐMT) meters feeding into 478/TAN (from sheet 'ĐMT 478_TAN')
DMT_478_TAN_CODES = ("PC08EE0562797001", "PC08EE0562798001", "PC08EE0562799001")


def to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, dict):
        val = val.get("parsedValue") if val.get("parsedValue") is not None else val.get("source")
    try:
        v = float(val)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except (ValueError, TypeError):
        return None


_f = to_float


def parse_ts(val: Any) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


_parse_ts = parse_ts


def calc_i0_strict(ia: float, ib: float, ic: float) -> Tuple[float, float]:
    """Compute Io and Io% requiring all 3 phase currents strictly > 0 (legacy compatible)."""
    if ia <= 0 or ib <= 0 or ic <= 0:
        return 0.0, 0.0
    return calc_i0_3ph(ia, ib, ic)


_calc_i0 = calc_i0_strict


def calc_i0_3ph(ia: float, ib: float, ic: float) -> Tuple[float, float]:
    """Compute vector neutral current Io and Io% = (Io / Itb) * 100 for 3-phase (allows 0A phase loss)."""
    if ia < 0 or ib < 0 or ic < 0:
        return 0.0, 0.0
    itb = (ia + ib + ic) / 3.0
    if itb <= 0:
        return 0.0, 0.0
    inner = max(0.0, ia * ia + ib * ib + ic * ic - ia * ib - ia * ic - ib * ic)
    i0 = math.sqrt(inner)
    return round(i0, 2), round((i0 / itb) * 100.0, 2)


def classify_mcb(io_pct: float) -> str:
    if io_pct <= 5.0:
        return "cân bằng pha"
    if io_pct <= 15.0:
        return "có dấu hiệu mất cân bằng pha"
    if io_pct <= 30.0:
        return "mất cân bằng pha"
    return "mất cân bằng pha lớn"


_classify_mcb = classify_mcb


def est_day_s(r: Dict[str, Any], sdm: Optional[float] = None, loai_mba: str = "3 pha") -> float:
    """Return daily peak apparent power (kVA), falling back to U*I estimation when s_max == 0 (RF meters)."""
    s_raw = float(r.get("s_max") or 0.0)
    if s_raw > 0:
        return s_raw
    va = float(r.get("va_max") or 0.0)
    vb = float(r.get("vb_max") or 0.0)
    vc = float(r.get("vc_max") or 0.0)
    va = va if 50.0 < va < 400.0 else 0.0
    vb = vb if 50.0 < vb < 400.0 else 0.0
    vc = vc if 50.0 < vc < 400.0 else 0.0
    nz_v = [v for v in (va, vb, vc) if v > 50.0]
    ia = float(r.get("ia_max") or 0.0)
    ib = float(r.get("ib_max") or 0.0)
    ic = float(r.get("ic_max") or 0.0)
    day_imax = max(ia, ib, ic)
    if sdm and sdm > 0:
        i_rated = (sdm / 0.22) if loai_mba == "1 pha" else (sdm / 0.6928)
        i_cap = max(300.0, i_rated * 2.5)
    else:
        i_cap = 2500.0
    if not nz_v or day_imax < 3.0 or day_imax > i_cap:
        return 0.0
    v_ref = sum(nz_v) / len(nz_v)
    return round(((va or v_ref) * ia + (vb or v_ref) * ib + (vc or v_ref) * ic) / 1000.0, 2)


def classify_smax(s_max: Optional[float], sdm: Optional[float], tai_san: str) -> Tuple[Optional[float], str]:
    if tai_san == "Đầu nguồn":
        return None, "Đầu nguồn / XT"
    if not sdm or sdm <= 0:
        return None, "Công tơ KH"
    if s_max is None or s_max == 0:
        return 0.0, "Không lấy được giá trị Smax"
    pct = round((s_max / sdm) * 100.0, 2)
    if s_max < sdm * 0.30:
        return pct, "Non tải"
    if s_max < sdm * 0.80:
        return pct, "Bình thường"
    if s_max < sdm:
        return pct, "Đầy tải"
    return pct, "Quá tải"


_classify_smax = classify_smax


def median_pos(vals: List[float], fallback: float = 0.0) -> float:
    pos = sorted(v for v in vals if v > 0)
    return pos[len(pos) // 2] if pos else fallback


def median_threshold(values: List[float], min_floor: float = 50000.0, mult: float = 30.0) -> float:
    """Compute a robust upper bound using the median of positive values so register spikes are isolated."""
    pos = sorted(v for v in values if v > 0)
    if not pos:
        return min_floor
    med = pos[len(pos) // 2]
    return max(min_floor, med * mult)


_median_threshold = median_threshold


def is_valid_lv_volt(v: Optional[float], tai_san: str) -> bool:
    if v is None or v <= 0:
        return False
    if tai_san == "Đầu nguồn":
        return v < 60000.0
    return v <= 700.0


def is_valid_curr(i_val: Optional[float], idm: Optional[float], med_i: float) -> bool:
    if i_val is None or i_val < 0:
        return False
    hard_cap = max(3000.0, (idm * 6.0) if idm else 3000.0)
    if i_val > hard_cap:
        return False
    if med_i > 1.0 and i_val > max(20.0 * med_i, 800.0):
        return False
    return True


def find_optimal_phase(
    rows: List[Tuple[float, float, float, str]],
    avg_a: float,
    avg_b: float,
    avg_c: float,
    scale: float = 1.0,
) -> Optional[Dict[str, Any]]:
    if avg_a <= 0 or avg_b <= 0 or avg_c <= 0:
        return None
    candidates = []
    for ia, ib, ic, ts in rows:
        if 0 < ia <= avg_a and 0 < ib <= avg_b and 0 < ic <= avg_c:
            i0, i0_pct = calc_i0_strict(ia * scale, ib * scale, ic * scale)
            dist = abs(ia - avg_a) + abs(ib - avg_b) + abs(ic - avg_c)
            candidates.append((dist, i0_pct, ia * scale, ib * scale, ic * scale, i0, ts))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    chosen = next((c for c in candidates if c[1] < 15.0), None)
    if not chosen:
        candidates.sort(key=lambda x: x[1])
        chosen = candidates[0]
    return {
        "ia": round(chosen[2], 2),
        "ib": round(chosen[3], 2),
        "ic": round(chosen[4], 2),
        "i0": chosen[5],
        "i0_pct": chosen[1],
        "timestamp": chosen[6],
    }


_find_optimal_phase = find_optimal_phase


def load_master_lookups() -> Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[str, float], float], set, List[Dict[str, Any]]]:
    conn = get_conn()
    tba_map: Dict[str, Dict[str, Any]] = {}
    for r in conn.execute("SELECT ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, COALESCE(hsn, 1.0) AS hsn FROM master_tba"):
        code = (r["ma_diem_do"] or "").strip()
        if code and code not in tba_map:
            tba_map[code] = dict(r)
    idm_map: Dict[Tuple[str, float], float] = {}
    for r in conn.execute("SELECT loai, sdm, idm FROM master_idm_mba"):
        idm_map[(r["loai"], float(r["sdm"]))] = float(r["idm"])
    bu_set = {r["ma_diem_do"] for r in conn.execute("SELECT ma_diem_do FROM master_bu_ha")}
    xt_list = [dict(r) for r in conn.execute("SELECT stt, xt, ma_diem_do FROM master_xt_cspk ORDER BY rowid")]
    conn.close()
    return tba_map, idm_map, bu_set, xt_list


_load_master_lookups = load_master_lookups


def load_asset_history_map() -> Dict[str, List[Dict[str, Any]]]:
    conn = get_conn()
    hist: Dict[str, List[Dict[str, Any]]] = {}
    try:
        rows = conn.execute(
            "SELECT ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, effective_from, effective_to "
            "FROM master_asset_history ORDER BY effective_from ASC, id ASC"
        ).fetchall()
        for r in rows:
            hist.setdefault(r["ma_diem_do"], []).append(dict(r))
    except Exception:
        pass
    conn.close()
    return hist


def resolve_asset_on_date(
    code: str,
    stat_date: str,
    tba_map: Dict[str, Dict[str, Any]],
    hist_map: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Resolve SCD Type 2 attributes (sdm, xt, ma_phu, tai_san) effective at stat_date."""
    if hist_map and code in hist_map:
        d = stat_date[:10]
        matched = None
        for ver in hist_map[code]:
            ef = ver.get("effective_from") or "1900-01-01"
            et = ver.get("effective_to")
            if ef <= d and (et is None or d < et):
                matched = ver
        if matched:
            return matched
    return tba_map.get(code, {})


def compute_health_score_v2(
    tai_san: str,
    mang_tai_pct: Optional[float],
    days_total: int,
    days_overload: int,
    days_full: int,
    i_pct: Optional[float],
    days_severe_overvolt: int,
    days_mild_overvolt: int,
    days_undervolt: int,
    io_pct: float,
    real_load_for_unbalance: bool,
    suspected_phase_loss: bool,
    single_phase_overload: bool,
    sensor_fault_flag: bool,
    tinh_trang_cspk: str,
) -> Tuple[int, str, str, str, List[str]]:
    """Recalibrated Power Grid Engineering Health Score (0-100) and dispatching Action Queue."""
    if tai_san == "Đầu nguồn":
        return (
            100,
            "Đầu nguồn",
            "Đầu nguồn / XT",
            "feeder",
            ["Công tơ đầu nguồn / xuất tuyến trung áp — theo dõi tại mục CSPK Xuất tuyến."],
        )

    score = 100.0
    recs: List[str] = []
    dt = max(1, days_total)

    if mang_tai_pct is not None:
        if mang_tai_pct >= 100:
            pen = 28.0 + min(20.0, 20.0 * (days_overload / dt) + (mang_tai_pct - 100) * 0.30)
            score -= min(48.0, pen)
            recs.append(f"Quá tải MBA (Đỉnh {mang_tai_pct}%, xảy ra {days_overload}/{dt} ngày) → Cần san tải hoặc nâng công suất MBA.")
        elif mang_tai_pct >= 90:
            pen = 16.0 + min(14.0, 14.0 * (days_full / dt) + (mang_tai_pct - 90) * 0.45)
            score -= min(32.0, pen)
            recs.append(f"MBA vận hành Sát ngưỡng quá tải (Đỉnh {mang_tai_pct}%, {days_full}/{dt} ngày ≥80%) → Cần san tải sớm.")
        elif mang_tai_pct >= 80:
            pen = 8.0 + min(10.0, 10.0 * (days_full / dt))
            score -= pen
            recs.append(f"MBA vận hành Đầy tải (Đỉnh {mang_tai_pct}%, {days_full}/{dt} ngày ≥80%) → Theo dõi giờ cao điểm.")
        elif 0 < mang_tai_pct < 15 and dt >= 5:
            score -= 2.0
            recs.append(f"Non tải kéo dài (Đỉnh {mang_tai_pct}%) → Cân nhắc luân chuyển giảm công suất MBA để giảm tổn thất không tải.")

    if i_pct is not None:
        if i_pct > 100:
            score -= min(24.0, 14.0 + (i_pct - 100) * 0.25)
            if single_phase_overload and (mang_tai_pct is None or mang_tai_pct < 80):
                recs.append(f"Quá tải cục bộ 1 pha ({i_pct}% Iđm trong khi MBA mới mang tải {mang_tai_pct}%) → Chỉ cần ĐẢO PHA san tải, chưa cần nâng máy!")
            elif mang_tai_pct is not None and mang_tai_pct >= 80:
                recs.append(f"Quá tải pha ({i_pct}% Iđm) kết hợp MBA đầy tải → Cần ĐẢO PHA và SAN TẢI 0.4kV.")
            else:
                recs.append(f"Quá tải cuộn dây pha ({i_pct}% Iđm) → Nguy cơ phát nóng cuộn dây, cần san tải ngay.")
        elif i_pct >= 85:
            score -= 5.0
            recs.append(f"Dòng pha tiệm cận định mức ({i_pct}% Iđm).")

    if days_severe_overvolt >= 3:
        score -= min(12.0, 4.0 + 8.0 * (days_severe_overvolt / dt))
        recs.append(f"Quá áp cực đoan >+15% ({days_severe_overvolt}/{dt} ngày) → Hạ nấc phân áp MBA hoặc kiểm tra tụ bù giờ thấp điểm!")
    elif days_severe_overvolt > 0:
        score -= 2.0
        recs.append(f"Quá áp thoáng qua >+15% ({days_severe_overvolt}/{dt} ngày) → Theo dõi thêm giờ thấp điểm.")
    elif days_mild_overvolt >= max(3, dt // 3):
        score -= 2.0
        recs.append(f"Điện áp cao (+10% đến +15%, {days_mild_overvolt}/{dt} ngày) → Rà soát nấc phân áp MBA ở đợt bảo dưỡng.")

    if days_undervolt > 0:
        score -= min(16.0, 6.0 + 10.0 * (days_undervolt / dt))
        recs.append(f"Thấp áp giờ tải <-10% ({days_undervolt}/{dt} ngày) → Kiểm tra tiếp xúc, san tải hoặc tăng tiết diện dây.")

    high_load = (i_pct is not None and i_pct >= 65.0) or (mang_tai_pct is not None and mang_tai_pct >= 60.0)
    if suspected_phase_loss:
        score -= 12.0
        recs.append(f"Có pha dòng ≈ 0A trong khi pha khác mang tải (Io% = {io_pct}%) → Nghi mất pha hoặc đứt mạch dòng TI công tơ, kiểm tra ngay!")
    elif real_load_for_unbalance and io_pct > 15.0:
        if io_pct > 30.0:
            score -= 11.0 if high_load else 4.0
            recs.append(f"Mất cân bằng pha lớn (Io% = {io_pct}%) → {'Thực hiện đảo pha san tải giữa 3 pha.' if high_load else 'Theo dõi phân bổ phụ tải (trạm còn dự phòng tải).'}")
        else:
            score -= 4.0 if high_load else 1.5
            recs.append(f"Mất cân bằng pha (Io% = {io_pct}%) → Cần rà soát lại phân bổ phụ tải các pha.")

    if tinh_trang_cspk == "Dư bù":
        score -= 6.5 if (days_severe_overvolt > 0 or days_mild_overvolt >= 3) else 3.5
        recs.append("Dư bù CSPK (phát ngược Q lên lưới) → Kiểm tra rơ-le / cắt giảm tụ bù hạ thế.")
    elif tinh_trang_cspk == "Thiếu bù":
        score -= 5.0 if (high_load or days_undervolt > 0) else 2.5
        recs.append("Thiếu bù CSPK (>19% Q/P) → Bổ sung hoặc kiểm tra tụ bù bị nhảy CB.")

    if sensor_fault_flag:
        score -= 6.0
        recs.append("Phát hiện xung nhiễu thanh ghi hoặc kênh công suất bất thường → Đã tự cô lập nhiễu, cần kiểm tra lại công tơ.")

    final_score = max(0, min(100, int(round(score))))
    if final_score >= 82:
        level = "Tốt"
    elif final_score >= 65:
        level = "Theo dõi"
    elif final_score >= 48:
        level = "Cảnh báo"
    else:
        level = "Nguy cấp"

    if sensor_fault_flag or suspected_phase_loss:
        issue_type = "Kiểm tra Đo đếm / Mất pha"
        action_group = "meter"
    elif mang_tai_pct is not None and mang_tai_pct >= 100:
        issue_type = "Quá tải MBA (Smax ≥100%)"
        action_group = "overload"
    elif mang_tai_pct is not None and mang_tai_pct >= 80:
        issue_type = "Đầy tải MBA (80–100%)"
        action_group = "overload"
    elif single_phase_overload:
        issue_type = "Quá tải 1 pha (Cần đảo pha)"
        action_group = "unbalance"
    elif days_severe_overvolt >= 3 or days_undervolt > 0:
        issue_type = "Chất lượng Điện áp"
        action_group = "voltage_cspk"
    elif real_load_for_unbalance and io_pct > 35.0 and high_load:
        issue_type = "Mất cân bằng pha lớn"
        action_group = "unbalance"
    elif tinh_trang_cspk == "Dư bù" or (tinh_trang_cspk == "Thiếu bù" and ((mang_tai_pct is not None and mang_tai_pct >= 50.0) or days_undervolt > 0)):
        issue_type = f"Bù CSPK ({tinh_trang_cspk})"
        action_group = "voltage_cspk"
    else:
        issue_type = "Vận hành Ổn định"
        action_group = "ok"

    if not recs:
        recs.append("Thông số vận hành ổn định trong giới hạn cho phép.")
    return final_score, level, issue_type, action_group, recs
