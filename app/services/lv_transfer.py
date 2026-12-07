"""LV (0.4 kV) Topology Sync from TTHT & Optimal Split-Point / Emergency Restoration Engine."""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from app.db.database import get_conn, log_audit
from app.services.capacity_planner import _lookup_spec as _mba_lookup_spec
from app.services.grid_math import est_day_s
from app.services.lv_conductor_resolver import (
    AUTO_ABC_CANDIDATES,
    CONDUCTOR_SPECS,
    normalize_wire_type,
    resolve_station_conductors,
)
from app.services.lv_repair_engine import (
    _norm_edge_key,
    build_structured_diagnostics,
    build_unmatched_customer_diagnostics,
    calc_customer_load_weight,
    ensure_repair_tables,
    parse_topo_override,
    refresh_lv_diagnostic_index,
    reconcile_overrides_with_ttht,
    resolve_effective_station_poles_and_loads,
)
from app.services.ttht_sync import (
    TthtAuthError,
    _build_master_lookup,
    _extract_t_e_tokens,
    _get_setting,
    _norm_txt,
    _ttht_get_json,
    format_distance_label,
    haversine_km,
)

def _exact_gps_dist_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Precise GPS distance in km (sub-meter accuracy without 1m rounding)."""
    r = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp, dl = math.radians(float(lat2) - float(lat1)), math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


# Thermal correction at 50°C operating temperature (Project PSSAdept-TTĐN 2027)
TEMP_FACTOR_AL_50C = 1.1209
TEMP_FACTOR_CU_50C = 1.1179

# Shared 2-feeder pole prefixes (PSSAdept-6 SHARED_PREFIXES)
SHARED_PREFIXES: Set[str] = {"AB", "BA", "AC", "CA", "AD", "DA", "BC", "CB", "BD", "DB", "CD", "DC"}

# 6 typical time slots VT-12 (0-indexed hours, duration in hours)
VT12_SLOTS: List[Tuple[str, Set[int], int]] = [
    ("h1", {21, 22, 23, 0, 1, 2, 3, 4}, 8),
    ("h2", {5, 6}, 2),
    ("h3", {7, 8, 9, 10}, 4),
    ("h4", {11, 12}, 2),
    ("h5", {13, 14, 15, 16}, 4),
    ("h6", {17, 18, 19, 20}, 4),
]
DEFAULT_VT12_RATIOS: List[float] = [0.42, 0.55, 0.72, 0.78, 0.75, 0.95]


def _r1_at_50c(spec: Dict[str, Any]) -> float:
    """Return conductor resistance R1 (Ohm/km) corrected to 50°C operating temp."""
    factor = TEMP_FACTOR_CU_50C if spec.get("material") == "Cu" else TEMP_FACTOR_AL_50C
    return float(spec["r1"]) * factor


def _get_pole_feeders(so_cot: str) -> Set[str]:
    """Return candidate feeder letters for a pole, handling boundary 'R' and SHARED_PREFIXES."""
    s = (so_cot or "").strip().upper().lstrip("'")
    if not s:
        return set()
    if "_" in s:
        tail = s.rsplit("_", 1)[-1]
        if tail in ("A", "B", "C", "D"):
            return {tail}
    core = s.lstrip("R") if (s.startswith("R") and len(s.lstrip("R")) >= 1 and s.lstrip("R")[0] in "ABCD") else s
    if len(core) >= 3 and len(set(core[:3])) == 3 and all(c in "ABCD" for c in core[:3]):
        return {core[0], core[1], core[2]}
    if len(core) >= 2 and core[:2] in SHARED_PREFIXES:
        return {core[0], core[1]}
    if core and core[0] in "ABCD":
        return {core[0]}
    return set()


def _extract_feeder_name(so_cot: str, lk_type: str = "") -> str:
    """Extract LV feeder letter from pole name: 'A12'->'A', 'RB2/11'->'B', 'CA3'->'C', 'T524'/'E463'(SPRIVATE)->'TBA_TU'."""
    s = (so_cot or "").strip().upper().lstrip("'")
    lk = (lk_type or "").strip().upper()
    if not s or re.match(r"^T\d+", s) or re.match(r"^TB\d*$", s) or re.match(r"^TBA", s) or s == "CB":
        return "TBA_TU"
    fset = _get_pole_feeders(s)
    if lk in ("SPUBLIC", "SPRIVATE") and not fset:
        return "TBA_TU"
    if len(fset) == 1:
        return next(iter(fset))
    if len(fset) >= 2:
        core = s.lstrip("R") if (s.startswith("R") and len(s.lstrip("R")) >= 1) else s
        return core[0]
    m = re.match(r"^([A-Z]+)\d", s)
    if m:
        return m.group(1)
    return "TBA_TU"


def resolve_station_04kv_gps(
    poles: List[Dict[str, Any]],
    fallback_lat: Optional[float] = None,
    fallback_lon: Optional[float] = None,
) -> Tuple[Optional[float], Optional[float]]:
    """Prefer verified 0.4kV TBA symbol node (SPUBLIC/SPRIVATE + TBA_TU) on the LV pole cluster
    over stale/colliding 22kV coordinates (e.g. T.649 Tân Long 4 vs Mỹ Long 3)."""
    cands: List[Tuple[float, float]] = []
    other_pts: List[Tuple[float, float]] = []
    for p in poles or []:
        lat, lon = p.get("lat"), p.get("lon")
        if lat in (None, "") or lon in (None, ""):
            continue
        try:
            plat, plon = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        sc = str(p.get("so_cot") or "").strip().upper()
        lk = str(p.get("lk_type") or "").strip().upper()
        if lk in ("SPUBLIC", "SPRIVATE") and _extract_feeder_name(sc, lk) == "TBA_TU":
            cands.append((plat, plon))
        else:
            other_pts.append((plat, plon))
    for plat, plon in cands:
        if not other_pts:
            return plat, plon
        d_near_m = min(haversine_km(plat, plon, olat, olon) * 1000.0 for olat, olon in other_pts)
        if d_near_m <= 150.0:
            return plat, plon
    return fallback_lat, fallback_lon


def reconcile_tba_gis_from_04kv(conn: Any, ma_diem_do: Optional[str] = None) -> int:
    """Update ttht_tba_gis.lat/lon from verified 0.4kV SPUBLIC/SPRIVATE root poles when MV GIS drifted."""
    where_sql = "WHERE ma_diem_do=?" if ma_diem_do else ""
    params = (ma_diem_do.strip(),) if ma_diem_do else ()
    poles_by_st: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for pr in conn.execute(
        f"SELECT ma_diem_do, so_cot, feeder, lk_type, lat, lon FROM ttht_lv_poles {where_sql}",
        params,
    ).fetchall():
        poles_by_st[str(pr["ma_diem_do"] or "")].append(dict(pr))

    updated = 0
    for gr in conn.execute(
        f"SELECT ma_diem_do, lat, lon FROM ttht_tba_gis {where_sql}",
        params,
    ).fetchall():
        code = str(gr["ma_diem_do"] or "")
        p_list = poles_by_st.get(code)
        if not p_list:
            continue
        new_lat, new_lon = resolve_station_04kv_gps(p_list, gr["lat"], gr["lon"])
        if new_lat is None or new_lon is None:
            continue
        if gr["lat"] is not None and gr["lon"] is not None:
            if haversine_km(float(gr["lat"]), float(gr["lon"]), float(new_lat), float(new_lon)) * 1000.0 < 5.0:
                continue
        conn.execute(
            "UPDATE ttht_tba_gis SET lat=?, lon=? WHERE ma_diem_do=?",
            (float(new_lat), float(new_lon), code),
        )
        updated += 1
    return updated


def _format_tba_display_name(ten_tba: str, gis_row: Optional[Dict[str, Any]] = None) -> str:
    """Prefix station name with its dispatch T.xxx code (e.g. 'T.457 Hội Tín 4') when available."""
    base = (ten_tba or "").strip()
    if not base or re.match(r"^T\.\d+", base, re.IGNORECASE):
        return base
    if gis_row:
        sc = (gis_row.get("so_cot") or "").strip()
        m_sc = re.search(r"(?:^|_)T\.?(\d+[A-Za-z]?)\b", sc, re.IGNORECASE)
        if m_sc:
            return f"T.{m_sc.group(1).upper()} {base}"
        tt = (gis_row.get("ttht_ten_tram") or "").strip()
        m_tt = re.search(r"\bE(\d+[A-Za-z]?)/", tt, re.IGNORECASE)
        if m_tt:
            return f"T.{m_tt.group(1).upper()} {base}"
    return base


def _resolve_ttht_tram_code(conn: Any, code: str, cookie: str, madviqly: str = "PC08EE") -> str:
    m_row = conn.execute("SELECT ma_diem_do, ten_tba, xt, ma_phu FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
    m_dict = dict(m_row) if m_row else {}
    nm_target = _norm_txt(m_dict.get("ten_tba") or "")
    xt_target = re.sub(r"[^0-9A-Z]", "", (m_dict.get("xt") or "").upper())

    try:
        g_row = conn.execute("SELECT ttht_ma_tram, ttht_ten_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
    except Exception:
        g_row = conn.execute("SELECT ttht_ma_tram, '' AS ttht_ten_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
    if g_row and g_row["ttht_ma_tram"]:
        g_name_raw = (g_row["ttht_ten_tram"] or "").upper()
        # Only reject cached ttht_ma_tram if xt_target explicitly conflicts with a DIFFERENT 3-digit feeder in g_name_raw
        xt_m = re.search(r"(\d{3})", xt_target or "")
        g_xt_m = re.search(r"/(\d{3})/", g_name_raw)
        if not (xt_m and g_xt_m and xt_m.group(1) != g_xt_m.group(1)):
            return g_row["ttht_ma_tram"].strip()

    if not m_row:
        raise ValueError(f"Không tìm thấy trạm {code}")
    tokens = set(_extract_t_e_tokens(m_dict.get("ma_phu") or "") + _extract_t_e_tokens(m_dict.get("ten_tba") or ""))

    trams = _ttht_get_json(f"/api/HATHE_getDMTram_byMadviqly/{urllib.parse.quote(madviqly)}", cookie)
    tram_list = trams if isinstance(trams, list) else (trams.get("result") or [])
    best_code = ""
    best_score = -1
    for tr in tram_list:
        t_name = tr.get("TEN_TRAM") or ""
        t_code = (tr.get("MA_TRAM") or "").strip()
        if not t_code:
            continue
        t_norm = _norm_txt(t_name)
        cleaned = re.sub(r"^(tram|tba)\s+[et]\.?\d+[^ ]*\s*", "", t_norm)
        t_toks = set(_extract_t_e_tokens(t_name))
        score = 0
        if nm_target and (nm_target == cleaned):
            score += 100
        elif nm_target and (nm_target in cleaned or cleaned in nm_target):
            score += 60
        if xt_target and xt_target in re.sub(r"[^0-9A-Z]", "", t_name.upper()):
            score += 30
        if tokens & t_toks:
            score += 20
        if score > best_score and score >= 20:
            best_score = score
            best_code = t_code
    if best_code:
        return best_code
    raise ValueError(f"Không tìm thấy mã trạm tương ứng trên TTHT Hạ thế cho {m_dict.get('ten_tba') or code}")


def sync_lv_topology_for_station(ma_diem_do: str, madviqly: str = "PC08EE") -> Dict[str, Any]:
    """Fetch LV poles and CMIS customer meter loads per pole from ttht.cpc.vn for one TBA."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo TBA")

    conn = get_conn()
    try:
        cookie = _get_setting(conn, "ttht_cookie")
        if not cookie:
            raise TthtAuthError("Chưa nạp Cookie phiên TTHT. Vui lòng nạp Cookie ở Tab 8 → Đồng bộ GIS (TTHT) trước.")
        ttht_ma_tram = _resolve_ttht_tram_code(conn, code, cookie, madviqly)
    finally:
        conn.close()

    poles_raw = _ttht_get_json(
        f"/api/HATHE_getDSCot_byTramhathe/{urllib.parse.quote(madviqly)}/%20/HA_THE/{urllib.parse.quote(ttht_ma_tram)}",
        cookie,
    )
    poles = poles_raw if isinstance(poles_raw, list) else (poles_raw.get("result") or [])

    cust_raw = _ttht_get_json(
        f"/api/HATHE_getDSThongtinkhachhang_byTram/{urllib.parse.quote(madviqly)}/{urllib.parse.quote(ttht_ma_tram)}",
        cookie,
    )
    customers = cust_raw if isinstance(cust_raw, list) else (cust_raw.get("result") or [])

    now = datetime.now().isoformat(timespec="seconds")
    pole_loads: Dict[str, Dict[str, Any]] = {}
    for cu in customers:
        sc = (cu.get("SO_COT") or "").strip().upper()
        if not sc:
            continue
        agg = pole_loads.setdefault(sc, {"c1": 0, "c3": 0, "sx": 0, "w": 0.0, "ma_lo": (cu.get("MA_LO") or "").strip()})
        so_pha = int(cu.get("SO_PHA") or 1)
        w, is_sx = calc_customer_load_weight(so_pha, cu.get("GIA_DIEN"))
        if so_pha >= 3:
            agg["c3"] += 1
        else:
            agg["c1"] += 1
        if is_sx:
            agg["sx"] += 1
        agg["w"] += w

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM ttht_lv_poles WHERE ma_diem_do=?", (code,))
        conn.execute("DELETE FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (code,))
        try:
            conn.execute("DELETE FROM ttht_lv_customers WHERE ma_diem_do=?", (code,))
        except Exception:
            pass

        pole_count = 0
        for p in poles:
            sc = (p.get("SO_COT") or "").strip().upper()
            if not sc:
                continue
            try:
                lat = float(p.get("X_COT")) if p.get("X_COT") not in (None, "") else None
                lon = float(p.get("Y_COT")) if p.get("Y_COT") not in (None, "") else None
            except (TypeError, ValueError):
                lat, lon = None, None
            lk2 = (p.get("LK_COT2") or "P").strip().upper()
            feeder = _extract_feeder_name(sc, lk2)
            conn.execute(
                """
                INSERT OR REPLACE INTO ttht_lv_poles(
                    ma_diem_do, ttht_ma_tram, so_cot, feeder, lat, lon, lk_next, lk_prev, lk_type, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    code,
                    ttht_ma_tram,
                    sc,
                    feeder,
                    lat,
                    lon,
                    (p.get("LK_COT1") or "").strip().upper(),
                    (p.get("LK_COT3") or "").strip().upper(),
                    lk2,
                    now,
                ),
            )
            pole_count += 1

        for sc, agg in pole_loads.items():
            conn.execute(
                """
                INSERT OR REPLACE INTO ttht_lv_pole_loads(
                    ma_diem_do, so_cot, cust_1p, cust_3p, cust_sxkd, load_weight, ma_lo, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, sc, agg["c1"], agg["c3"], agg["sx"], round(agg["w"], 2), agg["ma_lo"], now),
            )

        try:
            for cu in customers:
                ddo = (cu.get("MA_DDO") or "").strip()
                if not ddo:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO ttht_lv_customers(
                        ma_diem_do, ma_ddo, ma_khang, ten_khang, so_cot, so_pha, loai_cto, gia_dien, ma_lo, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code,
                        ddo,
                        (cu.get("MA_KHANG") or "").strip(),
                        (cu.get("TEN_KHANG") or "").strip(),
                        (cu.get("SO_COT") or "").strip().upper(),
                        int(cu.get("SO_PHA") or 1),
                        (cu.get("LOAI_CTO") or "").strip(),
                        (cu.get("GIA_DIEN") or "").strip(),
                        (cu.get("MA_LO") or "").strip(),
                        now,
                    ),
                )
        except Exception:
            pass

        log_audit("TTHT_LV_SYNC", code, {"ttht_ma_tram": ttht_ma_tram, "poles": pole_count, "customers": len(customers)}, conn=conn)
        try:
            reconcile_tba_gis_from_04kv(conn, code)
            reconcile_overrides_with_ttht(conn, code)
            refresh_lv_diagnostic_index(conn, code, commit=False)
        except Exception:
            pass
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "success": True,
        "ma_diem_do": code,
        "ttht_ma_tram": ttht_ma_tram,
        "pole_count": pole_count,
        "customer_count": len(customers),
    }


def _resolve_rolling_30d_window(conn: Any) -> Tuple[str, str]:
    """Return stable rolling 30-day window (start_date, end_date) ending at latest complete day in tba_daily_stats."""
    try:
        from datetime import datetime, timedelta
        row = conn.execute(
            "SELECT stat_date FROM tba_daily_stats GROUP BY stat_date HAVING COUNT(*) >= 100 ORDER BY stat_date DESC LIMIT 1"
        ).fetchone()
        if not row:
            row = conn.execute("SELECT MAX(stat_date) AS stat_date FROM tba_daily_stats").fetchone()
        if row and row["stat_date"]:
            end_dt = datetime.strptime(str(row["stat_date"])[:10], "%Y-%m-%d")
            start_dt = end_dt - timedelta(days=29)
            return start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return "", ""


def _load_station_cutoff_dates(conn: Any) -> Dict[str, str]:
    """Return latest post-change start date (YYYY-MM-DD = event_date + 1 day) per station after MBA swap/upgrade or executed LV transfer."""
    from datetime import datetime, timedelta
    raw_events: Dict[str, str] = {}

    def _rec(code_v: Any, dt_v: Any) -> None:
        c = (str(code_v or "")).strip()
        d = (str(dt_v or ""))[:10].strip()
        if not c or len(d) != 10:
            return
        if d > raw_events.get(c, ""):
            raw_events[c] = d

    try:
        for r in conn.execute(
            "SELECT ma_diem_do, MAX(effective_from) AS dt FROM master_asset_history WHERE effective_from > '2025-01-01' GROUP BY ma_diem_do"
        ).fetchall():
            _rec(r["ma_diem_do"], r["dt"])
    except Exception:
        pass
    try:
        for r in conn.execute(
            "SELECT ma_diem_do, target_ma_diem_do, resolved_date FROM tba_remediations WHERE status IN ('resolved','completed','done') AND COALESCE(resolved_date,'') != ''"
        ).fetchall():
            _rec(r["ma_diem_do"], r["resolved_date"])
            _rec(r["target_ma_diem_do"], r["resolved_date"])
    except Exception:
        pass
    try:
        for r in conn.execute(
            "SELECT ma_diem_do, partner_code, event_date FROM mba_operation_logs WHERE (COALESCE(new_sdm,0) > 0 OR event_type IN ('SWAP','UPGRADE','LOAD_TRANSFER')) AND COALESCE(event_date,'') != ''"
        ).fetchall():
            _rec(r["ma_diem_do"], r["event_date"])
            _rec(r["partner_code"], r["event_date"])
    except Exception:
        pass
    try:
        for r in conn.execute(
            "SELECT ma_diem_do, MAX(substr(updated_at, 1, 10)) AS dt FROM lv_saved_plans WHERE status IN ('executed','completed','done') GROUP BY ma_diem_do"
        ).fetchall():
            _rec(r["ma_diem_do"], r["dt"])
    except Exception:
        pass

    out: Dict[str, str] = {}
    for c, d_str in raw_events.items():
        try:
            dt_next = datetime.strptime(d_str, "%Y-%m-%d") + timedelta(days=1)
            out[c] = dt_next.strftime("%Y-%m-%d")
        except Exception:
            pass
    return out


def _load_station_peaks(
    conn: Any,
    start_date: str = "",
    end_date: str = "",
    cutoff_dates: Optional[Dict[str, str]] = None,
) -> Dict[str, float]:
    where_clause = ""
    params: Tuple[Any, ...] = ()
    if start_date and end_date:
        where_clause = "WHERE stat_date >= ? AND stat_date <= ?"
        params = (start_date, end_date)
    sdm_map = {
        r["ma_diem_do"]: float(r["sdm"] or 0)
        for r in conn.execute("SELECT ma_diem_do, sdm FROM master_tba WHERE status='active'").fetchall()
    }
    cut_map = cutoff_dates or {}
    peaks: Dict[str, float] = {}
    cur = conn.execute(
        f"SELECT ma_diem_do, stat_date, s_max, va_max, vb_max, vc_max, ia_max, ib_max, ic_max FROM tba_daily_stats {where_clause}",
        params,
    )
    for code, stat_dt, s_max, va_m, vb_m, vc_m, ia_m, ib_m, ic_m in cur:
        c_cut = cut_map.get(code)
        if c_cut and str(stat_dt or "")[:10] < c_cut:
            continue
        sdm = sdm_map.get(code, 0.0)
        loai = "1 pha" if 0 < sdm <= 37.5 else "3 pha"
        if s_max and s_max > 0:
            s_val = float(s_max)
        elif (ia_m or 0) >= 3.0 or (ib_m or 0) >= 3.0 or (ic_m or 0) >= 3.0:
            s_val = est_day_s(
                {"s_max": s_max, "va_max": va_m, "vb_max": vb_m, "vc_max": vc_m, "ia_max": ia_m, "ib_max": ib_m, "ic_max": ic_m},
                sdm,
                loai,
            )
        else:
            s_val = 0.0
        if s_val > peaks.get(code, 0.0):
            peaks[code] = round(s_val, 2)
    return peaks


def _load_station_p95_peak(conn: Any, code: str, start_date: str = "", end_date: str = "") -> float:
    """Return 95th-percentile daily peak kVA (filters out 1-day switching surges for ΔU calibration)."""
    try:
        where = "WHERE ma_diem_do=? AND s_max > 0"
        params: List[Any] = [code]
        if start_date and end_date:
            where += " AND stat_date>=? AND stat_date<=?"
            params.extend([start_date, end_date])
        vals = [
            float(r[0])
            for r in conn.execute(f"SELECT s_max FROM tba_daily_stats {where} ORDER BY s_max ASC", tuple(params)).fetchall()
        ]
        if vals:
            idx = min(len(vals) - 1, max(0, int(0.95 * (len(vals) - 1))))
            return round(vals[idx], 2)
    except Exception:
        pass
    return 0.0


def _load_station_cosphi(conn: Any, code: str, start_date: str = "", end_date: str = "") -> float:
    """Compute realistic TBA cos(phi) from tba_daily_stats (clamped [0.60, 0.98], default 0.95)."""
    try:
        where = "WHERE ma_diem_do=?"
        params: List[Any] = [code]
        if start_date and end_date:
            where += " AND stat_date>=? AND stat_date<=?"
            params.extend([start_date, end_date])
        row = conn.execute(
            f"SELECT AVG(CASE WHEN s_max>0 AND p_max>0 THEN p_max/s_max END) AS pf FROM tba_daily_stats {where}",
            tuple(params),
        ).fetchone()
        if row and row["pf"]:
            return round(min(0.98, max(0.60, float(row["pf"]))), 3)
    except Exception:
        pass
    return 0.95


def _load_neighbor_phase_info(conn: Any, start_date: str = "", end_date: str = "") -> Dict[str, Dict[str, Any]]:
    """Detect phase imbalance and lightest phase (A/B/C) for candidate receiving TBAs using simultaneous currents when available."""
    info: Dict[str, Dict[str, Any]] = {}
    try:
        where = ""
        params: Tuple[Any, ...] = ()
        if start_date and end_date:
            where = "WHERE stat_date>=? AND stat_date<=?"
            params = (start_date, end_date)
        rows = conn.execute(
            f"SELECT ma_diem_do, ia_at_iomax, ib_at_iomax, ic_at_iomax, ia_max, ib_max, ic_max, s_max FROM tba_daily_stats {where} ORDER BY s_max DESC",
            params,
        ).fetchall()
        for r in rows:
            mc = r["ma_diem_do"]
            if mc in info:
                continue
            ia_s = float(r["ia_at_iomax"] or 0.0)
            ib_s = float(r["ib_at_iomax"] or 0.0)
            ic_s = float(r["ic_at_iomax"] or 0.0)
            if (ia_s + ib_s + ic_s) > 3.0:
                ia, ib, ic = ia_s, ib_s, ic_s
            else:
                ia = float(r["ia_max"] or 0.0)
                ib = float(r["ib_max"] or 0.0)
                ic = float(r["ic_max"] or 0.0)
            avg_i = (ia + ib + ic) / 3.0
            if avg_i <= 1.0:
                continue
            imb_pct = (max(ia, ib, ic) - min(ia, ib, ic)) / avg_i * 100.0
            lightest = min([("A", ia), ("B", ib), ("C", ic)], key=lambda x: x[1])[0]
            info[mc] = {"imbalance_pct": round(imb_pct, 1), "lightest_phase": lightest}
    except Exception:
        pass
    return info


def _load_vt12_ratios(conn: Any, code: str, start_date: str = "", end_date: str = "", ref_peak_kva: float = 0.0) -> List[float]:
    """Compute 6-slot VT-12 RMS load ratios relative to ref_peak_kva from tba_daily_stats.hourly_s_json.

    Using S_rms_slot / ref_peak_kva guarantees that ΔP_peak * r_k^2 * dur_k equals the TRUE
    historical RMS loss energy, completely immune to single-day s_max spikes & Jensen's inequality.
    """
    import json as _json
    try:
        where = "WHERE ma_diem_do=?"
        params: List[Any] = [code]
        if start_date and end_date:
            where += " AND stat_date>=? AND stat_date<=?"
            params.extend([start_date, end_date])
        rows = conn.execute(
            f"SELECT hourly_s_json FROM tba_daily_stats {where} AND COALESCE(hourly_s_json, '')!=''",
            tuple(params),
        ).fetchall()
        sq_sums = [0.0] * 24
        cnt = 0
        for r in rows:
            try:
                arr = _json.loads(r["hourly_s_json"] or "[]")
            except Exception:
                arr = []
            if isinstance(arr, list) and len(arr) == 24:
                cnt += 1
                for i, v in enumerate(arr):
                    fv = max(0.0, float(v or 0.0))
                    sq_sums[i] += fv * fv
        if cnt > 0:
            rms_by_h = {h: math.sqrt(sq_sums[h] / cnt) for h in range(24)}
            denom = ref_peak_kva if ref_peak_kva > 1.0 else max(rms_by_h.values())
            if denom > 0:
                ratios = []
                for _, hrs, _ in VT12_SLOTS:
                    slot_sq = sum(rms_by_h[h] ** 2 for h in hrs) / len(hrs)
                    r_val = math.sqrt(slot_sq) / denom
                    ratios.append(min(1.0, max(0.05, r_val)))
                return ratios
    except Exception:
        pass
    return list(DEFAULT_VT12_RATIOS)


def _detect_is_1p_from_currents(mia: float, mib: float, mic: float, sdm_val: float = 0.0) -> bool:
    """Classify a TBA as physically 1-phase (2-wire 230V) vs 3-phase (4-wire 400V) from measured phase currents."""
    active_phases = sum(1 for x in (mia, mib, mic) if x >= 2.0)
    if active_phases >= 2:
        return False
    if active_phases == 1 and max(mia, mib, mic) >= 2.0 and (sdm_val <= 0 or sdm_val <= 50.0):
        return True
    return sdm_val in (10.0, 15.0, 25.0, 31.5, 37.5)


def _is_station_1p(conn: Any, code: str, sdm_val: float = 0.0) -> bool:
    """Determine if a substation is physically 1-phase using measured tba_daily_stats currents."""
    try:
        if conn is not None and code:
            r = conn.execute(
                "SELECT MAX(COALESCE(ia_max,0)) AS mia, MAX(COALESCE(ib_max,0)) AS mib, MAX(COALESCE(ic_max,0)) AS mic "
                "FROM tba_daily_stats WHERE ma_diem_do=?",
                (code,),
            ).fetchone()
            if r:
                return _detect_is_1p_from_currents(
                    float(r["mia"] or 0.0), float(r["mib"] or 0.0), float(r["mic"] or 0.0), sdm_val=sdm_val
                )
    except Exception:
        pass
    return sdm_val in (10.0, 15.0, 25.0, 31.5, 37.5)


def _load_station_1p_map(conn: Any, sdm_by_code: Optional[Dict[str, float]] = None) -> Dict[str, bool]:
    """Batch-detect 1-phase vs 3-phase stations across all active stations in DB."""
    out: Dict[str, bool] = {}
    sdms = sdm_by_code or {}
    try:
        for r in conn.execute(
            "SELECT ma_diem_do, MAX(COALESCE(ia_max,0)) AS mia, MAX(COALESCE(ib_max,0)) AS mib, MAX(COALESCE(ic_max,0)) AS mic "
            "FROM tba_daily_stats GROUP BY ma_diem_do"
        ).fetchall():
            mc = r["ma_diem_do"]
            out[mc] = _detect_is_1p_from_currents(
                float(r["mia"] or 0.0), float(r["mib"] or 0.0), float(r["mic"] or 0.0), sdm_val=sdms.get(mc, 0.0)
            )
    except Exception:
        pass
    return out


def _load_station_imbalance(conn: Any, code: str, start_date: str = "", end_date: str = "") -> Tuple[float, float]:
    """Compute (k_kcb, k_phase_worst) from actual ia, ib, ic in tba_daily_stats."""
    try:
        where = "WHERE ma_diem_do=? AND s_max > 0"
        params: List[Any] = [code]
        if start_date and end_date:
            where += " AND stat_date>=? AND stat_date<=?"
            params.extend([start_date, end_date])
        rows = conn.execute(
            f"SELECT * FROM tba_daily_stats {where}",
            tuple(params),
        ).fetchall()
        ks: List[float] = []
        kws: List[float] = []
        for r in rows:
            rd = dict(r)
            ia_s = float(rd.get("ia_at_iomax") or 0.0)
            ib_s = float(rd.get("ib_at_iomax") or 0.0)
            ic_s = float(rd.get("ic_at_iomax") or 0.0)
            if (ia_s + ib_s + ic_s) > 3.0:
                ia, ib, ic = ia_s, ib_s, ic_s
            else:
                ia = float(rd.get("ia_max") or 0.0)
                ib = float(rd.get("ib_max") or 0.0)
                ic = float(rd.get("ic_max") or 0.0)
            i_avg = (ia + ib + ic) / 3.0
            if i_avg > 1.0:
                in_sq = max(0.0, ia ** 2 + ib ** 2 + ic ** 2 - ia * ib - ib * ic - ic * ia)
                k_val = (ia ** 2 + ib ** 2 + ic ** 2 + in_sq) / (3.0 * (i_avg ** 2))
                ks.append(min(1.8, max(1.0, k_val)))
                kw_val = max(ia, ib, ic) / i_avg
                kws.append(min(2.0, max(1.0, kw_val)))
        if ks:
            return round(sum(ks) / len(ks), 3), round(sum(kws) / len(kws), 3)
    except Exception:
        pass
    return 1.0, 1.0


def _load_station_k_kcb(conn: Any, code: str, start_date: str = "", end_date: str = "") -> float:
    """Compute 3-phase-4-wire unbalance loss multiplier k_kcb from actual ia_max, ib_max, ic_max."""
    return _load_station_imbalance(conn, code, start_date, end_date)[0]


def _load_energy_closure(conn: Any, code: str, start_date: str = "", end_date: str = "") -> Dict[str, Any]:
    """Compare TBA metered energy (p_giao, fallback p_kwh_est) against summed customer Doxa2 kWh."""
    tba_kwh = 0.0
    cust_kwh = 0.0
    days = 0
    is_est_tba = False
    try:
        rc = conn.execute(
            "SELECT SUM(CASE WHEN COALESCE(is_actual,1)=1 THEN COALESCE(kwh_period, 0) ELSE 0 END) AS ck_act, "
            "SUM(COALESCE(kwh_period, 0)) AS ck, MIN(NULLIF(start_date,'')) AS c_sd, MAX(NULLIF(end_date,'')) AS c_ed "
            "FROM lv_customer_loads WHERE ma_diem_do=?",
            (code,),
        ).fetchone()
        eff_sd, eff_ed = start_date, end_date
        if rc:
            cust_kwh = round(float(rc["ck_act"] or 0.0), 1)
            if (not eff_sd or not eff_ed) and rc["c_sd"] and rc["c_ed"]:
                eff_sd, eff_ed = str(rc["c_sd"]), str(rc["c_ed"])
        where = "WHERE ma_diem_do=?"
        params: List[Any] = [code]
        if eff_sd and eff_ed:
            where += " AND stat_date>=? AND stat_date<=?"
            params.extend([eff_sd, eff_ed])
        st_sdm_r = conn.execute("SELECT sdm FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
        st_sdm = float(st_sdm_r["sdm"] or 0.0) if st_sdm_r else 0.0
        rows_pg = conn.execute(
            f"SELECT COALESCE(p_giao, 0) AS pg, COALESCE(p_kwh_est, 0) AS pk_est, COALESCE(s_max, 0) AS sm, "
            f"COALESCE(sum_ia, 0) AS sia, COALESCE(sum_ib, 0) AS sib, COALESCE(sum_ic, 0) AS sic, COALESCE(cnt_i, 0) AS ci "
            f"FROM tba_daily_stats {where}",
            tuple(params),
        ).fetchall()
        days = len(rows_pg)
        if days > 0:
            pg_vals = [float(x["pg"] or 0.0) for x in rows_pg]
            pos_vals = sorted(v for v in pg_vals if v > 0.1)
            med_pg = pos_vals[len(pos_vals) // 2] if pos_vals else 0.0
            valid_pg = []
            for x in rows_pg:
                pg_v = float(x["pg"] or 0.0)
                if pg_v <= 0.1:
                    continue
                sm_v = float(x["sm"] or 0.0)
                phys_cap = max(sm_v, st_sdm, 20.0) * 24.5
                if pg_v > phys_cap or (med_pg > 10.0 and pg_v > med_pg * 6.0):
                    continue
                valid_pg.append(pg_v)
            if len(valid_pg) >= 5:
                tba_kwh = round((sum(valid_pg) / len(valid_pg)) * days, 1)
            else:
                # Fallback to p_kwh_est or integrated 3-phase current (sum_ia+ib+ic)/cnt_i for RF_DAUNGUON meters
                est_vals = [
                    float(x["pk_est"] or 0.0)
                    for x in rows_pg
                    if 0.1 < float(x["pk_est"] or 0.0) <= max(float(x["sm"] or 0.0), st_sdm, 20.0) * 24.5
                ]
                if not est_vals:
                    for x in rows_pg:
                        ci = int(x["ci"] or 0)
                        isum = float(x["sia"] or 0.0) + float(x["sib"] or 0.0) + float(x["sic"] or 0.0)
                        if ci >= 10 and isum > 0.0:
                            est_vals.append((isum / float(ci)) * 0.23 * 0.92 * 24.0)
                if est_vals:
                    tba_kwh = round((sum(est_vals) / len(est_vals)) * days, 1)
                    is_est_tba = True
                elif valid_pg:
                    tba_kwh = round((sum(valid_pg) / len(valid_pg)) * days, 1)
    except Exception:
        pass
    closure_pct = round((cust_kwh / tba_kwh * 100.0), 1) if tba_kwh > 0 else 0.0
    return {
        "days": days,
        "tba_kwh": tba_kwh,
        "cust_kwh": cust_kwh,
        "gap_kwh": round(tba_kwh - cust_kwh, 1),
        "closure_pct": closure_pct,
        "is_est_tba": is_est_tba,
        "is_reliable": closure_pct >= 80.0 and closure_pct <= 115.0,
    }


def _calc_vt12_annual_kwh(delta_p_peak_kw: float, vt12_ratios: List[float]) -> float:
    """Convert peak power loss delta (kW) to annual energy (kWh/year) via VT-12 I^2 weighting."""
    daily_equiv_h = sum((r ** 2) * dur for r, (_, _, dur) in zip(vt12_ratios, VT12_SLOTS))
    return round(delta_p_peak_kw * daily_equiv_h * 365.0, 1)


def _calc_receiving_vt12_saved_kwh(
    r_src_list: List[float],
    r_dst_list: List[float],
    s_dst_rem: float,
    s_tr: float,
    mba_cu_bef: float,
    mba_cu_aft: float,
    grid_bef_kw: float,
    grid_aft_kw: float,
    tr_branch_kw: float,
    span_i_bef: Optional[Dict[str, complex]] = None,
    span_r_bef: Optional[Dict[str, float]] = None,
    span_i_aft: Optional[Dict[str, complex]] = None,
    span_r_aft: Optional[Dict[str, float]] = None,
    extra_tie_loss_kw: float = 0.0,
) -> float:
    """Exact per-span VT-12 annual energy delta (kWh/yr) for a receiving station with mixed I_B(t)+I_tr(t)."""
    s_dst_aft = max(1e-6, s_dst_rem + s_tr)
    saved_kwh = 0.0
    use_per_span = bool(span_i_aft and span_r_aft and span_i_bef is not None and span_r_bef is not None)
    if use_per_span:
        c_bb = 0.0  # sum(r_coeff * |I0|^2) for before-grid
        c_aft_bb = 0.0
        c_aft_bt = 0.0
        c_aft_tt = 0.0
        for p_id, r_b0 in (span_r_bef or {}).items():
            i0 = (span_i_bef or {}).get(p_id, 0j)
            c_bb += r_b0 * (abs(i0) ** 2)
        for p_id, r_a1 in (span_r_aft or {}).items():
            i1 = (span_i_aft or {}).get(p_id, 0j)
            if p_id.startswith("__TR_"):
                c_aft_tt += r_a1 * (abs(i1) ** 2)
            else:
                i0 = (span_i_bef or {}).get(p_id, 0j)
                i_tr = i1 - i0
                c_aft_bb += r_a1 * (abs(i0) ** 2)
                c_aft_bt += r_a1 * 2.0 * (i0.real * i_tr.real + i0.imag * i_tr.imag)
                c_aft_tt += r_a1 * (abs(i_tr) ** 2)
        c_aft_tt += max(0.0, float(extra_tie_loss_kw or 0.0))
        for r_a, r_b, (_, _, dur) in zip(r_src_list, r_dst_list, VT12_SLOTS):
            alpha_k = (s_dst_rem * r_b + s_tr * r_a) / s_dst_aft
            p_bef_t = (c_bb + mba_cu_bef) * (r_b ** 2)
            p_aft_t = (
                c_aft_bb * (r_b ** 2)
                + c_aft_bt * r_b * r_a
                + c_aft_tt * (r_a ** 2)
                + mba_cu_aft * (alpha_k ** 2)
            )
            saved_kwh += (p_bef_t - p_aft_t) * dur * 365.0
        return saved_kwh

    p_b_bef = grid_bef_kw + mba_cu_bef
    p_b_own_aft = max(0.0, (grid_aft_kw - tr_branch_kw) + mba_cu_aft)
    for r_a, r_b, (_, _, dur) in zip(r_src_list, r_dst_list, VT12_SLOTS):
        alpha_k = (s_dst_rem * r_b + s_tr * r_a) / s_dst_aft
        saved_kwh += (p_b_bef * (r_b ** 2) - p_b_own_aft * (alpha_k ** 2) - tr_branch_kw * (r_a ** 2)) * dur * 365.0
    return saved_kwh


def _span_loss_and_vdrop(
    s_kva: float,
    length_km: float,
    spec: Dict[str, Any],
    cosfi: float = 0.95,
    is_single_phase: bool = False,
) -> Tuple[float, float]:
    """Compute LV span active loss (kW) at 50°C and voltage drop (%) for 3P (0.4kV) or 1P lateral (0.23kV)."""
    if s_kva <= 0 or length_km <= 0:
        return 0.0, 0.0
    r50 = _r1_at_50c(spec)
    x1 = float(spec["x1"])
    sinfi = math.sqrt(max(0.0, 1.0 - cosfi ** 2))
    if is_single_phase:
        v_ph_kv = 0.4 / math.sqrt(3.0)
        i_amp = s_kva / v_ph_kv
        # 1P 2-wire lateral (phase + neutral return)
        loss_kw = 2.0 * (i_amp ** 2) * r50 * length_km / 1000.0
        vdrop_pct = (2.0 * i_amp * (r50 * cosfi + x1 * sinfi) * length_km / (v_ph_kv * 1000.0)) * 100.0
    else:
        i_amp = s_kva / (math.sqrt(3.0) * 0.4)
        loss_kw = 3.0 * (i_amp ** 2) * r50 * length_km / 1000.0
        vdrop_pct = (math.sqrt(3.0) * i_amp * (r50 * cosfi + x1 * sinfi) * length_km / 400.0) * 100.0
    return loss_kw, vdrop_pct


def _calc_mba_vroot_pu(s_kva: float, sdm_kva: float, cosfi: float = 0.95) -> float:
    """Estimate LV busbar voltage (p.u.) after transformer internal impedance Z_mba drop."""
    if sdm_kva <= 0 or s_kva <= 0:
        return 1.0
    _, dpk_kw, _ = _mba_lookup_spec(sdm_kva)
    ur_pct = (dpk_kw / sdm_kva) * 100.0
    uk_pct = 4.0 if sdm_kva <= 630.0 else 4.5
    ux_pct = math.sqrt(max(0.0, uk_pct ** 2 - ur_pct ** 2))
    sinfi = math.sqrt(max(0.0, 1.0 - cosfi ** 2))
    beta = s_kva / sdm_kva
    du_pct = beta * (ur_pct * cosfi + ux_pct * sinfi)
    return max(0.85, 1.0 - du_pct / 100.0)


def _run_radial_bfs(
    pole_map: Dict[str, Dict[str, Any]],
    children: Dict[str, List[str]],
    orders: Dict[str, List[Tuple[str, Optional[str], int]]],
    own_kva: Dict[str, float],
    own_c3: Dict[str, int],
    span_km_map: Dict[Any, float],
    spec: Dict[str, Any],
    cosfi: float = 0.95,
    excluded_nodes: Optional[Set[str]] = None,
    shared_poles_map: Optional[Dict[str, Set[str]]] = None,
    span_spec_map: Optional[Dict[Any, Dict[str, Any]]] = None,
    k_kcb: float = 1.0,
    v_root_pu: float = 1.0,
    is_single_phase_station: bool = False,
) -> Dict[str, Any]:
    """Iterative complex Forward-Backward Sweep (BFS) at 50°C for 3P-4W (400V) or true 1P-2W (230V) grids."""
    excl = excluded_nodes or set()
    sh_map = shared_poles_map or {}
    sp_map = span_spec_map or {}
    sinfi = math.sqrt(max(0.0, 1.0 - cosfi ** 2))
    v_ph_v = 230.0 if is_single_phase_station else (400.0 / math.sqrt(3.0))
    v_root_c = complex(float(v_root_pu or 1.0), 0.0)

    # Subtree aggregation (isolated per feeder so shared poles never cross-contaminate feeders)
    branch_currents_a: Dict[str, float] = {}
    branch_currents_by_fd: Dict[Tuple[str, str], float] = {}
    span_is_1p: Dict[str, bool] = {}
    feeder_losses: Dict[str, float] = {}
    vdrop_by_pole: Dict[str, float] = {}
    vdrop_by_fd: Dict[Tuple[str, str], float] = {}
    span_i_seg: Dict[str, complex] = {}
    span_r_coeff: Dict[str, float] = {}
    total_loss_kw = 0.0
    tr_branch_loss_kw = 0.0
    max_vdrop_pct = 0.0
    total_p_src_kw = 0.0
    total_q_src_kvar = 0.0

    # Coupled Forward-Backward Sweep (BFS) across feeders:
    # Detect any feeder branch that roots mid-line on another feeder's pole (e.g. CA6 -> B7..RB12)
    # without inventing fake parallel circuits upstream, so current propagates upstream to TBA_TU
    # and downstream voltage drop inherits directly from the physical hub node.
    active_orders: Dict[str, List[Tuple[str, Optional[str], int]]] = {}
    active_nodes_by_fd: Dict[str, Set[str]] = {}
    fd_children_by_fd: Dict[str, Dict[str, List[str]]] = {}
    for fd, order in orders.items():
        ao = [(cur, par, dpt) for cur, par, dpt in order if cur not in excl]
        active_orders[fd] = ao
        anodes = {cur for cur, _, _ in ao}
        active_nodes_by_fd[fd] = anodes
        fch: Dict[str, List[str]] = defaultdict(list)
        for cur, par, _ in ao:
            if par is not None and par in anodes:
                fch[par].append(cur)
        fd_children_by_fd[fd] = fch

    # mid_line_hosts maps (child_fd, root_pole) -> (host_fds, anchor_pole, is_same_pole)
    mid_line_hosts: Dict[Tuple[str, str], Tuple[List[str], str, bool]] = {}
    feeder_deps: Dict[str, Set[str]] = defaultdict(set)
    for fd, ao in active_orders.items():
        if fd == "TBA_TU":
            continue
        for cur, par, _ in ao:
            if par is None:
                hosts = [
                    ofd for ofd, oao in active_orders.items()
                    if ofd != fd and ofd != "TBA_TU"
                    and cur in active_nodes_by_fd[ofd]
                    and any(oc == cur and op is not None and op in active_nodes_by_fd[ofd] for oc, op, _ in oao)
                ]
                if hosts:
                    mid_line_hosts[(fd, cur)] = (sorted(hosts), cur, True)
                    feeder_deps[fd].update(hosts)
                else:
                    par_phys = (pole_map.get(cur) or {}).get("_phys_parent")
                    if par_phys:
                        hosts2 = [
                            ofd for ofd in active_nodes_by_fd
                            if ofd != fd and ofd != "TBA_TU" and par_phys in active_nodes_by_fd[ofd]
                        ]
                        if hosts2:
                            mid_line_hosts[(fd, cur)] = (sorted(hosts2), par_phys, False)
                            feeder_deps[fd].update(hosts2)

    # Topological order: hosts before dependent child feeders
    feeder_topo_order: List[str] = []
    _vis_topo: Set[str] = set()
    _vis_stack: Set[str] = set()

    def _topo_visit(f_name: str) -> None:
        if f_name in _vis_topo or f_name in _vis_stack:
            return
        _vis_stack.add(f_name)
        for h_f in sorted(feeder_deps.get(f_name, set())):
            _topo_visit(h_f)
        _vis_stack.discard(f_name)
        _vis_topo.add(f_name)
        feeder_topo_order.append(f_name)

    for fd in active_orders.keys():
        _topo_visit(fd)

    def _sh_div_for(node_id: str) -> float:
        if node_id in sh_map:
            return float(max(1, len(sh_map[node_id])))
        return 1.0

    # Complex BFS iterations across coupled feeders (bottom-up current -> top-down voltage)
    v_node_by_fd: Dict[str, Dict[str, complex]] = {
        fd: {cur: v_root_c for cur, _, _ in active_orders[fd]}
        for fd in feeder_topo_order
    }
    i_br_by_fd: Dict[str, Dict[str, complex]] = {}
    fd_losses_map: Dict[str, float] = {fd: 0.0 for fd in feeder_topo_order}
    fd_tr_losses_map: Dict[str, float] = {fd: 0.0 for fd in feeder_topo_order}

    for _ in range(6):
        i_br_by_fd = {}
        injected_i_to_host: Dict[Tuple[str, str], complex] = defaultdict(complex)
        for fd in reversed(feeder_topo_order):
            ao = active_orders[fd]
            if not ao:
                continue
            fch = fd_children_by_fd[fd]
            v_node_fd = v_node_by_fd[fd]
            i_br: Dict[str, complex] = {}
            for cur, _, _ in reversed(ao):
                sk = own_kva.get(cur, 0.0) / _sh_div_for(cur)
                s_va = sk * 1000.0 * complex(cosfi, sinfi)
                v_c = v_node_fd[cur] * v_ph_v
                if abs(v_c) > 1.0:
                    if is_single_phase_station:
                        i_self = (s_va / v_c).conjugate()
                    else:
                        i_self = ((s_va / 3.0) / v_c).conjugate()
                else:
                    i_self = complex(0.0, 0.0)
                i_sum = (
                    i_self
                    + sum((i_br.get(ch, complex(0.0, 0.0)) for ch in fch.get(cur, [])), complex(0.0, 0.0))
                    + injected_i_to_host.get((fd, cur), complex(0.0, 0.0))
                )
                i_br[cur] = i_sum
                if (fd, cur) in mid_line_hosts:
                    hosts, anchor_p, _ = mid_line_hosts[(fd, cur)]
                    share_i = i_sum / float(len(hosts))
                    for hfd in hosts:
                        injected_i_to_host[(hfd, anchor_p)] += share_i
            i_br_by_fd[fd] = i_br

        max_dv = 0.0
        for fd in feeder_topo_order:
            ao = active_orders[fd]
            if not ao:
                fd_losses_map[fd] = 0.0
                fd_tr_losses_map[fd] = 0.0
                continue
            v_node_fd = v_node_by_fd[fd]
            i_br = i_br_by_fd.get(fd, {})
            fd_loss = 0.0
            fd_tr_loss = 0.0
            for cur, par, _ in ao:
                v_par_override = None
                if par is None and (fd, cur) in mid_line_hosts:
                    hosts, anchor_p, is_same_p = mid_line_hosts[(fd, cur)]
                    v_hub = sum((v_node_by_fd[hfd].get(anchor_p, v_root_c) for hfd in hosts), complex(0.0, 0.0)) / float(len(hosts))
                    if is_same_p:
                        max_dv = max(max_dv, abs(v_hub - v_node_fd[cur]))
                        v_node_fd[cur] = v_hub
                        seg_key = cur if cur.startswith("__TR_") else f"{fd}::{cur}"
                        span_i_seg[seg_key] = complex(0.0, 0.0)
                        span_r_coeff[seg_key] = 0.0
                        continue
                    v_par_override = v_hub
                l_km = span_km_map.get((fd, cur), span_km_map.get(cur, 0.04))
                seg_sp = sp_map.get((fd, cur), sp_map.get(cur, spec))
                r50_seg = _r1_at_50c(seg_sp)
                x1_seg = float(seg_sp["x1"])
                z_seg = complex(r50_seg * l_km, x1_seg * l_km)
                i_seg = i_br.get(cur, complex(0.0, 0.0))
                is_1p = bool(is_single_phase_station or seg_sp.get("is_1p"))
                v_par = v_par_override if v_par_override is not None else (v_node_fd.get(par, v_root_c) if (par and par in v_node_fd) else v_root_c)
                dv_v = (i_seg * z_seg) * (2.0 if is_1p else 1.0)
                v_new = v_par - (dv_v / v_ph_v)
                max_dv = max(max_dv, abs(v_new - v_node_fd[cur]))
                v_node_fd[cur] = v_new
                mult = 2.0 if is_1p else (3.0 * max(1.0, float(k_kcb)))
                r_coeff = mult * (r50_seg * l_km) / 1000.0
                seg_l = (abs(i_seg) ** 2) * r_coeff
                seg_key = cur if cur.startswith("__TR_") else f"{fd}::{cur}"
                span_i_seg[seg_key] = i_seg
                span_r_coeff[seg_key] = r_coeff
                fd_loss += seg_l
                if cur.startswith("__TR_"):
                    fd_tr_loss += seg_l
            fd_losses_map[fd] = fd_loss
            fd_tr_losses_map[fd] = fd_tr_loss
        if max_dv < 1e-4:
            break

    for fd in feeder_topo_order:
        ao = active_orders[fd]
        if not ao:
            feeder_losses[fd] = 0.0
            continue
        v_node_fd = v_node_by_fd[fd]
        i_br = i_br_by_fd.get(fd, {})
        p_fd_src = 0.0
        q_fd_src = 0.0
        for cur, _, _ in ao:
            seg_sp = sp_map.get((fd, cur), sp_map.get(cur, spec))
            is_1p = bool(is_single_phase_station or seg_sp.get("is_1p"))
            span_is_1p[cur] = is_1p
            i_cur = i_br.get(cur, complex(0.0, 0.0))
            i_amp_val = round(abs(i_cur), 1)
            branch_currents_a[cur] = i_amp_val
            branch_currents_by_fd[(fd, cur)] = i_amp_val
            drop_pct = max(0.0, (1.0 - abs(v_node_fd[cur])) * 100.0)
            vdrop_by_pole[cur] = max(vdrop_by_pole.get(cur, 0.0), drop_pct) if cur in vdrop_by_pole else drop_pct
            vdrop_by_fd[(fd, cur)] = drop_pct
            if drop_pct > max_vdrop_pct:
                max_vdrop_pct = drop_pct
            sk = own_kva.get(cur, 0.0) / _sh_div_for(cur)
            p_fd_src += sk * cosfi
            q_fd_src += sk * sinfi

        fd_loss = fd_losses_map.get(fd, 0.0)
        feeder_losses[fd] = fd_loss
        total_loss_kw += fd_loss
        tr_branch_loss_kw += fd_tr_losses_map.get(fd, 0.0)
        total_p_src_kw += p_fd_src + fd_loss
        total_q_src_kvar += q_fd_src

    return {
        "total_loss_kw": total_loss_kw,
        "tr_branch_loss_kw": tr_branch_loss_kw,
        "max_vdrop_pct": max_vdrop_pct,
        "feeder_losses": feeder_losses,
        "vdrop_by_pole": vdrop_by_pole,
        "vdrop_by_fd": vdrop_by_fd,
        "branch_currents_a": branch_currents_a,
        "branch_currents_by_fd": branch_currents_by_fd,
        "span_is_1p": span_is_1p,
        "span_i_seg": span_i_seg,
        "span_r_coeff": span_r_coeff,
        "p_source_kw": total_p_src_kw,
        "q_source_kvar": total_q_src_kvar,
    }


def _build_lv_tree_and_bfs(
    poles: List[Dict[str, Any]],
    loads: Dict[str, Dict[str, Any]],
    station_kva: float,
    station_lat: Optional[float],
    station_lon: Optional[float],
    spec: Dict[str, Any],
    cosfi: float = 0.95,
    branch_spec: Optional[Dict[str, Any]] = None,
    feeder_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    conn: Any = None,
    ma_diem_do: str = "",
    ttht_ma_tram: str = "",
    explicit_feeder_wires: Optional[Dict[str, str]] = None,
    default_trunk_wire: str = "ABC70",
    default_branch_wire: str = "ABC50",
    k_kcb: float = 1.0,
    vdrop_cal_kva: float = 0.0,
    station_sdm_kva: float = 0.0,
    extra_span_overrides: Optional[Dict[Tuple[str, str], str]] = None,
    is_single_phase_station: Optional[bool] = None,
    extra_topo_override: Optional[Dict[str, Any]] = None,
    extra_topo_overrides_by_station: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construct feeder radial trees, run Auto-Scale Load Calibration & iterative BFS (50°C)."""
    sdm_val = float(station_sdm_kva or 0.0)
    if sdm_val <= 0 and conn is not None and ma_diem_do:
        try:
            r_sdm = conn.execute("SELECT sdm FROM master_tba WHERE ma_diem_do=?", (ma_diem_do,)).fetchone()
            if r_sdm and r_sdm["sdm"]:
                sdm_val = float(r_sdm["sdm"])
        except Exception:
            pass

    # Load user-saved topology overrides (v1/v2) + merge any live preview patch
    raw_topo_src: Any = {}
    if conn is not None and ma_diem_do:
        try:
            ensure_repair_tables(conn)
            ov_row = conn.execute("SELECT override_json, note, updated_at FROM lv_topology_overrides WHERE ma_diem_do=?", (ma_diem_do,)).fetchone()
            if ov_row and ov_row["override_json"]:
                raw_topo_src = json.loads(ov_row["override_json"]) or {}
                raw_topo_src["_note"] = ov_row["note"] or ""
                raw_topo_src["_updated_at"] = ov_row["updated_at"] or ""
        except Exception:
            raw_topo_src = {}
    if extra_topo_overrides_by_station and ma_diem_do and ma_diem_do in extra_topo_overrides_by_station:
        raw_topo_src = extra_topo_overrides_by_station[ma_diem_do]
    elif extra_topo_override is not None:
        raw_topo_src = extra_topo_override

    topo_ov = parse_topo_override(raw_topo_src)
    ov_phase_mode = str(topo_ov.get("phase_mode_override") or "auto").upper()
    if ov_phase_mode == "1P":
        is_1p_station = True
    elif ov_phase_mode == "3P":
        is_1p_station = False
    elif is_single_phase_station is None:
        is_1p_station = _is_station_1p(conn, ma_diem_do, sdm_val=sdm_val)
    else:
        is_1p_station = bool(is_single_phase_station)
    v_root_pu = _calc_mba_vroot_pu(station_kva, sdm_val, cosfi)

    # Stage 1 normalization: TBA coords, added/merged/deleted poles, GPS coords, and synced loads
    poles, loads, station_lat, station_lon, _naming_errors, _stale_notes = resolve_effective_station_poles_and_loads(
        conn, ma_diem_do, poles, loads, station_lat, station_lon, topo_ov
    )
    ov_feeder_wires = {
        k: v for k, v in (topo_ov.get("feeder_wire_overrides") or {}).items()
        if v and v != "AUTO"
    }
    if ov_feeder_wires or explicit_feeder_wires:
        merged_explicit_fw: Dict[str, str] = dict(ov_feeder_wires)
        for fk, fv in (explicit_feeder_wires or {}).items():
            if fv:
                merged_explicit_fw[fk] = fv
        explicit_feeder_wires = merged_explicit_fw
        feeder_specs = dict(feeder_specs or {})
        for fk, fv in merged_explicit_fw.items():
            if fv in CONDUCTOR_SPECS and fk not in feeder_specs:
                feeder_specs[fk] = CONDUCTOR_SPECS[fv]

    pole_map = {p["so_cot"]: dict(p) for p in poles}
    for _sc_p, _p_obj in pole_map.items():
        _lk_p = (_p_obj.get("lk_type") or "").strip().upper()
        if _lk_p in ("SPUBLIC", "SPRIVATE") and not _get_pole_feeders(_sc_p):
            _p_obj["feeder"] = "TBA_TU"

    ov_root_pole = str(topo_ov.get("root_pole") or "").strip()
    ov_pole_feeders: Dict[str, Set[str]] = {
        str(k).strip(): {x.strip().upper() for x in str(v).split(",") if x.strip()}
        for k, v in (topo_ov.get("pole_feeders") or {}).items()
        if str(k).strip()
    }
    ov_connect_edges: List[Tuple[str, str]] = [
        (str(pair[0]).strip(), str(pair[1]).strip())
        for pair in (topo_ov.get("connect_edges") or [])
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    ]
    ov_remove_set: Set[Tuple[str, str]] = {
        ek for pair in (topo_ov.get("remove_edges") or [])
        for ek in [_norm_edge_key(pair[0], pair[1])] if ek
    }
    ov_open_list: List[Tuple[str, str]] = [
        (str(pair[0]).strip(), str(pair[1]).strip())
        for pair in (topo_ov.get("open_switches") or [])
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and str(pair[0]).strip() and str(pair[1]).strip()
    ]
    ov_open_set: Set[Tuple[str, str]] = {
        ek for pair in ov_open_list
        for ek in [_norm_edge_key(pair[0], pair[1])] if ek
    }
    ov_dismissed_set: Set[str] = {str(x).strip() for x in (topo_ov.get("dismissed_anomalies") or []) if str(x).strip()}
    def _effective_feeders(sc_name: str) -> Set[str]:
        if sc_name in ov_pole_feeders and ov_pole_feeders[sc_name]:
            return set(ov_pole_feeders[sc_name])
        return _get_pole_feeders(sc_name)
    total_weight = sum(float(l.get("load_weight") or 0) for l in loads.values())
    if total_weight <= 0:
        total_weight = float(max(1, len(poles)))
        use_equal = True
    else:
        use_equal = False

    undirected_adj: Dict[str, List[str]] = defaultdict(list)
    all_raw_edges: List[Tuple[str, str]] = []
    seen_raw_edges: Set[Tuple[str, str]] = set()
    tie_switches: List[Dict[str, Any]] = []
    candidate_tie_edges: List[Tuple[str, str, Set[str], Set[str]]] = []
    filtered_collision_edges: List[Tuple[str, str, float]] = []

    def _raw_pair_dist_m(u: str, v: str) -> Optional[float]:
        pu, pv = pole_map.get(u) or {}, pole_map.get(v) or {}
        if pu.get("lat") and pu.get("lon") and pv.get("lat") and pv.get("lon"):
            try:
                return haversine_km(float(pu["lat"]), float(pu["lon"]), float(pv["lat"]), float(pv["lon"])) * 1000.0
            except Exception:
                return None
        return None

    raw_nb_lookup: Dict[str, List[str]] = {}
    raw_nb_sets: Dict[str, Set[str]] = {}
    lk1_pairs: List[Tuple[str, str]] = []
    lk3_pairs: List[Tuple[str, str]] = []
    seen_lk1: Set[Tuple[str, str]] = set()
    for sc, p in pole_map.items():
        neighbors_raw = []
        ln_vals = [x.strip() for x in (p.get("lk_next") or "").split("$") if x.strip() and x.strip() in pole_map and x.strip() != sc]
        lp_vals = [x.strip() for x in (p.get("lk_prev") or "").split("$") if x.strip() and x.strip() in pole_map and x.strip() != sc]
        for ref in ln_vals:
            ek1 = tuple(sorted((sc, ref)))
            if ek1 in ov_remove_set or ek1 in ov_open_set:
                continue
            if ek1 not in seen_lk1:
                seen_lk1.add(ek1)
                lk1_pairs.append((sc, ref))
        for ref in lp_vals:
            ek3 = tuple(sorted((sc, ref)))
            if ek3 in ov_remove_set or ek3 in ov_open_set:
                continue
            lk3_pairs.append((sc, ref))
        neighbors_raw.extend(ref for ref in ln_vals if tuple(sorted((sc, ref))) not in ov_remove_set and tuple(sorted((sc, ref))) not in ov_open_set)
        neighbors_raw.extend(ref for ref in lp_vals if tuple(sorted((sc, ref))) not in ov_remove_set and tuple(sorted((sc, ref))) not in ov_open_set)
        raw_nb_lookup[sc] = list(dict.fromkeys(neighbors_raw))
        raw_nb_sets[sc] = set(raw_nb_lookup[sc])

    def _span_cost(u: str, v: str) -> Tuple[int, float]:
        recip = (v in raw_nb_sets.get(u, ())) and (u in raw_nb_sets.get(v, ()))
        dm = _raw_pair_dist_m(u, v)
        return (0 if recip else 1, round(dm if dm is not None else 40.0, 2))

    def _has_other_local_nb(u: str, exclude_v: str, max_local_m: float = 150.0) -> bool:
        for cand in raw_nb_lookup.get(u, []):
            if cand == exclude_v:
                continue
            dc = _raw_pair_dist_m(u, cand)
            if dc is not None and dc <= max_local_m:
                return True
        return False

    # Match ttht.cpc.vn drawing rule: LK_COT1 (lk_next) defines official spans;
    # LK_COT3 (lk_prev) only rescues genuinely isolated poles/branches lacking LK_COT1 (never re-introduces stale chords/cross-station collisions).
    uf_parent: Dict[str, str] = {sc: sc for sc in pole_map}

    def _uf_find(x: str) -> str:
        while uf_parent[x] != x:
            uf_parent[x] = uf_parent[uf_parent[x]]
            x = uf_parent[x]
        return x

    def _uf_union(a: str, b: str) -> bool:
        ra, rb = _uf_find(a), _uf_find(b)
        if ra != rb:
            uf_parent[ra] = rb
            return True
        return False

    seen_collision_pairs: Set[Tuple[str, str]] = set()

    def _register_pair(sc: str, nb_sc: str, require_disconnected: bool = False) -> None:
        ek = tuple(sorted((sc, nb_sc)))
        d_raw = _raw_pair_dist_m(sc, nb_sc)
        f_cur = _effective_feeders(sc)
        f_nb = _effective_feeders(nb_sc)
        is_r_cur = sc.upper().startswith("R")
        is_cross_fd = bool(not is_r_cur and not nb_sc.upper().startswith("R") and f_cur and f_nb and not (f_cur & f_nb))
        is_collision = bool(
            d_raw is not None
            and ((d_raw > 220.0 and _has_other_local_nb(sc, nb_sc) and _has_other_local_nb(nb_sc, sc))
                 or (is_cross_fd and d_raw > 160.0 and _has_other_local_nb(sc, nb_sc) and _has_other_local_nb(nb_sc, sc)))
        )
        if is_collision:
            if ek not in seen_collision_pairs:
                seen_collision_pairs.add(ek)
                filtered_collision_edges.append((sc, nb_sc, round(d_raw or 0.0, 1)))
            return
        if require_disconnected and _uf_find(sc) == _uf_find(nb_sc):
            return
        _uf_union(sc, nb_sc)
        if ek not in seen_raw_edges:
            seen_raw_edges.add(ek)
            all_raw_edges.append((sc, nb_sc))
            if is_cross_fd:
                candidate_tie_edges.append((sc, nb_sc, f_cur, f_nb))
                return
        if not is_cross_fd:
            undirected_adj[sc].append(nb_sc)
            undirected_adj[nb_sc].append(sc)

    for sc, nb_sc in lk1_pairs:
        _register_pair(sc, nb_sc, require_disconnected=False)
    # Apply explicit user connect_edges BEFORE reachability & LK_COT3 fallback
    for sc_a, sc_b in ov_connect_edges:
        if sc_a in pole_map and sc_b in pole_map and sc_a != sc_b:
            ek = tuple(sorted((sc_a, sc_b)))
            _uf_union(sc_a, sc_b)
            if ek not in seen_raw_edges:
                seen_raw_edges.add(ek)
                all_raw_edges.append((sc_a, sc_b))
            undirected_adj[sc_a].append(sc_b)
            undirected_adj[sc_b].append(sc_a)
    # Record user open switches (normally-open NO inter-feeder / tie points) without energizing them in BFS
    for sc_a, sc_b in ov_open_list:
        if sc_a in pole_map and sc_b in pole_map and sc_a != sc_b:
            f_a_op = _effective_feeders(sc_a) or {str(pole_map[sc_a].get("feeder") or "?").upper()}
            f_b_op = _effective_feeders(sc_b) or {str(pole_map[sc_b].get("feeder") or "?").upper()}
            tie_switches.append({
                "from": sc_a,
                "to": sc_b,
                "feeders": f"{','.join(sorted(f_a_op))}↔{','.join(sorted(f_b_op))}",
                "is_open_switch": True,
            })
    # Sort LK_COT3-only fallback candidates by shortest GPS span so isolated poles bridge via nearest physical link
    lk3_unique: List[Tuple[float, str, str]] = []
    seen_lk3_cand: Set[Tuple[str, str]] = set()
    for sc, nb_sc in lk3_pairs:
        ek = tuple(sorted((sc, nb_sc)))
        if ek in seen_lk1 or ek in seen_lk3_cand:
            continue
        seen_lk3_cand.add(ek)
        d_raw = _raw_pair_dist_m(sc, nb_sc)
        lk3_unique.append((d_raw if d_raw is not None else 40.0, ek[0], ek[1]))
    lk3_unique.sort()
    for _, sc, nb_sc in lk3_unique:
        _register_pair(sc, nb_sc, require_disconnected=True)

    # Only treat a cross-feeder edge as a normally-open Tie-Switch if BOTH endpoints
    # already have a path to TBA_TU (i.e. it genuinely closes a loop, per PSSAdept-6).
    # Hub-fed links like CA1 <-> B2 or CA1 <-> B1/1 remain energized feed edges.
    if candidate_tie_edges:
        tba_seeds = [
            sc for sc in pole_map
            if (ov_root_pole and sc == ov_root_pole)
            or (pole_map[sc].get("feeder") or "").strip().upper() == "TBA_TU"
            or _extract_feeder_name(sc) == "TBA_TU"
        ]
        if not tba_seeds and pole_map and station_lat and station_lon:
            gps_p = [sc for sc, po in pole_map.items() if po.get("lat") and po.get("lon")]
            if gps_p:
                tba_seeds = [min(gps_p, key=lambda sc: haversine_km(station_lat, station_lon, pole_map[sc]["lat"], pole_map[sc]["lon"]))]
        reach_set: Set[str] = set()
        if tba_seeds:
            tq: deque[str] = deque(tba_seeds)
            while tq:
                u = tq.popleft()
                if u in reach_set:
                    continue
                reach_set.add(u)
                for v in undirected_adj.get(u, []):
                    if v not in reach_set:
                        tq.append(v)
        # Keep feeding edges that connect unreached branches first, then mark true loop ties
        changed = True
        remaining_ties = list(candidate_tie_edges)
        while changed and remaining_ties:
            changed = False
            next_rem = []
            for sc, nb_sc, f_cur, f_nb in remaining_ties:
                if tba_seeds and ((sc in reach_set) != (nb_sc in reach_set)):
                    undirected_adj[sc].append(nb_sc)
                    undirected_adj[nb_sc].append(sc)
                    changed = True
                    start_n = nb_sc if sc in reach_set else sc
                    tq2: deque[str] = deque([start_n])
                    while tq2:
                        u = tq2.popleft()
                        if u in reach_set:
                            continue
                        reach_set.add(u)
                        for v in undirected_adj.get(u, []):
                            if v not in reach_set:
                                tq2.append(v)
                else:
                    next_rem.append((sc, nb_sc, f_cur, f_nb))
            remaining_ties = next_rem
        for sc, nb_sc, f_cur, f_nb in remaining_ties:
            tie_switches.append({"from": sc, "to": nb_sc, "feeders": f"{','.join(sorted(f_cur))}↔{','.join(sorted(f_nb))}"})

    for k in list(undirected_adj.keys()):
        undirected_adj[k] = list(dict.fromkeys(undirected_adj[k]))

    # Identify true substation/cabinet root nodes (SPUBLIC/SPRIVATE) so they NEVER enter
    # shared_poles_map, feeder orders, or cut_options (preventing inverted TBA trees).
    true_tba_nodes: Set[str] = {
        sc for sc in pole_map
        if (
            (pole_map[sc].get("lk_type") or "").strip().upper() in ("SPUBLIC", "SPRIVATE")
            and not _get_pole_feeders(sc)
        )
        or (
            (pole_map[sc].get("feeder") or "").strip().upper() == "TBA_TU"
            and (pole_map[sc].get("lk_type") or "").strip().upper() not in ("P", "D", "R", "T")
            and not _get_pole_feeders(sc)
        )
    }
    if ov_root_pole and ov_root_pole in pole_map:
        true_tba_nodes.add(ov_root_pole)

    single_pole_feeders: Set[str] = {
        _extract_feeder_name(k, (pole_map[k].get("lk_type") or ""))
        for k in pole_map
        if len(_get_pole_feeders(k)) == 1 and k not in true_tba_nodes
    }

    # Resolve feeder of external 'R...' boundary poles and identify shared multi-feeder poles (>= 2 feeders, incl. ABC and R-prefixed)
    pole_feeder: Dict[str, str] = {}
    shared_poles_map: Dict[str, Set[str]] = {}
    for sc in pole_map:
        if sc in true_tba_nodes:
            pole_feeder[sc] = "TBA_TU"
            continue
        if sc in ov_pole_feeders and ov_pole_feeders[sc]:
            fset = set(ov_pole_feeders[sc])
            if "TBA_TU" in fset or len(fset) >= 2:
                if len(fset - {"TBA_TU"}) >= 2:
                    shared_poles_map[sc] = set(fset - {"TBA_TU"})
                    pole_feeder[sc] = sorted(shared_poles_map[sc])[0]
                else:
                    pole_feeder[sc] = next(iter(fset))
                continue
            pole_feeder[sc] = next(iter(fset))
            continue
        fset = _get_pole_feeders(sc)
        if len(fset) >= 2:
            adj_f = {f for nb in undirected_adj.get(sc, []) for f in _effective_feeders(nb)}
            adj_real_f = adj_f - {"TBA_TU"}
            db_fd = (pole_map[sc].get("feeder") or "").strip().upper()
            touches_tba_hub = any(nb in true_tba_nodes for nb in undirected_adj.get(sc, []))
            missing_fset_letters = fset - adj_real_f
            # Handle hub poles named e.g. CA1 connecting TBA -> A2 + B1/2 when feeder 'C' doesn't exist separately
            if (
                touches_tba_hub
                and len(adj_real_f) >= 2
                and (fset & adj_real_f)
                and missing_fset_letters
                and not (missing_fset_letters & single_pole_feeders)
            ):
                shared_poles_map[sc] = set(adj_real_f)
                pole_feeder[sc] = sorted(adj_real_f)[0]
            # Treat as shared multi-feeder pole if >= 2 feeders attach, 3-feeder prefix (e.g. ABC1..), or R-prefixed shared pole touching its branch
            elif (
                len(fset & adj_f) >= 2
                or len(fset) >= 3
                or (sc.upper().startswith("R") and len(fset & adj_f) >= 1)
                or (not db_fd and any(f in adj_f for f in fset))
            ):
                shared_poles_map[sc] = set(fset)
                pole_feeder[sc] = sorted(fset)[0]
            else:
                pole_feeder[sc] = db_fd if db_fd in ("A", "B", "C", "D") else _extract_feeder_name(sc)
        elif sc.upper().startswith("R"):
            parent_feeders = [_extract_feeder_name(nb, (pole_map[nb].get("lk_type") or "")) for nb in undirected_adj.get(sc, []) if not nb.upper().startswith("R") and _extract_feeder_name(nb, (pole_map[nb].get("lk_type") or "")) != "TBA_TU"]
            pole_feeder[sc] = parent_feeders[0] if parent_feeders else _extract_feeder_name(sc, (pole_map[sc].get("lk_type") or ""))
        else:
            pole_feeder[sc] = _extract_feeder_name(sc, (pole_map[sc].get("lk_type") or ""))

    # Global physical spanning tree from true TBA seeds (avoid mistaking line shared poles like CB4 with db.feeder='TBA_TU' as TBA hubs)
    tba_tu_poles = [
        sc for sc in pole_map
        if sc in true_tba_nodes
        or (not true_tba_nodes and pole_feeder.get(sc) == "TBA_TU")
        or (ov_root_pole and sc == ov_root_pole)
    ]
    # Prioritize true TTHT substation symbol node (SPUBLIC/SPRIVATE) closest to station GPS at front of tba_tu_poles
    def _tba_seed_rank(s: str) -> Tuple[int, float, str]:
        is_sub = 0 if (pole_map[s].get("lk_type") or "").strip().upper() in ("SPUBLIC", "SPRIVATE") else 1
        po_s = pole_map[s]
        d_s = haversine_km(station_lat, station_lon, po_s["lat"], po_s["lon"]) if (station_lat and station_lon and po_s.get("lat") and po_s.get("lon")) else 999.0
        return (is_sub, round(d_s, 4), s)
    tba_tu_poles.sort(key=_tba_seed_rank)
    if ov_root_pole and ov_root_pole in pole_map:
        phys_seeds = [ov_root_pole] + [s for s in tba_tu_poles if s != ov_root_pole]
    else:
        phys_seeds = list(tba_tu_poles)
    if not phys_seeds and pole_map:
        if station_lat and station_lon:
            near_p = [
                sc for sc, p_o in pole_map.items()
                if p_o.get("lat") and p_o.get("lon")
                and haversine_km(station_lat, station_lon, p_o["lat"], p_o["lon"]) * 1000.0 <= 45.0
            ]
            if near_p:
                phys_seeds = sorted(
                    near_p,
                    key=lambda sc: haversine_km(station_lat, station_lon, pole_map[sc]["lat"], pole_map[sc]["lon"]),
                )
            else:
                gps_poles = [sc for sc, p_o in pole_map.items() if p_o.get("lat") and p_o.get("lon")]
                if gps_poles:
                    phys_seeds = [min(gps_poles, key=lambda sc: haversine_km(station_lat, station_lon, pole_map[sc]["lat"], pole_map[sc]["lon"]))]
        if not phys_seeds:
            phys_seeds = [next(iter(pole_map.keys()))]
    import heapq
    tba_reachable: Set[str] = set()
    phys_depth: Dict[str, int] = {}
    phys_parent: Dict[str, str] = {}
    if phys_seeds:
        # Shortest reciprocal-span Dijkstra from true TBA seeds so one-way bypass shortcuts (e.g. RA7->A9 84m over RA7->A8->A9) never beat real local spans
        rq_h: List[Tuple[int, float, int, str, Optional[str], int]] = []
        _seq_r = 0
        for s_p in phys_seeds:
            _seq_r += 1
            heapq.heappush(rq_h, (0, 0.0, _seq_r, s_p, None, 0))
        while rq_h:
            ow_sum, dist_sum, _, cur_r, par_r, dpt_r = heapq.heappop(rq_h)
            if cur_r in tba_reachable:
                continue
            tba_reachable.add(cur_r)
            phys_depth[cur_r] = dpt_r
            if par_r is not None:
                phys_parent[cur_r] = par_r
                if par_r not in true_tba_nodes and cur_r not in true_tba_nodes:
                    pole_map[cur_r]["_phys_parent"] = par_r
            for nb_r in undirected_adj.get(cur_r, []):
                if nb_r not in tba_reachable:
                    ew_r, ed_r = _span_cost(cur_r, nb_r)
                    _seq_r += 1
                    heapq.heappush(rq_h, (ow_sum + ew_r, dist_sum + ed_r, _seq_r, nb_r, cur_r, dpt_r + 1))

    # Smart Hub Feeder Recovery: if a line hub/shared pole (e.g. CB1, BC1, CA6) is the physical parent
    # feeding a branch pole of another feeder, attach that feeder to shared_poles_map[hub] ONLY on
    # non-TBA poles (never promote a SPUBLIC/SPRIVATE substation node into shared_poles_map).
    for sc_c, par_h in phys_parent.items():
        fd_c = pole_feeder.get(sc_c)
        if not fd_c or fd_c == "TBA_TU" or sc_c.upper().startswith("R") or par_h in true_tba_nodes:
            continue
        if par_h in shared_poles_map or (pole_map.get(par_h, {}).get("feeder") or "").strip().upper() == "TBA_TU":
            if par_h in shared_poles_map:
                shared_poles_map[par_h].add(fd_c)
            elif phys_depth.get(par_h, 99) <= 1:
                # Hub pole with db.feeder=='TBA_TU' feeding multiple feeders (e.g. CB1 -> A2, B2, C2)
                child_fds = {pole_feeder.get(ch) for ch in undirected_adj.get(par_h, []) if phys_parent.get(ch) == par_h and pole_feeder.get(ch) not in (None, "TBA_TU")}
                if len(child_fds) >= 2:
                    shared_poles_map[par_h] = set(child_fds)
                    pole_feeder[par_h] = sorted(child_fds)[0]

    children: Dict[str, List[str]] = defaultdict(list)
    roots_by_feeder: Dict[str, List[str]] = defaultdict(list)
    all_feeders = sorted(set(pole_feeder.values()) | {f for fset in shared_poles_map.values() for f in fset})
    for fd in all_feeders:
        if fd == "TBA_TU":
            fd_poles = [p["so_cot"] for p in poles if p["so_cot"] in true_tba_nodes or pole_feeder.get(p["so_cot"]) == "TBA_TU"]
        else:
            fd_poles = [
                p["so_cot"] for p in poles
                if p["so_cot"] not in true_tba_nodes
                and (pole_feeder.get(p["so_cot"]) == fd or fd in shared_poles_map.get(p["so_cot"], set()))
            ]
        if not fd_poles:
            continue
        if fd == "TBA_TU":
            tba_only = [s for s in fd_poles if s in true_tba_nodes]
            roots_by_feeder[fd] = tba_only if tba_only else fd_poles[:1]
            continue
        # Pick true root closest to TBA (preferring directly touching TBA_TU / shared pole / <FD>1, else min GPS distance to TBA)
        def _root_rank(sc_name: str) -> Tuple[int, int, float, int]:
            touches_tba = 0 if any(nb_t in true_tba_nodes for nb_t in undirected_adj.get(sc_name, [])) else 1
            is_first = 0 if (sc_name == f"{fd}1" or sc_name in shared_poles_map) else 1
            p_obj = pole_map[sc_name]
            dist = haversine_km(station_lat, station_lon, p_obj["lat"], p_obj["lon"]) if (station_lat and station_lon and p_obj.get("lat") and p_obj.get("lon")) else 999.0
            return (touches_tba, is_first, dist, len(sc_name))

        # Include every pole of this feeder directly fed from TBA_TU or another feeder's hub pole
        # (e.g. T917 -> CA1 -> both B2 and B1/1, or T170 -> CA1 and C1) so connected branches stay properly rooted.
        entry_roots = [
            sc_e for sc_e in fd_poles
            if any(
                (nb_e in true_tba_nodes or (pole_feeder.get(nb_e) != fd and fd not in shared_poles_map.get(nb_e, set())))
                and (not tba_tu_poles or nb_e in tba_reachable)
                for nb_e in undirected_adj.get(sc_e, [])
            )
        ]
        if entry_roots:
            entry_roots.sort(key=lambda sc_e: (0 if any(nb_t in true_tba_nodes for nb_t in undirected_adj.get(sc_e, [])) else 1, phys_depth.get(sc_e, 999), _root_rank(sc_e)))
            roots_by_feeder[fd] = entry_roots
        else:
            roots_by_feeder[fd] = [min(fd_poles, key=lambda sc_e: (phys_depth.get(sc_e, 999), _root_rank(sc_e)))]

    # Initial pole kVA & 3P customer count (shared 2-feeder poles split 50/50 per PSSAdept-6)
    base_kva: Dict[str, float] = {}
    own_c3: Dict[str, int] = {}
    own_cust: Dict[str, int] = {}
    for sc in pole_map:
        ld = loads.get(sc, {})
        w = 1.0 if use_equal else float(ld.get("load_weight") or 0.0)
        base_kva[sc] = station_kva * (w / total_weight) if total_weight > 0 else 0.0
        c1 = int(ld.get("cust_1p") or 0)
        c3 = int(ld.get("cust_3p") or 0)
        own_c3[sc] = c3
        own_cust[sc] = c1 + c3

    orders: Dict[str, List[Tuple[str, Optional[str], int]]] = {}
    pole_subtree_kva: Dict[str, float] = {}
    pole_subtree_cust: Dict[str, int] = {}
    pole_subtree_list: Dict[str, List[str]] = {}
    pole_depth: Dict[str, int] = {}
    span_km_map: Dict[Any, float] = {}
    span_spec_map: Dict[Any, Dict[str, Any]] = {}
    island_poles: List[str] = []

    for fd in all_feeders:
        if fd == "TBA_TU":
            fd_poles = [p["so_cot"] for p in poles if p["so_cot"] in true_tba_nodes or pole_feeder.get(p["so_cot"]) == "TBA_TU"]
        else:
            fd_poles = [
                p["so_cot"] for p in poles
                if p["so_cot"] not in true_tba_nodes
                and (pole_feeder.get(p["so_cot"]) == fd or fd in shared_poles_map.get(p["so_cot"], set()))
            ]
        fd_roots = roots_by_feeder.get(fd) or (fd_poles[:1] if fd_poles else [])
        visited: Set[str] = set()
        order: List[Tuple[str, Optional[str], int]] = []
        # Traverse sequentially from closest-to-TBA root so downstream shared poles never hijack upstream parents
        for r_root in fd_roots:
            if r_root in visited:
                continue
            # Prim's minimum-span tree prioritized by (reciprocity, span length, parent depth)
            # so real pole-to-pole chains (e.g. RA7->A8->A9, A1/8->AA1/8->A1/8/1->A1/8/2) always win over bypass chords.
            qh: List[Tuple[int, float, int, int, str, Optional[str], int]] = []
            _seq_f = 0
            heapq.heappush(qh, (0, 0.0, 0, _seq_f, r_root, None, 1))
            while qh:
                _, _, _, _, cur, par, dpt = heapq.heappop(qh)
                if cur in visited:
                    continue
                visited.add(cur)
                if par is not None and cur not in children[par]:
                    children[par].append(cur)
                pole_depth[cur] = dpt
                order.append((cur, par, dpt))
                nbs_fd = [
                    ch for ch in undirected_adj.get(cur, [])
                    if ch not in visited
                    and (fd == "TBA_TU" or ch not in true_tba_nodes)
                    and (pole_feeder.get(ch) == fd or fd in shared_poles_map.get(ch, set()))
                ]
                for ch in nbs_fd:
                    ow_c, dm_c = _span_cost(cur, ch)
                    dir_pen = 0 if phys_depth.get(ch, 999) >= phys_depth.get(cur, 0) else 1
                    _seq_f += 1
                    heapq.heappush(qh, (ow_c, dm_c, dir_pen, _seq_f, ch, cur, dpt + 1))
        for leftover in fd_poles:
            if leftover not in visited:
                visited.add(leftover)
                pole_depth[leftover] = 1
                order.append((leftover, None, 1))
                island_poles.append(leftover)
        orders[fd] = order

        for cur, par, _ in order:
            p_cur = pole_map[cur]
            lat_c, lon_c = p_cur.get("lat"), p_cur.get("lon")
            _phys_p = phys_parent.get(cur)
            eff_par = par or (_phys_p if (_phys_p and _phys_p not in true_tba_nodes) else None)
            if eff_par and eff_par in pole_map and pole_map[eff_par].get("lat") and lat_c:
                skm = _exact_gps_dist_km(pole_map[eff_par]["lat"], pole_map[eff_par]["lon"], lat_c, lon_c)
                skm_clamped = max(0.002, min(0.5, skm))
            elif (
                par is None
                and _phys_p
                and _phys_p in true_tba_nodes
                and _phys_p in pole_map
                and pole_map[_phys_p].get("lat")
                and lat_c
            ):
                skm = _exact_gps_dist_km(pole_map[_phys_p]["lat"], pole_map[_phys_p]["lon"], lat_c, lon_c)
                skm_clamped = max(0.002, min(0.5, skm))
            elif par is None and (
                cur in phys_seeds
                or (ov_root_pole and cur == ov_root_pole)
                or cur in true_tba_nodes
            ):
                # Root substation pole: only ~2m riser cable from transformer to LV cabinet
                skm_clamped = 0.002
            elif station_lat and station_lon and lat_c:
                skm = _exact_gps_dist_km(station_lat, station_lon, lat_c, lon_c)
                skm_clamped = max(0.002, min(0.5, skm))
            else:
                skm_clamped = 0.04
            span_km_map[cur] = skm_clamped
            span_km_map[(fd, cur)] = skm_clamped
            if feeder_specs and fd in feeder_specs:
                sp_init = feeder_specs[fd]
            elif "/" in cur and branch_spec is not None and not feeder_specs:
                sp_init = branch_spec
            else:
                sp_init = spec
            span_spec_map[cur] = sp_init
            span_spec_map[(fd, cur)] = sp_init

    # 4-Tier Conductor Resolution Engine (Tier 1 GIS/User -> Tier 2 BM2 2027 -> Tier 3 ΔU -> Tier 4 Imax)
    resolved_cond: Dict[str, Any] = {
        "feeder_wire_info": {},
        "span_wire_map": {},
        "has_tier4_estimate": False,
    }
    span_wire_meta: Dict[Tuple[str, str], Dict[str, Any]] = {}
    bm2_ref_map: Dict[str, Dict[str, Any]] = {}
    wire_suspect_notes: List[Tuple[str, str, str, float]] = []
    pvd_rows_raw: List[Dict[str, Any]] = []
    if conn is not None and ma_diem_do:
        feeder_currents_est: Dict[str, float] = {}
        edges_meta: List[Dict[str, Any]] = []
        feeder_vdrop_inputs: Dict[str, Tuple[Any, ...]] = {}
        pole_vd_by_fd: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        try:
            from app.services.lv_conductor_resolver import get_bm2_station_wires
            bm2_ref_map = get_bm2_station_wires(conn, ttht_ma_tram)
        except Exception:
            bm2_ref_map = {}
        try:
            vd_rows = conn.execute(
                "SELECT feeder, vdrop_peak_pct, vdrop_sample_v, tba_kw_at_sample, sample_pole, sample_count FROM lv_feeder_vdrop_obs WHERE ma_diem_do=?",
                (ma_diem_do,),
            ).fetchall()
            vd_by_fd = {str(r["feeder"]).upper(): dict(r) for r in vd_rows}
        except Exception:
            vd_by_fd = {}
        pvd_rows_raw = []
        pole_effective_fd_map = dict(pole_feeder)
        try:
            # Check 30d TBA phase voltage spread and P95 kW to filter corrupted 1P/spike obs records
            _tba_spread = 0.0
            try:
                _spr_r = conn.execute(
                    "SELECT AVG(va_max) va, AVG(vb_max) vb, AVG(vc_max) vc FROM tba_daily_stats WHERE ma_diem_do=? AND stat_date >= date('now', '-30 day')",
                    (ma_diem_do,),
                ).fetchone()
                if _spr_r:
                    _vs_t = [float(x) for x in (_spr_r["va"], _spr_r["vb"], _spr_r["vc"]) if x and float(x) > 150.0]
                    if len(_vs_t) >= 2:
                        _tba_spread = max(_vs_t) - min(_vs_t)
            except Exception:
                _tba_spread = 0.0
            _p_ref_kw = max(5.0, float(vdrop_cal_kva or station_kva or 0.0) * float(cosfi or 0.95))

            def _clean_obs_row(row_d: Dict[str, Any], is_pole: bool = True) -> Optional[Dict[str, Any]]:
                pct = float(row_d.get("vdrop_peak_pct") or 0.0)
                dv_s = float(row_d.get("vdrop_sample_v") or 0.0)
                kw_s = float(row_d.get("tba_kw_at_sample") or 0.0)
                sc_k = str(row_d.get("so_cot") or row_d.get("sample_pole") or "").strip().upper()
                if kw_s > 0.5 and dv_s > 0.0:
                    _sc_ratio = _p_ref_kw / kw_s
                    if _sc_ratio > 4.0:
                        return None
                    _re_pct = round((dv_s / 230.0) * 100.0 * _sc_ratio, 2)
                    if pct >= 5.0 and _re_pct > 0.0 and pct > _re_pct * 1.8:
                        row_d["vdrop_peak_pct"] = _re_pct
                        pct = _re_pct
                if _tba_spread >= 10.0 and pct >= 8.0:
                    return None
                return row_d

            vd_by_fd = {k: v for k, v in ((k0, _clean_obs_row(dict(v0), False)) for k0, v0 in vd_by_fd.items()) if v is not None}

            pvd_rows = conn.execute(
                "SELECT feeder, so_cot, vdrop_peak_pct, vdrop_sample_v, tba_kw_at_sample, sample_count FROM lv_pole_vdrop_obs WHERE ma_diem_do=?",
                (ma_diem_do,),
            ).fetchall()
            for r_pv in pvd_rows:
                rd_pv = _clean_obs_row(dict(r_pv), True)
                if rd_pv is None:
                    continue
                pvd_rows_raw.append(rd_pv)
                sc_pv = str(rd_pv.get("so_cot") or "").strip().upper()
                eff_fd_pv = str(rd_pv["feeder"]).upper()
                if ov_pole_feeders and sc_pv in pole_effective_fd_map and pole_effective_fd_map[sc_pv] not in ("", "TBA_TU"):
                    eff_fd_pv = pole_effective_fd_map[sc_pv]
                pole_vd_by_fd[eff_fd_pv].append(rd_pv)
        except Exception:
            pole_vd_by_fd = defaultdict(list)

        _wire_rank_idx = {
            "ABC50": 1, "AV-50": 1, "ABC70": 2, "AV-70": 2,
            "ABC95": 3, "AV-95": 3, "ABC120": 4, "AV-120": 4,
            "ABC95_50": 5, "ABC95_70": 6, "ABC95_95": 7, "ABC95_2": 7, "ABC120_2": 8,
        }
        v_denom_v = 230.0 if is_1p_station else (math.sqrt(3.0) * 400.0)
        for fd in all_feeders:
            fd_poles_all = [cur for cur, _, _ in orders[fd]]
            fd_nodes_set = set(fd_poles_all)
            fd_children_est: Dict[str, List[str]] = defaultdict(list)
            for cur_e, par_e, _ in orders[fd]:
                if par_e is not None and par_e in fd_nodes_set:
                    fd_children_est[par_e].append(cur_e)
            sub_kva_est: Dict[str, float] = {}
            for cur, _, _ in reversed(orders[fd]):
                sh_n = float(max(1, len(shared_poles_map[cur]))) if cur in shared_poles_map else 1.0
                sk_c = base_kva.get(cur, 0.0) / sh_n
                for ch in fd_children_est.get(cur, []):
                    sk_c += sub_kva_est.get(ch, 0.0)
                sub_kva_est[cur] = sk_c
            fd_kva_est = sum(
                (base_kva.get(x, 0.0) / (float(max(1, len(shared_poles_map[x]))) if x in shared_poles_map else 1.0))
                for x in fd_poles_all
            )
            i_fd = (fd_kva_est * 1000.0) / v_denom_v if fd_kva_est > 0 else 0.0
            feeder_currents_est[fd] = i_fd
            p_vd_pts = [pt for pt in pole_vd_by_fd.get(fd, []) if pt.get("so_cot") in pole_map]
            trunk_len_km = sum(span_km_map.get((fd, c), span_km_map.get(c, 0.04)) for c in fd_poles_all if "/" not in c)
            if (fd in vd_by_fd and int(vd_by_fd[fd].get("sample_count") or 0) >= 2) or len(p_vd_pts) >= 3:
                vpct = float(vd_by_fd.get(fd, {}).get("vdrop_peak_pct") or (max((float(pt["vdrop_peak_pct"]) for pt in p_vd_pts), default=0.0)))
                spole = (vd_by_fd.get(fd, {}).get("sample_pole") or "").strip().upper()
                if vpct >= 0.8 and fd_kva_est > 5.0 and ((spole and spole in pole_map) or len(p_vd_pts) >= 3):
                    best_cand = None
                    best_err = 1e9
                    best_rmse = None
                    best_slope_ok = False
                    bm2_sim_pct = None
                    bm2_rmse = None
                    bm2_w_fd = bm2_ref_map.get(fd, {}).get("wire_type")
                    fd_orders = {fd: orders[fd]}
                    cal_ratio = (vdrop_cal_kva / station_kva) if (vdrop_cal_kva > 0 and station_kva > 0) else 1.0
                    cal_kva_map = {k: v * cal_ratio for k, v in base_kva.items()} if abs(cal_ratio - 1.0) > 1e-3 else base_kva
                    use_multipoint = len(p_vd_pts) >= 3
                    y_spread = (max(float(pt["vdrop_peak_pct"]) for pt in p_vd_pts) - min(float(pt["vdrop_peak_pct"]) for pt in p_vd_pts)) if use_multipoint else 0.0
                    cand_pool = list(AUTO_ABC_CANDIDATES)
                    if bm2_w_fd and bm2_w_fd in CONDUCTOR_SPECS and bm2_w_fd not in cand_pool:
                        cand_pool.append(bm2_w_fd)
                    for cand in cand_pool:
                        # Do not hallucinate parallel double cables on lightly loaded feeders (<180A) unless BM2 specifies double cable
                        is_parallel_cand = cand in ("ABC95_50", "ABC95_70", "ABC95_95")
                        allow_cand_eval = (not is_parallel_cand) or i_fd >= 180.0 or cand == bm2_w_fd
                        cand_sp = {
                            c: (CONDUCTOR_SPECS["ABC50"] if "/" in c else CONDUCTOR_SPECS[cand])
                            for c in fd_poles_all
                        }
                        bfs_c = _run_radial_bfs(
                            pole_map, children, fd_orders, cal_kva_map, own_c3,
                            span_km_map, CONDUCTOR_SPECS[cand], cosfi,
                            shared_poles_map=shared_poles_map, span_spec_map=cand_sp, k_kcb=k_kcb,
                            is_single_phase_station=is_1p_station,
                        )
                        if bm2_w_fd and cand == bm2_w_fd and spole:
                            bm2_sim_pct = bfs_c["vdrop_by_pole"].get(spole, 0.0)
                        cand_slope_ok = False
                        cand_rmse = None
                        if use_multipoint:
                            xs = [float(bfs_c["vdrop_by_pole"].get(pt["so_cot"], 0.0)) for pt in p_vd_pts]
                            ys = [float(pt["vdrop_peak_pct"]) for pt in p_vd_pts]
                            # Anchor near origin with bounded customer drop-wire offset [0, 0.8%] so level matches Ohm's law
                            diffs_sorted = sorted(y - x for x, y in zip(xs, ys))
                            med_diff = diffs_sorted[len(diffs_sorted) // 2]
                            c_drop = min(0.8, max(0.0, med_diff))
                            cand_rmse = math.sqrt(sum(((x + c_drop) - y) ** 2 for x, y in zip(xs, ys)) / len(xs))
                            err = cand_rmse
                            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
                            sxx = sum((x - mx) ** 2 for x in xs)
                            sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
                            syy = sum((y - my) ** 2 for y in ys)
                            if y_spread >= 0.8 and sxx > 1e-6 and syy > 1e-6:
                                slope_b = sxy / sxx
                                r2 = (sxy * sxy) / (sxx * syy)
                                if r2 >= 0.60:
                                    err += 0.35 * abs(slope_b - 1.0)
                                if r2 >= 0.70 and 0.65 <= slope_b <= 1.50:
                                    cand_slope_ok = True
                        else:
                            calc_pct = bfs_c["vdrop_by_pole"].get(spole, 0.0)
                            cand_rmse = abs(calc_pct - vpct)
                            err = cand_rmse
                        if bm2_w_fd and cand == bm2_w_fd:
                            bm2_rmse = cand_rmse
                        if allow_cand_eval and err < best_err:
                            best_err = err
                            best_cand = cand
                            best_rmse = cand_rmse
                            best_slope_ok = cand_slope_ok
                    allow_ov_bm2 = False
                    user_confirmed_fd = bool(explicit_feeder_wires and fd in explicit_feeder_wires)
                    if not bm2_w_fd:
                        allow_ov_bm2 = True
                    elif best_cand and best_cand != bm2_w_fd and not user_confirmed_fd:
                        rk_best = _wire_rank_idx.get(best_cand, 2)
                        rk_bm2 = _wire_rank_idx.get(bm2_w_fd, 2)
                        if rk_best < rk_bm2:
                            if use_multipoint and best_slope_ok and vpct >= 3.0 and bm2_rmse is not None and (bm2_rmse - (best_rmse or 0.0)) >= 1.0:
                                allow_ov_bm2 = True
                                wire_suspect_notes.append((fd, bm2_w_fd, best_cand, vpct))
                            elif bm2_sim_pct is not None and vpct >= 4.5 and (vpct - bm2_sim_pct) >= 2.0:
                                allow_ov_bm2 = True
                                wire_suspect_notes.append((fd, bm2_w_fd, best_cand, vpct))
                        elif rk_best > rk_bm2:
                            if use_multipoint and best_slope_ok and bm2_rmse is not None and (bm2_rmse - (best_rmse or 0.0)) >= 1.2 and (best_rmse or 9.0) <= 1.2:
                                allow_ov_bm2 = True
                                wire_suspect_notes.append((fd, bm2_w_fd, best_cand, vpct))
                            elif bm2_sim_pct is not None and bm2_sim_pct >= 4.0 and (bm2_sim_pct - vpct) >= 2.0:
                                allow_ov_bm2 = True
                                wire_suspect_notes.append((fd, bm2_w_fd, best_cand, vpct))
                    if best_cand:
                        feeder_vdrop_inputs[fd] = (fd_kva_est * cosfi, trunk_len_km, (vpct / 100.0) * (230.0 if is_1p_station else 400.0), best_cand, allow_ov_bm2)
                elif vpct >= 0.8 and fd_kva_est > 5.0 and trunk_len_km > 0.02:
                    feeder_vdrop_inputs[fd] = (fd_kva_est * cosfi, trunk_len_km, (vpct / 100.0) * (230.0 if is_1p_station else 400.0))
            for cur, par, _ in orders[fd]:
                sk_span = sub_kva_est.get(cur, 0.0)
                is_lat = "/" in cur
                i_span = (sk_span * 1000.0) / v_denom_v
                eff_u = par or (phys_parent.get(cur) if (phys_parent.get(cur) and phys_parent.get(cur) not in true_tba_nodes) else "")
                edges_meta.append({
                    "u": eff_u,
                    "v": cur,
                    "feeder": fd,
                    "is_lateral": is_lat,
                    "i_amp": i_span,
                    "riser_u": phys_parent.get(cur) or ov_root_pole or "",
                })
        resolved_cond = resolve_station_conductors(
            conn=conn,
            ma_diem_do=ma_diem_do,
            ttht_ma_tram=ttht_ma_tram,
            feeders=list(all_feeders),
            edges_meta=edges_meta,
            feeder_currents_a=feeder_currents_est,
            feeder_vdrop_inputs=feeder_vdrop_inputs,
            explicit_feeder_wires=explicit_feeder_wires,
            default_trunk_wire=default_trunk_wire,
            default_branch_wire=default_branch_wire,
            extra_span_overrides=extra_span_overrides,
        )
        span_wire_meta = resolved_cond.get("span_wire_map", {})

        def _lookup_span_meta(p_node: Optional[str], c_node: str) -> Optional[Dict[str, Any]]:
            sw_exact = span_wire_meta.get((p_node or "", c_node))
            if sw_exact:
                return sw_exact
            _pp = phys_parent.get(c_node)
            if _pp and (_pp, c_node) in span_wire_meta and int((span_wire_meta[(_pp, c_node)] or {}).get("tier") or 4) == 1:
                return span_wire_meta[(_pp, c_node)]
            for _tb in true_tba_nodes:
                if (_tb, c_node) in span_wire_meta and int((span_wire_meta[(_tb, c_node)] or {}).get("tier") or 4) == 1:
                    return span_wire_meta[(_tb, c_node)]
            return None

        for fd in all_feeders:
            for cur, par, _ in orders[fd]:
                sw = _lookup_span_meta(par, cur)
                if sw and sw.get("spec"):
                    span_spec_map[cur] = sw["spec"]
                    span_spec_map[(fd, cur)] = sw["spec"]

    # Auto-Scale Load Calibration: match P_source (sum P_poles + P_loss) to station_kva * cosfi
    auto_scale_kp = 1.0
    p_target_kw = station_kva * cosfi
    own_kva = dict(base_kva)
    if station_kva > 0 and sum(base_kva.values()) > 0:
        for _ in range(8):
            bfs_tmp = _run_radial_bfs(pole_map, children, orders, own_kva, own_c3, span_km_map, spec, cosfi, shared_poles_map=shared_poles_map, span_spec_map=span_spec_map, k_kcb=k_kcb, v_root_pu=v_root_pu, is_single_phase_station=is_1p_station)
            err_p = p_target_kw - bfs_tmp["p_source_kw"]
            if abs(err_p) < 0.05:
                break
            sum_base_p = sum(base_kva.values()) * cosfi
            if sum_base_p > 0.01:
                auto_scale_kp = min(1.5, max(0.5, auto_scale_kp + err_p / sum_base_p))
                own_kva = {k: v * auto_scale_kp for k, v in base_kva.items()}

    bfs_final = _run_radial_bfs(pole_map, children, orders, own_kva, own_c3, span_km_map, spec, cosfi, shared_poles_map=shared_poles_map, span_spec_map=span_spec_map, k_kcb=k_kcb, v_root_pu=v_root_pu, is_single_phase_station=is_1p_station)

    loss_band: Optional[Dict[str, float]] = None
    if resolved_cond.get("has_tier4_estimate"):
        min_sp_map: Dict[Any, Dict[str, Any]] = {}
        max_sp_map: Dict[Any, Dict[str, Any]] = {}
        for fd in all_feeders:
            for cur, par, _ in orders[fd]:
                sw = (span_wire_meta.get((par or "", cur)) or span_wire_meta.get((phys_parent.get(cur) or "", cur)) or span_wire_meta.get(("", cur))) if span_wire_meta else None
                if sw and sw.get("tier") in (1, 2):
                    min_sp_map[(fd, cur)] = sw["spec"]
                    max_sp_map[(fd, cur)] = sw["spec"]
                else:
                    min_sp_map[(fd, cur)] = CONDUCTOR_SPECS["ABC95"]
                    max_sp_map[(fd, cur)] = CONDUCTOR_SPECS["ABC50"]
        bfs_min = _run_radial_bfs(pole_map, children, orders, own_kva, own_c3, span_km_map, CONDUCTOR_SPECS["ABC95"], cosfi, shared_poles_map=shared_poles_map, span_spec_map=min_sp_map, k_kcb=k_kcb, v_root_pu=v_root_pu, is_single_phase_station=is_1p_station)
        bfs_max = _run_radial_bfs(pole_map, children, orders, own_kva, own_c3, span_km_map, CONDUCTOR_SPECS["ABC50"], cosfi, shared_poles_map=shared_poles_map, span_spec_map=max_sp_map, k_kcb=k_kcb, v_root_pu=v_root_pu, is_single_phase_station=is_1p_station)
        loss_band = {
            "min_kw": round(bfs_min["total_loss_kw"], 3),
            "max_kw": round(bfs_max["total_loss_kw"], 3),
        }

    pole_subtree_by_fd: Dict[Tuple[str, str], Dict[str, Any]] = {}
    feeder_summary: List[Dict[str, Any]] = []
    v_denom_sum = 230.0 if is_1p_station else (math.sqrt(3.0) * 400.0)
    for fd in all_feeders:
        order = orders[fd]
        fd_poles = [cur for cur, _, _ in order]
        fd_nodes_set2 = set(fd_poles)
        fd_children_sum: Dict[str, List[str]] = defaultdict(list)
        for cur_s, par_s, _ in order:
            if par_s is not None and par_s in fd_nodes_set2:
                fd_children_sum[par_s].append(cur_s)
        for cur, _, _ in reversed(order):
            sh_n = float(max(1, len(shared_poles_map[cur]))) if cur in shared_poles_map else 1.0
            sk = own_kva.get(cur, 0.0) / sh_n
            sc_cnt = int(round(own_cust.get(cur, 0) / sh_n))
            p_lst = [cur]
            for ch in fd_children_sum.get(cur, []):
                ch_rec = pole_subtree_by_fd.get((fd, ch))
                if ch_rec:
                    sk += ch_rec["kva"]
                    sc_cnt += ch_rec["cust"]
                    p_lst.extend(ch_rec["poles"])
            pole_subtree_by_fd[(fd, cur)] = {"kva": sk, "cust": sc_cnt, "poles": p_lst}

        def _fd_sh(x_p: str) -> float:
            return float(max(1, len(shared_poles_map[x_p]))) if x_p in shared_poles_map else 1.0

        fd_kva = sum((own_kva.get(x, 0.0) / _fd_sh(x)) for x in fd_poles)
        fd_c1 = sum(int(round(int(loads.get(x, {}).get("cust_1p") or 0) / _fd_sh(x))) for x in fd_poles)
        fd_c3 = sum(int(round(int(loads.get(x, {}).get("cust_3p") or 0) / _fd_sh(x))) for x in fd_poles)
        fd_sx = sum(int(round(int(loads.get(x, {}).get("cust_sxkd") or 0) / _fd_sh(x))) for x in fd_poles)
        fd_roots = roots_by_feeder.get(fd) or (fd_poles[:1] if fd_poles else [])
        fw_info = resolved_cond.get("feeder_wire_info", {}).get(fd, {})
        w_t = fw_info.get("wire_type", default_trunk_wire)
        w_spec = CONDUCTOR_SPECS.get(w_t, spec)
        i_ampacity_fd = float(w_spec.get("ampacity") or 210.0)
        fd_len_km = round(sum(span_km_map.get((fd, c), span_km_map.get(c, 0.0)) for c in fd_poles), 3)
        fd_vd_map = bfs_final.get("vdrop_by_fd") or {}
        fd_max_vdrop = round(max([fd_vd_map.get((fd, c), bfs_final["vdrop_by_pole"].get(c, 0.0)) for c in fd_poles], default=0.0), 2)
        i_head_fd = round((fd_kva * 1000.0) / v_denom_sum, 1) if fd_kva > 0 else 0.0
        vd_obs_fd = vd_by_fd.get(fd) if "vd_by_fd" in locals() else None
        if fd == "TBA_TU" and fd_kva < 0.05 and (fd_c1 + fd_c3) == 0:
            continue
        feeder_summary.append(
            {
                "feeder": fd,
                "feeder_label": "⚡ Đầu nguồn TBA / Tủ PP" if fd == "TBA_TU" else f"Lộ {fd}",
                "pole_count": len(fd_poles),
                "cust_count": fd_c1 + fd_c3,
                "cust_1p": fd_c1,
                "cust_3p": fd_c3,
                "cust_sxkd": fd_sx,
                "allocated_kva": round(fd_kva, 1),
                "pct_of_station": round((fd_kva / station_kva * 100.0), 1) if station_kva > 0 else 0.0,
                "loss_kw": round(bfs_final["feeder_losses"].get(fd, 0.0), 3),
                "length_km": fd_len_km,
                "i_head_a": i_head_fd,
                "i_ampacity_a": i_ampacity_fd,
                "loading_pct": round((i_head_fd / i_ampacity_fd * 100.0), 1) if i_ampacity_fd > 0 else 0.0,
                "max_vdrop_pct": fd_max_vdrop,
                "vdrop_obs_pct": vd_obs_fd.get("vdrop_peak_pct") if vd_obs_fd else None,
                "vdrop_obs_pole": vd_obs_fd.get("sample_pole") if vd_obs_fd else None,
                "vdrop_obs_count": vd_obs_fd.get("sample_count") if vd_obs_fd else 0,
                "root_pole": fd_roots[0] if fd_roots else "",
                "wire_type": w_t,
                "wire_source": fw_info.get("source", "Mặc định"),
                "wire_tier": fw_info.get("tier", 4),
                "wire_raw": fw_info.get("raw", ""),
            }
        )
    feeder_summary.sort(key=lambda x: (1 if x["feeder"] == "TBA_TU" else 0, x["feeder"]))

    # Detect mid-line branching hubs (both shared hubs like CA6->B7 AND cross-feeder tap roots like A10->CA5)
    # so upstream poles aggregate 100% of dependent child branch subtrees.
    midline_hub_children: Dict[str, List[Tuple[str, str, bool]]] = defaultdict(list)
    for _m_fd in all_feeders:
        if _m_fd == "TBA_TU":
            continue
        for _m_cur, _m_par, _ in orders[_m_fd]:
            if _m_par is None:
                _has_host = any(
                    _ofd != _m_fd and _ofd != "TBA_TU"
                    and any(_oc == _m_cur and _op is not None for _oc, _op, _ in orders[_ofd])
                    for _ofd in all_feeders
                )
                if _has_host:
                    item_h = (_m_fd, _m_cur, True)
                    if item_h not in midline_hub_children[_m_cur]:
                        midline_hub_children[_m_cur].append(item_h)
                else:
                    _p_host = phys_parent.get(_m_cur)
                    if _p_host and _p_host not in true_tba_nodes and _p_host != _m_cur:
                        item_h = (_m_fd, _m_cur, False)
                        if item_h not in midline_hub_children[_p_host]:
                            midline_hub_children[_p_host].append(item_h)

    def _expand_with_midline(init_poles: List[str]) -> Tuple[List[str], List[str], List[str]]:
        res = list(dict.fromkeys(init_poles))
        seen_res = set(res)
        added_extra: List[str] = []
        added_same_hubs: List[str] = []
        seen_hub_pairs: Set[Tuple[str, str]] = set()
        q_m: deque[str] = deque([px for px in res if px in midline_hub_children])
        while q_m:
            h_node = q_m.popleft()
            for c_fd, tap_root, is_same in midline_hub_children.get(h_node, []):
                if (c_fd, tap_root) in seen_hub_pairs:
                    continue
                seen_hub_pairs.add((c_fd, tap_root))
                if is_same and h_node not in added_same_hubs:
                    added_same_hubs.append(h_node)
                c_rec = pole_subtree_by_fd.get((c_fd, tap_root))
                for cp in (c_rec or {}).get("poles", []):
                    if cp not in seen_res:
                        seen_res.add(cp)
                        res.append(cp)
                        added_extra.append(cp)
                        if cp in midline_hub_children:
                            q_m.append(cp)
        return res, added_extra, added_same_hubs

    # Aggregate pole_subtree_*: shared poles use 100% Full-Bundle union across ALL feeders passing through the pole,
    # and upstream poles before a mid-line branch hub include the dependent branch subtree.
    for sc_s in pole_map:
        if sc_s in shared_poles_map:
            raw_bundle = list(
                dict.fromkeys(
                    p_b
                    for fd_b in sorted(shared_poles_map[sc_s])
                    for p_b in (pole_subtree_by_fd.get((fd_b, sc_s)) or {}).get("poles", [sc_s])
                )
            )
            if sc_s not in raw_bundle:
                raw_bundle.insert(0, sc_s)
            bundle_list, _, _ = _expand_with_midline(raw_bundle)
            pole_subtree_list[sc_s] = bundle_list
            pole_subtree_kva[sc_s] = sum(own_kva.get(p_b, 0.0) for p_b in bundle_list)
            pole_subtree_cust[sc_s] = sum(own_cust.get(p_b, 0) for p_b in bundle_list)
        else:
            fd_s = pole_feeder.get(sc_s, _extract_feeder_name(sc_s))
            rec_s = pole_subtree_by_fd.get((fd_s, sc_s))
            if rec_s:
                expanded_list, added_ex, added_same_hubs = _expand_with_midline(rec_s["poles"])
                pole_subtree_list[sc_s] = expanded_list
                if added_ex:
                    extra_kva = sum(own_kva.get(p_x, 0.0) for p_x in added_ex)
                    extra_cust = sum(own_cust.get(p_x, 0) for p_x in added_ex)
                    # Add child-feeder share on same-pole mid-line hubs (e.g. CA6 shared across A,B,C)
                    for hb_x in added_same_hubs:
                        if hb_x in shared_poles_map and hb_x != sc_s:
                            sh_cnt_h = float(max(1, len(shared_poles_map[hb_x])))
                            c_len_h = sum(1 for _, _, is_sm in midline_hub_children.get(hb_x, []) if is_sm)
                            extra_kva += (own_kva.get(hb_x, 0.0) / sh_cnt_h) * c_len_h
                            extra_cust += int(round((own_cust.get(hb_x, 0) / sh_cnt_h) * c_len_h))
                    pole_subtree_kva[sc_s] = rec_s["kva"] + extra_kva
                    pole_subtree_cust[sc_s] = rec_s["cust"] + extra_cust
                else:
                    pole_subtree_kva[sc_s] = rec_s["kva"]
                    pole_subtree_cust[sc_s] = rec_s["cust"]
            else:
                pole_subtree_list[sc_s] = [sc_s]
                pole_subtree_kva[sc_s] = own_kva.get(sc_s, 0.0)
                pole_subtree_cust[sc_s] = own_cust.get(sc_s, 0)

    parent_of: Dict[str, str] = {}
    edges: List[Dict[str, Any]] = []
    seen_map_edges: Set[Tuple[str, str]] = set()
    edge_by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for fd in all_feeders:
        for cur, par, _ in orders[fd]:
            _phys_p = phys_parent.get(cur)
            _edge_par = par or (
                _phys_p
                if (fd != "TBA_TU" and _phys_p and _phys_p not in true_tba_nodes and _phys_p != cur)
                else None
            )
            if par:
                parent_of[cur] = par
            elif cur not in parent_of and _phys_p:
                parent_of[cur] = _phys_p
            if _edge_par:
                ek = tuple(sorted((_edge_par, cur)))
                sw = span_wire_meta.get((_edge_par, cur)) or span_wire_meta.get((cur, _edge_par)) or {}
                e_wire = sw.get("wire_type", default_trunk_wire)
                e_ampacity = float((sw.get("spec") or CONDUCTOR_SPECS.get(e_wire, spec)).get("ampacity") or 210.0)
                e_i_amp = float((bfs_final.get("branch_currents_by_fd") or {}).get((fd, cur), bfs_final.get("branch_currents_a", {}).get(cur, 0.0)))
                e_load_pct = round((e_i_amp / e_ampacity * 100.0), 1) if e_ampacity > 0 else 0.0
                e_vd_pct = round((bfs_final.get("vdrop_by_fd") or {}).get((fd, cur), bfs_final["vdrop_by_pole"].get(cur, 0.0)), 2)
                sh_par = shared_poles_map.get(_edge_par, set()) or (_get_pole_feeders(_edge_par) if len(_get_pole_feeders(_edge_par)) >= 2 else set())
                sh_cur = shared_poles_map.get(cur, set()) or (_get_pole_feeders(cur) if len(_get_pole_feeders(cur)) >= 2 else set())
                sh_both = sorted(sh_par & sh_cur) if (sh_par and sh_cur) else sorted(sh_cur if len(sh_cur) >= 2 and pole_feeder.get(_edge_par) == "TBA_TU" else set())
                if ek in edge_by_pair:
                    ex_e = edge_by_pair[ek]
                    cd = ex_e.setdefault("circuit_details", {})
                    cd[fd] = {"i_amp": round(e_i_amp, 1), "loading_pct": e_load_pct, "vdrop_to_pct": e_vd_pct, "wire_type": e_wire}
                    if fd not in ex_e.get("shared_feeders", []):
                        ex_e["shared_feeders"] = sorted(set(ex_e.get("shared_feeders") or [ex_e["feeder"]]) | {fd} | set(sh_both))
                    ex_e["total_i_amp"] = round(sum(float(v.get("i_amp") or 0.0) for v in cd.values()), 1)
                    ex_e["i_amp"] = round(max(float(v.get("i_amp") or 0.0) for v in cd.values()), 1)
                    ex_e["loading_pct"] = round(max(float(v.get("loading_pct") or 0.0) for v in cd.values()), 1)
                    ex_e["vdrop_to_pct"] = round(max(float(v.get("vdrop_to_pct") or 0.0) for v in cd.values()), 2)
                    continue
                seen_map_edges.add(ek)
                edge_obj = {
                    "from": _edge_par,
                    "to": cur,
                    "feeder": fd,
                    "shared_feeders": sh_both if len(sh_both) >= 2 else [],
                    "circuit_details": {
                        fd: {"i_amp": round(e_i_amp, 1), "loading_pct": e_load_pct, "vdrop_to_pct": e_vd_pct, "wire_type": e_wire}
                    },
                    "total_i_amp": round(e_i_amp, 1),
                    "is_tie": False,
                    "is_disconnected": False,
                    "wire_type": e_wire,
                    "wire_source": sw.get("source", "Mặc định"),
                    "wire_tier": sw.get("tier", 4),
                    "cad_raw_wire": sw.get("raw_wire", ""),
                    "is_2wire": bool(sw.get("is_2wire", False)),
                    "length_m": round(span_km_map.get((fd, cur), span_km_map.get(cur, 0.04)) * 1000.0, 2),
                    "i_amp": round(e_i_amp, 1),
                    "ampacity": e_ampacity,
                    "loading_pct": e_load_pct,
                    "vdrop_to_pct": e_vd_pct,
                }
                edges.append(edge_obj)
                edge_by_pair[ek] = edge_obj
    for ts in tie_switches:
        ek = tuple(sorted((ts["from"], ts["to"])))
        seen_map_edges.add(ek)
        is_no = bool(ts.get("is_open_switch"))
        edges.append({
            "from": ts["from"],
            "to": ts["to"],
            "feeder": "TIE",
            "is_tie": True,
            "is_open_switch": is_no,
            "is_disconnected": False,
            "wire_type": default_trunk_wire,
            "wire_source": "Điểm mở thường trực (NO)" if is_no else "Đấu nối dự phòng",
            "wire_tier": 1 if is_no else 4,
        })
    # Ensure physical TBA riser spans (e.g. E463<->CB1, T457<->AB1) are drawn, track disconnected island spans,
    # and quarantine redundant cyclic triangle/chord edges inside the already-connected tree into chord_loop_edges.
    _real_fds_on_node: Dict[str, Set[str]] = defaultdict(set)
    _fd_head_i_map: Dict[str, float] = {f["feeder"]: float(f.get("i_head_a") or 0.0) for f in feeder_summary}
    _fd_wire_map: Dict[str, str] = {f["feeder"]: str(f.get("wire_type") or default_trunk_wire) for f in feeder_summary}
    for _e_ex in edges:
        _efd = _e_ex.get("feeder") or ""
        if _efd and _efd not in ("TBA_TU", "TIE"):
            _real_fds_on_node[_e_ex["from"]].add(_efd)
            _real_fds_on_node[_e_ex["to"]].add(_efd)
            for _sf in (_e_ex.get("shared_feeders") or []):
                if _sf and _sf not in ("TBA_TU", "TIE"):
                    _real_fds_on_node[_e_ex["from"]].add(_sf)
                    _real_fds_on_node[_e_ex["to"]].add(_sf)

    def _append_raw_edge_to_map(u: str, v: str, is_disconnected_span: bool = False) -> None:
        fu = pole_feeder.get(u, "TBA_TU")
        fv = pole_feeder.get(v, "TBA_TU")
        _lk_u = (pole_map.get(u, {}).get("lk_type") or "").strip().upper()
        _lk_v = (pole_map.get(v, {}).get("lk_type") or "").strip().upper()
        _shared_fds: List[str] = []
        _hub_node = v if (_lk_u in ("SPUBLIC", "SPRIVATE") or fu == "TBA_TU") else u
        if _lk_u in ("SPUBLIC", "SPRIVATE") or _lk_v in ("SPUBLIC", "SPRIVATE") or fu == "TBA_TU" or fv == "TBA_TU":
            _cand_fds = sorted(_real_fds_on_node.get(_hub_node, set()))
            if not _cand_fds:
                _other_node = u if _hub_node == v else v
                _cand_fds = sorted(_real_fds_on_node.get(_other_node, set()))
            if len(_cand_fds) >= 2:
                _shared_fds = _cand_fds
        _edge_fd = _shared_fds[0] if _shared_fds else (fv if fu == "TBA_TU" else fu)
        _is_tba_riser = _lk_u in ("SPUBLIC", "SPRIVATE") or _lk_v in ("SPUBLIC", "SPRIVATE")
        if _is_tba_riser:
            _len_m = 2.0
        else:
            _pu, _pv = pole_map.get(u, {}), pole_map.get(v, {})
            if _pu.get("lat") and _pv.get("lat"):
                _len_m = round(max(2.0, min(500.0, _exact_gps_dist_km(float(_pu["lat"]), float(_pu["lon"]), float(_pv["lat"]), float(_pv["lon"])) * 1000.0)), 2)
            else:
                _len_m = 25.0
        _ew_sw = span_wire_meta.get((u, v)) or span_wire_meta.get((v, u)) or {}
        _ew = _ew_sw.get("wire_type") or _fd_wire_map.get(_edge_fd, default_trunk_wire)
        _ew_tier = _ew_sw.get("tier") or (2 if (_shared_fds and _edge_fd in _fd_wire_map and not is_disconnected_span) else 4)
        _ew_src = _ew_sw.get("source") if _ew_sw.get("source") and not is_disconnected_span else ("Đứt mạch khỏi TBA" if is_disconnected_span else ("Xuất tuyến tổng (" + "+".join(_shared_fds) + ")" if _shared_fds else "Liên kết GIS"))
        _ew_spec = _ew_sw.get("spec") or CONDUCTOR_SPECS.get(_ew, spec)
        _e_amp_base = float(_ew_spec.get("ampacity") or 210.0)
        if _shared_fds and not is_disconnected_span:
            _bc_by_fd = bfs_final.get("branch_currents_by_fd") or {}
            _hub_cd = {}
            for _sf in _shared_fds:
                _sf_i = float(_bc_by_fd.get((_sf, _hub_node), _fd_head_i_map.get(_sf, 0.0)))
                _sf_w = _fd_wire_map.get(_sf, default_trunk_wire)
                _sf_amp = float(CONDUCTOR_SPECS.get(_sf_w, _ew_spec).get("ampacity") or _e_amp_base)
                _hub_cd[_sf] = {
                    "i_amp": round(_sf_i, 1),
                    "loading_pct": round((_sf_i / _sf_amp * 100.0), 1) if _sf_amp > 0 else 0.0,
                    "vdrop_to_pct": round(float((bfs_final.get("vdrop_by_fd") or {}).get((_sf, _hub_node), 0.0)), 2),
                    "wire_type": _sf_w,
                }
            _e_i = round(max((val["i_amp"] for val in _hub_cd.values()), default=0.0), 1)
            _e_amp = round(sum(float(CONDUCTOR_SPECS.get(_fd_wire_map.get(_sf, default_trunk_wire), _ew_spec).get("ampacity") or _e_amp_base) for _sf in _shared_fds) / float(len(_shared_fds)), 1)
            _e_cd = _hub_cd
            _e_tot_i = round(sum(val["i_amp"] for val in _hub_cd.values()), 1)
        elif is_disconnected_span:
            _e_i = 0.0
            _e_amp = _e_amp_base
            _e_cd = {_edge_fd: {"i_amp": 0.0, "loading_pct": 0.0, "vdrop_to_pct": 0.0, "wire_type": _ew}}
            _e_tot_i = 0.0
        else:
            _sub_u = (pole_subtree_by_fd.get((_edge_fd, u)) or {}).get("kva", 0.0)
            _sub_v = (pole_subtree_by_fd.get((_edge_fd, v)) or {}).get("kva", 0.0)
            _sub_k = max(_sub_u, _sub_v)
            if _sub_k <= 0.0 and _edge_fd in _fd_head_i_map and (_lk_u in ("SPUBLIC", "SPRIVATE") or _lk_v in ("SPUBLIC", "SPRIVATE") or fu == "TBA_TU" or fv == "TBA_TU"):
                _e_i = round(_fd_head_i_map.get(_edge_fd, 0.0), 1)
            else:
                _e_i = round((_sub_k * 1000.0) / v_denom_sum, 1) if _sub_k > 0 else 0.0
            _e_amp = _e_amp_base
            _e_cd = {_edge_fd: {"i_amp": _e_i, "loading_pct": round((_e_i / _e_amp * 100.0), 1) if _e_amp > 0 else 0.0, "vdrop_to_pct": round(float(bfs_final["vdrop_by_pole"].get(_hub_node if (_lk_u in ("SPUBLIC","SPRIVATE") or _lk_v in ("SPUBLIC","SPRIVATE")) else v, 0.0)), 2), "wire_type": _ew}}
            _e_tot_i = _e_i
        _vd_u = 0.0 if is_disconnected_span else float(bfs_final["vdrop_by_pole"].get(u, 0.0))
        _vd_v = 0.0 if is_disconnected_span else float(bfs_final["vdrop_by_pole"].get(v, 0.0))
        edges.append({
            "from": u,
            "to": v,
            "feeder": _edge_fd,
            "shared_feeders": _shared_fds,
            "circuit_details": _e_cd,
            "total_i_amp": _e_tot_i,
            "is_tie": False,
            "is_disconnected": bool(is_disconnected_span),
            "wire_type": _ew,
            "wire_source": _ew_src,
            "wire_tier": _ew_tier,
            "length_m": _len_m,
            "i_amp": _e_i,
            "ampacity": _e_amp,
            "loading_pct": round((_e_i / _e_amp * 100.0), 1) if _e_amp > 0 else 0.0,
            "vdrop_to_pct": round(max(_vd_u, _vd_v), 2),
        })

    # Pass 1: add missing TBA_TU risers connected to true substation hubs
    for u, v in all_raw_edges:
        ek = tuple(sorted((u, v)))
        if ek in seen_map_edges:
            continue
        _lk_u = (pole_map.get(u, {}).get("lk_type") or "").strip().upper()
        _lk_v = (pole_map.get(v, {}).get("lk_type") or "").strip().upper()
        _is_hub_link = (
            pole_feeder.get(u) == "TBA_TU" or pole_feeder.get(v) == "TBA_TU"
            or _lk_u in ("SPUBLIC", "SPRIVATE") or _lk_v in ("SPUBLIC", "SPRIVATE")
            or u in true_tba_nodes or v in true_tba_nodes
        )
        if _is_hub_link:
            seen_map_edges.add(ek)
            _append_raw_edge_to_map(u, v, is_disconnected_span=False)

    # Determine nodes reachable from active feeder/TBA roots via main non-tie tree edges
    _conn_roots = {f.get("root_pole") for f in feeder_summary if f.get("root_pole")}
    _vis_e: Set[str] = set(_conn_roots)
    if _conn_roots:
        _adj_e: Dict[str, Set[str]] = defaultdict(set)
        for _e in edges:
            if _e.get("is_tie"):
                continue
            _u, _v = _e.get("from"), _e.get("to")
            if _u and _v:
                _adj_e[_u].add(_v)
                _adj_e[_v].add(_u)
        _stk_e = list(_conn_roots)
        while _stk_e:
            _cur_e = _stk_e.pop()
            for _nxt_e in _adj_e[_cur_e]:
                if _nxt_e not in _vis_e:
                    _vis_e.add(_nxt_e)
                    _stk_e.append(_nxt_e)

    # Pass 2: quarantine redundant cyclic chords inside _vis_e; draw disconnected island spans with dashed red-gray flag
    chord_loop_edges: List[Tuple[str, str, float]] = []
    for u, v in all_raw_edges:
        ek = tuple(sorted((u, v)))
        if ek in seen_map_edges or ek in ov_remove_set or ek in ov_open_set:
            continue
        seen_map_edges.add(ek)
        if _vis_e and u in _vis_e and v in _vis_e:
            _pu, _pv = pole_map.get(u, {}), pole_map.get(v, {})
            _dm = round(_exact_gps_dist_km(float(_pu["lat"]), float(_pu["lon"]), float(_pv["lat"]), float(_pv["lon"])) * 1000.0, 2) if (_pu.get("lat") and _pv.get("lat")) else 25.0
            chord_loop_edges.append((u, v, _dm))
        else:
            _append_raw_edge_to_map(u, v, is_disconnected_span=bool(_vis_e))

    _orphan_set: Set[str] = {sc for sc in pole_map if (_vis_e and sc not in _vis_e)}
    poles_detail = [
        {
            "so_cot": sc,
            "feeder": pole_feeder.get(sc, _extract_feeder_name(sc, p.get("lk_type") or "")),
            "shared_feeders": sorted(shared_poles_map.get(sc, set())),
            "parent": parent_of.get(sc, ""),
            "lat": p.get("lat"),
            "lon": p.get("lon"),
            "lk_next": p.get("lk_next") or "",
            "lk_prev": p.get("lk_prev") or "",
            "cust_cnt": own_cust.get(sc, 0),
            "own_kva": round(own_kva.get(sc, 0.0), 2),
            "subtree_kva": round(pole_subtree_kva.get(sc, 0.0), 2),
            "vdrop_pct": round(bfs_final["vdrop_by_pole"].get(sc, 0.0), 2),
            "depth": pole_depth.get(sc, 1),
            "downstream_poles": pole_subtree_list.get(sc, [sc]),
            "is_disconnected": (sc in _orphan_set),
        }
        for sc, p in pole_map.items()
    ]

    # Audit raw TTHT topology anomalies so engineer sees and can override/fix field mistakes
    topology_anomalies: List[Dict[str, Any]] = []
    if phys_seeds and station_lat and station_lon:
        hub0 = phys_seeds[0]
        p_h0 = pole_map.get(hub0) or {}
        if p_h0.get("lat") and p_h0.get("lon"):
            gps_gap_m = round(haversine_km(station_lat, station_lon, float(p_h0["lat"]), float(p_h0["lon"])) * 1000.0, 1)
            if gps_gap_m > 12.0:
                topology_anomalies.append({
                    "code": "GPS_OFFSET_HUB",
                    "severity": "info",
                    "title": f"Lệch tọa độ GPS Trạm ↔ Cột đầu ({hub0}) {gps_gap_m:.0f}m",
                    "detail": f"Tọa độ TBA và cột đầu nguồn {hub0} trên TTHT lệch {gps_gap_m:.0f}m. Đã tự khóa cáp tổng = 2m để không cộng khống {gps_gap_m:.0f}m không khí.",
                })
    # Check if phys_seeds form more than 1 disconnected root cluster (e.g. E463<->CB1 is 1 connected hub, not multi-hub)
    if len(phys_seeds) >= 2:
        _hub_set = set(phys_seeds)
        _hub_vis: Set[str] = set()
        _hub_clusters: List[str] = []
        for _hs in phys_seeds:
            if _hs in _hub_vis:
                continue
            _hub_clusters.append(_hs)
            _hq = [_hs]
            _hub_vis.add(_hs)
            while _hq:
                _hc = _hq.pop()
                for _hnb in undirected_adj.get(_hc, []):
                    if _hnb in _hub_set and _hnb not in _hub_vis:
                        _hub_vis.add(_hnb)
                        _hq.append(_hnb)
        if len(_hub_clusters) >= 2:
            topology_anomalies.append({
                "code": "MULTI_HUB_POLES",
                "severity": "warning",
                "title": f"Có {len(_hub_clusters)} cột gắn đầu trạm rời rạc: {', '.join(_hub_clusters[:4])}",
                "detail": "Trên TTHT có nhiều cột cùng khai báo gốc TBA nhưng không nối liền nhau. Bạn có thể chỉ định lại 1 cột đặt TBA chuẩn.",
            })
    for fd_chk, ord_chk in orders.items():
        if fd_chk == "TBA_TU" or not ord_chk:
            continue
        fd_only = [c for c, _, _ in ord_chk if pole_feeder.get(c) == fd_chk and "/" not in c]
        if fd_only:
            first_c = fd_only[0]
            m_num = re.search(r"(\d+)$", first_c)
            has_tba_or_shared_hub = any(
                pole_feeder.get(nb) == "TBA_TU"
                or (pole_map.get(nb, {}).get("feeder") or "").strip().upper() == "TBA_TU"
                or (nb in shared_poles_map and any(
                    pole_feeder.get(n2) == "TBA_TU" or n2 in true_tba_nodes
                    for n2 in undirected_adj.get(nb, [])
                ))
                for nb in undirected_adj.get(first_c, [])
            )
            if m_num and int(m_num.group(1)) >= 2 and f"{fd_chk}1" not in pole_map and not has_tba_or_shared_hub:
                topology_anomalies.append({
                    "code": "MISSING_FIRST_POLE",
                    "severity": "info",
                    "title": f"Lộ {fd_chk} bắt đầu từ cột {first_c} (không thấy tên {fd_chk}1)",
                    "detail": f"Cột đầu nhánh hiện mang ký hiệu {first_c}; kiểm tra lại nếu cần đánh số bổ sung cột {fd_chk}1.",
                })
    if filtered_collision_edges:
        topology_anomalies.append({
            "code": "CROSS_STATION_NAME_COLLISION",
            "severity": "info",
            "title": f"Đã tự lọc {len(filtered_collision_edges)} liên kết trùng tên cột sang trạm lân cận trên TTHT",
            "detail": "TTHT ghi tham chiếu cột sang trạm bên cạnh trùng tên ký hiệu cột nội trạm ở xa (>160–220m): " + ", ".join(f"{u}↔{v} ({dm:.0f}m)" for u, v, dm in filtered_collision_edges[:5]),
        })
    _fake_ties_only = [t for t in tie_switches if not t.get("is_open_switch")]
    if _fake_ties_only:
        topology_anomalies.append({
            "code": "FAKE_TIE_LOOP",
            "severity": "warning",
            "title": f"Phát hiện {len(_fake_ties_only)} liên kết vòng/nhầm giữa các lộ",
            "detail": ", ".join(f"{t['from']}↔{t['to']} ({t['feeders']})" for t in _fake_ties_only[:4]),
        })
    # Disconnected/orphan poles & smart bridge suggestions
    _orphans = sorted(_orphan_set)
    disconnected_bridges: List[Dict[str, Any]] = []
    disc_kva_total = round(sum(own_kva.get(sc, 0.0) for sc in _orphans), 2)
    if _orphans:
        # Group orphans into connected island clusters so 1 suggestion fixes each island (e.g. An Linh 21 poles)
        _isl_adj: Dict[str, Set[str]] = defaultdict(set)
        for _e in edges:
            if _e.get("is_disconnected"):
                _isl_adj[_e["from"]].add(_e["to"])
                _isl_adj[_e["to"]].add(_e["from"])
        _isl_vis: Set[str] = set()
        _isl_clusters: List[List[str]] = []
        for _o in _orphans:
            if _o in _isl_vis:
                continue
            _cl = []
            _q_cl = [_o]
            _isl_vis.add(_o)
            while _q_cl:
                _xc = _q_cl.pop()
                _cl.append(_xc)
                for _xn in _isl_adj[_xc]:
                    if _xn in _orphan_set and _xn not in _isl_vis:
                        _isl_vis.add(_xn)
                        _q_cl.append(_xn)
            _isl_clusters.append(sorted(_cl))

        def _pole_num_key(name_s: str) -> Tuple[str, int]:
            m_n = re.match(r"^[A-Z]+(\d+)", str(name_s or "").upper())
            return (_extract_feeder_name(name_s), int(m_n.group(1)) if m_n else -999)

        _conn_coords = [(sc_c, pole_map[sc_c]) for sc_c in _vis_e if pole_map.get(sc_c, {}).get("lat") and pole_map.get(sc_c, {}).get("lon")]
        for _cl in sorted(_isl_clusters, key=lambda x: -len(x)):
            _cl_kva = round(sum(own_kva.get(x, 0.0) for x in _cl), 2)
            _cl_set = set(_cl)
            _best_cand = None
            for dp in _cl:
                p_dp = pole_map.get(dp) or {}
                if not (p_dp.get("lat") and p_dp.get("lon")):
                    continue
                fd_dp, num_dp = _pole_num_key(dp)
                for cp, p_cp in _conn_coords:
                    dist_bc = round(haversine_km(float(p_dp["lat"]), float(p_dp["lon"]), float(p_cp["lat"]), float(p_cp["lon"])) * 1000.0, 1)
                    if dist_bc > 150.0:
                        continue
                    fd_cp, num_cp = _pole_num_key(cp)
                    same_fd = (fd_dp == fd_cp and fd_dp != "TBA_TU") or (fd_dp in shared_poles_map.get(cp, set()))
                    consec = (num_dp >= 0 and num_cp >= 0 and abs(num_dp - num_cp) <= 1 and same_fd)
                    prefix_sub = (same_fd and (dp.startswith(cp + "/") or cp.startswith(dp + "/")))
                    score_b = dist_bc - (100.0 if same_fd else 0.0) - (80.0 if consec else 0.0) - (60.0 if prefix_sub else 0.0)
                    cand = (score_b, cp, dp, dist_bc, same_fd, consec)
                    if _best_cand is None or cand[0] < _best_cand[0]:
                        _best_cand = cand
            # Detect blank single-pole relay (e.g. B5 --35m-- B5B --20m-- B6) sitting collinearly between connected pole and larger island
            _relay_added = False
            if _best_cand and len(_cl) == 1 and _conn_coords:
                _solo = _cl[0]
                _p_solo = pole_map.get(_solo) or {}
                _other_islands = [c2 for c2 in _isl_clusters if c2 is not _cl]
                for _cl2 in _other_islands:
                    for dp2 in _cl2:
                        _p_dp2 = pole_map.get(dp2) or {}
                        if not (_p_solo.get("lat") and _p_dp2.get("lat")):
                            continue
                        d_sd = round(haversine_km(float(_p_solo["lat"]), float(_p_solo["lon"]), float(_p_dp2["lat"]), float(_p_dp2["lon"])) * 1000.0, 1)
                        if d_sd <= 60.0 and _extract_feeder_name(_solo) == _extract_feeder_name(dp2):
                            disconnected_bridges.append({
                                "from": _best_cand[1],
                                "via": _solo,
                                "to": dp2,
                                "pairs": [[_best_cand[1], _solo], [_solo, dp2]],
                                "dist_m": round(_best_cand[3] + d_sd, 1),
                                "cluster_poles": len(_cl2) + 1,
                                "cluster_kva": round(_cl_kva + sum(own_kva.get(x, 0.0) for x in _cl2), 2),
                                "label": f"{_best_cand[1]} ↔ {_solo} ↔ {dp2} ({_best_cand[3]:.0f}m + {d_sd:.0f}m • {len(_cl2)+1} cột)",
                            })
                            _relay_added = True
                            break
                    if _relay_added:
                        break
            if _best_cand and not _relay_added:
                disconnected_bridges.append({
                    "from": _best_cand[1],
                    "to": _best_cand[2],
                    "pairs": [[_best_cand[1], _best_cand[2]]],
                    "dist_m": _best_cand[3],
                    "cluster_poles": len(_cl),
                    "cluster_kva": _cl_kva,
                    "label": f"{_best_cand[1]} ↔ {_best_cand[2]} ({_best_cand[3]:.0f}m • {len(_cl)} cột / {_cl_kva} kVA)",
                })
        disconnected_bridges.sort(key=lambda b: (-int(b.get("cluster_poles") or 0), float(b.get("dist_m") or 9999.0)))
        _br_txt = (" • Gợi ý nối: " + "; ".join(b["label"] for b in disconnected_bridges[:2])) if disconnected_bridges else ""
        topology_anomalies.append({
            "code": "DISCONNECTED_POLES",
            "severity": "warning" if (disc_kva_total > 0 or len(_orphans) >= 2) else "info",
            "title": f"Có {len(_orphans)} cột đứt mạch không nối về TBA ({disc_kva_total} kVA): {', '.join(_orphans[:5])}",
            "detail": f"Các cột này thiếu liên kết nối với mạch chính trên TTHT (đã vẽ nét đứt đỏ trên bản đồ) nên chưa được tính I, ΔU, kVA.{_br_txt}",
        })
    if chord_loop_edges:
        topology_anomalies.append({
            "code": "TTHT_CHORD_LOOP",
            "severity": "warning",
            "title": f"Phát hiện {len(chord_loop_edges)} cạnh nối vòng/tam giác kín trên TTHT (vẽ nét đứt tím)",
            "detail": "TTHT nối tạo tam giác kín/chéo giữa các cột đã có mạch về TBA (đã tách 1 cạnh khỏi cây tia BFS để giải điện áp, kiểm tra thực địa tránh chọn nhầm nhánh): " + ", ".join(f"{u}↔{v} ({dm:.1f}m)" for u, v, dm in chord_loop_edges[:5]) + ".",
        })
    # Geometric wire crossings & sharp fold-backs (<15 deg on spans >25m) & high-degree hubs (>=5)
    def _seg_ccw(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> bool:
        return (cy - ay) * (bx - ax) > (by - ay) * (cx - ax)

    def _seg_cross(a1: Tuple[float, float], b1: Tuple[float, float], a2: Tuple[float, float], b2: Tuple[float, float]) -> bool:
        if a1 == a2 or a1 == b2 or b1 == a2 or b1 == b2:
            return False
        return (_seg_ccw(*a1, *a2, *b2) != _seg_ccw(*b1, *a2, *b2)) and (_seg_ccw(*a1, *b1, *a2) != _seg_ccw(*a1, *b1, *b2))

    _geom_segs: List[Tuple[str, str, Tuple[float, float], Tuple[float, float], float]] = []
    _deg_map: Dict[str, List[str]] = defaultdict(list)
    for _e in edges:
        if _e.get("is_tie") or _e.get("is_disconnected"):
            continue
        _u, _v = _e.get("from"), _e.get("to")
        if not (_u and _v):
            continue
        _deg_map[_u].append(_v)
        _deg_map[_v].append(_u)
        _pu, _pv = pole_map.get(_u), pole_map.get(_v)
        if _pu and _pv and _pu.get("lat") and _pu.get("lon") and _pv.get("lat") and _pv.get("lon"):
            _dm_g = float(_e.get("length_m") or 0.0)
            if _dm_g > 3.0 and pole_feeder.get(_u) != "TBA_TU" and pole_feeder.get(_v) != "TBA_TU":
                _geom_segs.append((_u, _v, (float(_pu["lat"]), float(_pu["lon"])), (float(_pv["lat"]), float(_pv["lon"])), _dm_g))

    _cross_pairs: List[str] = []
    _cross_items: List[Dict[str, str]] = []
    for _i in range(len(_geom_segs)):
        _u1, _v1, _a1, _b1, _ = _geom_segs[_i]
        for _j in range(_i + 1, len(_geom_segs)):
            _u2, _v2, _a2, _b2, _ = _geom_segs[_j]
            if _u1 in (_u2, _v2) or _v1 in (_u2, _v2):
                continue
            if _seg_cross(_a1, _b1, _a2, _b2):
                _cross_pairs.append(f"{_u1}–{_v1} × {_u2}–{_v2}")
                _cross_items.append({"u1": _u1, "v1": _v1, "u2": _u2, "v2": _v2})
    if _cross_pairs:
        topology_anomalies.append({
            "code": "WIRE_CROSSING",
            "severity": "warning",
            "title": f"Phát hiện {len(_cross_pairs)} vị trí dây đan chéo cắt nhau trên mặt bằng",
            "detail": f"Kiểm tra khả năng TTHT nhập nhảy cóc/ngược thứ tự cột tại: {'; '.join(_cross_pairs[:4])}. Có thể sửa lại thứ tự nối trong mục Đính chính Topo.",
        })

    _fold_notes: List[str] = []
    _fold_items: List[Dict[str, Any]] = []
    for _sc_f, _nbs_f in _deg_map.items():
        if len(_nbs_f) < 2 or pole_feeder.get(_sc_f) == "TBA_TU":
            continue
        _p0 = pole_map.get(_sc_f)
        if not (_p0 and _p0.get("lat") and _p0.get("lon")):
            continue
        _vecs_f: List[Tuple[str, float, float, float]] = []
        for _nb_f in _nbs_f:
            _pn = pole_map.get(_nb_f)
            if not (_pn and _pn.get("lat") and _pn.get("lon")):
                continue
            _dx = (float(_pn["lon"]) - float(_p0["lon"])) * 107000.0
            _dy = (float(_pn["lat"]) - float(_p0["lat"])) * 111000.0
            _L = math.hypot(_dx, _dy)
            if _L > 25.0:
                _vecs_f.append((_nb_f, _dx, _dy, _L))
        for _i in range(len(_vecs_f)):
            for _j in range(_i + 1, len(_vecs_f)):
                _n1, _x1, _y1, _l1 = _vecs_f[_i]
                _n2, _x2, _y2, _l2 = _vecs_f[_j]
                _cos = max(-1.0, min(1.0, (_x1 * _x2 + _y1 * _y2) / (_l1 * _l2)))
                _ang = math.degrees(math.acos(_cos))
                if _ang < 15.0:
                    _fold_notes.append(f"{_sc_f}: {_n1} vs {_n2} ({_ang:.1f}°)")
                    _fold_items.append({"pivot": _sc_f, "n1": _n1, "n2": _n2, "angle_deg": round(_ang, 1)})
    if _fold_notes:
        topology_anomalies.append({
            "code": "SHARP_FOLD_BACK",
            "severity": "warning",
            "title": f"Có {len(_fold_notes)} đoạn dây gập góc nhọn (<15°) chồng đè lên nhau",
            "detail": f"Dễ gây nhầm tuyến khi soi bản đồ (thường do nhập nhầm nhảy cột/trùng nhánh): {'; '.join(_fold_notes[:4])}.",
        })

    _hi_deg = [f"{sc} ({len(nbs)} nhánh)" for sc, nbs in sorted(_deg_map.items()) if len(nbs) >= 5 and pole_feeder.get(sc) != "TBA_TU"]
    if _hi_deg:
        topology_anomalies.append({
            "code": "HIGH_DEGREE_POLE",
            "severity": "info",
            "title": f"Có {len(_hi_deg)} cột không phải TBA chia từ 5 hướng dây trở lên",
            "detail": f"Cột nút nhiều hướng cần kiểm tra đối chiếu tủ/hộp phân dây thực tế: {', '.join(_hi_deg[:4])}.",
        })

    _weird_fds = [f["feeder"] for f in feeder_summary if f.get("feeder") and f.get("feeder") != "TBA_TU" and (len(str(f["feeder"])) > 1 or str(f["feeder"]) not in "ABCDEFGH")]
    if _weird_fds:
        topology_anomalies.append({
            "code": "PHANTOM_FEEDER_NAME",
            "severity": "info",
            "title": f"Phát hiện ký hiệu lộ lạ trên TTHT: {', '.join(_weird_fds)}",
            "detail": "Tên cột không theo quy ước chuẩn A/B/C/D (thường là cột kiểm tra/nhập nhầm ký hiệu trên TTHT).",
        })
    _long_spans = [
        f"{_e.get('from')}→{_e.get('to')} ({float(_e.get('length_m') or 0):.0f}m)"
        for _e in edges
        if not _e.get("is_tie") and float(_e.get("length_m") or 0) > 150.0
    ]
    if _long_spans:
        topology_anomalies.append({
            "code": "LONG_SPAN_ANOMALY",
            "severity": "warning",
            "title": f"Có {len(_long_spans)} khoảng cột dài bất thường (>150m)",
            "detail": f"Kiểm tra khả năng nhập thiếu cột trung gian hoặc lệch GPS: {', '.join(_long_spans[:4])}.",
        })
    # Build per-pole measured ΔU comparison points (lv_pole_vdrop_obs vs BFS line-only drop after TBA busbar)
    vdrop_obs_points: List[Dict[str, Any]] = []
    _mba_vdrop_pct = max(0.0, (1.0 - float(v_root_pu or 1.0)) * 100.0)
    _fd_with_span_ov = {
        str(_e.get("feeder") or "").upper()
        for _e in edges
        if int(_e.get("wire_tier") or 4) == 1
    }
    _fd_max_obs_err: Dict[str, float] = defaultdict(float)
    for r_pv in pvd_rows_raw:
        sc_pv = str(r_pv.get("so_cot") or "").strip().upper()
        if sc_pv not in pole_map:
            continue
        obs_pct = float(r_pv.get("vdrop_peak_pct") or 0.0)
        bfs_total_pct = float(bfs_final["vdrop_by_pole"].get(sc_pv, 0.0))
        bfs_line_pct = max(0.0, bfs_total_pct - _mba_vdrop_pct)
        eff_fd_pv = pole_feeder.get(sc_pv)
        if not eff_fd_pv or eff_fd_pv == "TBA_TU":
            eff_fd_pv = str(r_pv.get("feeder") or "").upper()
        obs_adj = max(bfs_line_pct, obs_pct - 0.6) if obs_pct > bfs_line_pct else obs_pct
        diff_pct = round(bfs_line_pct - obs_adj, 2)
        if abs(diff_pct) > _fd_max_obs_err[eff_fd_pv]:
            _fd_max_obs_err[eff_fd_pv] = abs(diff_pct)
        vdrop_obs_points.append({
            "so_cot": sc_pv,
            "feeder": eff_fd_pv,
            "obs_pct": round(obs_pct, 2),
            "bfs_pct": round(bfs_line_pct, 2),
            "bfs_total_pct": round(bfs_total_pct, 2),
            "diff_pct": diff_pct,
            "depth": int(pole_depth.get(sc_pv) or 1),
            "sample_count": int(r_pv.get("sample_count") or 0),
        })

    # Suppress WIRE_BM2_SUSPECT on feeders where user applied Tier 1 span wire overrides AND obs error < 2.5%
    if wire_suspect_notes:
        wire_suspect_notes = [
            (fd_w, bm2w, calw, vpct)
            for fd_w, bm2w, calw, vpct in wire_suspect_notes
            if not (fd_w in _fd_with_span_ov and _fd_max_obs_err.get(fd_w, 99.0) < 2.5)
        ]
    if wire_suspect_notes:
        topology_anomalies.append({
            "code": "WIRE_BM2_SUSPECT",
            "severity": "warning",
            "title": f"Nghi vấn sai cỡ dây BM2 tại {len(wire_suspect_notes)} lộ (ΔU đo xa cao bất thường)",
            "detail": "; ".join(f"Lộ {fd}: BM2 ghi {bm2w} nhưng đo xa ΔU={vpct:.1f}% (khớp {calw})" for fd, bm2w, calw, vpct in wire_suspect_notes[:3]),
        })
    # Check feeder count mismatch between TTHT topology vs official BM2 2027
    _ttht_fds_only = sorted(f["feeder"] for f in feeder_summary if f.get("feeder") and f.get("feeder") != "TBA_TU")
    _bm2_fds_only = sorted(k for k in (bm2_ref_map or {}).keys() if k and k != "TBA_TU")
    if _ttht_fds_only and _bm2_fds_only and set(_ttht_fds_only) != set(_bm2_fds_only):
        _bm2_desc = ", ".join(
            f"Lộ {k}: {bm2_ref_map[k].get('wire_type', '')} ({bm2_ref_map[k].get('length_km', 0)}km)"
            for k in _bm2_fds_only
        )
        _sh_sample = sorted(k for k in shared_poles_map.keys())[:4]
        _sh_part = f" (cột chung {', '.join(_sh_sample)})" if _sh_sample else ""
        topology_anomalies.append({
            "code": "FEEDER_COUNT_MISMATCH_BM2",
            "severity": "info",
            "title": f"Lệch tên lộ TTHT ({len(_ttht_fds_only)} lộ: {', '.join(_ttht_fds_only)}) vs BM2 ({len(_bm2_fds_only)} lộ: {', '.join(_bm2_fds_only)})",
            "detail": f"TTHT tách {len(_ttht_fds_only)} lộ{_sh_part}, còn BM2 2027 ghi [{_bm2_desc}].",
        })
    # Mid-line hub branch warning (branch starting mid-line instead of TBA_TU)
    if midline_hub_children:
        _mid_desc = []
        for _hb, _cfds in sorted(midline_hub_children.items()):
            for _item in _cfds:
                if isinstance(_item, tuple):
                    _cfd, _tap_root = _item[0], _item[1]
                else:
                    _cfd, _tap_root = _item, _hb
                _ckva = round((pole_subtree_by_fd.get((_cfd, _tap_root)) or {}).get("kva", 0.0), 1)
                _tap_lbl = f"{_hb}→{_tap_root}" if _tap_root != _hb else _hb
                _mid_desc.append(f"Lộ {_cfd} rẽ tại cột giữa tuyến {_tap_lbl} ({_ckva} kVA)")
        topology_anomalies.append({
            "code": "MIDLINE_HUB_FEEDER",
            "severity": "info",
            "title": f"Phát hiện {len(_mid_desc)} nhánh lộ rẽ từ cột giữa tuyến (không đi riêng từ TBA)",
            "detail": "; ".join(_mid_desc[:4]) + ". Hệ thống đã tự kế thừa điện áp tại nút rẽ và cộng truyền ngược dòng tải về đầu nguồn TBA.",
        })
    # Shared-tail check: shared poles with >=2 feeders that have no downstream split beyond a certain pole
    if len(shared_poles_map) >= 3:
        _leaf_shared = [sc for sc in sorted(shared_poles_map) if not any(ch in pole_map and ch not in shared_poles_map for ch in undirected_adj.get(sc, []))]
        if len(_leaf_shared) >= 2:
            topology_anomalies.append({
                "code": "SHARED_TAIL_SUSPECT",
                "severity": "info",
                "title": f"Có {len(_leaf_shared)} cột ngọn/cuối tuyến mang tên đi chung ({', '.join(_leaf_shared[:4])}...)",
                "detail": "Kiểm tra thực địa xem đoạn cuối thực sự treo 2–3 mạch song song hay chỉ còn 1 mạch mang tên ghép cũ từ TTHT.",
            })
    # Wire 4-source triangulation conflicts & Tier 4 fallback alerts
    if conn is not None and ma_diem_do:
        try:
            _tri_rows = conn.execute(
                "SELECT feeder, grade, recommended_wire, cad_trunk_wire, note FROM lv_wire_triangulation WHERE ma_diem_do=?",
                (ma_diem_do,),
            ).fetchall()
            _fwi = resolved_cond.get("feeder_wire_info", {})
            _tri_warns = []
            for _tr in _tri_rows:
                _g = (_tr["grade"] or "").upper()
                if _g.startswith("C") or _g.startswith("D") or _g == "B3_CAD_RESCUED_TIER4":
                    _tfd = _tr["feeder"]
                    _act_w = (_fwi.get(_tfd) or {}).get("wire_type", "")
                    _rec_w = _tr["recommended_wire"] or ""
                    if _act_w and _rec_w and _act_w != _rec_w:
                        _tri_warns.append(f"Lộ {_tfd} (đang áp {_act_w} vs đối soát {_rec_w}): {_tr['note']}")
                    else:
                        _tri_warns.append(f"Lộ {_tfd} [{_rec_w}]: {_tr['note']}")
            if _tri_warns:
                topology_anomalies.append({
                    "code": "WIRE_TRIANGULATION_ANOMALY",
                    "severity": "info",
                    "title": f"Gợi ý kiểm tra dây ({len(_tri_warns)} lộ theo đối soát đo xa)",
                    "detail": " | ".join(_tri_warns[:4]),
                })
        except Exception:
            pass
    _tier4_fds = [
        f"Lộ {f['feeder']} ({f['wire_type']})"
        for f in feeder_summary
        if f.get("feeder") != "TBA_TU" and int(f.get("wire_tier") or 4) >= 4
    ]
    if _tier4_fds:
        topology_anomalies.append({
            "code": "WIRE_TIER4_FALLBACK",
            "severity": "warning",
            "title": f"Có {len(_tier4_fds)} lộ đang dùng dây ước lượng (Tier 4, chưa xác nhận BM2/CAD)",
            "detail": f"Các lộ chưa có dữ liệu chuẩn BM2/CAD: {', '.join(_tier4_fds)}. Nên kiểm tra thực địa hoặc chỉnh tay cỡ dây.",
        })

    _chord_dicts = [{"from": u, "to": v, "length_m": dm} for u, v, dm in chord_loop_edges]
    diagnostic_items, _active_diag_items = build_structured_diagnostics(
        ma_diem_do=ma_diem_do,
        pole_map=pole_map,
        edges=edges,
        poles_detail=poles_detail,
        topology_anomalies=topology_anomalies,
        disconnected_bridges=disconnected_bridges,
        chord_loop_edges=_chord_dicts,
        tie_switches=tie_switches,
        wire_crossings=_cross_items,
        fold_backs=_fold_items,
        vdrop_obs_points=vdrop_obs_points,
        unmatched_customers=[],
        station_lat=station_lat,
        station_lon=station_lon,
        stale_notes=_stale_notes,
        dismissed_ids=ov_dismissed_set,
    )
    if ov_dismissed_set:
        _active_diag_codes = {it.get("code") for it in _active_diag_items}
        _dismissable_codes = {"WIRE_CROSSING", "SHARP_FOLD_BACK", "FAKE_TIE_LOOP", "TTHT_CHORD_LOOP"}
        topology_anomalies = [
            a for a in topology_anomalies
            if not (a.get("code") in _dismissable_codes and a.get("code") not in _active_diag_codes)
        ]

    return {
        "feeders": feeder_summary,
        "pole_map": pole_map,
        "pole_feeder": pole_feeder,
        "parent_of": parent_of,
        "pole_subtree_by_fd": pole_subtree_by_fd,
        "is_single_phase": is_1p_station,
        "poles_detail": poles_detail,
        "edges": edges,
        "pole_subtree_kva": pole_subtree_kva,
        "pole_subtree_cust": pole_subtree_cust,
        "pole_subtree_list": pole_subtree_list,
        "pole_depth": pole_depth,
        "total_loss_before_kw": round(bfs_final["total_loss_kw"], 3),
        "max_vdrop_before_pct": round(bfs_final["max_vdrop_pct"], 2),
        "auto_scale_kp": round(auto_scale_kp, 4),
        "has_tier4_estimate": bool(resolved_cond.get("has_tier4_estimate")),
        "loss_band": loss_band,
        "feeder_wire_info": resolved_cond.get("feeder_wire_info", {}),
        "wire_tier_counts": resolved_cond.get("tier_counts", {}),
        "wire_confidence_pct": resolved_cond.get("confidence_pct", 0.0),
        "tie_switches": tie_switches,
        "chord_loop_edges": _chord_dicts,
        "island_poles": island_poles,
        "disconnected_bridges": disconnected_bridges,
        "disconnected_kva": disc_kva_total,
        "topology_anomalies": topology_anomalies,
        "topology_override": topo_ov,
        "diagnostic_items": diagnostic_items,
        "vdrop_obs_points": vdrop_obs_points,
        "_naming_errors": _naming_errors,
        "_stale_notes": _stale_notes,
        "_bfs_ctx": {
            "children": children,
            "orders": orders,
            "own_kva": own_kva,
            "own_c3": own_c3,
            "span_km_map": span_km_map,
            "span_spec_map": span_spec_map,
            "shared_poles_map": shared_poles_map,
            "v_root_pu": v_root_pu,
            "station_sdm_kva": sdm_val,
            "is_single_phase": is_1p_station,
            "span_i_seg": bfs_final.get("span_i_seg") or {},
            "span_r_coeff": bfs_final.get("span_r_coeff") or {},
        },
    }


def _attach_rerooted_subtree(
    src_pmap: Dict[str, Dict[str, Any]],
    src_ctx: Dict[str, Any],
    ds_set: Set[str],
    tie_pole_src: str,
    tie_pole_dst: str,
    tie_dist_m: float,
    tie_spec: Dict[str, Any],
    cut_label: str,
    dst_pmap: Dict[str, Dict[str, Any]],
    dst_children: Dict[str, List[str]],
    dst_orders: Dict[str, List[Tuple[str, Optional[str], int]]],
    dst_own_kva: Dict[str, float],
    dst_own_c3: Dict[str, int],
    dst_span_km: Dict[Any, float],
    dst_span_spec: Dict[Any, Dict[str, Any]],
    full_bundle_poles: Optional[Set[str]] = None,
) -> bool:
    """Re-root a cut radial subtree at tie_pole_src and attach it under tie_pole_dst on destination grid."""
    if tie_pole_dst not in dst_pmap or tie_pole_src not in ds_set or not src_ctx:
        return False
    ds_adj: Dict[str, List[Tuple[str, float, Dict[str, Any]]]] = defaultdict(list)
    seen_ds_edges: Set[Tuple[str, str]] = set()
    src_sp_map = src_ctx.get("span_spec_map") or {}
    src_km_map = src_ctx.get("span_km_map") or {}
    for fd_s, ord_s in (src_ctx.get("orders") or {}).items():
        for cur_s, par_s, _ in ord_s:
            if cur_s in ds_set and par_s in ds_set:
                ek_s = tuple(sorted((cur_s, par_s)))
                if ek_s in seen_ds_edges:
                    continue
                seen_ds_edges.add(ek_s)
                l_s = float(src_km_map.get((fd_s, cur_s), src_km_map.get(cur_s, 0.04)))
                sp_s = src_sp_map.get((fd_s, cur_s), src_sp_map.get(cur_s, tie_spec))
                ds_adj[cur_s].append((par_s, l_s, sp_s))
                ds_adj[par_s].append((cur_s, l_s, sp_s))

    dst_fd = next(iter(dst_orders.keys()), "A")
    tp_dst_depth = 1
    for fdk, ord_d_l in dst_orders.items():
        for c_d, _, d_d in ord_d_l:
            if c_d == tie_pole_dst:
                dst_fd = fdk
                tp_dst_depth = d_d
                break

    pfx = f"__TR_{cut_label}__"
    src_sh = src_ctx.get("shared_poles_map") or {}
    q_rr: deque[Tuple[str, str, int, float, Dict[str, Any]]] = deque([(
        tie_pole_src, tie_pole_dst, tp_dst_depth + 1, max(0.005, float(tie_dist_m or 10.0) / 1000.0), tie_spec
    )])
    vis_rr: Set[str] = set()
    while q_rr:
        orig_n, par_id, dpt_rr, skm_rr, sspec_rr = q_rr.popleft()
        if orig_n in vis_rr:
            continue
        vis_rr.add(orig_n)
        nid = f"{pfx}{orig_n}"
        dst_pmap[nid] = src_pmap.get(orig_n, {"so_cot": nid})
        # Full-bundle shared-pole cut transfers 100% of pole load (sh_div = 1.0); single-feeder fallback uses 1/N
        if orig_n in src_sh:
            if full_bundle_poles is not None and orig_n in full_bundle_poles:
                sh_div = 1.0
            else:
                sh_div = float(max(1, len(src_sh[orig_n])))
        else:
            sh_div = 1.0
        dst_own_kva[nid] = float(src_ctx["own_kva"].get(orig_n, 0.0)) / sh_div
        dst_own_c3[nid] = int(src_ctx["own_c3"].get(orig_n, 0))
        dst_span_km[nid] = skm_rr
        dst_span_km[(dst_fd, nid)] = skm_rr
        dst_span_spec[nid] = sspec_rr
        dst_span_spec[(dst_fd, nid)] = sspec_rr
        dst_children.setdefault(par_id, []).append(nid)
        dst_children.setdefault(nid, [])
        dst_orders[dst_fd].append((nid, par_id, dpt_rr))
        for nb_n, l_n, sp_n in ds_adj.get(orig_n, []):
            if nb_n not in vis_rr:
                q_rr.append((nb_n, nid, dpt_rr + 1, l_n, sp_n))
    return True


def analyze_lv_transfer(
    ma_diem_do: str,
    mode: str = "relief",
    radius_m: float = 1000.0,
    target_load_pct: float = 85.0,
    wire_type: str = "ABC70",
    branch_wire: str = "ABC50",
    feeder_wires: Optional[Dict[str, str]] = None,
    start_date: str = "",
    end_date: str = "",
    extra_span_overrides: Optional[Dict[Tuple[str, str], str]] = None,
    extra_topo_override: Optional[Dict[str, Any]] = None,
    extra_topo_overrides_by_station: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo TBA")
    spec = CONDUCTOR_SPECS.get(wire_type, CONDUCTOR_SPECS["ABC70"])
    b_spec = CONDUCTOR_SPECS.get(branch_wire, CONDUCTOR_SPECS["ABC50"])
    f_specs = {k: CONDUCTOR_SPECS[v] for k, v in (feeder_wires or {}).items() if v in CONDUCTOR_SPECS}

    conn = get_conn()
    try:
        st_row = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=? AND status='active'", (code,)).fetchone()
        if not st_row:
            raise ValueError(f"Không tìm thấy trạm {code}")
        st_a = dict(st_row)
        sdm_a = float(st_a.get("sdm") or 0)

        if not start_date or not end_date or start_date == end_date:
            eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        else:
            eff_sd, eff_ed = start_date, end_date
        cutoff_dates = _load_station_cutoff_dates(conn)
        eff_sd_a = eff_sd
        c_cut_a = cutoff_dates.get(code, "")
        if c_cut_a and eff_ed and c_cut_a <= eff_ed and (not eff_sd_a or c_cut_a > eff_sd_a):
            eff_sd_a = c_cut_a
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoff_dates)
        cosphi_a = _load_station_cosphi(conn, code, eff_sd_a, eff_ed)
        k_kcb_a, k_phase_worst_a = _load_station_imbalance(conn, code, eff_sd_a, eff_ed)
        energy_closure_a = _load_energy_closure(conn, code, eff_sd_a, eff_ed)
        neighbor_phase_info = _load_neighbor_phase_info(conn, eff_sd, eff_ed)
        s_a = peaks.get(code, 0.0)
        s_a_p95 = _load_station_p95_peak(conn, code, eff_sd_a, eff_ed) or s_a
        vt12_ratios = _load_vt12_ratios(conn, code, eff_sd_a, eff_ed, ref_peak_kva=s_a)
        cur_pct_a = round((s_a / sdm_a * 100.0), 1) if sdm_a > 0 else 0.0

        gis_map = {
            r["ma_diem_do"]: dict(r)
            for r in conn.execute("SELECT * FROM ttht_tba_gis WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall()
        }
        try:
            _poles_for_gps: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for _pr in conn.execute(
                "SELECT ma_diem_do, so_cot, lk_type, lat, lon FROM ttht_lv_poles WHERE lat IS NOT NULL AND lon IS NOT NULL"
            ).fetchall():
                _poles_for_gps[str(_pr["ma_diem_do"] or "")].append(dict(_pr))
            for _mc, _plist in _poles_for_gps.items():
                _cur_g = gis_map.get(_mc, {})
                _tlat, _tlon = resolve_station_04kv_gps(_plist, _cur_g.get("lat"), _cur_g.get("lon"))
                if _tlat is not None and _tlon is not None:
                    if not _cur_g:
                        gis_map[_mc] = {"ma_diem_do": _mc, "lat": _tlat, "lon": _tlon}
                    else:
                        _cur_g["lat"] = _tlat
                        _cur_g["lon"] = _tlon
        except Exception:
            pass
        gis_a = gis_map.get(code, {})
        lat_a, lon_a = gis_a.get("lat"), gis_a.get("lon")
        ensure_repair_tables(conn)
        saved_ov_map: Dict[str, Dict[str, Any]] = {}
        try:
            for ovr in conn.execute("SELECT ma_diem_do, override_json, note, updated_at FROM lv_topology_overrides").fetchall():
                if ovr["override_json"]:
                    parsed_o = parse_topo_override(ovr["override_json"])
                    saved_ov_map[ovr["ma_diem_do"]] = parsed_o
        except Exception:
            saved_ov_map = {}
        if extra_topo_overrides_by_station:
            for ek_st, ev_st in extra_topo_overrides_by_station.items():
                saved_ov_map[ek_st] = parse_topo_override(ev_st)
        elif extra_topo_override is not None:
            saved_ov_map[code] = parse_topo_override(extra_topo_override)
        for st_ov_code, st_ov_obj in saved_ov_map.items():
            tc_ov = st_ov_obj.get("tba_coords")
            if isinstance(tc_ov, dict) and tc_ov.get("lat") is not None and tc_ov.get("lon") is not None:
                gm_entry = gis_map.setdefault(st_ov_code, {"ma_diem_do": st_ov_code})
                gm_entry["lat"] = float(tc_ov["lat"])
                gm_entry["lon"] = float(tc_ov["lon"])
        gis_a = gis_map.get(code, {})
        lat_a, lon_a = gis_a.get("lat"), gis_a.get("lon")

        adj_rows = conn.execute(
            "SELECT ma_diem_do_a, ma_diem_do_b FROM tba_adjacency WHERE ma_diem_do_a=? OR ma_diem_do_b=?",
            (code, code),
        ).fetchall()
        confirmed_ties: Dict[str, Optional[float]] = {}
        for ar in adj_rows:
            other = ar["ma_diem_do_b"] if ar["ma_diem_do_a"] == code else ar["ma_diem_do_a"]
            confirmed_ties[other] = None

        special_excluded: Set[str] = set()
        try:
            for sr in conn.execute("SELECT ma_diem_do, special_flag FROM mba_asset_specs WHERE COALESCE(special_flag,'')!=''").fetchall():
                if sr["special_flag"] in ("Cô lập", "Thanh lý"):
                    special_excluded.add(sr["ma_diem_do"])
        except Exception:
            pass

        all_active = [
            dict(r)
            for r in conn.execute("SELECT ma_diem_do, ten_tba, xt, tai_san, sdm FROM master_tba WHERE status='active'").fetchall()
        ]
        sdm_by_code_all = {r["ma_diem_do"]: float(r["sdm"] or 0.0) for r in all_active}
        station_is_1p_map = _load_station_1p_map(conn, sdm_by_code_all)
        station_is_1p_a = station_is_1p_map.get(code, _is_station_1p(conn, code, sdm_val=sdm_a))
        if station_is_1p_a:
            k_kcb_a, k_phase_worst_a = 1.0, 1.0
        from app.services.lv_repair_engine import load_station_poles_and_loads
        raw_poles_a, raw_loads_a, eff_pole_code_a = load_station_poles_and_loads(conn, code)
        raw_lat_a, raw_lon_a = lat_a, lon_a
        ov_a = saved_ov_map.get(code) or {}
        if ov_a:
            poles, loads, lat_a, lon_a, _, _ = resolve_effective_station_poles_and_loads(
                conn, code, raw_poles_a, raw_loads_a, raw_lat_a, raw_lon_a, ov_a
            )
        else:
            poles, loads = raw_poles_a, raw_loads_a
        cust_pole_ov_a = ov_a.get("customer_pole_map") or {}
        merged_pole_ov_a = ov_a.get("merged_poles") or {}
        doxa_actual_count = 0
        total_cust_count = 0
        kwh_period_total = 0.0
        customers_by_pole: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        try:
            d_row = conn.execute(
                "SELECT COUNT(*) AS total_c, SUM(CASE WHEN is_actual=1 THEN 1 ELSE 0 END) AS act_c, SUM(COALESCE(kwh_period, 0)) AS tot_kwh "
                "FROM lv_customer_loads WHERE ma_diem_do=?",
                (code,),
            ).fetchone()
            if d_row:
                total_cust_count = int(d_row["total_c"] or 0)
                doxa_actual_count = int(d_row["act_c"] or 0)
                kwh_period_total = round(float(d_row["tot_kwh"] or 0.0), 1)
            for cr in conn.execute(
                """
                SELECT c.ma_ddo, c.ten_khang, c.so_cot, c.so_pha, c.gia_dien,
                       COALESCE(l.kwh_period, 0) AS kwh_period, COALESCE(l.p_max_kw, 0) AS p_max_kw,
                       COALESCE(l.is_actual, 0) AS is_actual
                FROM ttht_lv_customers c
                LEFT JOIN lv_customer_loads l ON l.ma_diem_do=c.ma_diem_do AND l.ma_ddo=c.ma_ddo
                WHERE c.ma_diem_do=?
                ORDER BY COALESCE(l.p_max_kw, 0) DESC, c.ten_khang
                """,
                (code,),
            ).fetchall():
                c_dict = dict(cr)
                ddo_c = str(c_dict.get("ma_ddo") or "").strip()
                sc_c = (c_dict.get("so_cot") or "").strip().upper()
                if ddo_c in cust_pole_ov_a:
                    sc_c = cust_pole_ov_a[ddo_c]
                sc_c = merged_pole_ov_a.get(sc_c, sc_c)
                c_dict["so_cot"] = sc_c
                if sc_c:
                    customers_by_pole[sc_c].append(c_dict)
        except Exception:
            pass
    finally:
        conn.close()

    # Preload pole GPS coordinates for boundary-pole proximity expansion (catches long feeders > radius_m whose end poles meet <= 650m)
    scan_radius_m = max(float(radius_m) * 1.8, 1800.0)
    poles_a_gps = [(float(p["lat"]), float(p["lon"])) for p in poles if p.get("lat") and p.get("lon")]
    pole_gps_by_station: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    unmapped_ttht_neighbors: List[Dict[str, Any]] = []
    conn_nb = get_conn()
    try:
        if poles_a_gps:
            raw_by_st_tmp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for pr in conn_nb.execute("SELECT ma_diem_do, so_cot, feeder, lat, lon, lk_next, lk_prev, lk_type FROM ttht_lv_poles WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall():
                if pr["ma_diem_do"] in saved_ov_map:
                    raw_by_st_tmp[pr["ma_diem_do"]].append(dict(pr))
                else:
                    pole_gps_by_station[pr["ma_diem_do"]].append((float(pr["lat"]), float(pr["lon"])))
            for ov_m, ov_p_list in raw_by_st_tmp.items():
                eff_nb_p, _, _, _, _, _ = resolve_effective_station_poles_and_loads(
                    conn_nb, ov_m, ov_p_list, {}, None, None, saved_ov_map[ov_m]
                )
                for ep in eff_nb_p:
                    if ep.get("lat") is not None and ep.get("lon") is not None:
                        pole_gps_by_station[ov_m].append((float(ep["lat"]), float(ep["lon"])))
        if lat_a and lon_a:
            try:
                for ur in conn_nb.execute(
                    "SELECT ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen, lat, lon FROM ttht_all_substations "
                    "WHERE COALESCE(matched_ma_diem_do,'')='' AND lat IS NOT NULL AND lon IS NOT NULL AND tram_type='SPUBLIC'"
                ).fetchall():
                    ud = round(haversine_km(lat_a, lon_a, float(ur["lat"]), float(ur["lon"])) * 1000.0, 0)
                    if ud <= float(radius_m):
                        unmapped_ttht_neighbors.append({
                            "ttht_ma_tram": ur["ttht_ma_tram"],
                            "ttht_ten_tram": ur["ttht_ten_tram"],
                            "xuattuyen": ur["xuattuyen"],
                            "distance_m": ud,
                            "lat": float(ur["lat"]),
                            "lon": float(ur["lon"]),
                        })
                unmapped_ttht_neighbors.sort(key=lambda x: x["distance_m"])
            except Exception:
                pass
        committed_kva_map: Dict[str, float] = defaultdict(float)
        try:
            sp_rows = conn_nb.execute("SELECT ma_diem_do, scenario_json FROM lv_saved_plans WHERE ma_diem_do != ?", (code,)).fetchall()
            for spr in sp_rows:
                try:
                    sc_obj = json.loads(spr["scenario_json"] or "{}")
                    for c_saved in (sc_obj.get("cuts") or []):
                        tc_s = (c_saved.get("target_code") or "").strip()
                        if tc_s:
                            committed_kva_map[tc_s] += float(c_saved.get("transfer_kva") or 0.0)
                except Exception:
                    pass
        except Exception:
            pass
    finally:
        conn_nb.close()

    # Find eligible neighboring receiving TBAs AND nearby map-context TBAs (even if headroom < 3 kVA)
    neighbors: List[Dict[str, Any]] = []
    nearby_map_only: List[Dict[str, Any]] = []
    limit_pct = min(100.0, max(60.0, float(target_load_pct)))
    for st_b in all_active:
        cb = st_b["ma_diem_do"]
        if cb == code or cb in special_excluded:
            continue
        cb_is_1p = station_is_1p_map.get(cb, float(st_b.get("sdm") or 0) in (10.0, 15.0, 25.0, 31.5, 37.5))
        if (not station_is_1p_a) and cb_is_1p:
            continue
        ts_low = (st_b.get("tai_san") or "").lower()
        dt_low = (st_b.get("doi_tuong") or "").lower()
        gb_chk = gis_map.get(cb) or {}
        if ("khách" in ts_low or "chuyên" in ts_low or "khách" in dt_low or "chuyên" in dt_low or (gb_chk.get("tram_type") or "").upper() == "SPRIVATE") and cb not in confirmed_ties:
            continue
        sdm_b = float(st_b.get("sdm") or 0)
        if sdm_b <= 0:
            continue
        s_b = peaks.get(cb, 0.0)
        pct_b = (s_b / sdm_b * 100.0)
        committed_b = committed_kva_map.get(cb, 0.0)
        eff_nb_limit_pct = 100.0 if mode == "emergency_100" else float(limit_pct)
        headroom_kva = max(0.0, (eff_nb_limit_pct / 100.0) * sdm_b - s_b - committed_b)

        gb = gis_map.get(cb)
        dist_m: Optional[float] = None
        if lat_a and lon_a and gb and gb.get("lat") and gb.get("lon"):
            dist_m = round(haversine_km(lat_a, lon_a, gb["lat"], gb["lon"]) * 1000.0, 0)
        elif cb in confirmed_ties and confirmed_ties[cb]:
            dist_m = float(confirmed_ties[cb])

        is_tie = cb in confirmed_ties
        if not is_tie:
            if dist_m is None or dist_m > scan_radius_m:
                continue
            if dist_m > radius_m:
                # Keep only if boundary poles actually meet within 650m
                b_gps = pole_gps_by_station.get(cb) or []
                if not (poles_a_gps and b_gps):
                    continue
                min_p_m = min(haversine_km(pa[0], pa[1], pb[0], pb[1]) * 1000.0 for pa in poles_a_gps for pb in b_gps)
                if min_p_m > 650.0:
                    continue

        nb_entry = {
            "ma_diem_do": cb,
            "ten_tba": _format_tba_display_name(st_b.get("ten_tba") or cb, gb),
            "xt": st_b.get("xt") or "",
            "sdm": sdm_b,
            "cur_kva": round(s_b, 1),
            "cur_pct": round(pct_b, 1),
            "headroom_kva": round(headroom_kva, 1),
            "distance_m": dist_m,
            "is_confirmed_tie": is_tie,
            "is_single_phase": bool(cb_is_1p),
            "lat": gb.get("lat") if gb else None,
            "lon": gb.get("lon") if gb else None,
        }
        if headroom_kva < 3.0:
            nearby_map_only.append(nb_entry)
            continue
        neighbors.append(nb_entry)

    neighbors.sort(key=lambda x: (0 if x["is_confirmed_tie"] else 1, x["distance_m"] if x["distance_m"] is not None else 99999.0, -x["headroom_kva"]))
    nearby_map_only.sort(key=lambda x: (x["distance_m"] if x["distance_m"] is not None else 99999.0,))

    # Load (and if needed auto-sync) LV pole topologies for top neighbors so we find TRUE boundary pole tie-ins
    neighbor_poles_map: Dict[str, List[Dict[str, Any]]] = {}
    neighbor_trees_map: Dict[str, Dict[str, Any]] = {}
    neighbor_cosphi_map: Dict[str, float] = {}
    neighbor_k_kcb_map: Dict[str, float] = {}
    neighbor_kpw_map: Dict[str, float] = {}
    neighbor_vt12_map: Dict[str, List[float]] = {}
    neighbor_grids: List[Dict[str, Any]] = []
    map_context_candidates = neighbors[:12] + nearby_map_only[:3]
    if map_context_candidates:
        nb_codes = [nb["ma_diem_do"] for nb in map_context_candidates]
        all_nb_meta = {nb["ma_diem_do"]: nb for nb in map_context_candidates}
        conn2 = get_conn()
        try:
            has_cookie = bool(_get_setting(conn2, "ttht_cookie"))
            for nbc in nb_codes:
                nb_poles, nb_loads, _ = load_station_poles_and_loads(conn2, nbc)
                if not nb_poles and has_cookie and len(neighbor_poles_map) < 5:
                    try:
                        sync_lv_topology_for_station(nbc)
                        nb_poles, nb_loads, _ = load_station_poles_and_loads(conn2, nbc)
                    except Exception:
                        pass
                if nb_poles or (saved_ov_map.get(nbc) or {}).get("added_poles"):
                    nb_meta = all_nb_meta.get(nbc, {})
                    nb_gis = gis_map.get(nbc, {})
                    nb_ttht_tram = (nb_gis.get("ttht_ma_tram") or "").strip()
                    if not nb_ttht_tram:
                        nb_tr_row = conn2.execute("SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (nbc,)).fetchone()
                        nb_ttht_tram = (nb_tr_row["ttht_ma_tram"] or "").strip() if nb_tr_row else ""
                    nb_cosphi = _load_station_cosphi(conn2, nbc, start_date, end_date)
                    nb_k_kcb, nb_kpw = _load_station_imbalance(conn2, nbc, start_date, end_date)
                    nb_is_1p = station_is_1p_map.get(nbc, _is_station_1p(conn2, nbc, float(nb_meta.get("sdm") or 0.0)))
                    if nb_is_1p:
                        nb_k_kcb, nb_kpw = 1.0, 1.0
                    nb_p95 = _load_station_p95_peak(conn2, nbc, start_date, end_date) or float(nb_meta.get("cur_kva") or 0.0)
                    nb_vt12 = _load_vt12_ratios(conn2, nbc, start_date, end_date, ref_peak_kva=float(nb_meta.get("cur_kva") or 0.0))
                    neighbor_cosphi_map[nbc] = nb_cosphi
                    neighbor_k_kcb_map[nbc] = nb_k_kcb
                    neighbor_kpw_map[nbc] = nb_kpw
                    neighbor_vt12_map[nbc] = nb_vt12
                    nb_tree_res = _build_lv_tree_and_bfs(
                        nb_poles, nb_loads, float(nb_meta.get("cur_kva") or 0.0),
                        nb_meta.get("lat"), nb_meta.get("lon"), spec, cosfi=nb_cosphi, branch_spec=b_spec,
                        conn=conn2, ma_diem_do=nbc, ttht_ma_tram=nb_ttht_tram,
                        default_trunk_wire=wire_type, default_branch_wire=branch_wire,
                        k_kcb=nb_k_kcb, vdrop_cal_kva=nb_p95,
                        station_sdm_kva=float(nb_meta.get("sdm") or 0.0),
                        is_single_phase_station=nb_is_1p,
                        extra_topo_overrides_by_station=saved_ov_map,
                    )
                    neighbor_trees_map[nbc] = nb_tree_res
                    nb_poles_eff = list((nb_tree_res.get("pole_map") or {}).values()) or nb_poles
                    neighbor_poles_map[nbc] = nb_poles_eff
                    nb_pmap = {p["so_cot"]: p for p in nb_poles_eff}
                    nb_edges: List[Dict[str, Any]] = []
                    seen_e: Set[Tuple[str, str]] = set()
                    for p in nb_poles_eff:
                        sc_b = p["so_cot"]
                        for field in ("lk_prev", "lk_next"):
                            for ref in (p.get(field) or "").split("$"):
                                ref_s = ref.strip()
                                if ref_s and ref_s in nb_pmap and ref_s != sc_b:
                                    ek = tuple(sorted((sc_b, ref_s)))
                                    if ek not in seen_e:
                                        seen_e.add(ek)
                                        nb_edges.append({"from": sc_b, "to": ref_s})
                    nb_meta = all_nb_meta.get(nbc, {})
                    nb_tree_obj = nb_tree_res
                    nb_tree_edges = nb_tree_obj.get("edges") or nb_edges
                    try:
                        nb_doxa_cnt = int(conn2.execute("SELECT COUNT(*) FROM lv_customer_loads WHERE ma_diem_do=? AND is_actual=1", (nbc,)).fetchone()[0])
                        nb_cust_cnt = int(conn2.execute("SELECT COUNT(*) FROM ttht_lv_customers WHERE ma_diem_do=?", (nbc,)).fetchone()[0])
                    except Exception:
                        nb_doxa_cnt, nb_cust_cnt = 0, 0
                    neighbor_grids.append({
                        "ma_diem_do": nbc,
                        "ten_tba": nb_meta.get("ten_tba") or nbc,
                        "poles": nb_poles_eff,
                        "edges": nb_tree_edges,
                        "feeders": nb_tree_obj.get("feeders") or [],
                        "total_loss_kw": nb_tree_obj.get("total_loss_before_kw"),
                        "max_vdrop_pct": nb_tree_obj.get("max_vdrop_before_pct"),
                        "cosphi": nb_cosphi,
                        "loss_band": nb_tree_obj.get("loss_band"),
                        "wire_confidence_pct": nb_tree_obj.get("wire_confidence_pct", 0.0),
                        "doxa2_actual_count": nb_doxa_cnt,
                        "total_cust_count": nb_cust_cnt,
                        "topology_override": nb_tree_obj.get("topology_override", {}),
                        "topology_anomalies": nb_tree_obj.get("topology_anomalies", []),
                        "diagnostic_items": nb_tree_obj.get("diagnostic_items", []),
                    })
        finally:
            conn2.close()

    # Topology-aware cut/split analysis if LV poles exist
    has_lv_topology = len(poles) > 0
    tree = None
    if has_lv_topology:
        conn_tree = get_conn()
        try:
            ttht_ma_tram_a = (gis_a.get("ttht_ma_tram") or "").strip()
            if not ttht_ma_tram_a:
                tr_a_row = conn_tree.execute("SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
                ttht_ma_tram_a = (tr_a_row["ttht_ma_tram"] or "").strip() if tr_a_row else ""
            tree = _build_lv_tree_and_bfs(
                raw_poles_a, raw_loads_a, s_a, raw_lat_a, raw_lon_a, spec,
                cosfi=cosphi_a, branch_spec=b_spec, feeder_specs=f_specs,
                conn=conn_tree, ma_diem_do=code, ttht_ma_tram=ttht_ma_tram_a,
                explicit_feeder_wires=feeder_wires, default_trunk_wire=wire_type, default_branch_wire=branch_wire,
                k_kcb=k_kcb_a, vdrop_cal_kva=s_a_p95,
                station_sdm_kva=sdm_a,
                extra_span_overrides=extra_span_overrides,
                is_single_phase_station=station_is_1p_a,
                extra_topo_override=extra_topo_override,
                extra_topo_overrides_by_station=extra_topo_overrides_by_station,
            )
        finally:
            conn_tree.close()

    cut_options: List[Dict[str, Any]] = []
    combo_options: List[Dict[str, Any]] = []
    multi_station_plan: Optional[Dict[str, Any]] = None
    all_scenarios: List[Dict[str, Any]] = []
    needed_relief_kva = max(0.0, s_a - 0.75 * sdm_a) if mode == "relief" else s_a

    if tree and neighbors:
        pmap = tree["pole_map"]
        # Precompute REAL boundary tie poles (<= 65m) per (feeder, target_code) so interior poles
        # like B4 or A5 NEVER invent diagonal sky-wires bypassing the actual boundary pole (e.g. RB2/1 <-> RA2/1).
        feeder_target_real_ties: Dict[Tuple[str, str], List[Tuple[str, str, float, Dict[str, Any]]]] = defaultdict(list)
        poles_by_fd_k: Dict[str, List[str]] = defaultdict(list)
        resolved_pf = tree.get("pole_feeder") or {}
        sh_map_a = (tree.get("_bfs_ctx") or {}).get("shared_poles_map") or {}
        parent_of_map = tree.get("parent_of") or {}
        for p_c, p_o in pmap.items():
            if not (p_o.get("lat") and p_o.get("lon")):
                continue
            p_fds = sorted(sh_map_a[p_c]) if p_c in sh_map_a else [(resolved_pf.get(p_c) or p_o.get("feeder") or _extract_feeder_name(p_c) or "A").strip()]
            for fd_k in p_fds:
                if fd_k and fd_k != "TBA_TU":
                    poles_by_fd_k[fd_k].append(p_c)
        for fd_k, fd_poles_k in poles_by_fd_k.items():
            for nb in neighbors:
                nb_poles = neighbor_poles_map.get(nb["ma_diem_do"]) or []
                for pa_code in fd_poles_k:
                    pa_obj = pmap[pa_code]
                    for pb_obj in nb_poles:
                        if not pb_obj.get("lat") or not pb_obj.get("lon"):
                            continue
                        dp = haversine_km(pa_obj["lat"], pa_obj["lon"], pb_obj["lat"], pb_obj["lon"]) * 1000.0
                        if dp <= 65.0:
                            feeder_target_real_ties[(fd_k, nb["ma_diem_do"])].append((
                                pa_code,
                                pb_obj["so_cot"],
                                dp,
                                {
                                    "is_pole_tie": True,
                                    "tie_pole_a": pa_code,
                                    "tie_pole_a_lat": pa_obj["lat"],
                                    "tie_pole_a_lon": pa_obj["lon"],
                                    "tie_pole_b": pb_obj["so_cot"],
                                    "tie_pole_b_lat": pb_obj["lat"],
                                    "tie_pole_b_lon": pb_obj["lon"],
                                },
                            ))
        # For each (feeder, target), prune poles dominated by a closer boundary tie within the same
        # 120m neighborhood so interior poles like B3 (44m) or B4 (58m) never bypass RB2/1 <-> RA2/1 (12m),
        # while preserving distinct boundary ties on separate branches >120m apart.
        for ft_key in list(feeder_target_real_ties.keys()):
            t_list = feeder_target_real_ties[ft_key]
            kept_ties = []
            for t in t_list:
                pa_lat = float(t[3]["tie_pole_a_lat"])
                pa_lon = float(t[3]["tie_pole_a_lon"])
                dominated = any(
                    (t2[2] + 5.0 < t[2])
                    and (haversine_km(pa_lat, pa_lon, float(t2[3]["tie_pole_a_lat"]), float(t2[3]["tie_pole_a_lon"])) * 1000.0 <= 120.0)
                    for t2 in t_list
                )
                if not dominated:
                    kept_ties.append(t)
            feeder_target_real_ties[ft_key] = kept_ties

        # Evaluate each (pole, neighbor) pair as a candidate boundary tie-in
        true_tba_set_a = {
            sc_t for sc_t, po_t in pmap.items()
            if (po_t.get("lk_type") or "").strip().upper() in ("SPUBLIC", "SPRIVATE")
            or ((po_t.get("feeder") or "").strip().upper() == "TBA_TU" and not _get_pole_feeders(sc_t))
        }
        for sc, p_obj in pmap.items():
            if sc in true_tba_set_a:
                continue
            ds_poles = tree["pole_subtree_list"].get(sc, [sc])
            ds_set = set(ds_poles)
            ds_fd_union: Set[str] = set()
            for dp_u in ds_poles:
                if dp_u in sh_map_a:
                    ds_fd_union |= {f for f in sh_map_a[dp_u] if f and f not in ("TBA_TU", "TIE")}
                else:
                    fd_u = resolved_pf.get(dp_u) or (pmap.get(dp_u) or {}).get("feeder") or _extract_feeder_name(dp_u)
                    if fd_u and fd_u not in ("TBA_TU", "TIE"):
                        ds_fd_union.add(fd_u)
            sh_fds = sorted(ds_fd_union)
            if len(sh_fds) >= 2:
                is_shared_cut = True
                fd_sc = "+".join(sh_fds)
                cut_feeders = sh_fds
                shared_cut_feeders_out = sh_fds
            else:
                is_shared_cut = False
                fd_sc = (sh_fds[0] if sh_fds else (resolved_pf.get(sc) or p_obj.get("feeder") or _extract_feeder_name(sc)))
                cut_feeders = [fd_sc]
                shared_cut_feeders_out = []
            if fd_sc == "TBA_TU":
                continue
            sub_kva = tree["pole_subtree_kva"].get(sc, 0.0)
            if sub_kva < 1.5:
                continue
            p_lat, p_lon = p_obj.get("lat"), p_obj.get("lon")
            # Evaluate ALL valid neighboring TBAs for this branch using ONLY real boundary tie poles when present
            valid_nb_ties: List[Tuple[Dict[str, Any], float, Dict[str, Any]]] = []
            for nb in neighbors:
                if nb["headroom_kva"] + 1e-6 < sub_kva and mode == "relief":
                    continue
                if nb["headroom_kva"] < min(sub_kva, 3.0 if mode == "emergency_100" else 5.0):
                    continue
                if mode == "emergency_100" and sub_kva > (1.0 * nb["sdm"] - nb["cur_kva"] + 1e-6):
                    continue
                real_ties = [t for fk in cut_feeders for t in (feeder_target_real_ties.get((fk, nb["ma_diem_do"])) or [])]
                if real_ties:
                    # Physical rule: if this (feeder, target) has real <=65m boundary tie poles,
                    # ONLY allow cuts whose subtree CONTAINS a real boundary tie pole!
                    matching_ties = [t for t in real_ties if t[0] in ds_set]
                    if not matching_ties:
                        continue
                    best_t = min(matching_ties, key=lambda t: t[2])
                    valid_nb_ties.append((nb, best_t[2], best_t[3]))
                    continue

                nb_poles = neighbor_poles_map.get(nb["ma_diem_do"]) or []
                d_m = None
                tie_info: Dict[str, Any] = {"is_pole_tie": False}
                if nb_poles:
                    min_pair_d = 999999.0
                    for pa_code in ds_poles:
                        pa_obj = pmap.get(pa_code)
                        if not pa_obj or not pa_obj.get("lat") or not pa_obj.get("lon"):
                            continue
                        for pb_obj in nb_poles:
                            if not pb_obj.get("lat") or not pb_obj.get("lon"):
                                continue
                            dp = haversine_km(pa_obj["lat"], pa_obj["lon"], pb_obj["lat"], pb_obj["lon"]) * 1000.0
                            if dp < min_pair_d:
                                min_pair_d = dp
                                tie_info = {
                                    "is_pole_tie": True,
                                    "tie_pole_a": pa_code,
                                    "tie_pole_a_lat": pa_obj["lat"],
                                    "tie_pole_a_lon": pa_obj["lon"],
                                    "tie_pole_b": pb_obj["so_cot"],
                                    "tie_pole_b_lat": pb_obj["lat"],
                                    "tie_pole_b_lon": pb_obj["lon"],
                                }
                    if min_pair_d < 999999.0:
                        d_m = min_pair_d
                if d_m is None:
                    if p_lat and p_lon and nb.get("lat") and nb.get("lon"):
                        d_m = haversine_km(p_lat, p_lon, nb["lat"], nb["lon"]) * 1000.0
                    else:
                        d_m = nb["distance_m"] if nb["distance_m"] is not None else 9999.0
                max_tie_m = 65.0 if nb_poles else min(float(radius_m), 250.0)
                if d_m > max_tie_m:
                    continue
                valid_nb_ties.append((nb, d_m, tie_info))

            for best_nb, best_d, best_tie_info in valid_nb_ties:

                eff_transfer = sub_kva if mode == "emergency_100" else min(sub_kva, best_nb["headroom_kva"])
                new_s_a = max(0.0, s_a - eff_transfer)
                new_pct_a = round((new_s_a / sdm_a * 100.0), 1) if sdm_a > 0 else 0.0
                new_s_b = best_nb["cur_kva"] + eff_transfer
                new_pct_b = round((new_s_b / best_nb["sdm"] * 100.0), 1)

                # Explicit 2-station loss comparison (Before vs After) using exact post-cut BFS + 50°C + VT-12
                dist_km = max(0.005, best_d / 1000.0)
                loss_a_before = tree["total_loss_before_kw"]
                bfs_ctx = tree.get("_bfs_ctx") or {}
                if bfs_ctx:
                    v_root_a_pre = _calc_mba_vroot_pu(new_s_a, sdm_a, cosphi_a)
                    bfs_after = _run_radial_bfs(
                        pmap,
                        bfs_ctx["children"],
                        bfs_ctx["orders"],
                        bfs_ctx["own_kva"],
                        bfs_ctx["own_c3"],
                        bfs_ctx["span_km_map"],
                        spec,
                        cosfi=cosphi_a,
                        excluded_nodes=set(ds_poles),
                        shared_poles_map=bfs_ctx.get("shared_poles_map"),
                        span_spec_map=bfs_ctx.get("span_spec_map"),
                        k_kcb=k_kcb_a,
                        v_root_pu=v_root_a_pre,
                        is_single_phase_station=station_is_1p_a,
                    )
                    loss_a_after = bfs_after["total_loss_kw"]
                else:
                    ratio_kept = (new_s_a / s_a) if s_a > 0 else 1.0
                    loss_a_after = loss_a_before * (ratio_kept ** 2)

                nb_tree = neighbor_trees_map.get(best_nb["ma_diem_do"])
                nb_cos = neighbor_cosphi_map.get(best_nb["ma_diem_do"], cosphi_a)
                nb_is_1p = bool((nb_tree or {}).get("is_single_phase", station_is_1p_map.get(best_nb["ma_diem_do"], False)))
                nb_k_kcb = neighbor_k_kcb_map.get(best_nb["ma_diem_do"], 1.0)
                tie_pole_b = best_tie_info.get("tie_pole_b") or ""
                if nb_tree and nb_tree.get("_bfs_ctx") and tie_pole_b in nb_tree["pole_map"]:
                    nb_ctx = nb_tree["_bfs_ctx"]
                    loss_b_before = nb_tree["total_loss_before_kw"]
                    vdrop_b_before = nb_tree.get("max_vdrop_before_pct", 0.0)
                    own_kva_b_after = dict(nb_ctx["own_kva"])
                    own_kva_b_after[tie_pole_b] = own_kva_b_after.get(tie_pole_b, 0.0) + eff_transfer
                    v_root_b_pre = _calc_mba_vroot_pu(new_s_b, best_nb["sdm"], nb_cos)
                    bfs_b_after = _run_radial_bfs(
                        nb_tree["pole_map"],
                        nb_ctx["children"],
                        nb_ctx["orders"],
                        own_kva_b_after,
                        nb_ctx["own_c3"],
                        nb_ctx["span_km_map"],
                        spec,
                        cosfi=nb_cos,
                        shared_poles_map=nb_ctx.get("shared_poles_map"),
                        span_spec_map=nb_ctx.get("span_spec_map"),
                        k_kcb=nb_k_kcb,
                        v_root_pu=v_root_b_pre,
                        is_single_phase_station=nb_is_1p,
                    )
                    loss_b_after_base = bfs_b_after["total_loss_kw"]
                    vdrop_b_after = bfs_b_after["max_vdrop_pct"]
                else:
                    loss_b_before, vdrop_b_before = _span_loss_and_vdrop(best_nb["cur_kva"], 0.15, spec, cosfi=nb_cos, is_single_phase=nb_is_1p)
                    loss_b_after_base, vdrop_b_after = _span_loss_and_vdrop(new_s_b, 0.15, spec, cosfi=nb_cos, is_single_phase=nb_is_1p)
                loss_tie_kw, vdrop_b = _span_loss_and_vdrop(eff_transfer, dist_km, spec, cosfi=nb_cos, is_single_phase=station_is_1p_a)
                loss_b_after = loss_b_after_base + loss_tie_kw
                vdrop_a_before = tree.get("max_vdrop_before_pct", 0.0)
                vdrop_a_after = bfs_after["max_vdrop_pct"] if bfs_ctx else round(vdrop_a_before * (new_s_a / s_a if s_a > 0 else 1.0), 2)
                # Include MBA Copper Loss ΔP_Cu = dPk * (S / Sdm)^2 for both Trạm A & Trạm B (TCVN 8525 / TTĐN 2027)
                _, dpk_a, _ = _mba_lookup_spec(sdm_a)
                _, dpk_b, _ = _mba_lookup_spec(best_nb["sdm"])
                mba_cu_a_before = dpk_a * ((s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0
                mba_cu_a_after = dpk_a * ((new_s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0
                mba_cu_b_before = dpk_b * ((best_nb["cur_kva"] / best_nb["sdm"]) ** 2) if best_nb["sdm"] > 0 else 0.0
                mba_cu_b_after = dpk_b * ((new_s_b / best_nb["sdm"]) ** 2) if best_nb["sdm"] > 0 else 0.0
                mba_cu_saved_kw = (mba_cu_a_before - mba_cu_a_after) - (mba_cu_b_after - mba_cu_b_before)

                tot_before = round(loss_a_before + loss_b_before + mba_cu_a_before + mba_cu_b_before, 3)
                tot_after = round(loss_a_after + loss_b_after + mba_cu_a_after + mba_cu_b_after, 3)
                loss_saved_kw = round(tot_before - tot_after, 3)
                loss_saved_pct = round((loss_saved_kw / tot_before * 100.0), 1) if tot_before > 0 else 0.0
                loss_saved_kwh_year = _calc_vt12_annual_kwh(loss_saved_kw, vt12_ratios)
                nb_phase = neighbor_phase_info.get(best_nb["ma_diem_do"], {})

                # Score: strongly prefer bringing A <= 80% AND true short boundary tie-ins (<= 100m)
                over_target = max(0.0, new_pct_a - 80.0) if mode == "relief" else 0.0
                tie_penalty = (best_d * 0.25) if best_d > 100.0 else (best_d * 0.02)
                score = over_target * 15.0 + tie_penalty - loss_saved_kw * 20.0
                xt_a_norm = (st_a.get("xt") or "").strip().upper()
                xt_b_norm = (best_nb.get("xt") or "").strip().upper()
                sub_c3_cnt = sum(int(bfs_ctx["own_c3"].get(dp_c, 0)) for dp_c in ds_poles) if bfs_ctx else 0
                cut_options.append(
                    {
                        "so_cot": sc,
                        "parent_pole": parent_of_map.get(sc) or p_obj.get("parent") or "TBA_TU",
                        "feeder": fd_sc,
                        "shared_cut_feeders": shared_cut_feeders_out,
                        "is_shared_pole_cut": is_shared_cut,
                        "pole_lat": p_lat,
                        "pole_lon": p_lon,
                        "target_code": best_nb["ma_diem_do"],
                        "target_name": best_nb["ten_tba"],
                        "target_xt": best_nb.get("xt") or "",
                        "cross_xt": bool(xt_a_norm and xt_b_norm and xt_a_norm != xt_b_norm),
                        "target_lat": best_nb.get("lat"),
                        "target_lon": best_nb.get("lon"),
                        "distance_m": round(best_d, 0),
                        "is_confirmed_tie": best_nb["is_confirmed_tie"],
                        "is_pole_tie": best_tie_info.get("is_pole_tie", False),
                        "tie_pole_a": best_tie_info.get("tie_pole_a") or sc,
                        "tie_pole_a_lat": best_tie_info.get("tie_pole_a_lat") or p_lat,
                        "tie_pole_a_lon": best_tie_info.get("tie_pole_a_lon") or p_lon,
                        "tie_pole_b": best_tie_info.get("tie_pole_b") or "",
                        "tie_pole_b_lat": best_tie_info.get("tie_pole_b_lat") or best_nb.get("lat"),
                        "tie_pole_b_lon": best_tie_info.get("tie_pole_b_lon") or best_nb.get("lon"),
                        "transfer_kva": round(eff_transfer, 1),
                        "transfer_cust": tree["pole_subtree_cust"].get(sc, 0),
                        "cust_3p": sub_c3_cnt,
                        "downstream_poles": ds_poles,
                        "downstream_count": len(ds_poles),
                        "a_before_pct": cur_pct_a,
                        "a_after_pct": new_pct_a,
                        "b_before_pct": best_nb["cur_pct"],
                        "b_after_pct": new_pct_b,
                        "b_imbalance_pct": nb_phase.get("imbalance_pct"),
                        "b_lightest_phase": nb_phase.get("lightest_phase"),
                        "loss_a_before_kw": round(loss_a_before, 3),
                        "loss_a_after_kw": round(loss_a_after, 3),
                        "loss_b_before_kw": round(loss_b_before, 3),
                        "loss_b_after_kw": round(loss_b_after, 3),
                        "loss_tie_kw": round(loss_tie_kw, 3),
                        "vdrop_a_before_pct": round(vdrop_a_before, 2),
                        "vdrop_a_after_pct": round(vdrop_a_after, 2),
                        "vdrop_b_before_pct": round(vdrop_b_before, 2),
                        "vdrop_b_after_pct": round(vdrop_b_after, 2),
                        "mba_cu_before_kw": round(mba_cu_a_before + mba_cu_b_before, 3),
                        "mba_cu_a_before_kw": round(mba_cu_a_before, 3),
                        "mba_cu_a_after_kw": round(mba_cu_a_after, 3),
                        "mba_cu_b_before_kw": round(mba_cu_b_before, 3),
                        "mba_cu_b_after_kw": round(mba_cu_b_after, 3),
                        "mba_cu_saved_kw": round(mba_cu_saved_kw, 3),
                        "total_loss_before_kw": tot_before,
                        "total_loss_after_kw": tot_after,
                        "loss_saved_kw": loss_saved_kw,
                        "loss_saved_pct": loss_saved_pct,
                        "loss_saved_kwh_year": loss_saved_kwh_year,
                        "tie_vdrop_pct": round(vdrop_b, 2),
                        "_score": score,
                    }
                )
        cut_options.sort(key=lambda x: (x["_score"], -len(x["so_cot"])))
        # Deduplicate cuts with identical (target_code, tie_pole_a, tie_pole_b, transfer_kva, transfer_cust) keeping the tightest branch
        deduped_cuts: List[Dict[str, Any]] = []
        seen_sigs: Set[Tuple[Any, ...]] = set()
        for c_item in cut_options:
            sig = (c_item["target_code"], c_item["tie_pole_a"], c_item["tie_pole_b"], c_item["transfer_kva"], c_item["transfer_cust"])
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            deduped_cuts.append(c_item)
        all_candidates = deduped_cuts
        # Diversify cut_options across (feeder, target_code) pairs so multi-cut DNR explores all branches & neighbors
        div_cuts: List[Dict[str, Any]] = []
        seen_div_ids: Set[int] = set()
        pair_counts: Dict[Tuple[str, str], int] = defaultdict(int)
        for idx_c, c_item in enumerate(deduped_cuts):
            pk = (str(c_item.get("feeder") or ""), str(c_item.get("target_code") or ""))
            if pair_counts[pk] < 2:
                pair_counts[pk] += 1
                div_cuts.append(c_item)
                seen_div_ids.add(idx_c)
            if len(div_cuts) >= 18:
                break
        if len(div_cuts) < 18:
            for idx_c, c_item in enumerate(deduped_cuts):
                if idx_c not in seen_div_ids:
                    div_cuts.append(c_item)
                    if len(div_cuts) >= 18:
                        break
        cut_options = div_cuts

        def _eval_cluster_scenario(cuts_list: List[Dict[str, Any]], return_bfs: bool = False) -> Dict[str, Any]:
            """Exact nonlinear multi-cut cluster evaluator across Trạm A and all receiving TBAs."""
            excluded_a: Set[str] = set()
            for cx in cuts_list:
                excluded_a |= set(cx.get("downstream_poles") or [])
            tot_tr_kva = sum(float(cx["transfer_kva"]) for cx in cuts_list)
            new_s_a = max(0.0, s_a - tot_tr_kva)
            pct_a_after = round((new_s_a / sdm_a * 100.0), 1) if sdm_a > 0 else 0.0

            bfs_ctx = tree.get("_bfs_ctx") or {}
            loss_a_before_v = float(tree["total_loss_before_kw"])
            vdrop_a_before_v = float(tree.get("max_vdrop_before_pct", 0.0))
            bfs_a: Dict[str, Any] = {}
            max_line_loading_pct = 0.0
            max_line_worst_phase_pct = 0.0
            if bfs_ctx:
                v_root_a_aft = _calc_mba_vroot_pu(new_s_a, sdm_a, cosphi_a)
                bfs_a = _run_radial_bfs(
                    pmap,
                    bfs_ctx["children"],
                    bfs_ctx["orders"],
                    bfs_ctx["own_kva"],
                    bfs_ctx["own_c3"],
                    bfs_ctx["span_km_map"],
                    spec,
                    cosfi=cosphi_a,
                    excluded_nodes=excluded_a,
                    shared_poles_map=bfs_ctx.get("shared_poles_map"),
                    span_spec_map=bfs_ctx.get("span_spec_map"),
                    k_kcb=k_kcb_a,
                    v_root_pu=v_root_a_aft,
                    is_single_phase_station=station_is_1p_a,
                )
                loss_a_after_v = float(bfs_a["total_loss_kw"])
                vdrop_a_after_v = float(bfs_a["max_vdrop_pct"])
                sp_map_a = bfs_ctx.get("span_spec_map") or {}
                span_1p_map_a = bfs_a.get("span_is_1p") or {}
                for p_cur, i_amp_v in (bfs_a.get("branch_currents_a") or {}).items():
                    amp_lim = float((sp_map_a.get(p_cur) or spec).get("ampacity") or 185.0)
                    if amp_lim > 0:
                        lp_pct = (float(i_amp_v) / amp_lim) * 100.0
                        max_line_loading_pct = max(max_line_loading_pct, lp_pct)
                        kpw_seg = 1.0 if span_1p_map_a.get(p_cur) else k_phase_worst_a
                        max_line_worst_phase_pct = max(max_line_worst_phase_pct, lp_pct * kpw_seg)
            else:
                ratio_a = (new_s_a / s_a) if s_a > 0 else 1.0
                loss_a_after_v = loss_a_before_v * (ratio_a ** 2)
                vdrop_a_after_v = vdrop_a_before_v * ratio_a

            dp0_a, dpk_a, _ = _mba_lookup_spec(sdm_a)
            mba_cu_a_before_v = dpk_a * ((s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0
            if mode == "emergency_100":
                # Dead/isolated transformer A carries 0 kVA and 0 kW copper loss; unserved load is de-energized
                mba_cu_a_after_v = 0.0
                loss_a_after_v = 0.0
                vdrop_a_after_v = 0.0
            else:
                mba_cu_a_after_v = dpk_a * ((new_s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0

            tot_tr_kva_ev = sum(float(c["transfer_kva"]) for c in cuts_list)
            ev_served_set = {dp for c in cuts_list for dp in (c.get("downstream_poles") or [c.get("so_cot")]) if dp}
            ev_unserved_poles = [
                float((bfs_ctx.get("own_kva") or {}).get(p_e, 0.0))
                for p_e, po_e in pmap.items()
                if (tree.get("pole_feeder", {}).get(p_e) or po_e.get("feeder") or "") != "TBA_TU" and p_e not in ev_served_set
            ] if bfs_ctx else []
            unserved_kva_ev = round(sum(ev_unserved_poles), 1) if bfs_ctx else round(max(0.0, s_a - tot_tr_kva_ev), 1)
            denom_ev = tot_tr_kva_ev + unserved_kva_ev
            restored_pct_ev = round(min(100.0, (tot_tr_kva_ev / denom_ev * 100.0)), 1) if denom_ev > 0 else 100.0

            station_breakdown: List[Dict[str, Any]] = [
                {
                    "role": "source",
                    "ma_diem_do": code,
                    "ten_tba": _format_tba_display_name(st_a.get("ten_tba") or code, gis_a),
                    "sdm_kva": round(sdm_a, 1),
                    "cosphi": round(cosphi_a, 3),
                    "k_kcb": k_kcb_a,
                    "before_kva": round(s_a, 1),
                    "after_kva": round(new_s_a, 1),
                    "before_pct": round(cur_pct_a, 1),
                    "after_pct": pct_a_after,
                    "grid_loss_before_kw": round(loss_a_before_v, 3),
                    "grid_loss_after_kw": round(loss_a_after_v, 3),
                    "tie_loss_kw": 0.0,
                    "mba_cu_before_kw": round(mba_cu_a_before_v, 3),
                    "mba_cu_after_kw": round(mba_cu_a_after_v, 3),
                    "mba_fe_kw": round(dp0_a, 3),
                    "vdrop_before_pct": round(vdrop_a_before_v, 2),
                    "vdrop_after_pct": round(vdrop_a_after_v, 2),
                }
            ]

            by_target: Dict[str, List[Dict[str, Any]]] = {}
            for cx in cuts_list:
                by_target.setdefault(cx["target_code"], []).append(cx)

            bfs_b_map: Dict[str, Dict[str, Any]] = {}
            for tc, t_cuts in by_target.items():
                nb_obj = next((n for n in neighbors if n["ma_diem_do"] == tc), None)
                b_before_kva = float(nb_obj["cur_kva"]) if nb_obj else float(t_cuts[0].get("b_before_kva", 0.0))
                b_sdm = float(nb_obj["sdm"]) if nb_obj else float(t_cuts[0].get("b_sdm", 1.0))
                b_name = nb_obj["ten_tba"] if nb_obj else t_cuts[0].get("target_name", tc)
                b_added = sum(float(cx["transfer_kva"]) for cx in t_cuts)
                b_after_kva = b_before_kva + b_added
                b_before_pct = round((b_before_kva / b_sdm * 100.0), 1) if b_sdm > 0 else 0.0
                b_after_pct = round((b_after_kva / b_sdm * 100.0), 1) if b_sdm > 0 else 0.0

                nb_tree = neighbor_trees_map.get(tc)
                nb_cos = neighbor_cosphi_map.get(tc, cosphi_a)
                nb_is_1p = bool((nb_tree or {}).get("is_single_phase", station_is_1p_map.get(tc, False)))
                tie_loss_sum = sum(float(cx.get("tie_loss_kw", cx.get("loss_tie_kw", 0.0))) for cx in t_cuts)
                v_tie_denom = 230.0 if station_is_1p_a else (math.sqrt(3.0) * 400.0)
                for cx in t_cuts:
                    i_tie_c = (float(cx["transfer_kva"]) * 1000.0) / v_tie_denom
                    tie_amp = float(spec.get("ampacity") or 185.0)
                    if tie_amp > 0:
                        max_line_loading_pct = max(max_line_loading_pct, (i_tie_c / tie_amp) * 100.0)
                if nb_tree and nb_tree.get("_bfs_ctx"):
                    nb_ctx = nb_tree["_bfs_ctx"]
                    b_grid_before = float(nb_tree["total_loss_before_kw"])
                    b_vdrop_before = float(nb_tree.get("max_vdrop_before_pct", 0.0))
                    own_kva_b = dict(nb_ctx["own_kva"])
                    own_c3_b = dict(nb_ctx["own_c3"])
                    children_b = {k: list(v) for k, v in nb_ctx["children"].items()}
                    orders_b = {k: list(v) for k, v in nb_ctx["orders"].items()}
                    span_km_b = dict(nb_ctx["span_km_map"])
                    span_spec_b = dict(nb_ctx.get("span_spec_map") or {})
                    pmap_b_ext = dict(nb_tree["pole_map"])
                    injected_any = False
                    rerooted_tie_loss = 0.0
                    # Re-root each transferred subtree ds_poles at tie_pole_a and attach it under tie_pole_b
                    # so reverse internal branch losses & voltage drop are solved simultaneously by exact nonlinear BFS!
                    for cb_item in t_cuts:
                        tp_b = cb_item.get("tie_pole_b") or ""
                        tp_a = cb_item.get("tie_pole_a") or cb_item.get("so_cot") or ""
                        ds_set_c = set(cb_item.get("downstream_poles") or [])
                        full_b_set = ds_set_c if cb_item.get("is_shared_pole_cut") else set()
                        if _attach_rerooted_subtree(
                            pmap, bfs_ctx, ds_set_c, tp_a, tp_b, float(cb_item.get("distance_m") or 10.0), spec,
                            cb_item["so_cot"], pmap_b_ext, children_b, orders_b, own_kva_b, own_c3_b, span_km_b, span_spec_b,
                            full_bundle_poles=full_b_set,
                        ):
                            injected_any = True
                        elif tp_b in pmap_b_ext:
                            own_kva_b[tp_b] = own_kva_b.get(tp_b, 0.0) + float(cb_item["transfer_kva"])
                            rerooted_tie_loss += float(cb_item.get("tie_loss_kw", cb_item.get("loss_tie_kw", 0.0)))
                            injected_any = True
                    if injected_any:
                        v_root_b_aft = _calc_mba_vroot_pu(b_after_kva, b_sdm, nb_cos)
                        bfs_b = _run_radial_bfs(
                            pmap_b_ext,
                            children_b,
                            orders_b,
                            own_kva_b,
                            own_c3_b,
                            span_km_b,
                            spec,
                            cosfi=nb_cos,
                            shared_poles_map=nb_ctx.get("shared_poles_map"),
                            span_spec_map=span_spec_b,
                            k_kcb=neighbor_k_kcb_map.get(tc, 1.0),
                            v_root_pu=v_root_b_aft,
                            is_single_phase_station=nb_is_1p,
                        )
                        bfs_b_map[tc] = bfs_b
                        b_grid_after_base = float(bfs_b["total_loss_kw"]) + rerooted_tie_loss
                        b_vdrop_after = float(bfs_b["max_vdrop_pct"])
                        is_1p_b = bfs_b.get("span_is_1p") or {}
                        kpw_b_val = neighbor_kpw_map.get(tc, 1.0)
                        for p_cur, i_amp_v in (bfs_b.get("branch_currents_a") or {}).items():
                            amp_lim = float((span_spec_b.get(p_cur) or spec).get("ampacity") or 185.0)
                            if amp_lim > 0:
                                lp_pct_b = (float(i_amp_v) / amp_lim) * 100.0
                                max_line_loading_pct = max(max_line_loading_pct, lp_pct_b)
                                kpw_seg_b = 1.0 if is_1p_b.get(p_cur) else kpw_b_val
                                max_line_worst_phase_pct = max(max_line_worst_phase_pct, lp_pct_b * kpw_seg_b)
                        tie_loss_sum = rerooted_tie_loss
                    else:
                        ratio_b = (b_after_kva / b_before_kva) if b_before_kva > 0 else 1.0
                        b_grid_after_base = b_grid_before * (ratio_b ** 2) + tie_loss_sum
                        b_vdrop_after = b_vdrop_before * ratio_b
                else:
                    b_grid_before, b_vdrop_before = _span_loss_and_vdrop(b_before_kva, 0.15, spec, cosfi=nb_cos)
                    b_grid_after_base, b_vdrop_after = _span_loss_and_vdrop(b_after_kva, 0.15, spec, cosfi=nb_cos)
                    b_grid_after_base += tie_loss_sum

                b_grid_after = b_grid_after_base
                dp0_b, dpk_b, _ = _mba_lookup_spec(b_sdm)
                mba_cu_b_before = dpk_b * ((b_before_kva / b_sdm) ** 2) if b_sdm > 0 else 0.0
                mba_cu_b_after = dpk_b * ((b_after_kva / b_sdm) ** 2) if b_sdm > 0 else 0.0

                station_breakdown.append(
                    {
                        "role": "target",
                        "ma_diem_do": tc,
                        "ten_tba": b_name,
                        "sdm_kva": round(b_sdm, 1),
                        "cosphi": round(nb_cos, 3),
                        "k_kcb": neighbor_k_kcb_map.get(tc, 1.0),
                        "before_kva": round(b_before_kva, 1),
                        "after_kva": round(b_after_kva, 1),
                        "before_pct": b_before_pct,
                        "after_pct": b_after_pct,
                        "grid_loss_before_kw": round(b_grid_before, 3),
                        "grid_loss_after_kw": round(b_grid_after, 3),
                        "tr_branch_loss_kw": round(float(bfs_b.get("tr_branch_loss_kw", 0.0)) if (nb_tree and nb_tree.get("_bfs_ctx") and injected_any) else 0.0, 3),
                        "tie_loss_kw": round(tie_loss_sum, 3),
                        "mba_cu_before_kw": round(mba_cu_b_before, 3),
                        "mba_cu_after_kw": round(mba_cu_b_after, 3),
                        "mba_fe_kw": round(dp0_b, 3),
                        "vdrop_before_pct": round(b_vdrop_before, 2),
                        "vdrop_after_pct": round(b_vdrop_after, 2),
                    }
                )

            tot_grid_before = round(sum(s["grid_loss_before_kw"] for s in station_breakdown), 3)
            tot_grid_after = round(sum(s["grid_loss_after_kw"] for s in station_breakdown), 3)
            tot_mba_before = round(sum(s["mba_cu_before_kw"] for s in station_breakdown), 3)
            tot_mba_after = round(sum(s["mba_cu_after_kw"] for s in station_breakdown), 3)
            tot_before = round(tot_grid_before + tot_mba_before, 3)
            tot_after = round(tot_grid_after + tot_mba_after, 3)
            loss_saved = round(tot_before - tot_after, 3)
            mba_cu_saved = round(tot_mba_before - tot_mba_after, 3)
            b_grid_before_sum = round(sum(s["grid_loss_before_kw"] for s in station_breakdown[1:]), 3)
            b_grid_after_sum = round(sum(s["grid_loss_after_kw"] for s in station_breakdown[1:]), 3)
            b_delta = round(b_grid_after_sum - b_grid_before_sum, 3)

            # Integrate each station's energy delta using exact per-span I_B(t) + I_tr(t) superposition
            saved_kwh_a = _calc_vt12_annual_kwh(
                (loss_a_before_v - loss_a_after_v) + (mba_cu_a_before_v - mba_cu_a_after_v),
                vt12_ratios,
            )
            saved_kwh_b = 0.0
            for sb_item in station_breakdown[1:]:
                tc_b = sb_item["ma_diem_do"]
                r_b_list = neighbor_vt12_map.get(tc_b, vt12_ratios)
                s_b0 = float(sb_item["before_kva"])
                s_tr_b = max(0.0, float(sb_item["after_kva"]) - s_b0)
                nb_tr_ctx = (neighbor_trees_map.get(tc_b) or {}).get("_bfs_ctx") or {}
                bfs_b_item = bfs_b_map.get(tc_b) or {}
                saved_kwh_b += _calc_receiving_vt12_saved_kwh(
                    r_src_list=vt12_ratios,
                    r_dst_list=r_b_list,
                    s_dst_rem=s_b0,
                    s_tr=s_tr_b,
                    mba_cu_bef=float(sb_item["mba_cu_before_kw"]),
                    mba_cu_aft=float(sb_item["mba_cu_after_kw"]),
                    grid_bef_kw=float(sb_item["grid_loss_before_kw"]),
                    grid_aft_kw=float(sb_item["grid_loss_after_kw"]),
                    tr_branch_kw=float(sb_item.get("tr_branch_loss_kw") or 0.0),
                    span_i_bef=nb_tr_ctx.get("span_i_seg"),
                    span_r_bef=nb_tr_ctx.get("span_r_coeff"),
                    span_i_aft=bfs_b_item.get("span_i_seg"),
                    span_r_aft=bfs_b_item.get("span_r_coeff"),
                    extra_tie_loss_kw=float(sb_item.get("tie_loss_kw") or 0.0) if not bfs_b_item.get("tr_branch_loss_kw") else 0.0,
                )
            total_saved_kwh_year = round(saved_kwh_a + saved_kwh_b, 1)

            max_b_after_pct = max((float(s["after_pct"]) for s in station_breakdown[1:]), default=0.0)
            max_vdrop_b_after_pct = max((float(s["vdrop_after_pct"]) for s in station_breakdown[1:]), default=0.0)

            res_ev: Dict[str, Any] = {
                "a_after_pct": pct_a_after,
                "restored_pct": restored_pct_ev,
                "unserved_kva": unserved_kva_ev,
                "max_b_after_pct": round(max_b_after_pct, 1),
                "max_vdrop_b_after_pct": round(max_vdrop_b_after_pct, 2),
                "max_line_loading_pct": round(max_line_loading_pct, 1),
                "max_line_worst_phase_pct": round(max_line_worst_phase_pct, 1),
                "loss_a_before_kw": round(loss_a_before_v, 3),
                "loss_a_after_kw": round(loss_a_after_v, 3),
                "vdrop_a_before_pct": round(vdrop_a_before_v, 2),
                "vdrop_a_after_pct": round(vdrop_a_after_v, 2),
                "loss_b_before_kw": b_grid_before_sum,
                "loss_b_after_kw": b_grid_after_sum,
                "loss_b_delta_kw": b_delta,
                "mba_cu_saved_kw": mba_cu_saved,
                "total_loss_before_kw": tot_before,
                "total_loss_after_kw": tot_after,
                "loss_saved_kw": loss_saved,
                "loss_saved_kwh_year": total_saved_kwh_year,
                "station_breakdown": station_breakdown,
            }
            if return_bfs:
                res_ev["_bfs_a"] = bfs_a
                res_ev["_bfs_b_map"] = bfs_b_map
                res_ev["_excluded_a"] = excluded_a
            return res_ev

        def _classify_and_explain_scenario(
            cuts_list: List[Dict[str, Any]],
            ev_res: Dict[str, Any],
        ) -> Dict[str, Any]:
            """Classify scenario into Priority Tiers 1..4 and generate detailed engineering explanation."""
            a_aft = float(ev_res["a_after_pct"])
            b_max = float(ev_res["max_b_after_pct"])
            du_a = float(ev_res["vdrop_a_after_pct"])
            du_b = float(ev_res["max_vdrop_b_after_pct"])
            i_max_pct = float(ev_res["max_line_loading_pct"])
            lp_kw = float(ev_res["loss_saved_kw"])
            lp_kwh = float(ev_res["loss_saved_kwh_year"])
            tot_tr_kva = round(sum(float(c["transfer_kva"]) for c in cuts_list), 1)
            tot_tr_cust = sum(int(c.get("transfer_cust") or 0) for c in cuts_list)
            tot_tie_m = round(sum(float(c.get("distance_m") or 0.0) for c in cuts_list), 0)

            a_ok = a_aft <= limit_pct + 0.05
            b_ok_85 = b_max <= 85.0
            b_ok_90 = b_max <= 90.0
            b_ok_95 = b_max <= 95.0
            du_ok = (du_a <= 7.0) and (du_b <= 7.0)
            du_soft = (du_a <= 10.5) and (du_b <= 10.5)
            line_ok = i_max_pct <= 100.0
            has_long_tie = any(float(c.get("distance_m") or 0.0) > 65.0 for c in cuts_list)
            restored_sc = float(ev_res.get("restored_pct") or 0.0)

            if mode == "emergency_100":
                full_restored = (restored_sc >= 99.0) or (a_aft <= 0.5)
                b_ok_em = b_max <= 95.0
                b_ok_100 = b_max <= 100.0
                du_em_ok = du_b <= 10.0
                if (not has_long_tie) and full_restored and b_ok_em and du_em_ok and line_ok:
                    tier = 1
                    tier_label = "Hạng 1 — Khôi phục 100% Sự cố (Đóng lèo ≤65m, TBA nhận ≤95%, ΔU ≤10%)"
                    verdict = "Khuyến nghị cứu hộ 100% qua lân cận"
                elif full_restored and b_ok_100 and du_b <= 12.0 and i_max_pct <= 105.0:
                    tier = 2
                    tier_label = "Hạng 2 — Khôi phục 100% Sự cố (Kéo cầu nối >65m hoặc tải khẩn cấp 95–100%)"
                    verdict = "Đạt khôi phục 100% (Chế độ khẩn cấp)"
                elif restored_sc > 0.0 and b_ok_100 and du_b <= 15.0 and i_max_pct <= 105.0:
                    tier = 3
                    tier_label = f"Hạng 3 — Cứu hộ {restored_sc:.1f}% qua lân cận + Bắt buộc lắp MBA nhỏ tạm để cấp đủ 100% KH"
                    verdict = f"Cấp ngược {restored_sc:.1f}%, phần còn lại lắp MBA nhỏ tạm để đủ 100% KH"
                else:
                    tier = 4
                    tier_label = "Hạng 4 — Quá tải TBA nhận (>100%), quá dòng dây hoặc sụt áp >15%"
                    verdict = "Không đạt an toàn thiết bị nhận / điện áp"
            elif (not has_long_tie) and a_ok and b_ok_85 and du_ok and line_ok and lp_kw >= 0 and lp_kwh >= 0:
                tier = 1
                tier_label = "Hạng 1 — Tối ưu toàn diện (Đóng lèo ≤65m + Đạt tải/áp + Giảm tổn thất điện năng)"
                verdict = "Khuyến nghị đóng cố định"
            elif cur_pct_a < 90.0 and (lp_kw < 0 or lp_kwh < 0):
                tier = 4
                tier_label = "Hạng 4 — Không khuyến nghị (Trạm nguồn chưa quá tải, tăng tổn thất)"
                verdict = "Không nên thực hiện"
            elif cur_pct_a < 90.0 and has_long_tie and b_ok_90 and du_soft and line_ok:
                tier = 3
                tier_label = "Hạng 3 — Cần kéo mới cầu nối (>65m) để giảm tổn thất"
                verdict = "Cân nhắc đầu tư nếu hoàn vốn tốt"
            elif (not has_long_tie) and a_ok and b_ok_90 and du_soft and line_ok:
                tier = 2
                if lp_kw >= 0:
                    tier_label = "Hạng 2 — Đóng lèo ≤65m đạt tải (Tổn thất điện năng năm tăng nếu đóng cố định)"
                    verdict = "Chỉ đóng giờ cao điểm"
                else:
                    tier_label = "Hạng 2 — Đóng lèo ≤65m đạt tải/áp nhưng TĂNG tổn thất cụm"
                    verdict = "Chỉ đóng nếu bắt buộc chống quá tải"
            elif (a_aft < cur_pct_a) and b_ok_95 and i_max_pct <= 105.0:
                tier = 3
                tier_label = "Hạng 3 — Cần kéo mới cầu nối (>65m)" if has_long_tie else "Hạng 3 — Cải thiện một phần / Chạm ngưỡng"
                src_lbl = st_a.get("ten_tba") or code
                if has_long_tie:
                    verdict = f"Kéo mới cầu nối nếu cần (hạ {src_lbl} về {a_aft}%)"
                elif lp_kw < -1.0 and lp_kwh < 0:
                    verdict = f"Không ưu tiên (tăng tổn thất +{abs(lp_kw):.2f} kW & +{abs(lp_kwh):.0f} kWh)"
                elif lp_kwh >= 0:
                    verdict = f"Hạ {src_lbl} về {a_aft}% (tiết kiệm {lp_kwh:.0f} kWh/năm)" + ("" if a_ok else " — cần bổ sung thêm")
                else:
                    verdict = f"Hạ {src_lbl} về {a_aft}% (chỉ đóng giờ cao điểm)"
            else:
                tier = 4
                tier_label = "Hạng 4 — Không đạt / Vượt ngưỡng vận hành"
                verdict = "Không khuyến nghị thực hiện"

            sb_list = ev_res["station_breakdown"]
            src_sb = sb_list[0]
            tgt_sbs = sb_list[1:]
            a_grid_delta = round(src_sb["grid_loss_after_kw"] - src_sb["grid_loss_before_kw"], 3)
            a_cu_delta = round(src_sb["mba_cu_after_kw"] - src_sb["mba_cu_before_kw"], 3)
            b_grid_delta = round(sum(t["grid_loss_after_kw"] - t["grid_loss_before_kw"] for t in tgt_sbs), 3)
            b_cu_delta = round(sum(t["mba_cu_after_kw"] - t["mba_cu_before_kw"] for t in tgt_sbs), 3)
            tie_loss_tot = round(sum(t["tie_loss_kw"] for t in tgt_sbs), 3)
            money_yr = round(lp_kwh * 2100.0)

            steps_desc = []
            v_tie_step_denom = 230.0 if station_is_1p_a else (math.sqrt(3.0) * 400.0)
            tie_cable_lbl = f"cáp 2 ruột {wire_type}" if station_is_1p_a else f"cáp 4 ruột {wire_type}"
            for idx_c, cx in enumerate(cuts_list, 1):
                i_tie_a = round((float(cx["transfer_kva"]) * 1000.0) / v_tie_step_denom, 1)
                amp_tie = float(spec.get("ampacity") or 185.0)
                tie_pct = round((i_tie_a / amp_tie) * 100.0, 1) if amp_tie > 0 else 0.0
                tie_action = "Đóng lèo ranh giới" if float(cx.get("distance_m") or 0.0) <= 65.0 else "Kéo mới dây cầu nối"
                p_par = cx.get("parent_pole") or "TBA_TU"
                pa_gps = f" ({cx['tie_pole_a_lat']:.6f}, {cx['tie_pole_a_lon']:.6f})" if cx.get("tie_pole_a_lat") and cx.get("tie_pole_a_lon") else ""
                pb_gps = f" ({cx['tie_pole_b_lat']:.6f}, {cx['tie_pole_b_lon']:.6f})" if cx.get("tie_pole_b_lat") and cx.get("tie_pole_b_lon") else ""
                c3_note = f" [Có {cx['cust_3p']} KH 3 pha — Bắt buộc kiểm tra đồng vị pha A-B-C trước khi đóng lèo]" if int(cx.get("cust_3p") or 0) > 0 else ""
                if cx.get("is_shared_pole_cut"):
                    cut_act_txt = (
                        f"Cắt trọn cụm mạch kép/mạch 3 (Lộ {cx['feeder']}) tại khoảng cột {p_par} ↔ {cx['so_cot']}, "
                        f"gỡ 100% tải thân cột chung & toàn bộ nhánh hạ lưu ({cx.get('downstream_count', 1)} cột / "
                        f"{cx.get('transfer_cust', 0)} KH = {cx['transfer_kva']} kVA — kiểm tra đấu lèo liên thông phía sau nếu có nhánh rẽ riêng)."
                    )
                else:
                    cut_act_txt = (
                        f"Tháo lèo cô lập tại khoảng cột {p_par} ↔ {cx['so_cot']} (Lộ {cx['feeder']}), "
                        f"gỡ {cx.get('downstream_count', 1)} cột / {cx.get('transfer_cust', 0)} KH ({cx['transfer_kva']} kVA)."
                    )
                steps_desc.append(
                    f"Điểm cắt #{idx_c}: (1) {cut_act_txt} "
                    f"(2) {tie_action} tại {cx.get('tie_pole_a') or cx['so_cot']}{pa_gps} ↔ {cx.get('tie_pole_b') or cx['target_name']}{pb_gps} "
                    f"(dài {cx.get('distance_m', 0):.0f} m, {tie_cable_lbl}, I_cầu={i_tie_a} A / {tie_pct}% Iđm) sang {cx['target_name']}.{c3_note}"
                )

            cross_xt_list = sorted({f"{st_a.get('xt') or ''} → {c['target_xt']}" for c in cuts_list if c.get("cross_xt")})
            has_3p = sum(int(c.get("cust_3p") or 0) for c in cuts_list)
            warnings: List[str] = []
            if cross_xt_list:
                warnings.append(f"Khác xuất tuyến trung thế ({', '.join(cross_xt_list)}) — lưu ý dịch chuyển phụ tải giữa 2 XT.")
            if du_b > 5.0:
                warnings.append(f"Sụt áp trạm nhận sau san tải đạt {du_b:.2f}% (> 5.0%).")
            if i_max_pct > 80.0:
                warnings.append(f"Dây đầu nguồn cụm đạt {i_max_pct:.1f}% Iđm (> 80%).")
            i_worst_pct = float(ev_res.get("max_line_worst_phase_pct") or i_max_pct)
            if i_worst_pct > 100.0:
                warnings.append(f"Cảnh báo lệch pha: dòng pha nặng nhất đạt {i_worst_pct:.1f}% Iđm (> 100%) — cần cân pha hoặc nâng tiết diện dây.")
            if has_3p > 0:
                warnings.append(f"Nhánh cắt có {has_3p} KH 3 pha — bắt buộc dùng cáp 4 ruột ABC & kiểm tra đồng vị pha A-B-C.")
            if any(c.get("is_shared_pole_cut") for c in cuts_list):
                sh_names = ", ".join(f"{c['so_cot']} (Lộ {c['feeder']})" for c in cuts_list if c.get("is_shared_pole_cut"))
                warnings.append(f"Cắt trọn cụm mạch kép/mạch 3 tại {sh_names} — đã gom 100% tải thân cột chung & toàn bộ nhánh hạ lưu; kiểm tra đấu lèo liên thông phía sau nếu có nhánh rẽ riêng không tự khép mạch.")

            tgt_summary = "; ".join(
                f"{t['ten_tba']} ({t['before_pct']}% → {t['after_pct']}%, ΔU: {t['vdrop_before_pct']}% → {t['vdrop_after_pct']}%)"
                for t in tgt_sbs
            )
            reason_phys = (
                f"Chuyển {tot_tr_kva} kVA ({tot_tr_cust} KH) qua {len(cuts_list)} điểm cắt: "
                f"Trạm nguồn {src_sb['ten_tba']} giảm tải {src_sb['before_pct']}% → {src_sb['after_pct']}% "
                f"(ΔP lưới {a_grid_delta:+.3f} kW, ΔP Cu MBA {a_cu_delta:+.3f} kW, ΔU_max {src_sb['vdrop_before_pct']}% → {src_sb['vdrop_after_pct']}%). "
                f"Phía trạm nhận [{tgt_summary}]: ΔP lưới + cầu nối {b_grid_delta:+.3f} kW (trong đó cầu nối {tie_loss_tot:.3f} kW), "
                f"ΔP Cu MBA {b_cu_delta:+.3f} kW. "
                f"Tổng tổn thất cụm thay đổi {-lp_kw:+.3f} kW đỉnh ({'giảm' if lp_kw >= 0 else 'tăng'} {abs(lp_kw):.3f} kW) "
                f"và tích phân VT-12 năm {'tiết kiệm' if lp_kwh >= 0 else 'tăng thêm'} {abs(lp_kwh):.1f} kWh/năm (~{abs(money_yr):,} đ/năm)."
            )

            return {
                "priority_tier": tier,
                "priority_label": tier_label,
                "verdict": verdict,
                "cut_count": len(cuts_list),
                "station_count": len({c["target_code"] for c in cuts_list}),
                "transfer_kva": tot_tr_kva,
                "transfer_cust": tot_tr_cust,
                "total_tie_m": tot_tie_m,
                "explanation": {
                    "verdict": verdict,
                    "summary_text": reason_phys,
                    "steps": steps_desc,
                    "warnings": warnings,
                    "cross_xt": bool(cross_xt_list),
                    "has_3p_cust": has_3p > 0,
                    "b_vdrop_warn": du_b > 5.0,
                    "b_line_warn": i_max_pct > 80.0,
                    "deltas": {
                        "a_grid_kw": a_grid_delta,
                        "a_mba_cu_kw": a_cu_delta,
                        "b_grid_plus_tie_kw": b_grid_delta,
                        "b_mba_cu_kw": b_cu_delta,
                        "tie_loss_kw": tie_loss_tot,
                        "money_vnd_year": money_yr,
                    },
                    "constraints": {
                        "a_target_ok": a_ok,
                        "b_85_ok": b_ok_85,
                        "vdrop_10_ok": du_ok,
                        "line_thermal_ok": line_ok,
                        "loss_kw_ok": lp_kw >= 0,
                        "vt12_kwh_ok": lp_kwh >= 0,
                    },
                },
            }

        def _seq_cuts_with_b_pct(cuts_seq: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            nb_run_c = {nb["ma_diem_do"]: float(nb["cur_kva"]) for nb in neighbors}
            nb_sdm_c = {nb["ma_diem_do"]: float(nb["sdm"] or 1.0) for nb in neighbors}
            out_seq: List[Dict[str, Any]] = []
            for cx in cuts_seq:
                cx_copy = dict(cx)
                tc = cx["target_code"]
                sb_v = nb_sdm_c.get(tc, 1.0)
                b0 = nb_run_c.get(tc, 0.0)
                b1 = b0 + float(cx["transfer_kva"])
                nb_run_c[tc] = b1
                cx_copy["cum_b_before_pct"] = round((b0 / sb_v * 100.0), 1)
                cx_copy["cum_b_after_pct"] = round((b1 / sb_v * 100.0), 1)
                out_seq.append(cx_copy)
            return out_seq

        # 1. Evaluate 100% of deduped 1-cut candidates
        all_scenarios: List[Dict[str, Any]] = []
        seen_scenario_sigs: Set[Tuple[Tuple[str, str, str], ...]] = set()

        def _is_physics_sane(ev_item: Dict[str, Any]) -> bool:
            if mode == "emergency_100":
                return True
            lb = float(ev_item.get("total_loss_before_kw") or 0.0)
            la = float(ev_item.get("total_loss_after_kw") or 0.0)
            imax_p = float(ev_item.get("max_line_loading_pct") or 0.0)
            if imax_p > 150.0:
                return False
            if lb > 0 and (la > 45.0 or (la > lb * 4.0 and (la - lb) > 8.0)):
                return False
            return True

        rejected_scenarios: List[Dict[str, Any]] = []
        for co in all_candidates:
            ev_single = _eval_cluster_scenario([co])
            co["station_breakdown"] = ev_single["station_breakdown"]
            co["loss_saved_kwh_year"] = ev_single["loss_saved_kwh_year"]
            co["max_b_after_pct"] = ev_single["max_b_after_pct"]
            co["max_vdrop_b_after_pct"] = ev_single["max_vdrop_b_after_pct"]
            co["max_line_loading_pct"] = ev_single["max_line_loading_pct"]

            sig = ((co["so_cot"], co["target_code"], co.get("tie_pole_b") or ""),)
            if sig in seen_scenario_sigs:
                continue
            seen_scenario_sigs.add(sig)
            meta = _classify_and_explain_scenario([co], ev_single)
            sc_payload = {
                "cuts": _seq_cuts_with_b_pct([co]),
                **meta,
                **ev_single,
                "a_before_pct": cur_pct_a,
            }
            if _is_physics_sane(ev_single):
                all_scenarios.append(sc_payload)
            else:
                rejected_scenarios.append(sc_payload)

        # 2. Exhaustive Disjoint Multi-Cut Enumeration (k = 2 .. K_max, K_max = min(6, independent groups))
        if len(all_candidates) >= 2:
            grouped_pool: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
            for cand in all_candidates:
                grouped_pool[(cand.get("feeder") or "A", cand["target_code"])].append(cand)
            distinct_groups = len(grouped_pool)
            k_max = min(8, max(2, distinct_groups)) if mode == "emergency_100" else min(6, max(2, distinct_groups))

            diverse_pool: List[Dict[str, Any]] = []
            seen_pool_sigs: Set[Tuple[str, str, str]] = set()
            pool_cap = 36 if mode == "emergency_100" else 24
            max_per_group = max(3 if mode == "emergency_100" else 2, pool_cap // max(1, distinct_groups))
            for grp_key in sorted(grouped_pool.keys()):
                if mode == "emergency_100":
                    feasible_g = [
                        x for x in grouped_pool[grp_key]
                        if float(x.get("max_b_after_pct") or 0.0) <= 100.0
                        and float(x.get("max_vdrop_b_after_pct") or 0.0) <= 12.0
                        and float(x.get("max_line_loading_pct") or 0.0) <= 105.0
                    ]
                    by_tr = sorted(feasible_g, key=lambda x: (-float(x.get("transfer_kva", 0.0)), float(x.get("distance_m", 0.0))))
                    by_loss = sorted(grouped_pool[grp_key], key=lambda x: (-float(x.get("loss_saved_kwh_year", 0.0)), -float(x.get("transfer_kva", 0.0))))
                    grp_items = by_tr[:2] + by_loss[:max_per_group]
                else:
                    grp_items = sorted(
                        grouped_pool[grp_key],
                        key=lambda x: (-float(x.get("loss_saved_kwh_year", 0.0)), -float(x.get("loss_saved_kw", 0.0)), float(x.get("distance_m", 0.0))),
                    )[:max_per_group]
                for item in grp_items:
                    psig = (item["so_cot"], item["target_code"], item.get("tie_pole_b") or "")
                    if psig not in seen_pool_sigs:
                        seen_pool_sigs.add(psig)
                        diverse_pool.append(item)
            diverse_pool = diverse_pool[:pool_cap]

            nb_hr_limit = {nb["ma_diem_do"]: float(nb["headroom_kva"]) for nb in neighbors}
            pool_ds = [set(c.get("downstream_poles") or [c["so_cot"]]) for c in diverse_pool]
            raw_multi_combos: List[Tuple[float, List[Dict[str, Any]]]] = []

            def _backtrack(start_idx: int, chosen_idx: List[int], used_ds: Set[str], used_hr: Dict[str, float]):
                if len(chosen_idx) >= 2:
                    cuts_c = [diverse_pool[idx_p] for idx_p in chosen_idx]
                    tr_sum = sum(float(c["transfer_kva"]) for c in cuts_c)
                    est_a = max(0.0, (s_a - tr_sum) / sdm_a * 100.0) if sdm_a > 0 else 0.0
                    est_loss_s = sum(float(c.get("loss_saved_kw", 0.0)) for c in cuts_c)
                    if mode == "emergency_100":
                        heur = max(0.0, s_a - tr_sum) * 5.0 + len(cuts_c) * 1.5 - est_loss_s * 2.0
                    else:
                        heur = abs(est_a - limit_pct) * 2.0 - est_loss_s * 10.0 + len(cuts_c) * 1.5
                    raw_multi_combos.append((heur, cuts_c))
                    if len(raw_multi_combos) >= 1200:
                        return
                if len(chosen_idx) >= k_max:
                    return
                for nxt in range(start_idx, len(diverse_pool)):
                    if len(raw_multi_combos) >= 1200:
                        return
                    cand_n = diverse_pool[nxt]
                    ds_n = pool_ds[nxt]
                    if used_ds & ds_n:
                        continue
                    tc_n = cand_n["target_code"]
                    new_hr = used_hr.get(tc_n, 0.0) + float(cand_n["transfer_kva"])
                    if new_hr > nb_hr_limit.get(tc_n, 0.0) + 1e-6:
                        continue
                    used_hr[tc_n] = new_hr
                    _backtrack(nxt + 1, chosen_idx + [nxt], used_ds | ds_n, used_hr)
                    used_hr[tc_n] -= float(cand_n["transfer_kva"])

            _backtrack(0, [], set(), {})
            raw_multi_combos.sort(key=lambda x: x[0])

            # Pick balanced top candidates across every cut count k = 2..k_max (so 4-cut doesn't crowd out 2-cut/3-cut)
            selected_multi: List[List[Dict[str, Any]]] = []
            per_k_quota = max(25, 200 // max(1, (k_max - 1)))
            by_k: Dict[int, List[List[Dict[str, Any]]]] = defaultdict(list)
            for _, cuts_c in raw_multi_combos:
                k_c = len(cuts_c)
                if len(by_k[k_c]) < per_k_quota:
                    by_k[k_c].append(cuts_c)
            for k_c in sorted(by_k.keys()):
                selected_multi.extend(by_k[k_c])

            for cuts_c in selected_multi[:220]:
                sig = tuple(sorted((c["so_cot"], c["target_code"], c.get("tie_pole_b") or "") for c in cuts_c))
                if sig in seen_scenario_sigs:
                    continue
                seen_scenario_sigs.add(sig)
                seq_cuts = _seq_cuts_with_b_pct(cuts_c)
                ev_m = _eval_cluster_scenario(seq_cuts)
                meta_m = _classify_and_explain_scenario(seq_cuts, ev_m)
                sc_payload_m = {
                    "cuts": seq_cuts,
                    **meta_m,
                    **ev_m,
                    "a_before_pct": cur_pct_a,
                }
                if _is_physics_sane(ev_m):
                    all_scenarios.append(sc_payload_m)
                else:
                    rejected_scenarios.append(sc_payload_m)

        if not all_scenarios and rejected_scenarios:
            all_scenarios = rejected_scenarios[:20]

        def _scenario_sort_key(sc_item: Dict[str, Any]) -> Tuple[Any, ...]:
            t = int(sc_item["priority_tier"])
            max_d = max((float(c.get("distance_m") or 0.0) for c in (sc_item.get("cuts") or [])), default=0.0)
            # 0 = true adjacent boundary pole (<= 30m, e.g. 12m across road), 1 = 1-span (<= 65m), 2 = new-build (> 65m)
            tie_band = 0 if max_d <= 30.0 else (1 if max_d <= 65.0 else 2)
            lp_yr = float(sc_item["loss_saved_kwh_year"])
            lp_kw = float(sc_item["loss_saved_kw"])
            k_cnt = int(sc_item["cut_count"])
            tie_m = float(sc_item["total_tie_m"])
            a_aft_val = float(sc_item["a_after_pct"])
            a_gap = abs(a_aft_val - limit_pct)
            still_over100 = 1 if (cur_pct_a > 100.0 and a_aft_val > 100.0) else 0
            exp = sc_item.get("explanation") or {}
            xt_pen = 1 if exp.get("cross_xt") else 0
            vd_b_pen = 1 if exp.get("b_vdrop_warn") else 0
            sh_pen = 1 if any(c.get("is_shared_pole_cut") for c in (sc_item.get("cuts") or [])) else 0
            max_ab_pct = round(max(a_aft_val, float(sc_item["max_b_after_pct"])), 1)
            # Continuous economic-technical score (thousand VND/yr equivalent) without artificial 500 kWh/yr cliffs
            net_econ = (
                lp_yr * 2.1
                - max(0, k_cnt - 1) * 400.0
                - tie_m * 5.0
                - xt_pen * 1500.0
                - vd_b_pen * 2000.0
                - sh_pen * 600.0
            )
            if mode == "emergency_100":
                rest_neg = -round(float(sc_item.get("restored_pct") or 0.0), 1)
                vd_em_pen = 1 if float(sc_item.get("max_vdrop_b_after_pct") or 0.0) > 12.0 else 0
                return (t, rest_neg, vd_em_pen, tie_band, sh_pen, k_cnt, float(sc_item.get("max_b_after_pct") or 0.0), tie_m, -lp_yr)
            if t in (1, 2):
                return (t, still_over100, tie_band, sh_pen, -round(net_econ, 2), k_cnt, xt_pen, vd_b_pen, -lp_yr, -lp_kw, max_ab_pct, tie_m)
            if t == 3:
                tech_viol = 1 if (
                    float(sc_item.get("max_vdrop_b_after_pct") or 0.0) > 10.0
                    or float(sc_item.get("vdrop_a_after_pct") or 0.0) > 10.0
                    or float(sc_item.get("max_line_worst_phase_pct") or 0.0) > 100.0
                    or float(sc_item.get("max_b_after_pct") or 0.0) > 95.0
                ) else 0
                return (t, still_over100, tech_viol, tie_band, sh_pen, a_gap, -round(net_econ, 2), k_cnt, xt_pen, vd_b_pen, -lp_yr, max_ab_pct, tie_m)
            return (t, still_over100, tie_band, sh_pen, -round(net_econ, 2), k_cnt, xt_pen, vd_b_pen, -lp_yr, -lp_kw, max_ab_pct, tie_m)

        all_scenarios.sort(key=_scenario_sort_key)
        seen_branch_reps: Set[Tuple[Tuple[str, str], ...]] = set()
        for r_idx, sc_item in enumerate(all_scenarios, 1):
            sc_item["rank"] = r_idx
            sc_item["scenario_id"] = f"SC_{r_idx}"
            rep_sig = tuple(sorted((c.get("tie_pole_a") or c["so_cot"], c["target_code"]) for c in (sc_item.get("cuts") or [])))
            if rep_sig not in seen_branch_reps:
                seen_branch_reps.add(rep_sig)
                sc_item["is_branch_rep"] = True
            else:
                sc_item["is_branch_rep"] = False

        for sc_item in all_scenarios:
            if sc_item["cut_count"] == 2 and len(combo_options) < 5:
                combo_options.append({
                    **sc_item,
                    "cut_1": sc_item["cuts"][0],
                    "cut_2": sc_item["cuts"][1],
                    "_score": sc_item["rank"],
                })
            if sc_item["cut_count"] >= 2 and multi_station_plan is None:
                multi_station_plan = sc_item

    # Select single recommended scenario directly from #1 ranked scenario in all_scenarios
    recommended_scenario: Dict[str, Any] = {"type": "none", "index": -1, "scenario_index": -1, "should_transfer": False, "reason": "Không tìm thấy điểm cắt phù hợp"}
    if "all_scenarios" in locals() and all_scenarios:
        top_sc = all_scenarios[0]
        if mode == "emergency_100":
            sc_type = "single" if top_sc["cut_count"] == 1 else ("combo" if top_sc["cut_count"] == 2 else "multi")
            recommended_scenario = {
                "type": sc_type,
                "index": 0,
                "scenario_index": 0,
                "should_transfer": True,
                "reason": f"#{top_sc['rank']} ({top_sc['cut_count']} điểm cắt, cứu {top_sc.get('restored_pct', 0)}% = {top_sc['transfer_kva']} kVA) — {top_sc['priority_label']}",
            }
        elif top_sc["priority_tier"] == 4 and cur_pct_a < 90.0:
            recommended_scenario = {
                "type": "none",
                "index": -1,
                "scenario_index": 0,
                "should_transfer": False,
                "reason": f"KHÔNG KHUYẾN NGHỊ SAN TẢI — Trạm nguồn chưa quá tải ({cur_pct_a:.1f}% MAX) và mọi phương án đều làm TĂNG tổn thất toàn cụm",
            }
        elif cur_pct_a <= limit_pct + 0.05 and top_sc["priority_tier"] != 1:
            recommended_scenario = {
                "type": "none",
                "index": -1,
                "scenario_index": 0,
                "should_transfer": False,
                "reason": f"KHÔNG CẦN SAN TẢI — Trạm nguồn đang vận hành bình thường ({cur_pct_a:.1f}% ≤ {limit_pct:.0f}%), không có phương án đóng lèo ≤65m tối ưu kinh tế (Hạng 1)",
            }
        else:
            sc_type = "single" if top_sc["cut_count"] == 1 else ("combo" if top_sc["cut_count"] == 2 else "multi")
            recommended_scenario = {
                "type": sc_type,
                "index": 0,
                "scenario_index": 0,
                "should_transfer": top_sc["priority_tier"] != 4,
                "reason": f"#{top_sc['rank']} ({top_sc['cut_count']} điểm cắt, {top_sc['transfer_kva']} kVA) — {top_sc['priority_label']}",
            }
    elif cut_options:
        recommended_scenario = {"type": "single", "index": 0, "scenario_index": 0, "should_transfer": True, "reason": "Phương án 1 điểm cắt tối ưu"}

    # Build multi-station split allocation plan (especially critical for emergency_100)
    remaining_to_move = needed_relief_kva
    allocations: List[Dict[str, Any]] = []
    if mode == "emergency_100" and tree and tree["feeders"]:
        # Try assigning each feeder of A (customer load + feeder loss) to best available neighbor
        rem_headroom = {nb["ma_diem_do"]: nb["headroom_kva"] for nb in neighbors}
        sum_fd_alloc = sum(f["allocated_kva"] for f in tree["feeders"]) or 1.0
        for fd in sorted(tree["feeders"], key=lambda x: x["allocated_kva"], reverse=True):
            need_fd = s_a * (fd["allocated_kva"] / sum_fd_alloc) if s_a > 0 else fd["allocated_kva"]
            if need_fd <= 0:
                continue
            for nb in neighbors:
                avail = rem_headroom.get(nb["ma_diem_do"], 0.0)
                if avail < 2.0:
                    continue
                take = min(need_fd, avail)
                rem_headroom[nb["ma_diem_do"]] -= take
                need_fd -= take
                remaining_to_move = max(0.0, remaining_to_move - take)
                new_b_pct = round(((nb["cur_kva"] + (nb["headroom_kva"] - rem_headroom[nb["ma_diem_do"]])) / nb["sdm"] * 100.0), 1)
                allocations.append(
                    {
                        "feeder": fd["feeder"],
                        "pole_hint": fd["root_pole"],
                        "target_code": nb["ma_diem_do"],
                        "target_name": nb["ten_tba"],
                        "distance_m": nb["distance_m"],
                        "is_confirmed_tie": nb["is_confirmed_tie"],
                        "allocated_kva": round(take, 1),
                        "b_before_pct": nb["cur_pct"],
                        "b_after_pct": new_b_pct,
                        "lat": nb["lat"],
                        "lon": nb["lon"],
                    }
                )
                if need_fd <= 0.5:
                    break
    else:
        for nb in neighbors:
            if remaining_to_move <= 0.5:
                break
            take = min(remaining_to_move, nb["headroom_kva"])
            if take <= 0:
                continue
            remaining_to_move -= take
            allocations.append(
                {
                    "feeder": "Tất cả / Chọn lộ",
                    "pole_hint": "",
                    "target_code": nb["ma_diem_do"],
                    "target_name": nb["ten_tba"],
                    "distance_m": nb["distance_m"],
                    "is_confirmed_tie": nb["is_confirmed_tie"],
                    "allocated_kva": round(take, 1),
                    "b_before_pct": nb["cur_pct"],
                    "b_after_pct": round(((nb["cur_kva"] + take) / nb["sdm"] * 100.0), 1),
                    "lat": nb["lat"],
                    "lon": nb["lon"],
                }
            )

    transferred_total = round(sum(a["allocated_kva"] for a in allocations), 1)
    unserved_kva = round(max(0.0, needed_relief_kva - transferred_total), 1)
    restored_pct = round((transferred_total / needed_relief_kva * 100.0), 1) if needed_relief_kva > 0 else 100.0

    internal_rebalance_options: List[Dict[str, Any]] = []
    if tree and len(tree.get("feeders") or []) >= 2 and tree.get("_bfs_ctx"):
        f_list = [f for f in tree["feeders"] if f.get("feeder") != "TBA_TU"]
        heavy_f = {f["feeder"] for f in f_list if float(f.get("max_vdrop_pct") or 0) > 5.0 or float(f.get("loading_pct") or 0) > 75.0}
        light_f = {f["feeder"]: f for f in f_list if float(f.get("loading_pct") or 0) < 55.0 and float(f.get("max_vdrop_pct") or 0) < 5.0}
        if heavy_f and light_f:
            pmap_i = tree["pole_map"]
            pf_i = tree.get("pole_feeder") or {}
            ctx_i = tree["_bfs_ctx"]
            raw_int_cands: List[Tuple[float, str, str, str, str, float, int]] = []
            poles_by_fd_i: Dict[str, List[str]] = defaultdict(list)
            for p_code, p_obj in pmap_i.items():
                fd_i = (pf_i.get(p_code) or p_obj.get("feeder") or _extract_feeder_name(p_code) or "").strip()
                if fd_i != "TBA_TU" and p_obj.get("lat") and p_obj.get("lon"):
                    poles_by_fd_i[fd_i].append(p_code)
            for hf in sorted(heavy_f):
                for sc_i in poles_by_fd_i.get(hf, []):
                    sub_i = float(tree["pole_subtree_kva"].get(sc_i, 0.0))
                    if sub_i < 1.5 or sub_i > 35.0:
                        continue
                    ds_i = tree["pole_subtree_list"].get(sc_i, [sc_i])
                    best_int = None
                    for lf in light_f:
                        if lf == hf:
                            continue
                        for pa_i in ds_i:
                            pa_o = pmap_i.get(pa_i)
                            if not pa_o or not pa_o.get("lat"):
                                continue
                            for pb_i in poles_by_fd_i.get(lf, []):
                                pb_o = pmap_i.get(pb_i)
                                d_i = haversine_km(pa_o["lat"], pa_o["lon"], pb_o["lat"], pb_o["lon"]) * 1000.0
                                if d_i <= 65.0 and (best_int is None or d_i < best_int[0]):
                                    best_int = (d_i, lf, pa_i, pb_i)
                    if best_int:
                        raw_int_cands.append((best_int[0], hf, best_int[1], sc_i, best_int[2], best_int[3], sub_i))
            # Verify each internal rebalance candidate with exact Re-rooted BFS on Trạm A
            raw_int_cands.sort(key=lambda x: (x[0], -x[6]))
            loss_bef_i = float(tree["total_loss_before_kw"])
            for d_i, hf, lf, sc_i, pa_i, pb_i, sub_i in raw_int_cands[:12]:
                ds_i_set = set(tree["pole_subtree_list"].get(sc_i, [sc_i]))
                pmap_int = dict(pmap_i)
                own_int = dict(ctx_i["own_kva"])
                c3_int = dict(ctx_i["own_c3"])
                ch_int = {k: list(v) for k, v in ctx_i["children"].items()}
                ord_int = {k: list(v) for k, v in ctx_i["orders"].items()}
                skm_int = dict(ctx_i["span_km_map"])
                ssp_int = dict(ctx_i.get("span_spec_map") or {})
                if not _attach_rerooted_subtree(
                    pmap_i, ctx_i, ds_i_set, pa_i, pb_i, d_i, spec, f"INT_{sc_i}",
                    pmap_int, ch_int, ord_int, own_int, c3_int, skm_int, ssp_int,
                ):
                    continue
                bfs_int = _run_radial_bfs(
                    pmap_int, ch_int, ord_int, own_int, c3_int, skm_int, spec,
                    cosfi=cosphi_a, excluded_nodes=ds_i_set,
                    shared_poles_map=ctx_i.get("shared_poles_map"),
                    span_spec_map=ssp_int, k_kcb=k_kcb_a,
                    v_root_pu=float(ctx_i.get("v_root_pu") or 1.0),
                )
                vd_aft_i = float(bfs_int.get("max_vdrop_pct") or 0.0)
                loss_saved_i = round(loss_bef_i - float(bfs_int.get("total_loss_kw") or 0.0), 3)
                max_line_i = 0.0
                for p_cur_i, ia_i in (bfs_int.get("branch_currents_a") or {}).items():
                    al_i = float((ssp_int.get(p_cur_i) or spec).get("ampacity") or 185.0)
                    if al_i > 0:
                        max_line_i = max(max_line_i, (float(ia_i) * k_phase_worst_a / al_i) * 100.0)
                if vd_aft_i > 10.0 or max_line_i > 100.0 or loss_saved_i <= 0.0:
                    continue
                internal_rebalance_options.append({
                    "cut_pole": sc_i,
                    "from_feeder": hf,
                    "to_feeder": lf,
                    "tie_pole_a": pa_i,
                    "tie_pole_b": pb_i,
                    "distance_m": round(d_i, 1),
                    "transfer_kva": round(sub_i, 1),
                    "transfer_cust": int(tree["pole_subtree_cust"].get(sc_i, 0)),
                    "loss_saved_kw": loss_saved_i,
                    "vdrop_after_pct": round(vd_aft_i, 2),
                    "max_line_worst_phase_pct": round(max_line_i, 1),
                })
            internal_rebalance_options.sort(key=lambda x: (-x["loss_saved_kw"], x["distance_m"]))
            internal_rebalance_options = internal_rebalance_options[:5]

    has_tier12 = any(int(s.get("priority_tier") or 9) <= 2 for s in all_scenarios)
    has_relief_scenario = any(
        float(s.get("a_after_pct") or 999.0) <= limit_pct + 0.05
        and float(s.get("max_b_after_pct") or 999.0) <= limit_pct + 0.05
        for s in all_scenarios
    )
    over_limit_kva = max(0.0, s_a - (limit_pct / 100.0) * sdm_a) if mode == "relief" else s_a
    total_neighbor_headroom = round(sum(float(n.get("headroom_kva") or 0.0) for n in neighbors), 1)
    is_actually_over = bool(over_limit_kva > 0.5)
    is_cluster_saturated = bool(
        is_actually_over and (len(neighbors) == 0 or total_neighbor_headroom < over_limit_kva or not has_relief_scenario)
    )
    vdrop_bef_a = float(tree.get("max_vdrop_before_pct") or 0.0) if tree else 0.0
    needs_infra_upgrade = bool(
        (is_actually_over and not has_tier12 and (cur_pct_a >= 90.0 or not has_relief_scenario or vdrop_bef_a > 8.0))
        or (vdrop_bef_a > 8.0)
    )
    domino_plans: List[Dict[str, Any]] = []
    warehouse_mba_suggestions: List[Dict[str, Any]] = []
    new_substation_hint: Optional[Dict[str, Any]] = None
    domino_diag: Dict[str, int] = {"b_scanned": 0, "c_with_poles": 0, "c_missing_poles": 0}

    if tree and (is_cluster_saturated or needs_infra_upgrade):
        conn_dom = get_conn()
        try:
            # 1. Candidate relay stations B (all nearby utility TBAs with poles, including full/near-full ones)
            relay_b_list: List[Dict[str, Any]] = []
            seen_b: Set[str] = set()
            for b_item in (neighbors + nearby_map_only):
                bc = b_item["ma_diem_do"]
                if bc not in seen_b and bc != code:
                    seen_b.add(bc)
                    relay_b_list.append(b_item)
            # Also scan all_active utility TBAs whose poles are within 250m of A's poles
            pmap_a = tree["pole_map"]
            a_gps_pts = [(sc_p, float(po["lat"]), float(po["lon"])) for sc_p, po in pmap_a.items() if po.get("lat") and po.get("lon") and (tree.get("pole_feeder", {}).get(sc_p) or po.get("feeder")) != "TBA_TU"]
            util_meta: Dict[str, Dict[str, Any]] = {}
            for st_u in all_active:
                uc = st_u["ma_diem_do"]
                ts_u = (st_u.get("tai_san") or "").lower()
                dt_u = (st_u.get("doi_tuong") or "").lower()
                gb_u = gis_map.get(uc) or {}
                if "khách" in ts_u or "chuyên" in ts_u or "khách" in dt_u or "chuyên" in dt_u or (gb_u.get("tram_type") or "").upper() == "SPRIVATE":
                    continue
                sdm_u = float(st_u.get("sdm") or 0.0)
                if sdm_u <= 0:
                    continue
                s_u = float(peaks.get(uc, 0.0)) + float(committed_kva_map.get(uc, 0.0))
                util_meta[uc] = {
                    "ma_diem_do": uc,
                    "ten_tba": _format_tba_display_name(st_u.get("ten_tba") or uc, gb_u),
                    "xt": st_u.get("xt") or "",
                    "sdm": sdm_u,
                    "cur_kva": s_u,
                    "cur_pct": round((s_u / sdm_u * 100.0), 1),
                    "headroom_kva": max(0.0, (eff_nb_limit_pct / 100.0) * sdm_u - s_u),
                    "lat": gb_u.get("lat"),
                    "lon": gb_u.get("lon"),
                    "is_single_phase": station_is_1p_map.get(uc, float(sdm_u) in (10.0, 15.0, 25.0, 31.5, 37.5)),
                }

            # Build A -> B boundary pole ties (d_ab <= 250m)
            for b_item in relay_b_list[:10]:
                bc = b_item["ma_diem_do"]
                if bc not in util_meta:
                    continue
                if (not station_is_1p_a) and util_meta[bc].get("is_single_phase"):
                    continue
                b_poles_rows = [dict(r) for r in conn_dom.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (bc,)).fetchall()]
                if not b_poles_rows:
                    continue
                # Find best cut on A -> B
                b_gps = [(bp["so_cot"], float(bp["lat"]), float(bp["lon"])) for bp in b_poles_rows if bp.get("lat") and bp.get("lon")]
                if not b_gps:
                    continue
                a_to_b_cuts: List[Tuple[float, str, str, str, float, int]] = []
                for sc_a, pa_obj in pmap_a.items():
                    fd_a = (tree.get("pole_feeder", {}).get(sc_a) or pa_obj.get("feeder") or "").strip()
                    if fd_a == "TBA_TU":
                        continue
                    sub_ab = float(tree["pole_subtree_kva"].get(sc_a, 0.0))
                    if sub_ab < max(1.5, needed_relief_kva * 0.35):
                        continue
                    ds_ab = tree["pole_subtree_list"].get(sc_a, [sc_a])
                    best_tie_ab = None
                    for pa_c in ds_ab:
                        po_a = pmap_a.get(pa_c)
                        if not po_a or not po_a.get("lat") or not po_a.get("lon"):
                            continue
                        for pb_c, pb_lat, pb_lon in b_gps:
                            d_ab = haversine_km(po_a["lat"], po_a["lon"], pb_lat, pb_lon) * 1000.0
                            if d_ab <= 250.0 and (best_tie_ab is None or d_ab < best_tie_ab[0]):
                                best_tie_ab = (d_ab, pa_c, pb_c)
                    if best_tie_ab:
                        a_to_b_cuts.append((best_tie_ab[0], sc_a, best_tie_ab[1], best_tie_ab[2], sub_ab, int(tree["pole_subtree_cust"].get(sc_a, 0))))
                if not a_to_b_cuts:
                    continue
                a_to_b_cuts.sort(key=lambda x: (0 if x[0] <= 65.0 else 1, x[0], abs(x[4] - needed_relief_kva)))
                # Deduplicate collinear trunk cuts with identical (tie_pole_a, tie_pole_b, transfer_kva)
                dedup_ab_dom: List[Tuple[float, str, str, str, float, int]] = []
                seen_ab_dom: Set[Tuple[str, str, float]] = set()
                for ab_item in a_to_b_cuts:
                    sig_ab = (ab_item[2], ab_item[3], round(ab_item[4], 1))
                    if sig_ab not in seen_ab_dom:
                        seen_ab_dom.add(sig_ab)
                        dedup_ab_dom.append(ab_item)
                a_to_b_cuts = dedup_ab_dom
                b_cos_d = neighbor_cosphi_map.get(bc) or _load_station_cosphi(conn_dom, bc, start_date, end_date)
                neighbor_cosphi_map[bc] = b_cos_d

                # Build B's radial tree if not already cached
                b_tree = neighbor_trees_map.get(bc)
                if not b_tree:
                    b_loads_raw = {
                        r["so_cot"]: dict(r)
                        for r in conn_dom.execute("SELECT * FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (bc,)).fetchall()
                    }
                    b_meta = util_meta[bc]
                    b_tree = _build_lv_tree_and_bfs(
                        b_poles_rows,
                        b_loads_raw,
                        b_meta["cur_kva"],
                        b_meta["lat"],
                        b_meta["lon"],
                        spec,
                        cosfi=b_cos_d,
                        branch_spec=b_spec,
                        conn=conn_dom,
                        ma_diem_do=bc,
                    )
                domino_diag["b_scanned"] += 1
                pmap_b = b_tree["pole_map"]
                b_meta = util_meta[bc]
                b_headroom_raw = (limit_pct / 100.0) * b_meta["sdm"] - b_meta["cur_kva"]
                a_to_b_dom = [ab for ab in a_to_b_cuts if ab[4] > b_headroom_raw + 1e-6][:12]
                if not a_to_b_dom:
                    continue

                # Find Tier-2 receiving stations C with headroom >= 5 kVA near B
                c_cands: List[Tuple[float, Dict[str, Any]]] = []
                for cc, cm in util_meta.items():
                    if cc in (code, bc) or cm["headroom_kva"] < 5.0:
                        continue
                    if (not b_meta.get("is_single_phase")) and cm.get("is_single_phase"):
                        continue
                    if b_meta["lat"] and cm["lat"]:
                        d_bc_tba = haversine_km(b_meta["lat"], b_meta["lon"], cm["lat"], cm["lon"]) * 1000.0
                        if d_bc_tba <= 1500.0:
                            c_cands.append((d_bc_tba, cm))
                c_cands.sort(key=lambda x: x[0])

                for _, cm in c_cands[:10]:
                    cc = cm["ma_diem_do"]
                    c_poles_rows = conn_dom.execute("SELECT so_cot, lat, lon FROM ttht_lv_poles WHERE ma_diem_do=? AND lat IS NOT NULL AND lon IS NOT NULL", (cc,)).fetchall()
                    if not c_poles_rows:
                        domino_diag["c_missing_poles"] += 1
                        continue
                    domino_diag["c_with_poles"] += 1
                    c_gps = [(r["so_cot"], float(r["lat"]), float(r["lon"])) for r in c_poles_rows]
                    for d_ab, cut_a, tie_a, tie_b_in, sub_ab, cust_ab in a_to_b_dom:
                        bc_cands: List[Tuple[Any, ...]] = []
                        for sc_b, pb_obj in pmap_b.items():
                            fd_b = (b_tree.get("pole_feeder", {}).get(sc_b) or pb_obj.get("feeder") or "").strip()
                            if fd_b == "TBA_TU":
                                continue
                            sub_bc = float(b_tree["pole_subtree_kva"].get(sc_b, 0.0))
                            if sub_bc < 1.5 or sub_bc > cm["headroom_kva"] + 1e-6:
                                continue
                            if b_headroom_raw + sub_bc + 1e-6 < sub_ab:
                                continue
                            ds_bc = b_tree["pole_subtree_list"].get(sc_b, [sc_b])
                            if tie_b_in in ds_bc:
                                continue  # cannot cut off the very pole receiving A's tie-in!
                            best_sc_b_tie = None
                            for pb_c in ds_bc:
                                po_b = pmap_b.get(pb_c)
                                if not po_b or not po_b.get("lat") or not po_b.get("lon"):
                                    continue
                                for pc_c, pc_lat, pc_lon in c_gps:
                                    d_bc = haversine_km(po_b["lat"], po_b["lon"], pc_lat, pc_lon) * 1000.0
                                    if d_bc <= 250.0:
                                        cand_bc = (0 if d_bc <= 65.0 else 1, d_bc, abs(sub_bc - max(0.0, sub_ab - b_headroom_raw)), sc_b, pb_c, pc_c, sub_bc, int(b_tree["pole_subtree_cust"].get(sc_b, 0)))
                                        if best_sc_b_tie is None or cand_bc < best_sc_b_tie:
                                            best_sc_b_tie = cand_bc
                            if best_sc_b_tie is not None:
                                bc_cands.append(best_sc_b_tie)
                        if not bc_cands:
                            continue
                        bc_cands.sort(key=lambda x: (x[0], x[1], x[2]))
                        for _, d_bc, _, cut_b, tie_b_out, tie_c, sub_bc, cust_bc in bc_cands[:3]:
                            a_aft_kva = max(0.0, s_a - sub_ab)
                            b_aft_kva = max(0.0, b_meta["cur_kva"] - sub_bc + sub_ab)
                            c_aft_kva = cm["cur_kva"] + sub_bc
                            a_aft_pct = round(a_aft_kva / sdm_a * 100.0, 1) if sdm_a > 0 else 0.0
                            b_aft_pct = round(b_aft_kva / b_meta["sdm"] * 100.0, 1)
                            c_aft_pct = round(c_aft_kva / cm["sdm"] * 100.0, 1)

                            # 3-station Re-rooted Subtree BFS (A + B + C)
                            a_ctx_dom = tree.get("_bfs_ctx") or {}
                            ds_ab_set = set(tree["pole_subtree_list"].get(cut_a, [cut_a]))
                            a_loss_bef = float(tree["total_loss_before_kw"])
                            a_loss_aft = a_loss_bef
                            a_vd_aft = float(tree.get("max_vdrop_before_pct") or 0.0)
                            if a_ctx_dom:
                                bfs_a_dom = _run_radial_bfs(
                                    pmap_a, a_ctx_dom["children"], a_ctx_dom["orders"], a_ctx_dom["own_kva"],
                                    a_ctx_dom["own_c3"], a_ctx_dom["span_km_map"], spec, cosfi=cosphi_a,
                                    excluded_nodes=ds_ab_set, shared_poles_map=a_ctx_dom.get("shared_poles_map"),
                                    span_spec_map=a_ctx_dom.get("span_spec_map"), k_kcb=k_kcb_a,
                                    v_root_pu=_calc_mba_vroot_pu(a_aft_kva, sdm_a, cosphi_a),
                                )
                                a_loss_aft = float(bfs_a_dom["total_loss_kw"])
                                a_vd_aft = round(float(bfs_a_dom.get("max_vdrop_pct") or 0.0), 2)

                            b_loss_bef = float(b_tree["total_loss_before_kw"])
                            b_loss_aft = b_loss_bef
                            b_vd_after = float(b_tree.get("max_vdrop_before_pct") or 0.0)
                            b_imax_pct = 0.0
                            b_tr_loss = 0.0
                            b_ctx_dom = b_tree.get("_bfs_ctx") or {}
                            ds_bc_set = set(b_tree["pole_subtree_list"].get(cut_b, [cut_b]))
                            if b_ctx_dom and tie_b_in in pmap_b:
                                pmap_b_ext = dict(pmap_b)
                                own_b_dom = dict(b_ctx_dom["own_kva"])
                                c3_b_dom = dict(b_ctx_dom["own_c3"])
                                ch_b_dom = {k: list(v) for k, v in b_ctx_dom["children"].items()}
                                ord_b_dom = {k: list(v) for k, v in b_ctx_dom["orders"].items()}
                                skm_b_dom = dict(b_ctx_dom["span_km_map"])
                                ssp_b_dom = dict(b_ctx_dom.get("span_spec_map") or {})
                                _attach_rerooted_subtree(
                                    pmap_a, a_ctx_dom, ds_ab_set, tie_a, tie_b_in, d_ab, spec, f"DOMA_{cut_a}",
                                    pmap_b_ext, ch_b_dom, ord_b_dom, own_b_dom, c3_b_dom, skm_b_dom, ssp_b_dom,
                                )
                                bfs_b_dom = _run_radial_bfs(
                                    pmap_b_ext, ch_b_dom, ord_b_dom, own_b_dom, c3_b_dom, skm_b_dom, spec, cosfi=b_cos_d,
                                    excluded_nodes=ds_bc_set, shared_poles_map=b_ctx_dom.get("shared_poles_map"),
                                    span_spec_map=ssp_b_dom, k_kcb=neighbor_k_kcb_map.get(bc, 1.0),
                                    v_root_pu=_calc_mba_vroot_pu(b_aft_kva, b_meta["sdm"], b_cos_d),
                                )
                                b_loss_aft = float(bfs_b_dom["total_loss_kw"])
                                b_tr_loss = float(bfs_b_dom.get("tr_branch_loss_kw") or 0.0)
                                b_vd_after = round(float(bfs_b_dom.get("max_vdrop_pct") or 0.0), 2)
                                for pc_d, ia_d in (bfs_b_dom.get("branch_currents_a") or {}).items():
                                    al_d = float((ssp_b_dom.get(pc_d) or spec).get("ampacity") or 185.0)
                                    if al_d > 0:
                                        b_imax_pct = max(b_imax_pct, round((float(ia_d) / al_d) * 100.0, 1))

                            # Tier-2 receiving station C full Re-rooted BFS
                            c_cos_d = neighbor_cosphi_map.get(cc) or _load_station_cosphi(conn_dom, cc, start_date, end_date)
                            neighbor_cosphi_map[cc] = c_cos_d
                            c_tree = neighbor_trees_map.get(cc)
                            if not c_tree:
                                c_poles_full = [dict(r) for r in conn_dom.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (cc,)).fetchall()]
                                c_loads_raw = {r["so_cot"]: dict(r) for r in conn_dom.execute("SELECT * FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (cc,)).fetchall()}
                                c_tree = _build_lv_tree_and_bfs(
                                    c_poles_full, c_loads_raw, cm["cur_kva"], cm["lat"], cm["lon"], spec,
                                    cosfi=c_cos_d, branch_spec=b_spec, conn=conn_dom, ma_diem_do=cc,
                                )
                                neighbor_trees_map[cc] = c_tree
                            c_loss_bef = float(c_tree["total_loss_before_kw"])
                            c_loss_aft = c_loss_bef
                            c_vd_after = float(c_tree.get("max_vdrop_before_pct") or 0.0)
                            c_imax_pct = 0.0
                            c_tr_loss = 0.0
                            c_ctx_dom = c_tree.get("_bfs_ctx") or {}
                            pmap_c = c_tree.get("pole_map") or {}
                            bfs_c_dom: Dict[str, Any] = {}
                            if c_ctx_dom and tie_c in pmap_c:
                                pmap_c_ext = dict(pmap_c)
                                own_c_dom = dict(c_ctx_dom["own_kva"])
                                c3_c_dom = dict(c_ctx_dom["own_c3"])
                                ch_c_dom = {k: list(v) for k, v in c_ctx_dom["children"].items()}
                                ord_c_dom = {k: list(v) for k, v in c_ctx_dom["orders"].items()}
                                skm_c_dom = dict(c_ctx_dom["span_km_map"])
                                ssp_c_dom = dict(c_ctx_dom.get("span_spec_map") or {})
                                _attach_rerooted_subtree(
                                    pmap_b, b_ctx_dom, ds_bc_set, tie_b_out, tie_c, d_bc, spec, f"DOMB_{cut_b}",
                                    pmap_c_ext, ch_c_dom, ord_c_dom, own_c_dom, c3_c_dom, skm_c_dom, ssp_c_dom,
                                )
                                bfs_c_dom = _run_radial_bfs(
                                    pmap_c_ext, ch_c_dom, ord_c_dom, own_c_dom, c3_c_dom, skm_c_dom, spec, cosfi=c_cos_d,
                                    shared_poles_map=c_ctx_dom.get("shared_poles_map"), span_spec_map=ssp_c_dom,
                                    k_kcb=neighbor_k_kcb_map.get(cc, 1.0),
                                    v_root_pu=_calc_mba_vroot_pu(c_aft_kva, cm["sdm"], c_cos_d),
                                )
                                c_loss_aft = float(bfs_c_dom["total_loss_kw"])
                                c_tr_loss = float(bfs_c_dom.get("tr_branch_loss_kw") or 0.0)
                                c_vd_after = round(float(bfs_c_dom.get("max_vdrop_pct") or 0.0), 2)
                                for pc_c2, ia_c2 in (bfs_c_dom.get("branch_currents_a") or {}).items():
                                    al_c2 = float((ssp_c_dom.get(pc_c2) or spec).get("ampacity") or 185.0)
                                    if al_c2 > 0:
                                        c_imax_pct = max(c_imax_pct, round((float(ia_c2) / al_c2) * 100.0, 1))

                            # MBA Cu losses + 3-station peak & VT-12 energy delta
                            _, dpk_a_d, _ = _mba_lookup_spec(sdm_a)
                            _, dpk_b_d, _ = _mba_lookup_spec(b_meta["sdm"])
                            _, dpk_c_d, _ = _mba_lookup_spec(cm["sdm"])
                            cu_a_bef = dpk_a_d * ((s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0
                            cu_a_aft = dpk_a_d * ((a_aft_kva / sdm_a) ** 2) if sdm_a > 0 else 0.0
                            cu_b_bef = dpk_b_d * ((b_meta["cur_kva"] / b_meta["sdm"]) ** 2)
                            cu_b_aft = dpk_b_d * ((b_aft_kva / b_meta["sdm"]) ** 2)
                            cu_c_bef = dpk_c_d * ((cm["cur_kva"] / cm["sdm"]) ** 2)
                            cu_c_aft = dpk_c_d * ((c_aft_kva / cm["sdm"]) ** 2)

                            tot_dom_bef = a_loss_bef + cu_a_bef + b_loss_bef + cu_b_bef + c_loss_bef + cu_c_bef
                            tot_dom_aft = a_loss_aft + cu_a_aft + b_loss_aft + cu_b_aft + c_loss_aft + cu_c_aft
                            dom_loss_saved_kw = round(tot_dom_bef - tot_dom_aft, 3)

                            r_b_d = neighbor_vt12_map.get(bc) or _load_vt12_ratios(conn_dom, bc, start_date, end_date, ref_peak_kva=b_meta["cur_kva"])
                            r_c_d = neighbor_vt12_map.get(cc) or _load_vt12_ratios(conn_dom, cc, start_date, end_date, ref_peak_kva=cm["cur_kva"])
                            dom_vt12_kwh = _calc_vt12_annual_kwh((a_loss_bef + cu_a_bef) - (a_loss_aft + cu_a_aft), vt12_ratios)
                            b_own_aft = max(0.0, (b_loss_aft - b_tr_loss) + cu_b_aft)
                            for ra_v, rb_v, (_, _, dur_v) in zip(vt12_ratios, r_b_d, VT12_SLOTS):
                                ak_b = (max(0.0, b_meta["cur_kva"] - sub_bc) * rb_v + sub_ab * ra_v) / max(1e-6, b_aft_kva)
                                dom_vt12_kwh += ((b_loss_bef + cu_b_bef) * (rb_v ** 2) - b_own_aft * (ak_b ** 2) - b_tr_loss * (ra_v ** 2)) * dur_v * 365.0
                            dom_vt12_kwh += _calc_receiving_vt12_saved_kwh(
                                r_src_list=r_b_d,
                                r_dst_list=r_c_d,
                                s_dst_rem=cm["cur_kva"],
                                s_tr=sub_bc,
                                mba_cu_bef=cu_c_bef,
                                mba_cu_aft=cu_c_aft,
                                grid_bef_kw=c_loss_bef,
                                grid_aft_kw=c_loss_aft,
                                tr_branch_kw=c_tr_loss,
                                span_i_bef=c_ctx_dom.get("span_i_seg"),
                                span_r_bef=c_ctx_dom.get("span_r_coeff"),
                                span_i_aft=bfs_c_dom.get("span_i_seg"),
                                span_r_aft=bfs_c_dom.get("span_r_coeff"),
                            )
                            dom_vt12_kwh = round(dom_vt12_kwh, 1)

                            vdrop_ok_dom = (a_vd_aft <= 10.0 and b_vd_after <= 10.0 and c_vd_after <= 10.0)
                            line_ok_dom = (b_imax_pct <= 100.0 and c_imax_pct <= 100.0)

                            # Ensure B and C grids are available in neighbor_grids for map rendering
                            existing_ng = {ng["ma_diem_do"] for ng in neighbor_grids}
                            for ng_code, ng_name, ng_tree in ((bc, b_meta["ten_tba"], b_tree), (cc, cm["ten_tba"], c_tree)):
                                if ng_code not in existing_ng and ng_tree:
                                    existing_ng.add(ng_code)
                                    neighbor_grids.append({
                                        "ma_diem_do": ng_code,
                                        "ten_tba": ng_name,
                                        "poles": ng_tree.get("poles_detail") or [],
                                        "edges": ng_tree.get("edges") or [],
                                    })

                            po_cut_b = pmap_b.get(cut_b, {})
                            po_tie_b_out = pmap_b.get(tie_b_out, {})
                            po_tie_c = pmap_c.get(tie_c, {})
                            po_cut_a = pmap_a.get(cut_a, {})
                            po_tie_a = pmap_a.get(tie_a, {})
                            po_tie_b_in = pmap_b.get(tie_b_in, {})
                            domino_plans.append({
                                "relay_b_code": bc,
                                "relay_b_name": b_meta["ten_tba"],
                                "target_c_code": cc,
                                "target_c_name": cm["ten_tba"],
                                "step1_cut_b": cut_b,
                                "step1_cut_b_lat": po_cut_b.get("lat"),
                                "step1_cut_b_lon": po_cut_b.get("lon"),
                                "step1_tie_b": tie_b_out,
                                "step1_tie_b_lat": po_tie_b_out.get("lat"),
                                "step1_tie_b_lon": po_tie_b_out.get("lon"),
                                "step1_tie_c": tie_c,
                                "step1_tie_c_lat": po_tie_c.get("lat"),
                                "step1_tie_c_lon": po_tie_c.get("lon"),
                                "step1_dist_m": round(d_bc, 0),
                                "step1_kva": round(sub_bc, 1),
                                "step1_cust": cust_bc,
                                "step2_cut_a": cut_a,
                                "step2_cut_a_lat": po_cut_a.get("lat"),
                                "step2_cut_a_lon": po_cut_a.get("lon"),
                                "step2_tie_a": tie_a,
                                "step2_tie_a_lat": po_tie_a.get("lat"),
                                "step2_tie_a_lon": po_tie_a.get("lon"),
                                "step2_tie_b": tie_b_in,
                                "step2_tie_b_lat": po_tie_b_in.get("lat"),
                                "step2_tie_b_lon": po_tie_b_in.get("lon"),
                                "step2_dist_m": round(d_ab, 0),
                                "step2_kva": round(sub_ab, 1),
                                "step2_cust": cust_ab,
                                "a_before_pct": cur_pct_a,
                                "a_after_pct": a_aft_pct,
                                "a_vdrop_after_pct": a_vd_aft,
                                "b_vdrop_after_pct": b_vd_after,
                                "b_max_line_pct": b_imax_pct,
                                "c_vdrop_after_pct": c_vd_after,
                                "c_max_line_pct": c_imax_pct,
                                "b_before_pct": b_meta["cur_pct"],
                                "b_after_pct": b_aft_pct,
                                "c_before_pct": cm["cur_pct"],
                                "c_after_pct": c_aft_pct,
                                "domino_loss_saved_kw": dom_loss_saved_kw,
                                "domino_vt12_kwh_year": dom_vt12_kwh,
                                "vdrop_ok": vdrop_ok_dom,
                                "vdrop_5pct_ok": bool(a_vd_aft <= 5.0 and b_vd_after <= 5.0 and c_vd_after <= 5.0),
                                "line_ok": line_ok_dom,
                                "is_feasible": bool(vdrop_ok_dom and line_ok_dom and a_aft_pct <= limit_pct + 0.05),
                                "total_tie_m": round(d_ab + d_bc, 0),
                                "both_close_tie": bool(d_ab <= 65.0 and d_bc <= 65.0),
                                "capex_mil": round(
                                    (4.0 if d_ab <= 35.0 else (10.0 + (d_ab - 35.0) * 0.25 if d_ab <= 100.0 else 30.0 + (d_ab - 100.0) * 0.35))
                                    + (4.0 if d_bc <= 35.0 else (10.0 + (d_bc - 35.0) * 0.25 if d_bc <= 100.0 else 30.0 + (d_bc - 100.0) * 0.35)),
                                    1,
                                ),
                                "payback_years": round(
                                    (
                                        (4.0 if d_ab <= 35.0 else (10.0 + (d_ab - 35.0) * 0.25 if d_ab <= 100.0 else 30.0 + (d_ab - 100.0) * 0.35))
                                        + (4.0 if d_bc <= 35.0 else (10.0 + (d_bc - 35.0) * 0.25 if d_bc <= 100.0 else 30.0 + (d_bc - 100.0) * 0.35))
                                    ) * 1000.0 / (dom_vt12_kwh * 2.1),
                                    1,
                                ) if dom_vt12_kwh > 0 else None,
                            })
            # Prefer strictly feasible Domino plans; filter out severe (>15%) voltage-drop infeasibility when feasible ones exist
            feasible_dom = [d for d in domino_plans if d["vdrop_ok"] and d["line_ok"]]
            if feasible_dom:
                domino_plans = feasible_dom
            else:
                domino_plans = [
                    d for d in domino_plans
                    if max(d["a_vdrop_after_pct"], d["b_vdrop_after_pct"], d["c_vdrop_after_pct"]) <= 15.0
                ]
            domino_plans.sort(key=lambda x: (
                0 if x["a_after_pct"] <= limit_pct + 0.05 else 1,
                0 if (x["vdrop_ok"] and x["line_ok"]) else 1,
                0 if x["both_close_tie"] else 1,
                -float(x["domino_vt12_kwh_year"]),
                x["total_tie_m"],
                max(x["a_after_pct"], x["b_after_pct"], x["c_after_pct"]),
            ))
            domino_plans = domino_plans[:8]
        except Exception:
            pass
        finally:
            conn_dom.close()

    conductor_upgrade_hint: Optional[Dict[str, Any]] = None

    # Warehouse MBA upgrade, New substation (Load Centroid + Split BFS) & Conductor upgrade hints
    if is_cluster_saturated or needs_infra_upgrade:
        dp0_old, dpk_old, _ = _mba_lookup_spec(sdm_a)
        cu_old_a = dpk_old * ((s_a / sdm_a) ** 2) if sdm_a > 0 else 0.0
        if is_actually_over:
            conn_wh = get_conn()
            try:
                wh_rows = conn_wh.execute(
                    "SELECT sdm, phase_type, qty, note FROM warehouse_spare_mba WHERE qty > 0 AND sdm > ? ORDER BY sdm ASC",
                    (sdm_a,),
                ).fetchall()
                warehouse_mba_suggestions = [dict(r) for r in wh_rows]
            except Exception:
                pass
            finally:
                conn_wh.close()
            if not warehouse_mba_suggestions:
                std_sizes = [100, 160, 250, 320, 400, 560, 630, 800, 1000]
                next_sz = next((sz for sz in std_sizes if sz > sdm_a and (s_a / sz * 100.0) <= 80.0), None)
                if next_sz:
                    warehouse_mba_suggestions = [{"sdm": next_sz, "phase_type": "3P", "qty": 0, "note": "Đề xuất công suất chuẩn (chưa có sẵn trong kho dự phòng)"}]

            for wh_item in warehouse_mba_suggestions:
                sz_new = float(wh_item.get("sdm") or 0.0)
                if sz_new <= 0:
                    continue
                dp0_new, dpk_new, _ = _mba_lookup_spec(sz_new)
                cu_new_a = dpk_new * ((s_a / sz_new) ** 2)
                peak_saved_mba = round((dp0_old + cu_old_a) - (dp0_new + cu_new_a), 3)
                annual_saved_mba = round((dp0_old - dp0_new) * 8760.0 + _calc_vt12_annual_kwh(cu_old_a - cu_new_a, vt12_ratios), 1)
                capex_mba = 35.0 if int(wh_item.get("qty") or 0) > 0 else round(180.0 + max(0.0, sz_new - 250.0) * 0.4, 1)
                payback_mba = round(capex_mba * 1000.0 / (annual_saved_mba * 2.1), 1) if annual_saved_mba > 0 else None
                wh_item.update({
                    "before_pct": round(cur_pct_a, 1),
                    "after_pct": round(s_a / sz_new * 100.0, 1),
                    "fe_before_kw": round(dp0_old, 3),
                    "fe_after_kw": round(dp0_new, 3),
                    "cu_before_kw": round(cu_old_a, 3),
                    "cu_after_kw": round(cu_new_a, 3),
                    "peak_saved_kw": peak_saved_mba,
                    "annual_saved_kwh": annual_saved_mba,
                    "capex_mil": capex_mba,
                    "payback_years": payback_mba,
                })

        bfs_ctx_a = (tree.get("_bfs_ctx") or {}) if tree else {}
        pmap_a_inf = (tree.get("pole_map") or {}) if tree else {}
        grid_bef_a = float(tree.get("total_loss_before_kw") or 0.0) if tree else 0.0

        if tree and vdrop_bef_a > 8.0:
            deep_poles = [
                p for p in (tree.get("poles_detail") or [])
                if float(p.get("vdrop_pct") or 0.0) > 6.0
                and float(p.get("subtree_kva") or 0.0) >= 15.0
                and p.get("lat") and p.get("lon")
            ]
            if deep_poles:
                # Weighted Load Centroid (Tâm phụ tải): (lat_c, lon_c) = sum(S_i * pos_i) / sum(S_i)
                w_tot = sum(max(0.5, float(p.get("own_kva") or p.get("subtree_kva") or 1.0)) for p in deep_poles)
                lat_c = sum(max(0.5, float(p.get("own_kva") or p.get("subtree_kva") or 1.0)) * float(p["lat"]) for p in deep_poles) / w_tot
                lon_c = sum(max(0.5, float(p.get("own_kva") or p.get("subtree_kva") or 1.0)) * float(p["lon"]) for p in deep_poles) / w_tot
                major_deep = [p for p in deep_poles if float(p.get("subtree_kva") or 0.0) >= max(25.0, s_a * 0.15)]
                cand_deep = major_deep if major_deep else deep_poles
                top_p = min(cand_deep, key=lambda x: haversine_km(lat_c, lon_c, float(x["lat"]), float(x["lon"])))
                anchor_pole = top_p["so_cot"]
                sub_new_kva = float(top_p.get("subtree_kva") or 0.0)
                new_sdm = next((sz for sz in [50, 75, 100, 160, 250, 320, 400] if (sub_new_kva / sz * 100.0) <= 75.0), 160)
                capex_nsh = 350.0 if new_sdm <= 100 else (450.0 if new_sdm <= 250 else 550.0)
                new_substation_hint = {
                    "anchor_pole": anchor_pole,
                    "cut_pole": anchor_pole,
                    "feeder": top_p["feeder"],
                    "subtree_kva": round(sub_new_kva, 2),
                    "vdrop_pct": top_p["vdrop_pct"],
                    "lat": top_p.get("lat"),
                    "lon": top_p.get("lon"),
                    "centroid_lat": round(lat_c, 6),
                    "centroid_lon": round(lon_c, 6),
                    "recommended_sdm": new_sdm,
                    "new_pct": round(sub_new_kva / new_sdm * 100.0, 1),
                    "capex_mil": capex_nsh,
                    "payback_years": None,
                }
                if bfs_ctx_a:
                    try:
                        parent_map_a: Dict[str, str] = {}
                        for _par_n, _kids_n in (bfs_ctx_a.get("children") or {}).items():
                            for _kn in (_kids_n or []):
                                parent_map_a[_kn] = _par_n
                        cand_cuts: List[str] = [anchor_pole]
                        _cur_up = parent_map_a.get(anchor_pole, "")
                        for _ in range(3):
                            if not _cur_up or _cur_up not in pmap_a_inf or _cur_up not in parent_map_a:
                                break
                            cand_cuts.append(_cur_up)
                            _cur_up = parent_map_a.get(_cur_up, "")

                        skm_orig = bfs_ctx_a["span_km_map"]
                        ssp_orig = bfs_ctx_a.get("span_spec_map") or {}
                        best_split: Optional[Tuple[float, Dict[str, Any]]] = None
                        for cut_p in cand_cuts:
                            ds_cut = set(tree["pole_subtree_list"].get(cut_p, [cut_p]))
                            sub_cut_kva = sum(float((bfs_ctx_a["own_kva"] or {}).get(n, 0.0)) for n in ds_cut)
                            cand_sdm = next((sz for sz in [50, 75, 100, 160, 250, 320, 400] if (sub_cut_kva / sz * 100.0) <= 75.0), None)
                            if cand_sdm is None:
                                if cut_p != anchor_pole:
                                    continue
                                cand_sdm = 400
                            if cut_p != anchor_pole and sub_cut_kva > cand_sdm * 0.85:
                                continue

                            s_a_rem = max(0.0, s_a - sub_cut_kva)
                            bfs_a_sp = _run_radial_bfs(
                                pmap_a_inf, bfs_ctx_a["children"], bfs_ctx_a["orders"], bfs_ctx_a["own_kva"],
                                bfs_ctx_a["own_c3"], skm_orig, spec, cosfi=cosphi_a,
                                excluded_nodes=ds_cut, shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                                span_spec_map=ssp_orig, k_kcb=k_kcb_a,
                                v_root_pu=_calc_mba_vroot_pu(s_a_rem, sdm_a, cosphi_a),
                            )

                            # Build undirected adjacency inside ds_cut to feed bidirectionally from anchor_pole
                            adj_cut: Dict[str, List[str]] = {}
                            edge_skm: Dict[Tuple[str, str], float] = {}
                            edge_ssp: Dict[Tuple[str, str], Any] = {}
                            for _u in ds_cut:
                                for _v in (bfs_ctx_a["children"].get(_u) or []):
                                    if _v in ds_cut:
                                        adj_cut.setdefault(_u, []).append(_v)
                                        adj_cut.setdefault(_v, []).append(_u)
                                        _l = float(skm_orig.get(_v, 0.04))
                                        _s = ssp_orig.get(_v, spec)
                                        edge_skm[(_u, _v)] = _l
                                        edge_skm[(_v, _u)] = _l
                                        edge_ssp[(_u, _v)] = _s
                                        edge_ssp[(_v, _u)] = _s

                            ch_new: Dict[str, List[str]] = {}
                            ord_nodes: List[Tuple[str, str, int]] = [(anchor_pole, "", 0)]
                            q_new: List[Tuple[str, int]] = [(anchor_pole, 0)]
                            seen_new: Set[str] = {anchor_pole}
                            skm_new = dict(skm_orig)
                            ssp_new = dict(ssp_orig)
                            skm_new[anchor_pole] = 0.005  # 5m drop from new MBA pole
                            while q_new:
                                cur_n, dpt_n = q_new.pop(0)
                                kids = [k for k in (adj_cut.get(cur_n) or []) if k not in seen_new]
                                ch_new[cur_n] = kids
                                for k in kids:
                                    seen_new.add(k)
                                    skm_new[k] = edge_skm.get((cur_n, k), 0.04)
                                    ssp_new[k] = edge_ssp.get((cur_n, k), spec)
                                    ord_nodes.append((k, cur_n, dpt_n + 1))
                                    q_new.append((k, dpt_n + 1))

                            ord_new: Dict[str, List[Tuple[str, str, int]]] = {str(top_p.get("feeder") or "A"): ord_nodes}
                            bfs_new_st = _run_radial_bfs(
                                pmap_a_inf, ch_new, ord_new, bfs_ctx_a["own_kva"],
                                bfs_ctx_a["own_c3"], skm_new, spec, cosfi=cosphi_a,
                                shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                                span_spec_map=ssp_new, k_kcb=k_kcb_a,
                                v_root_pu=_calc_mba_vroot_pu(sub_cut_kva, cand_sdm, cosphi_a),
                            )
                            vd_a_sp = float(bfs_a_sp.get("max_vdrop_pct") or 0.0)
                            vd_n_sp = float(bfs_new_st.get("max_vdrop_pct") or 0.0)
                            worst_vd_sp = max(vd_a_sp, vd_n_sp)

                            # Identify which remaining feeder on station A still exceeds 5%
                            p_fd_map_a = tree.get("pole_feeder") or {}
                            res_fd_vd: Dict[str, float] = {}
                            for _pn, _pvd in (bfs_a_sp.get("vdrop_by_pole") or {}).items():
                                _pfd = str(p_fd_map_a.get(_pn) or (pmap_a_inf.get(_pn) or {}).get("feeder") or "")
                                if _pfd and _pfd != "TBA_TU" and float(_pvd) > res_fd_vd.get(_pfd, 0.0):
                                    res_fd_vd[_pfd] = round(float(_pvd), 2)
                            res_over_5 = [(k, v) for k, v in sorted(res_fd_vd.items(), key=lambda x: -x[1]) if v > 5.0]
                            res_warn = (
                                f"Lộ {res_over_5[0][0]} của trạm cũ vẫn còn ΔU={res_over_5[0][1]}% (>5%) sau tách nhánh."
                                if res_over_5 else ""
                            )
                            hybrid_a_vdrop_pct = None
                            hybrid_addon_spans = 0
                            hybrid_addon_capex = 0.0
                            if res_over_5:
                                res_fd_name = res_over_5[0][0]
                                ssp_a_hyb = dict(ssp_orig)
                                spec_95_hyb = CONDUCTOR_SPECS.get("ABC95", spec)
                                spec_95x2_hyb = CONDUCTOR_SPECS.get("ABC95_95", spec_95_hyb)
                                hyb_cands = []
                                for _eh in (tree.get("edges") or []):
                                    if _eh.get("is_tie") or str(_eh.get("feeder") or "") != res_fd_name:
                                        continue
                                    _tn = _eh.get("to")
                                    if not _tn or _tn in ds_cut:
                                        continue
                                    _ia = float(_eh.get("i_amp") or 0.0)
                                    _lm = float(_eh.get("length_m") or 20.0)
                                    _wt = str(_eh.get("wire_type") or "ABC70")
                                    _sp_to = spec_95x2_hyb if _wt in ("ABC95", "ABC95_50", "ABC95_70", "CV-95") else spec_95_hyb
                                    if _wt != "ABC95_95" and _ia >= 20.0:
                                        hyb_cands.append((_ia, _tn, _lm, _sp_to, _sp_to is spec_95x2_hyb))
                                hyb_cands.sort(key=lambda x: -x[0])
                                _hyb_len = 0.0
                                for _, _tn, _lm, _sp_to, _is2x in hyb_cands[:6]:
                                    ssp_a_hyb[_tn] = _sp_to
                                    hybrid_addon_spans += 1
                                    hybrid_addon_capex += _lm * (0.35 if _is2x else 0.28)
                                if hybrid_addon_spans > 0:
                                    bfs_a_hyb = _run_radial_bfs(
                                        pmap_a_inf, bfs_ctx_a["children"], bfs_ctx_a["orders"], bfs_ctx_a["own_kva"],
                                        bfs_ctx_a["own_c3"], skm_orig, spec, cosfi=cosphi_a,
                                        excluded_nodes=ds_cut, shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                                        span_spec_map=ssp_a_hyb, k_kcb=k_kcb_a,
                                        v_root_pu=_calc_mba_vroot_pu(s_a_rem, sdm_a, cosphi_a),
                                    )
                                    hybrid_a_vdrop_pct = round(float(bfs_a_hyb.get("max_vdrop_pct") or 0.0), 2)

                            # If new TBA still has vdrop > 5.0%, test upgrading up to 3 head spans (< ABC95) to ABC95
                            new_vd_wire_aft = None
                            wire_addon_len = 0.0
                            wire_addon_spans = 0
                            if vd_n_sp > 5.0:
                                spec_95_n = CONDUCTOR_SPECS.get("ABC95", spec)
                                ssp_n_up = dict(ssp_new)
                                r95_n = float(spec_95_n.get("r_ohm_per_km") or 0.32)
                                for _nd, _par, _dpt in ord_nodes:
                                    if _dpt <= 0 or _dpt > 3 or wire_addon_spans >= 3:
                                        continue
                                    _cur_sp = ssp_n_up.get(_nd, spec)
                                    if float(_cur_sp.get("r_ohm_per_km") or 0.443) > r95_n + 0.02:
                                        ssp_n_up[_nd] = spec_95_n
                                        wire_addon_spans += 1
                                        wire_addon_len += float(skm_new.get(_nd, 0.04)) * 1000.0
                                if wire_addon_spans > 0:
                                    bfs_n_up = _run_radial_bfs(
                                        pmap_a_inf, ch_new, ord_new, bfs_ctx_a["own_kva"],
                                        bfs_ctx_a["own_c3"], skm_new, spec, cosfi=cosphi_a,
                                        shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                                        span_spec_map=ssp_n_up, k_kcb=k_kcb_a,
                                        v_root_pu=_calc_mba_vroot_pu(sub_cut_kva, cand_sdm, cosphi_a),
                                    )
                                    new_vd_wire_aft = round(float(bfs_n_up.get("max_vdrop_pct") or 0.0), 2)

                            dp0_n, dpk_n, _ = _mba_lookup_spec(cand_sdm)
                            cu_a_sp = dpk_old * ((s_a_rem / sdm_a) ** 2) if sdm_a > 0 else 0.0
                            cu_n_sp = dpk_n * ((sub_cut_kva / cand_sdm) ** 2)
                            tot_bef_sp = grid_bef_a + dp0_old + cu_old_a
                            tot_aft_sp = float(bfs_a_sp["total_loss_kw"]) + dp0_old + cu_a_sp + float(bfs_new_st["total_loss_kw"]) + dp0_n + cu_n_sp
                            pk_sav_sp = round(tot_bef_sp - tot_aft_sp, 3)
                            ann_sav_sp = round(_calc_vt12_annual_kwh((grid_bef_a + cu_old_a) - (float(bfs_a_sp["total_loss_kw"]) + cu_a_sp + float(bfs_new_st["total_loss_kw"]) + cu_n_sp), vt12_ratios) - dp0_n * 8760.0, 1)
                            capex_cand = 350.0 if cand_sdm <= 100 else (450.0 if cand_sdm <= 250 else 550.0)
                            payback_cand = round(capex_cand * 1000.0 / (ann_sav_sp * 2.1), 1) if ann_sav_sp > 0 else None
                            cand_info = {
                                "cut_pole": cut_p,
                                "subtree_kva": round(sub_cut_kva, 2),
                                "recommended_sdm": cand_sdm,
                                "new_pct": round(sub_cut_kva / cand_sdm * 100.0, 1),
                                "a_before_pct": round(cur_pct_a, 1),
                                "a_after_pct": round(s_a_rem / sdm_a * 100.0, 1) if sdm_a > 0 else 0.0,
                                "a_vdrop_before_pct": round(vdrop_bef_a, 2),
                                "a_vdrop_after_pct": round(vd_a_sp, 2),
                                "new_vdrop_pct": round(vd_n_sp, 2),
                                "new_vdrop_after_wire_pct": new_vd_wire_aft,
                                "wire_addon_spans": wire_addon_spans,
                                "wire_addon_capex_mil": round(wire_addon_len * 0.28, 1) if wire_addon_spans else 0.0,
                                "residual_feeder_warning": res_warn,
                                "hybrid_a_vdrop_pct": hybrid_a_vdrop_pct,
                                "hybrid_addon_spans": hybrid_addon_spans,
                                "hybrid_addon_capex_mil": round(hybrid_addon_capex, 1),
                                "grid_loss_before_kw": round(grid_bef_a, 3),
                                "grid_loss_after_kw": round(float(bfs_a_sp["total_loss_kw"]) + float(bfs_new_st["total_loss_kw"]), 3),
                                "peak_saved_kw": pk_sav_sp,
                                "annual_saved_kwh": ann_sav_sp,
                                "capex_mil": capex_cand,
                                "payback_years": payback_cand,
                            }
                            if best_split is None or worst_vd_sp < best_split[0] - 0.05:
                                best_split = (worst_vd_sp, cand_info)
                        if best_split is not None:
                            new_substation_hint.update(best_split[1])
                    except Exception:
                        pass

        # Conductor upgrade hint: Greedy Marginal Cost-Benefit Optimizer on bottleneck spans
        if tree and bfs_ctx_a and vdrop_bef_a > 6.0:
            try:
                target_feeders = sorted({
                    str(p.get("feeder"))
                    for p in (tree.get("poles_detail") or [])
                    if p.get("feeder") and p.get("feeder") != "TBA_TU" and float(p.get("vdrop_pct") or 0.0) > 5.0
                })
                if not target_feeders and new_substation_hint and new_substation_hint.get("feeder"):
                    target_feeders = [str(new_substation_hint["feeder"])]
                if target_feeders:
                    spec_95 = CONDUCTOR_SPECS.get("ABC95", spec)
                    spec_95x2 = CONDUCTOR_SPECS.get("ABC95_95", spec_95)
                    r95 = float(spec_95.get("r_ohm_per_km") or 0.32)
                    r95x2 = float(spec_95x2.get("r_ohm_per_km") or 0.16)
                    pole_meta = {p["so_cot"]: p for p in (tree.get("poles_detail") or []) if p.get("so_cot")}

                    # Rank bottleneck spans by marginal loss & vdrop benefit per million VND
                    cands_95: List[Tuple[float, Dict[str, Any]]] = []
                    cands_2x: List[Tuple[float, Dict[str, Any]]] = []
                    for e_it in (tree.get("edges") or []):
                        if e_it.get("is_tie") or str(e_it.get("feeder") or "") not in target_feeders:
                            continue
                        to_node = e_it.get("to")
                        if not to_node:
                            continue
                        len_m = max(1.0, float(e_it.get("length_m") or 20.0))
                        i_amp = float(e_it.get("i_amp") or 0.0)
                        if i_amp < 5.0:
                            continue
                        wt_cur = str(e_it.get("wire_type") or "ABC70")
                        cur_sp = (bfs_ctx_a.get("span_spec_map") or {}).get(to_node) or CONDUCTOR_SPECS.get(wt_cur, spec)
                        r_cur = float(cur_sp.get("r_ohm_per_km") or 0.443)
                        pm_to = pole_meta.get(to_node) or {}
                        depth_to = int(pm_to.get("depth") or 99)
                        if wt_cur not in ("ABC95", "ABC95_50", "ABC95_70", "ABC95_95", "CV-95") and r_cur > r95 + 0.02:
                            score_95 = (i_amp * i_amp * (r_cur - r95)) / 0.28
                            cands_95.append((score_95, {
                                "from": e_it.get("from"),
                                "to": to_node,
                                "feeder": e_it.get("feeder"),
                                "len_m": len_m,
                                "from_wire": wt_cur,
                                "to_wire": "ABC95",
                                "spec": spec_95,
                                "i_amp": round(i_amp, 1),
                            }))
                        if wt_cur != "ABC95_95" and (depth_to <= 4 or i_amp >= 70.0):
                            r_base = r95 if r_cur > r95 + 0.02 else r_cur
                            if r_base > r95x2 + 0.02:
                                score_2x = (i_amp * i_amp * (r_base - r95x2)) / 0.35
                                cands_2x.append((score_2x, {
                                    "from": e_it.get("from"),
                                    "to": to_node,
                                    "feeder": e_it.get("feeder"),
                                    "len_m": len_m,
                                    "from_wire": wt_cur,
                                    "to_wire": "ABC95_95",
                                    "spec": spec_95x2,
                                    "i_amp": round(i_amp, 1),
                                }))
                    cands_95.sort(key=lambda x: -x[0])
                    cands_2x.sort(key=lambda x: -x[0])

                    ssp_up = dict(bfs_ctx_a.get("span_spec_map") or {})
                    chosen_map: Dict[str, Dict[str, Any]] = {}
                    vd_cur = round(vdrop_bef_a, 2)
                    bfs_cur = None

                    def _excess_sq(bfs_res: Dict[str, Any]) -> float:
                        return sum(max(0.0, float(v) - 5.0) ** 2 for v in (bfs_res.get("vdrop_by_pole") or {}).values())

                    pen_cur = sum(
                        max(0.0, float(p.get("vdrop_pct") or 0.0) - 5.0) ** 2
                        for p in (tree.get("poles_detail") or [])
                    )

                    # Phase 1: Greedy add top ABC95 bottleneck spans using multi-feeder excess-squared penalty
                    batch_sz = max(1, min(3, len(cands_95) // 4 or 1))
                    idx = 0
                    while idx < len(cands_95) and vd_cur > 5.0:
                        batch = [c[1] for c in cands_95[idx: idx + batch_sz]]
                        idx += batch_sz
                        for sp_c in batch:
                            ssp_up[sp_c["to"]] = sp_c["spec"]
                        bfs_try = _run_radial_bfs(
                            pmap_a_inf, bfs_ctx_a["children"], bfs_ctx_a["orders"], bfs_ctx_a["own_kva"],
                            bfs_ctx_a["own_c3"], bfs_ctx_a["span_km_map"], spec, cosfi=cosphi_a,
                            shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                            span_spec_map=ssp_up, k_kcb=k_kcb_a,
                            v_root_pu=_calc_mba_vroot_pu(s_a, sdm_a, cosphi_a),
                        )
                        pen_try = _excess_sq(bfs_try)
                        if pen_cur - pen_try < 0.8:
                            # Revert marginal batch with negligible system-wide voltage relief
                            for sp_c in batch:
                                orig_sp = (bfs_ctx_a.get("span_spec_map") or {}).get(sp_c["to"])
                                if orig_sp is not None:
                                    ssp_up[sp_c["to"]] = orig_sp
                                else:
                                    ssp_up.pop(sp_c["to"], None)
                            continue
                        for sp_c in batch:
                            chosen_map[sp_c["to"]] = sp_c
                        pen_cur = pen_try
                        vd_cur = round(float(bfs_try.get("max_vdrop_pct") or 0.0), 2)
                        bfs_cur = bfs_try

                    # Phase 2: If still > 5.0%, greedily upgrade top trunk spans to 2-circuit ABC95_95
                    if vd_cur > 5.0 and cands_2x:
                        for _, sp_c in cands_2x[:12]:
                            if vd_cur <= 5.0:
                                break
                            prev_sp = ssp_up.get(sp_c["to"])
                            ssp_up[sp_c["to"]] = sp_c["spec"]
                            bfs_try2 = _run_radial_bfs(
                                pmap_a_inf, bfs_ctx_a["children"], bfs_ctx_a["orders"], bfs_ctx_a["own_kva"],
                                bfs_ctx_a["own_c3"], bfs_ctx_a["span_km_map"], spec, cosfi=cosphi_a,
                                shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
                                span_spec_map=ssp_up, k_kcb=k_kcb_a,
                                v_root_pu=_calc_mba_vroot_pu(s_a, sdm_a, cosphi_a),
                            )
                            pen_try2 = _excess_sq(bfs_try2)
                            if pen_cur - pen_try2 >= 0.8:
                                chosen_map[sp_c["to"]] = sp_c
                                pen_cur = pen_try2
                                vd_cur = round(float(bfs_try2.get("max_vdrop_pct") or 0.0), 2)
                                bfs_cur = bfs_try2
                            else:
                                if prev_sp is not None:
                                    ssp_up[sp_c["to"]] = prev_sp
                                else:
                                    ssp_up.pop(sp_c["to"], None)

                    if chosen_map and bfs_cur is not None:
                        chosen_list = list(chosen_map.values())
                        up_len_m = sum(c["len_m"] for c in chosen_list)
                        up_from_wires = sorted({c["from_wire"] for c in chosen_list})
                        used_2x = any(c["to_wire"] == "ABC95_95" for c in chosen_list)
                        used_1x = any(c["to_wire"] == "ABC95" for c in chosen_list)
                        to_wire_label = "ABC95 + ABC95_95" if (used_1x and used_2x) else ("ABC95_95" if used_2x else "ABC95")
                        loss_up_sav = round(grid_bef_a - float(bfs_cur["total_loss_kw"]), 3)
                        ann_up_sav = round(_calc_vt12_annual_kwh(loss_up_sav, vt12_ratios), 1)
                        capex_cond = round(sum(c["len_m"] * (0.35 if c["to_wire"] == "ABC95_95" else 0.28) for c in chosen_list), 1)
                        payback_cond = round(capex_cond * 1000.0 / (ann_up_sav * 2.1), 1) if ann_up_sav > 0 else None
                        if vd_cur < vdrop_bef_a - 0.2 or loss_up_sav > 0.1:
                            conductor_upgrade_hint = {
                                "feeder": ", ".join(target_feeders),
                                "feeders": target_feeders,
                                "spans_count": len(chosen_list),
                                "total_length_m": round(up_len_m, 0),
                                "from_wires": up_from_wires,
                                "to_wire": to_wire_label,
                                "vdrop_before_pct": round(vdrop_bef_a, 2),
                                "vdrop_after_pct": vd_cur,
                                "cannot_reach_5pct": bool(vd_cur > 5.0),
                                "loss_saved_kw": loss_up_sav,
                                "annual_saved_kwh": ann_up_sav,
                                "capex_mil": capex_cond,
                                "payback_years": payback_cond,
                                "top_spans": [
                                    f"{c['from']}→{c['to']} ({c['from_wire']}→{c['to_wire']}, {round(c['len_m'])}m, {c['i_amp']}A)"
                                    for c in sorted(chosen_list, key=lambda x: -x["i_amp"])[:5]
                                ],
                                "spans": [
                                    {
                                        "from": c["from"],
                                        "to": c["to"],
                                        "from_wire": c["from_wire"],
                                        "to_wire": c["to_wire"],
                                        "len_m": round(c["len_m"]),
                                        "i_amp": c["i_amp"],
                                    }
                                    for c in chosen_list
                                ],
                            }
            except Exception:
                pass

    # Build engineering Decision Matrix & 1-day spike advisory
    decision_matrix: List[Dict[str, Any]] = []
    if is_cluster_saturated or needs_infra_upgrade:
        if domino_plans:
            dm0 = domino_plans[0]
            dm_vd = max(float(dm0.get("a_vdrop_after_pct") or 0), float(dm0.get("b_vdrop_after_pct") or 0), float(dm0.get("c_vdrop_after_pct") or 0))
            decision_matrix.append({
                "key": "domino",
                "name": f"Domino B→C→A→B ({dm0['relay_b_name']} / {dm0['target_c_name']})",
                "solves_overload": bool(dm0["a_after_pct"] <= limit_pct + 0.05),
                "solves_vdrop_10": bool(dm_vd <= 10.0),
                "solves_vdrop_5": bool(dm_vd <= 5.0),
                "a_after_pct": dm0["a_after_pct"],
                "vdrop_after_pct": round(dm_vd, 2),
                "annual_saved_kwh": dm0.get("domino_vt12_kwh_year"),
                "capex_mil": dm0.get("capex_mil"),
                "payback_years": dm0.get("payback_years"),
            })
        if warehouse_mba_suggestions:
            w0 = warehouse_mba_suggestions[0]
            decision_matrix.append({
                "key": "mba",
                "name": f"Nâng MBA lên {w0['sdm']} kVA",
                "solves_overload": bool((w0.get("after_pct") or 999) <= limit_pct + 0.05),
                "solves_vdrop_10": bool(vdrop_bef_a <= 10.0),
                "solves_vdrop_5": bool(vdrop_bef_a <= 5.0),
                "a_after_pct": w0.get("after_pct"),
                "vdrop_after_pct": round(vdrop_bef_a, 2),
                "annual_saved_kwh": w0.get("annual_saved_kwh"),
                "capex_mil": w0.get("capex_mil"),
                "payback_years": w0.get("payback_years"),
            })
        if conductor_upgrade_hint:
            cuh0 = conductor_upgrade_hint
            decision_matrix.append({
                "key": "conductor",
                "name": f"Thay dây nút cổ chai ({cuh0['spans_count']} khoảng, {int(cuh0['total_length_m'])}m)",
                "solves_overload": bool(cur_pct_a <= limit_pct + 0.05),
                "solves_vdrop_10": bool(cuh0["vdrop_after_pct"] <= 10.0),
                "solves_vdrop_5": bool(cuh0["vdrop_after_pct"] <= 5.0),
                "a_after_pct": round(cur_pct_a, 1),
                "vdrop_after_pct": cuh0["vdrop_after_pct"],
                "annual_saved_kwh": cuh0.get("annual_saved_kwh"),
                "capex_mil": cuh0.get("capex_mil"),
                "payback_years": cuh0.get("payback_years"),
            })
        if new_substation_hint and new_substation_hint.get("a_after_pct") is not None:
            n0 = new_substation_hint
            n_vd_max = max(float(n0.get("a_vdrop_after_pct") or 0), float(n0.get("new_vdrop_pct") or 0))
            decision_matrix.append({
                "key": "new_tba",
                "name": f"Cấy TBA {n0['recommended_sdm']} kVA tại {n0['anchor_pole']} (cắt {n0.get('cut_pole')})",
                "solves_overload": bool(n0["a_after_pct"] <= limit_pct + 0.05 and (n0.get("new_pct") or 0) <= limit_pct + 0.05),
                "solves_vdrop_10": bool(n_vd_max <= 10.0),
                "solves_vdrop_5": bool(n_vd_max <= 5.0),
                "a_after_pct": n0["a_after_pct"],
                "vdrop_after_pct": round(n_vd_max, 2),
                "annual_saved_kwh": n0.get("annual_saved_kwh"),
                "capex_mil": n0.get("capex_mil"),
                "payback_years": n0.get("payback_years"),
            })
        decision_matrix.sort(key=lambda x: (
            0 if (x["solves_overload"] and x["solves_vdrop_10"] and (vdrop_bef_a <= 8.0 or float(x.get("vdrop_after_pct") or 99) < vdrop_bef_a - 0.5)) else 1,
            0 if (x["solves_vdrop_5"] or (vdrop_bef_a > 8.0 and float(x.get("vdrop_after_pct") or 99) < vdrop_bef_a - 0.5)) else 1,
            0 if (x["solves_overload"] and x["solves_vdrop_10"]) else 1,
            float(x.get("capex_mil") or 9999.0),
        ))
        for _ri, _rm in enumerate(decision_matrix):
            _rm["rank"] = _ri + 1

    is_one_day_spike_a = bool(s_a_p95 > 1.0 and s_a > 1.8 * s_a_p95)
    typical_pct_a = round((s_a_p95 / sdm_a * 100.0), 1) if sdm_a > 0 else 0.0
    spike_advisory = ""
    if is_one_day_spike_a and (is_cluster_saturated or needs_infra_upgrade):
        spike_advisory = (
            f"Trạm chỉ quá tải đột biến 1 ngày ({round(cur_pct_a, 1)}% = {round(s_a, 1)} kVA), trong khi tải nền P95 chỉ {typical_pct_a}% ({round(s_a_p95, 1)} kVA). "
            f"KHÔNG khuyến nghị giải ngân đầu tư CAPEX lớn (200–450 tr đ) ngay; ưu tiên theo dõi thêm, cân pha hoặc chuyển lộ nội bộ."
        )

    saturation_reason = ""
    if is_cluster_saturated:
        if len(neighbors) == 0:
            saturation_reason = f"Không có TBA lân cận nào đủ dữ liệu cột TTHT trong bán kính 1.000m để tiếp nhận {round(over_limit_kva, 1)} kVA vượt ngưỡng {limit_pct}%."
        elif total_neighbor_headroom < over_limit_kva:
            saturation_reason = f"Tổng dung lượng còn dư của cụm lân cận ({total_neighbor_headroom} kVA) nhỏ hơn mức cần giảm tải ({round(over_limit_kva, 1)} kVA)."
        else:
            saturation_reason = f"Các trạm lân cận còn dư {total_neighbor_headroom} kVA nhưng không có nhánh cắt đơn/cụm nào đưa tải trạm nguồn về ≤ {limit_pct}% mà không làm tăng tổn thất / sụt áp."
        if not domino_plans:
            saturation_reason += f" Đã quét {domino_diag['b_scanned']} trạm đệm B và {domino_diag['c_with_poles']} trạm bậc 2 có cột TTHT ({domino_diag['c_missing_poles']} trạm bậc 2 chưa đồng bộ cột TTHT) nhưng không có cầu nối B → C ≤ 250m đạt ΔU ≤ 15% & không quá tải dây."
    elif needs_infra_upgrade:
        if not is_actually_over:
            saturation_reason = (
                f"MBA hiện mang tải bình thường ({round(cur_pct_a, 1)}% ≤ {limit_pct}%), nhưng đường dây hạ thế đang bị sụt áp sâu ΔU = {round(vdrop_bef_a, 2)}% (> 8.0%) — "
                f"cần xử lý nâng tiết diện dây nút cổ chai hoặc cấy TBA mới chống sụt áp dưới đây:"
            )
        else:
            relief_cnt = sum(
                1 for s in all_scenarios
                if float(s.get("a_after_pct") or 999.0) <= limit_pct + 0.05
                and float(s.get("max_b_after_pct") or 999.0) <= limit_pct + 0.05
            )
            saturation_reason = (
                f"Cụm lân cận KHÔNG thiếu dung lượng (còn dư {total_neighbor_headroom} kVA cho nhu cầu giảm {round(over_limit_kva, 1)} kVA về ≤ {limit_pct}%; có {relief_cnt} phương án san tải trực tiếp đạt ngưỡng ở bảng trên). "
                f"Tuy nhiên các phương án san tải trực tiếp đều bị sụt áp >10% hoặc tăng tổn thất — cân nhắc giải pháp nâng MBA / cấy TBA bổ sung dưới đây:"
            )

    cluster_saturation_fallback = {
        "is_saturated": is_cluster_saturated,
        "needs_infra_upgrade": needs_infra_upgrade,
        "total_neighbor_headroom_kva": total_neighbor_headroom,
        "saturation_reason": saturation_reason,
        "spike_advisory": spike_advisory,
        "domino_diag": domino_diag,
        "domino_plans": domino_plans,
        "warehouse_mba_suggestions": warehouse_mba_suggestions,
        "new_substation_hint": new_substation_hint,
        "conductor_upgrade_hint": conductor_upgrade_hint,
        "decision_matrix": decision_matrix,
    }

    # Data-integrity gate: require real TTHT poles and actual Doxa2 customer meter readings
    total_cust_dg = int(total_cust_count or 0)
    actual_doxa2_dg = int(doxa_actual_count or 0)
    missing_ttht_dg = not has_lv_topology
    tba_kwh_dg = float(energy_closure_a.get("tba_kwh") or 0.0)
    closure_pct_dg = float(energy_closure_a.get("closure_pct") or 0.0)
    missing_doxa2_dg = bool(has_lv_topology and (actual_doxa2_dg == 0 or (tba_kwh_dg > 0 and closure_pct_dg < 50.0)))
    dg_reasons: List[str] = []
    if missing_ttht_dg:
        dg_reasons.append("Chưa có sơ đồ cột hạ thế từ TTHT")
    if missing_doxa2_dg:
        if actual_doxa2_dg == 0:
            dg_reasons.append(f"Chưa có dữ liệu đo đếm Doxa2 thực tế cho {total_cust_dg} công tơ KH (0/{total_cust_dg})")
        else:
            dg_reasons.append(f"Dữ liệu đo đếm Doxa2 mới khép kín {closure_pct_dg}% (< 50%), chưa đủ tin cậy để kết luận")
    data_gate = {
        "is_ready": (not missing_ttht_dg) and (not missing_doxa2_dg),
        "missing_ttht": missing_ttht_dg,
        "missing_doxa2": missing_doxa2_dg,
        "actual_doxa2_count": actual_doxa2_dg,
        "total_cust_count": total_cust_dg,
        "closure_pct": closure_pct_dg,
        "reason": " • ".join(dg_reasons),
    }

    emergency_plan: Optional[Dict[str, Any]] = None
    if mode == "emergency_100":
        best_em_sc = all_scenarios[0] if all_scenarios and int(all_scenarios[0].get("priority_tier") or 4) <= 3 else None
        served_poles_set: Set[str] = set()
        served_kva_real = 0.0
        served_cust_real = 0
        if best_em_sc:
            for c_em in (best_em_sc.get("cuts") or []):
                for dp_em in (c_em.get("downstream_poles") or [c_em.get("so_cot")]):
                    if dp_em:
                        served_poles_set.add(dp_em)
            served_kva_real = round(float(best_em_sc.get("transfer_kva") or 0.0), 1)
            served_cust_real = int(best_em_sc.get("transfer_cust") or 0)

        unserved_poles_list: List[Dict[str, Any]] = []
        unserved_cust_real = 0
        unserved_3p_real = 0
        if tree and tree.get("_bfs_ctx"):
            pmap_em = tree["pole_map"]
            ctx_em = tree["_bfs_ctx"]
            pf_em = tree.get("pole_feeder") or {}
            for p_em, po_em in pmap_em.items():
                fd_em = (pf_em.get(p_em) or po_em.get("feeder") or "").strip()
                if fd_em == "TBA_TU" or p_em in served_poles_set:
                    continue
                pk_em = round(float((ctx_em.get("own_kva") or {}).get(p_em, 0.0)), 2)
                c_list_em = customers_by_pole.get(p_em) or []
                c_cnt_em = len(c_list_em)
                c3_cnt_em = int((ctx_em.get("own_c3") or {}).get(p_em, 0))
                prio_names = []
                for c_obj_e in c_list_em:
                    t_kh_u = str(c_obj_e.get("ten_kh") or c_obj_e.get("ten_khang") or "").upper()
                    g_d_u = str(c_obj_e.get("gia_dien") or "").upper()
                    if any(kw in t_kh_u for kw in ("UBND", "TRƯỜNG", "TRUONG", "Y TẾ", "Y TE", "BỆNH", "BENH", "BƠM", "BOM", "BTS", "VIỄN THÔNG", "CÔNG AN")) or "CQHC" in g_d_u or int(c_obj_e.get("so_pha") or 1) == 3:
                        prio_names.append(str(c_obj_e.get("ten_kh") or c_obj_e.get("ten_khang") or "3P/Ưu tiên"))
                unserved_cust_real += c_cnt_em
                unserved_3p_real += c3_cnt_em
                if pk_em > 0.0 or c_cnt_em > 0:
                    unserved_poles_list.append({
                        "so_cot": p_em,
                        "feeder": fd_em,
                        "kva": pk_em,
                        "cust_count": c_cnt_em,
                        "cust_3p": c3_cnt_em,
                        "is_priority": bool(prio_names or c3_cnt_em > 0),
                        "priority_note": ", ".join(prio_names[:2]),
                    })
            unserved_poles_list.sort(key=lambda x: (1 if x["is_priority"] else 0, -x["kva"], x["feeder"], x["so_cot"]))
        else:
            unserved_cust_real = max(0, int(total_cust_count or 0) - served_cust_real)

        if tree and tree.get("_bfs_ctx"):
            unserved_kva_real = round(sum(p["kva"] for p in unserved_poles_list), 1)
            denom_real = served_kva_real + unserved_kva_real
            restored_pct_real = round(min(100.0, (served_kva_real / denom_real * 100.0)), 1) if denom_real > 0 else 100.0
        else:
            unserved_kva_real = round(max(0.0, s_a - served_kva_real), 1)
            restored_pct_real = round(min(100.0, (served_kva_real / s_a * 100.0)), 1) if s_a > 0 else 100.0
        if best_em_sc:
            transferred_total = served_kva_real
            unserved_kva = unserved_kva_real
            restored_pct = restored_pct_real

        # Exact BFS on the remaining unserved portion of A when energized by temporary smaller MBA at busbar A
        residual_grid_loss_kw = 0.0
        residual_vdrop_pct = 0.0
        if unserved_kva_real > 0.5 and tree and tree.get("_bfs_ctx"):
            ctx_g = tree["_bfs_ctx"]
            bfs_unserved = _run_radial_bfs(
                tree["pole_map"],
                ctx_g["children"],
                ctx_g["orders"],
                ctx_g["own_kva"],
                ctx_g["own_c3"],
                ctx_g["span_km_map"],
                spec,
                cosfi=cosphi_a,
                excluded_nodes=served_poles_set,
                shared_poles_map=ctx_g.get("shared_poles_map"),
                span_spec_map=ctx_g.get("span_spec_map"),
                k_kcb=k_kcb_a,
                v_root_pu=1.0,
                is_single_phase_station=station_is_1p_a,
            )
            residual_grid_loss_kw = round(float(bfs_unserved.get("total_loss_kw") or 0.0), 3)
            residual_vdrop_pct = round(float(bfs_unserved.get("max_vdrop_pct") or 0.0), 2)

        residual_need_kva = unserved_kva_real + (residual_grid_loss_kw / max(cosphi_a, 0.7))
        priority_unserved_kva = round(sum(p["kva"] for p in unserved_poles_list if p.get("is_priority")), 1)
        priority_unserved_cust = sum(int(p.get("cust_count") or 0) for p in unserved_poles_list if p.get("is_priority"))

        # Temporary smaller replacement MBA sizing + unified Tab 7/8 warehouse & donor TBA evaluation
        from app.services.capacity_planner import _load_recent_sdm_changed_codes, _load_spare_mba

        conn_em = get_conn()
        try:
            try:
                spare_mba_rows = _load_spare_mba(conn_em)
            except Exception:
                spare_mba_rows = []
            try:
                recent_changed_30d = _load_recent_sdm_changed_codes(conn_em, days=30)
            except Exception:
                recent_changed_30d = set()
        finally:
            conn_em.close()

        phase_a = "1P" if station_is_1p_a else "3P"
        temp_mba_kva: Optional[int] = None
        if unserved_kva_real > 0.5:
            for sz_m in (10, 15, 25, 31.5, 50, 75, 100, 160, 180, 250, 320, 400, 500, 630):
                if 0.95 * sz_m >= residual_need_kva:
                    temp_mba_kva = sz_m
                    break

        tot_cust_kva_tmp = (served_kva_real + unserved_kva_real) if (tree and tree.get("_bfs_ctx")) else s_a
        p95_residual_kva = max(0.0, (tot_cust_kva_tmp * (s_a_p95 / s_a) if s_a > 0 else tot_cust_kva_tmp) - served_kva_real)

        def _sim_temp_mba_on_a(sdm_t: float) -> Dict[str, Any]:
            dp0_t, dpk_t, _ = _mba_lookup_spec(sdm_t)
            a_pct_m = round((residual_need_kva / sdm_t * 100.0), 1) if sdm_t > 0 else 999.0
            a_pct_p = round((p95_residual_kva / sdm_t * 100.0), 1) if sdm_t > 0 else 0.0
            mba_cu_t = round(dpk_t * ((residual_need_kva / sdm_t) ** 2), 3) if sdm_t > 0 else 0.0
            mba_vd_t = round((1.0 - _calc_mba_vroot_pu(residual_need_kva, sdm_t, cosphi_a)) * 100.0, 2)
            return {
                "a_after_kva_max": round(residual_need_kva, 1),
                "a_after_pct_max": a_pct_m,
                "a_after_kva_p95": round(p95_residual_kva, 1),
                "a_after_pct_p95": a_pct_p,
                "mba_loss_kw": round(dp0_t + mba_cu_t, 3),
                "grid_loss_kw": residual_grid_loss_kw,
                "total_loss_kw": round(dp0_t + mba_cu_t + residual_grid_loss_kw, 3),
                "total_vdrop_pct": round(residual_vdrop_pct + mba_vd_t, 2),
                "is_safe": a_pct_m <= 95.0,
            }

        spare_mba_candidates: List[Dict[str, Any]] = []
        if temp_mba_kva:
            for sp_r in spare_mba_rows:
                sdm_sp = float(sp_r.get("sdm") or 0.0)
                ph_sp = "1P" if "1P" in str(sp_r.get("phase_type") or "").upper() else "3P"
                if ph_sp != phase_a or sdm_sp < temp_mba_kva or sdm_sp > max(sdm_a, temp_mba_kva):
                    continue
                spare_mba_candidates.append({
                    "sdm": int(sdm_sp),
                    "phase_type": ph_sp,
                    "qty": int(sp_r.get("qty") or 0),
                    "note": sp_r.get("note") or "",
                    **_sim_temp_mba_on_a(sdm_sp),
                })
            spare_mba_candidates.sort(key=lambda x: x["sdm"])

        donor_mba_candidates: List[Dict[str, Any]] = []
        if temp_mba_kva:
            for st_d in all_active:
                dc = st_d["ma_diem_do"]
                if dc == code or dc in recent_changed_30d or committed_kva_map.get(dc, 0.0) > 0.5:
                    continue
                phase_d = "1P" if station_is_1p_map.get(dc, float(st_d.get("sdm") or 0.0) in (10.0, 15.0, 25.0, 31.5, 37.5)) else "3P"
                if phase_d != phase_a:
                    continue
                ts_d = (st_d.get("tai_san") or "").lower()
                dt_d = (st_d.get("doi_tuong") or "").lower()
                nm_d_raw = (st_d.get("ten_tba") or "").lower()
                gd = gis_map.get(dc) or {}
                if "khách" in ts_d or "chuyên" in ts_d or "khách" in dt_d or "chuyên" in dt_d or (gd.get("tram_type") or "").upper() == "SPRIVATE":
                    continue
                if any(k_tdc in nm_d_raw for k_tdc in ("tđc", "tái định cư", "kdc")):
                    continue
                sdm_d = float(st_d.get("sdm") or 0.0)
                if sdm_d < temp_mba_kva or sdm_d > max(sdm_a, temp_mba_kva):
                    continue
                s_d = float(peaks.get(dc, 0.0))
                pct_d = round((s_d / sdm_d * 100.0), 1) if sdm_d > 0 else 999.0
                if s_d > 0.0 and pct_d <= 35.0:
                    dist_d_km = round(haversine_km(lat_a, lon_a, gd["lat"], gd["lon"]), 1) if (lat_a and lon_a and gd.get("lat") and gd.get("lon")) else None
                    # Check if donor D can offload 100% of its own load to a nearby public TBA with REAL <=65m LV pole tie
                    d_offload_nb = None
                    d_poles_gps = pole_gps_by_station.get(dc) or []
                    if gd.get("lat") and gd.get("lon"):
                        best_d_nb = None
                        for st_dn in all_active:
                            dnc = st_dn["ma_diem_do"]
                            if dnc in (dc, code) or dnc in recent_changed_30d:
                                continue
                            ts_dn = (st_dn.get("tai_san") or "").lower()
                            dt_dn = (st_dn.get("doi_tuong") or "").lower()
                            gdn = gis_map.get(dnc) or {}
                            if "khách" in ts_dn or "chuyên" in ts_dn or "khách" in dt_dn or "chuyên" in dt_dn or (gdn.get("tram_type") or "").upper() == "SPRIVATE":
                                continue
                            if not (gdn.get("lat") and gdn.get("lon")):
                                continue
                            dist_dn_m = haversine_km(gd["lat"], gd["lon"], gdn["lat"], gdn["lon"]) * 1000.0
                            if dist_dn_m > 1000.0:
                                continue
                            dn_poles_gps = pole_gps_by_station.get(dnc) or []
                            if d_poles_gps and dn_poles_gps:
                                tie_gap_m = min(haversine_km(pa[0], pa[1], pb[0], pb[1]) * 1000.0 for pa in d_poles_gps for pb in dn_poles_gps)
                                if tie_gap_m > 65.0:
                                    continue
                                eff_d_m = round(tie_gap_m, 0)
                            else:
                                if dist_dn_m > 250.0:
                                    continue
                                eff_d_m = round(dist_dn_m, 0)
                            sdm_dn = float(st_dn.get("sdm") or 0.0)
                            s_dn = float(peaks.get(dnc, 0.0))
                            hr_dn = 0.90 * sdm_dn - s_dn - committed_kva_map.get(dnc, 0.0)
                            if hr_dn >= s_d:
                                after_dn_pct = round(((s_dn + s_d) / sdm_dn * 100.0), 1) if sdm_dn > 0 else 999.0
                                cand_dn = (eff_d_m, after_dn_pct, dnc, _format_tba_display_name(st_dn.get("ten_tba") or dnc, gdn), int(sdm_dn))
                                if best_d_nb is None or cand_dn[0] < best_d_nb[0]:
                                    best_d_nb = cand_dn
                        if best_d_nb:
                            d_offload_nb = {
                                "target_code": best_d_nb[2],
                                "target_name": best_d_nb[3],
                                "target_sdm": best_d_nb[4],
                                "distance_m": best_d_nb[0],
                                "after_pct": best_d_nb[1],
                            }
                    donor_mba_candidates.append({
                        "ma_diem_do": dc,
                        "ten_tba": _format_tba_display_name(st_d.get("ten_tba") or dc, gd),
                        "sdm": int(sdm_d),
                        "phase_type": phase_d,
                        "cur_kva": round(s_d, 1),
                        "cur_pct": pct_d,
                        "distance_km": dist_d_km,
                        "d_offload_neighbor": d_offload_nb,
                        **_sim_temp_mba_on_a(sdm_d),
                    })
            donor_mba_candidates.sort(key=lambda x: (0 if x["d_offload_neighbor"] else 1, x["sdm"], x["cur_pct"], x["distance_km"] if x["distance_km"] is not None else 999.0))
            donor_mba_candidates = donor_mba_candidates[:3]
        domino_rescue_list = [
            dp_i for dp_i in domino_plans
            if float(dp_i.get("freed_b_kva") or 0.0) >= max(5.0, min(unserved_kva_real, 25.0))
        ][:2]

        isolation_steps: List[str] = [
            f"Bước 1 (Cô lập hoàn toàn MBA hỏng): Cắt áp-tô-mát tổng 0.4kV và mở FCO/LBS 22kV phía nguồn TBA {st_a.get('ten_tba') or code} — đưa MBA A về trạng thái 0 kVA."
        ]
        if best_em_sc:
            cut_txt = "; ".join(
                f"mở lèo {c_x['so_cot']} (Lộ {c_x['feeder']}, {c_x['transfer_kva']} kVA) → đóng cầu nối {c_x.get('tie_pole_a') or c_x['so_cot']}↔{c_x.get('tie_pole_b') or c_x['target_name']} ({c_x['distance_m']}m)"
                for c_x in (best_em_sc.get("cuts") or [])
            )
            isolation_steps.append(
                f"Bước 2 (Cấp ngược tối đa qua lưới lân cận — cứu {restored_pct_real}% = {served_kva_real} kVA / {served_cust_real} KH): {cut_txt}."
            )
        else:
            isolation_steps.append(
                "Bước 2 (Không có cầu nối lân cận khả dụng): Mở toàn bộ ATM các lộ tại tủ PP TBA để chuẩn bị lắp MBA nhỏ tạm / hoán đổi máy."
            )
        if unserved_kva_real > 0.5:
            top_donor = donor_mba_candidates[0] if donor_mba_candidates else None
            if top_donor:
                off_txt = (
                    f" (san 100% {top_donor['cur_kva']} kVA của {top_donor['ten_tba']} sang {top_donor['d_offload_neighbor']['target_name']} cách {top_donor['d_offload_neighbor']['distance_m']} m)"
                    if top_donor.get("d_offload_neighbor") else f" (bổ sung máy nhỏ hơn thay thế tại {top_donor['ten_tba']})"
                )
                mba_txt = (
                    f"mượn/lắp tạm MBA {top_donor['sdm']} kVA từ {top_donor['ten_tba']}{off_txt} về lắp tại TBA {st_a.get('ten_tba') or code} "
                    f"→ mang tải {top_donor['a_after_pct_max']}% đỉnh MAX ({top_donor['a_after_pct_p95']}% P95), tổng ΔU = {top_donor['total_vdrop_pct']}%, tổn thất {top_donor['total_loss_kw']} kW"
                )
            elif temp_mba_kva:
                mba_txt = f"lắp tạm MBA nhỏ ≥ {temp_mba_kva} kVA (mượn/hoán đổi từ TBA non tải cùng Điện lực)"
            else:
                mba_txt = "điều chuyển MBA thay thế"
            isolation_steps.append(
                f"Bước 3 (Cấp đủ 100% cho {unserved_cust_real} KH còn lại = {unserved_kva_real} kVA, KHÔNG sa thải dân): "
                f"Giữ mở lèo các nhánh đã chuyển sang lân cận ở Bước 2, đồng thời {mba_txt}."
            )
        else:
            isolation_steps.append("Bước 3 (Hoàn tất 100%): Đã khôi phục 100% phụ tải qua TBA lân cận — không cần lắp MBA tạm.")

        # Diagnose bottleneck: neighbor kVA shortage vs tail-end wire/voltage-drop bottleneck (NO >65m temp cables)
        bottleneck_reason = ""
        express_trunk_tie_hint: Optional[Dict[str, Any]] = None
        if unserved_kva_real > 0.5:
            if total_neighbor_headroom >= s_a:
                bottleneck_reason = (
                    f"Cụm lân cận DƯ công suất (tổng dự phòng khẩn cấp {total_neighbor_headroom} kVA ≥ {round(s_a, 1)} kVA), "
                    f"NHƯNG bị nghẽn cổ chai dây nhánh cuối (ABC50 / ΔU > 10% hoặc quá dòng) khi đẩy ngược qua lèo hiện hữu ≤ 65 m — "
                    f"do đó chỉ cấp ngược được {restored_pct_real}% qua cầu nối sẵn có; phần {unserved_kva_real} kVA còn lại xử lý bằng lắp tạm MBA nhỏ ≥ {temp_mba_kva or int(sdm_a)} kVA."
                )
            else:
                bottleneck_reason = (
                    f"Tổng dự phòng khẩn cấp toàn cụm lân cận ({total_neighbor_headroom} kVA) NHỎ HƠN phụ tải trạm hỏng ({round(s_a, 1)} kVA) — "
                    f"để đảm bảo cấp đủ 100% KH (không sa thải), bắt buộc lắp tạm MBA nhỏ ≥ {temp_mba_kva or int(sdm_a)} kVA (mượn/hoán đổi từ TBA non tải) gánh phần {unserved_kva_real} kVA ({unserved_cust_real} KH) còn lại."
                )
        if best_em_sc and 10.0 < float(best_em_sc.get("max_vdrop_b_after_pct") or 0.0) <= 15.0:
            vd_em_val = float(best_em_sc["max_vdrop_b_after_pct"])
            isolation_steps.append(
                f"Lưu ý điện áp (ΔU = {vd_em_val}% > 10%): Cân nhắc nâng nấc phân áp TBA nhận lên +2.5% đến +5% trong thời gian cứu hộ khẩn cấp để giữ điện áp cuối nguồn ≥ 198V."
            )

        # 24-hour VT-12 emergency supply schedule (distinguishes off-peak 100% supply vs peak-only shedding)
        max_vt_r = max(vt12_ratios) if vt12_ratios else 1.0
        if max_vt_r <= 0.01:
            max_vt_r = 1.0
        tot_cust_kva_24h = (served_kva_real + unserved_kva_real) if (tree and tree.get("_bfs_ctx")) else s_a
        vt12_labels_24h = [
            ("21h–04h (Thấp điểm đêm)", 8),
            ("05h–06h (Sáng sớm)", 2),
            ("07h–10h (Cao điểm sáng)", 4),
            ("11h–12h (Trưa)", 2),
            ("13h–16h (Chiều)", 4),
            ("17h–20h (Cao điểm tối)", 4),
        ]
        vt12_24h_schedule: List[Dict[str, Any]] = []
        full_supply_hours = 0
        sum_b_cur_em = sum(
            float(sb.get("before_kva") or 0.0)
            for sb in ((best_em_sc or {}).get("station_breakdown") or [])
            if sb.get("role") == "target"
        )
        for (lbl_24, hrs_24), r_24 in zip(vt12_labels_24h, vt12_ratios):
            slot_ratio = float(r_24) / max_vt_r
            load_slot = round(tot_cust_kva_24h * slot_ratio, 1)
            nb_extra_hr = round(sum_b_cur_em * max(0.0, 1.0 - slot_ratio), 1)
            def_slot = round(max(0.0, load_slot - served_kva_real), 1)
            rest_slot = round(min(100.0, (served_kva_real / load_slot * 100.0)), 1) if load_slot > 0 else 100.0
            if def_slot <= 0.5:
                full_supply_hours += hrs_24
            vt12_24h_schedule.append({
                "slot": lbl_24,
                "hours": hrs_24,
                "load_kva": load_slot,
                "served_cap_kva": served_kva_real,
                "nb_extra_headroom_kva": nb_extra_hr,
                "deficit_kva": def_slot,
                "restored_pct": rest_slot,
                "is_full": def_slot <= 0.5,
            })
        p95_cust_kva = tot_cust_kva_24h * (s_a_p95 / s_a) if s_a > 0 else tot_cust_kva_24h
        p95_restored_pct = round(min(100.0, (served_kva_real / p95_cust_kva * 100.0)), 1) if p95_cust_kva > 0 else 100.0

        closure_pct_em = float(energy_closure_a.get("closure_pct") or 0.0)
        wire_conf_em = float(tree.get("wire_confidence_pct") or 0.0) if tree else 0.0
        accuracy_notes: List[str] = []
        if energy_closure_a.get("tba_kwh", 0) > 0:
            if energy_closure_a.get("is_reliable"):
                accuracy_notes.append(f"Đo đếm Doxa2 chuẩn ({closure_pct_em}% khép kín)")
            else:
                accuracy_notes.append(f"Cảnh báo khép kín Doxa2 lệch ({closure_pct_em}%) — tỷ trọng tải giữa các cột có sai số")
        else:
            accuracy_notes.append("Chưa có sản lượng TBA đầu nguồn 30 ngày")
        accuracy_notes.append(f"Độ tin cậy tiết diện dây: {wire_conf_em}%")
        if s_a_p95 > 1.0 and s_a > 1.8 * s_a_p95:
            accuracy_notes.append(f"Đỉnh MAX ({round(s_a, 1)} kVA) là đột biến 1 ngày; tải P95 thường ngày = {round(s_a_p95, 1)} kVA")

        emergency_plan = {
            "is_full_restoration": unserved_kva_real <= 0.5,
            "neighbor_emergency_limit_pct": round(eff_nb_limit_pct, 1),
            "served_kva": served_kva_real,
            "served_cust": served_cust_real,
            "served_poles": sorted(served_poles_set),
            "unserved_kva": unserved_kva_real,
            "unserved_cust": unserved_cust_real,
            "unserved_3p_cust": unserved_3p_real,
            "priority_unserved_kva": priority_unserved_kva,
            "priority_unserved_cust": priority_unserved_cust,
            "restored_pct": restored_pct_real,
            "p95_restored_pct": p95_restored_pct,
            "full_supply_hours": full_supply_hours,
            "vt12_24h_schedule": vt12_24h_schedule,
            "unserved_poles": unserved_poles_list[:60],
            "unserved_pole_count": len(unserved_poles_list),
            "residual_grid_loss_kw": residual_grid_loss_kw,
            "residual_vdrop_pct": residual_vdrop_pct,
            "temp_mba_kva": temp_mba_kva,
            "spare_mba_candidates": spare_mba_candidates,
            "donor_mba_candidates": donor_mba_candidates,
            "accuracy_audit": " • ".join(accuracy_notes),
            "bottleneck_reason": bottleneck_reason,
            "express_trunk_tie_hint": express_trunk_tie_hint,
            "domino_rescue_plans": domino_rescue_list,
            "isolation_steps": isolation_steps,
        }

    # Detect CMIS customers whose pole code does not exist in TTHT LV poles
    _topo_anomalies_out = list(tree.get("topology_anomalies", []) if tree else [])
    unmatched_customers_out: List[Dict[str, Any]] = []
    diag_items_out: List[Dict[str, Any]] = list(tree.get("diagnostic_items") or []) if tree else []
    if tree and customers_by_pole:
        _pole_keys_up = {str(sc_p).strip().upper() for sc_p in (tree.get("pole_map") or {})}
        _all_pole_names = sorted(_pole_keys_up)
        _unmatched_poles = sorted(k for k in customers_by_pole if k not in _pole_keys_up)
        if _unmatched_poles:
            _unmatched_cnt = sum(len(customers_by_pole[k]) for k in _unmatched_poles)
            _topo_anomalies_out.append({
                "code": "UNMATCHED_CUSTOMER_POLES",
                "severity": "warning",
                "title": f"Có {_unmatched_cnt} KH trên CMIS lệch tên cột TTHT ({', '.join(_unmatched_poles[:4])})",
                "detail": "Các mã cột này có trong danh sách khách hàng CMIS/Doxa2 nhưng chưa có cột tương ứng trên bản đồ TTHT nên chưa ghim đúng tọa độ cột.",
            })
            for uk in _unmatched_poles:
                for cu_u in customers_by_pole[uk]:
                    sugg_u = [pn for pn in _all_pole_names if uk and (uk.startswith(pn) or pn.startswith(uk[:2]))][:3]
                    unmatched_customers_out.append({
                        "ma_ddo": cu_u.get("ma_ddo") or "",
                        "ten_khang": cu_u.get("ten_khang") or "",
                        "so_cot_cmis": uk,
                        "so_pha": int(cu_u.get("so_pha") or 1),
                        "suggested_poles": sugg_u,
                    })
            diag_items_out.extend(build_unmatched_customer_diagnostics(unmatched_customers_out, tree.get("pole_map") or {}))

    return {
        "data_gate": data_gate,
        "station": {
            "ma_diem_do": code,
            "ten_tba": _format_tba_display_name(st_a.get("ten_tba") or code, gis_a),
            "xt": st_a.get("xt") or "",
            "sdm": sdm_a,
            "cur_kva": round(s_a, 1),
            "cur_pct": cur_pct_a,
            "typical_kva": round(s_a_p95, 1),
            "typical_pct": round((s_a_p95 / sdm_a * 100.0), 1) if sdm_a > 0 else 0.0,
            "is_one_day_spike": bool(s_a_p95 > 1.0 and s_a > 1.8 * s_a_p95),
            "is_single_phase": bool(station_is_1p_a),
            "lat": lat_a,
            "lon": lon_a,
        },
        "mode": mode,
        "radius_m": radius_m,
        "target_load_pct": limit_pct,
        "wire_type": wire_type,
        "branch_wire": branch_wire,
        "feeder_wires": feeder_wires or {},
        "has_lv_topology": has_lv_topology,
        "pole_count": len(poles),
        "poles_detail": tree["poles_detail"] if tree else [],
        "edges": tree["edges"] if tree else [],
        "customers_by_pole": dict(customers_by_pole),
        "all_scenarios": all_scenarios,
        "combo_options": combo_options,
        "multi_station_plan": multi_station_plan,
        "recommended_scenario": recommended_scenario,
        "doxa2_actual_count": doxa_actual_count,
        "total_cust_count": total_cust_count,
        "kwh_period_total": kwh_period_total,
        "data_source": "doxa2_actual" if doxa_actual_count > 0 else ("ttht_weighted" if has_lv_topology else "none"),
        "feeders": tree["feeders"] if tree else [],
        "total_loss_before_kw": tree["total_loss_before_kw"] if tree else None,
        "max_vdrop_before_pct": tree["max_vdrop_before_pct"] if tree else None,
        "cosphi_a": cosphi_a,
        "analysis_window": {"start_date": eff_sd_a, "end_date": eff_ed, "post_change_cutoff": c_cut_a},
        "k_kcb_a": k_kcb_a,
        "k_phase_worst_a": k_phase_worst_a,
        "worst_phase_vdrop_before_pct": round(float((tree or {}).get("max_vdrop_before_pct", 0.0)) * k_phase_worst_a, 2),
        "energy_closure": energy_closure_a,
        "auto_scale_kp": tree["auto_scale_kp"] if tree else 1.0,
        "has_tier4_estimate": tree["has_tier4_estimate"] if tree else False,
        "loss_band": tree["loss_band"] if tree else None,
        "feeder_wire_info": tree["feeder_wire_info"] if tree else {},
        "wire_tier_counts": tree["wire_tier_counts"] if tree else {},
        "wire_confidence_pct": tree["wire_confidence_pct"] if tree else 0.0,
        "tie_switches": tree["tie_switches"] if tree else [],
        "chord_loop_edges": tree.get("chord_loop_edges", []) if tree else [],
        "island_poles": tree["island_poles"] if tree else [],
        "island_count": len(tree["island_poles"]) if tree else 0,
        "disconnected_bridges": tree.get("disconnected_bridges", []) if tree else [],
        "disconnected_kva": tree.get("disconnected_kva", 0.0) if tree else 0.0,
        "topology_anomalies": _topo_anomalies_out,
        "topology_override": tree.get("topology_override", {}) if tree else {},
        "diagnostic_items": diag_items_out,
        "unmatched_customers": unmatched_customers_out,
        "vdrop_obs_points": tree.get("vdrop_obs_points", []) if tree else [],
        "temp_50c": True,
        "vt12_ratios": vt12_ratios,
        "vt12_equiv_hours": round(sum((r ** 2) * dur for r, (_, _, dur) in zip(vt12_ratios, VT12_SLOTS)) * 365.0, 1),
        "spec_detail": {
            "wire_type": wire_type,
        "branch_wire": branch_wire,
        "feeder_wires": feeder_wires or {},
            "material": spec.get("material", "Al"),
            "temp_factor": TEMP_FACTOR_CU_50C if spec.get("material") == "Cu" else TEMP_FACTOR_AL_50C,
            "r20": spec["r1"],
            "r50": round(_r1_at_50c(spec), 4),
            "x1": spec["x1"],
            "ampacity": spec["ampacity"],
        },
        "needed_kva": round(needed_relief_kva, 1),
        "transferred_kva": transferred_total,
        "unserved_kva": unserved_kva,
        "restored_pct": min(100.0, restored_pct),
        "cut_options": cut_options,
        "allocations": allocations,
        "neighbors": neighbors,
        "unmapped_ttht_neighbors": unmapped_ttht_neighbors,
        "internal_rebalance_options": internal_rebalance_options,
        "cluster_saturation_fallback": cluster_saturation_fallback,
        "emergency_plan": emergency_plan,
        "neighbor_grids": neighbor_grids,
    }


def get_lv_stations_list(start_date: str = "", end_date: str = "") -> List[Dict[str, Any]]:
    """Return active EVN public substations (Ngành điện) sorted by peak load % descending for Tab 9 selector."""
    conn = get_conn()
    try:
        if not start_date or not end_date or start_date == end_date:
            eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        else:
            eff_sd, eff_ed = start_date, end_date
        cutoff_dates = _load_station_cutoff_dates(conn)
        peaks_range = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoff_dates)
        peaks_all = _load_station_peaks(conn, "", "", cutoff_dates=cutoff_dates)
        rows = conn.execute(
            "SELECT ma_diem_do, ten_tba, xt, tai_san, sdm FROM master_tba "
            "WHERE status='active' AND tai_san='Ngành điện' AND COALESCE(doi_tuong, 'SPUBLIC') != 'SPRIVATE' "
            "AND COALESCE(ma_diem_do, '') != '' "
            "ORDER BY ten_tba"
        ).fetchall()
        pole_counts = {
            r["ma_diem_do"]: int(r["cnt"])
            for r in conn.execute("SELECT ma_diem_do, COUNT(*) AS cnt FROM ttht_lv_poles GROUP BY ma_diem_do").fetchall()
        }
        doxa_counts = {}
        try:
            for r in conn.execute(
                "SELECT ma_diem_do, SUM(CASE WHEN is_actual=1 THEN 1 ELSE 0 END) AS act_c, COUNT(*) AS tot_c "
                "FROM lv_customer_loads GROUP BY ma_diem_do"
            ).fetchall():
                doxa_counts[r["ma_diem_do"]] = (int(r["act_c"] or 0), int(r["tot_c"] or 0))
        except Exception:
            pass
        gis_names = {}
        try:
            for gr in conn.execute("SELECT ma_diem_do, so_cot, ttht_ten_tram FROM ttht_tba_gis").fetchall():
                gis_names[gr["ma_diem_do"]] = dict(gr)
        except Exception:
            pass
        out = []
        for r in rows:
            c = r["ma_diem_do"]
            sdm = float(r["sdm"] or 0)
            kva = peaks_range.get(c, 0.0) if (c in peaks_range) else peaks_all.get(c, 0.0)
            pct = round((kva / sdm * 100.0), 1) if sdm > 0 else 0.0
            act_c, tot_c = doxa_counts.get(c, (0, 0))
            out.append({
                "ma_diem_do": c,
                "ten_tba": _format_tba_display_name(r["ten_tba"] or c, gis_names.get(c)),
                "xt": r["xt"] or "",
                "tai_san": r["tai_san"] or "",
                "sdm": sdm,
                "cur_kva": round(kva, 1),
                "cur_pct": pct,
                "pole_count": pole_counts.get(c, 0),
                "doxa2_actual": act_c,
                "total_cust": tot_c,
            })
        out.sort(key=lambda x: x["cur_pct"], reverse=True)
        return out
    finally:
        conn.close()


def evaluate_lv_scenario_detail(
    ma_diem_do: str,
    cuts: Optional[List[Dict[str, Any]]] = None,
    scenario_index: Optional[int] = None,
    mode: str = "relief",
    radius_m: float = 1000.0,
    target_load_pct: float = 80.0,
    wire_type: str = "ABC70",
    branch_wire: str = "ABC50",
    feeder_wires: Optional[Dict[str, str]] = None,
    start_date: str = "",
    end_date: str = "",
    extra_span_overrides: Optional[Dict[Tuple[str, str], str]] = None,
    extra_topo_override: Optional[Dict[str, Any]] = None,
    extra_topo_overrides_by_station: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return full Before -> After per-span & per-customer audit detail for a selected scenario."""
    plan = analyze_lv_transfer(
        ma_diem_do=ma_diem_do,
        mode=mode,
        radius_m=radius_m,
        target_load_pct=target_load_pct,
        wire_type=wire_type,
        branch_wire=branch_wire,
        feeder_wires=feeder_wires,
        start_date=start_date,
        end_date=end_date,
        extra_span_overrides=extra_span_overrides,
        extra_topo_override=extra_topo_override,
        extra_topo_overrides_by_station=extra_topo_overrides_by_station,
    )
    scenarios = plan.get("all_scenarios") or []
    selected_sc: Optional[Dict[str, Any]] = None
    if scenario_index is not None and 0 <= scenario_index < len(scenarios):
        selected_sc = scenarios[scenario_index]
    elif cuts:
        req_sig = tuple(sorted((str(c.get("so_cot") or ""), str(c.get("target_code") or "")) for c in cuts))
        for sc in scenarios:
            sc_sig = tuple(sorted((str(c.get("so_cot") or ""), str(c.get("target_code") or "")) for c in (sc.get("cuts") or [])))
            if sc_sig == req_sig:
                selected_sc = sc
                break
    if selected_sc is None and scenarios:
        selected_sc = scenarios[0]

    cuts_list = (selected_sc.get("cuts") if selected_sc else cuts) or []
    excluded_a: Set[str] = set()
    pole_to_cut: Dict[str, Dict[str, Any]] = {}
    for cx in cuts_list:
        for dp in (cx.get("downstream_poles") or [cx.get("so_cot")]):
            if dp:
                excluded_a.add(dp)
                pole_to_cut[dp] = cx

    # Build After-BFS for Trạm A
    code = plan["station"]["ma_diem_do"]
    spec = CONDUCTOR_SPECS.get(wire_type, CONDUCTOR_SPECS["ABC70"])
    b_spec = CONDUCTOR_SPECS.get(branch_wire, CONDUCTOR_SPECS["ABC50"])
    conn = get_conn()
    try:
        from app.services.lv_repair_engine import load_station_poles_and_loads
        poles_a, loads_a, _ = load_station_poles_and_loads(conn, code)
        cosphi_a = _load_station_cosphi(conn, code, start_date, end_date)
        k_kcb_a, k_phase_worst_a = _load_station_imbalance(conn, code, start_date, end_date)
        st_a = plan["station"]
        is_1p_a_det = _is_station_1p(conn, code, sdm_val=float(st_a.get("sdm") or 0.0))
        if is_1p_a_det:
            k_kcb_a, k_phase_worst_a = 1.0, 1.0
        tr_a_det = conn.execute("SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
        ttht_ma_tram_a_det = ((tr_a_det["ttht_ma_tram"] or "").strip() if tr_a_det else "") or code
        tree_a = _build_lv_tree_and_bfs(
            poles_a, loads_a, float(st_a["cur_kva"]), st_a.get("lat"), st_a.get("lon"),
            spec, cosfi=cosphi_a, branch_spec=b_spec,
            explicit_feeder_wires=feeder_wires, ma_diem_do=code, ttht_ma_tram=ttht_ma_tram_a_det, conn=conn,
            vdrop_cal_kva=float(st_a.get("typical_kva") or st_a["cur_kva"]),
            station_sdm_kva=float(st_a.get("sdm") or 0.0),
            k_kcb=k_kcb_a,
            extra_span_overrides=extra_span_overrides,
            is_single_phase_station=is_1p_a_det,
            extra_topo_override=extra_topo_override,
            extra_topo_overrides_by_station=extra_topo_overrides_by_station,
        )
        bfs_ctx_a = tree_a.get("_bfs_ctx") or {}
        a_aft_kva_det = max(0.0, float(st_a["cur_kva"]) - sum(float(cx.get("transfer_kva") or 0.0) for cx in cuts_list))
        v_root_a_det = _calc_mba_vroot_pu(a_aft_kva_det, float(st_a.get("sdm") or 0.0), cosphi_a)
        bfs_a_after = _run_radial_bfs(
            tree_a["pole_map"], bfs_ctx_a["children"], bfs_ctx_a["orders"],
            bfs_ctx_a["own_kva"], bfs_ctx_a["own_c3"], bfs_ctx_a["span_km_map"],
            spec, cosfi=cosphi_a, excluded_nodes=excluded_a,
            shared_poles_map=bfs_ctx_a.get("shared_poles_map"),
            span_spec_map=bfs_ctx_a.get("span_spec_map"), k_kcb=k_kcb_a,
            v_root_pu=v_root_a_det,
            is_single_phase_station=is_1p_a_det,
        ) if bfs_ctx_a else {}

        edges_a_comparison: List[Dict[str, Any]] = []
        i_aft_map_a = bfs_a_after.get("branch_currents_a") or {}
        i_aft_fd_a = bfs_a_after.get("branch_currents_by_fd") or {}
        vd_aft_map_a = bfs_a_after.get("vdrop_by_pole") or {}
        vd_aft_fd_a = bfs_a_after.get("vdrop_by_fd") or {}
        for e in (plan.get("edges") or []):
            if e.get("is_tie"):
                continue
            to_p = e["to"]
            sh_fds_e = e.get("shared_feeders") or []
            fd_e = e.get("feeder") or ""
            fd_disp = "+".join(sh_fds_e) if len(sh_fds_e) >= 2 else fd_e
            fd_keys = sh_fds_e if len(sh_fds_e) >= 2 else [fd_e]
            removed = to_p in excluded_a
            i_bef = float(e.get("i_amp") or 0.0)
            i_aft = 0.0 if removed else max((float(i_aft_fd_a.get((fk, to_p), i_aft_map_a.get(to_p, i_bef))) for fk in fd_keys), default=i_bef)
            vd_aft = 0.0 if removed else max((float(vd_aft_fd_a.get((fk, to_p), vd_aft_map_a.get(to_p, e.get("vdrop_to_pct") or 0.0))) for fk in fd_keys), default=0.0)
            amp_e = float(e.get("ampacity") or 185.0)
            edges_a_comparison.append({
                "from": e["from"],
                "to": to_p,
                "feeder": fd_disp,
                "wire_type": e.get("wire_type", wire_type),
                "wire_source": e.get("wire_source", ""),
                "length_m": float(e.get("length_m") or 0.0),
                "i_before": round(i_bef, 1),
                "i_after": round(i_aft, 1),
                "ampacity": round(amp_e, 1),
                "loading_before": round((i_bef / amp_e * 100.0), 1) if amp_e > 0 else 0.0,
                "loading_after": round((i_aft / amp_e * 100.0), 1) if amp_e > 0 else 0.0,
                "vdrop_before": round(float(e.get("vdrop_to_pct") or 0.0), 2),
                "vdrop_after": round(vd_aft, 2),
                "is_removed": removed,
            })

        # Before -> After spans for each receiving TBA
        by_target: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for cx in cuts_list:
            by_target[cx["target_code"]].append(cx)

        edges_b_comparisons: List[Dict[str, Any]] = []
        nb_grid_map = {ng["ma_diem_do"]: ng for ng in (plan.get("neighbor_grids") or [])}
        nb_info_map = {nb["ma_diem_do"]: nb for nb in (plan.get("neighbors") or [])}
        for tc, t_cuts in by_target.items():
            ng = nb_grid_map.get(tc)
            nb_inf = nb_info_map.get(tc) or {}
            if not ng:
                continue
            poles_b, loads_b, _ = load_station_poles_and_loads(conn, tc)
            cos_b = _load_station_cosphi(conn, tc, start_date, end_date)
            k_kcb_b = _load_station_k_kcb(conn, tc, start_date, end_date)
            sdm_b_det = float(nb_inf.get("sdm") or 0.0)
            is_1p_b_det = _is_station_1p(conn, tc, sdm_val=sdm_b_det)
            if is_1p_b_det:
                k_kcb_b = 1.0
            tr_b_det = conn.execute("SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (tc,)).fetchone()
            ttht_ma_tram_b_det = ((tr_b_det["ttht_ma_tram"] or "").strip() if tr_b_det else "") or tc
            tree_b = _build_lv_tree_and_bfs(
                poles_b, loads_b, float(nb_inf.get("cur_kva") or 0.0), nb_inf.get("lat"), nb_inf.get("lon"),
                spec, cosfi=cos_b, branch_spec=b_spec,
                ma_diem_do=tc, ttht_ma_tram=ttht_ma_tram_b_det, conn=conn,
                vdrop_cal_kva=float(nb_inf.get("typical_kva") or nb_inf.get("cur_kva") or 0.0),
                station_sdm_kva=sdm_b_det,
                k_kcb=k_kcb_b,
                is_single_phase_station=is_1p_b_det,
                extra_span_overrides=extra_span_overrides,
                extra_topo_overrides_by_station=extra_topo_overrides_by_station,
            )
            nb_ctx = tree_b.get("_bfs_ctx") or {}
            i_aft_b = {}
            i_aft_fd_b = {}
            vd_aft_b = {}
            vd_aft_fd_b = {}
            if nb_ctx:
                own_kva_b = dict(nb_ctx["own_kva"])
                own_c3_b = dict(nb_ctx["own_c3"])
                children_b = {k: list(v) for k, v in nb_ctx["children"].items()}
                orders_b = {k: list(v) for k, v in nb_ctx["orders"].items()}
                span_km_b = dict(nb_ctx["span_km_map"])
                span_spec_b = dict(nb_ctx.get("span_spec_map") or {})
                pmap_b_ext = dict(tree_b["pole_map"])
                a_ctx_det = tree_a.get("_bfs_ctx") or {}
                for cx in t_cuts:
                    tp_b = cx.get("tie_pole_b") or ""
                    tp_a = cx.get("tie_pole_a") or cx.get("so_cot") or ""
                    ds_set_det = set(cx.get("downstream_poles") or [])
                    full_b_det = ds_set_det if cx.get("is_shared_pole_cut") else set()
                    if not _attach_rerooted_subtree(
                        tree_a["pole_map"], a_ctx_det, ds_set_det, tp_a, tp_b, float(cx.get("distance_m") or 10.0), spec,
                        cx["so_cot"], pmap_b_ext, children_b, orders_b, own_kva_b, own_c3_b, span_km_b, span_spec_b,
                        full_bundle_poles=full_b_det,
                    ):
                        if tp_b in pmap_b_ext:
                            own_kva_b[tp_b] = own_kva_b.get(tp_b, 0.0) + float(cx["transfer_kva"])
                b_aft_kva_det = float(nb_inf.get("cur_kva") or 0.0) + sum(float(cx.get("transfer_kva") or 0.0) for cx in t_cuts)
                v_root_b_det = _calc_mba_vroot_pu(b_aft_kva_det, float(nb_inf.get("sdm") or 0.0), cos_b)
                bfs_b_aft = _run_radial_bfs(
                    pmap_b_ext, children_b, orders_b,
                    own_kva_b, own_c3_b, span_km_b,
                    spec, cosfi=cos_b,
                    shared_poles_map=nb_ctx.get("shared_poles_map"),
                    span_spec_map=span_spec_b, k_kcb=k_kcb_b,
                    v_root_pu=v_root_b_det,
                    is_single_phase_station=is_1p_b_det,
                )
                i_aft_b = bfs_b_aft.get("branch_currents_a") or {}
                i_aft_fd_b = bfs_b_aft.get("branch_currents_by_fd") or {}
                vd_aft_b = bfs_b_aft.get("vdrop_by_pole") or {}
                vd_aft_fd_b = bfs_b_aft.get("vdrop_by_fd") or {}

            b_rows: List[Dict[str, Any]] = []
            for e in (ng.get("edges") or []):
                if e.get("is_tie"):
                    continue
                to_p = e["to"]
                sh_fds_eb = e.get("shared_feeders") or []
                fd_eb = e.get("feeder") or ""
                fd_disp_b = "+".join(sh_fds_eb) if len(sh_fds_eb) >= 2 else fd_eb
                fd_keys_b = sh_fds_eb if len(sh_fds_eb) >= 2 else [fd_eb]
                i_bef = float(e.get("i_amp") or 0.0)
                i_aft = max((float(i_aft_fd_b.get((fk, to_p), i_aft_b.get(to_p, i_bef))) for fk in fd_keys_b), default=i_bef)
                vd_aft_b_val = max((float(vd_aft_fd_b.get((fk, to_p), vd_aft_b.get(to_p, e.get("vdrop_to_pct") or 0.0))) for fk in fd_keys_b), default=0.0)
                amp_e = float(e.get("ampacity") or 185.0)
                b_rows.append({
                    "from": e["from"],
                    "to": to_p,
                    "feeder": fd_disp_b,
                    "wire_type": e.get("wire_type", wire_type),
                    "wire_source": e.get("wire_source", ""),
                    "length_m": float(e.get("length_m") or 0.0),
                    "i_before": round(i_bef, 1),
                    "i_after": round(i_aft, 1),
                    "ampacity": round(amp_e, 1),
                    "loading_before": round((i_bef / amp_e * 100.0), 1) if amp_e > 0 else 0.0,
                    "loading_after": round((i_aft / amp_e * 100.0), 1) if amp_e > 0 else 0.0,
                    "vdrop_before": round(float(e.get("vdrop_to_pct") or 0.0), 2),
                    "vdrop_after": round(vd_aft_b_val, 2),
                })
            edges_b_comparisons.append({
                "ma_diem_do": tc,
                "ten_tba": ng.get("ten_tba") or tc,
                "edges": b_rows,
            })

        # Full 100% transferred customers list
        cust_by_pole = plan.get("customers_by_pole") or {}
        transferred_customers: List[Dict[str, Any]] = []
        for p_code in sorted(excluded_a):
            cx_info = pole_to_cut.get(p_code) or {}
            tie_lbl = f"{cx_info.get('tie_pole_a') or cx_info.get('so_cot', '')} ↔ {cx_info.get('tie_pole_b') or ''}"
            for cu in cust_by_pole.get(p_code, []):
                kwh_v = float(cu.get("kwh_period") or cu.get("kwh_ky") or 0.0)
                p_avg_v = float(cu.get("p_avg_kw") or (kwh_v / 720.0))
                transferred_customers.append({
                    "ma_kh": cu.get("ma_ddo") or cu.get("ma_kh") or "",
                    "ten_kh": cu.get("ten_khang") or cu.get("ten_kh") or "",
                    "so_cot": p_code,
                    "pha": "3P" if int(cu.get("so_pha") or 1) == 3 else "1P",
                    "loai_cong_to": cu.get("loai_cong_to") or "",
                    "gia_dien": cu.get("gia_dien") or "",
                    "kwh_ky": round(kwh_v, 2),
                    "p_avg_kw": round(p_avg_v, 3),
                    "p_max_kw": round(float(cu.get("p_max_kw") or 0.0), 3),
                    "cut_pole": cx_info.get("so_cot") or "",
                    "tie_label": tie_lbl,
                    "target_name": cx_info.get("target_name") or "",
                })
    finally:
        conn.close()

    return {
        "plan": plan,
        "scenario": selected_sc,
        "edges_a_comparison": edges_a_comparison,
        "edges_b_comparisons": edges_b_comparisons,
        "transferred_customers": transferred_customers,
    }


def build_lv_scenario_docx_bytes(detail_data: Dict[str, Any]) -> bytes:
    """Build a complete A4-landscape Word (.docx) audit dossier for one scenario."""
    import io
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Cm, Pt, RGBColor

    plan = detail_data["plan"]
    sc = detail_data.get("scenario") or {}
    st = plan["station"]
    ec = plan.get("energy_closure") or {}
    exp = sc.get("explanation") or {}

    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width = Cm(29.7)
    sec.page_height = Cm(21.0)
    sec.top_margin = Cm(1.2)
    sec.bottom_margin = Cm(1.2)
    sec.left_margin = Cm(1.2)
    sec.right_margin = Cm(1.2)
    doc.styles["Normal"].font.name = "Times New Roman"
    doc.styles["Normal"].font.size = Pt(10.5)

    def _add_h(text: str, size: float = 13.0, center: bool = False):
        p = doc.add_paragraph()
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(8 if not center else 2)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.keep_with_next = not center
        r = p.add_run(text)
        r.bold = True
        r.font.name = "Times New Roman"
        r.font.size = Pt(size)
        r.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)

    def _add_p(text: str, bold_prefix: str = ""):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(2)
        if bold_prefix:
            rb = p.add_run(bold_prefix)
            rb.bold = True
            rb.font.name = "Times New Roman"
            rb.font.size = Pt(10.0)
        r = p.add_run(text)
        r.font.name = "Times New Roman"
        r.font.size = Pt(10.0)

    def _add_table(headers: List[str], rows: List[List[Any]], right_cols: Optional[Set[int]] = None):
        right_set = right_cols or set()
        tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tblPr = tbl._tbl.tblPr
        tblPr.append(parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            f'<w:top w:val="single" w:sz="6" w:space="0" w:color="D0D7DE"/>'
            f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="D0D7DE"/>'
            f'<w:left w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
            f'<w:right w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
            f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
            f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
            f'</w:tblBorders>'
        ))
        hdr = tbl.rows[0]
        hdr._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        hdr._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for ci, h_txt in enumerate(headers):
            c = hdr.cells[ci]
            c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            c._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="1F4E79"/>'))
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if ci in right_set else WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(str(h_txt))
            r.bold = True
            r.font.name = "Times New Roman"
            r.font.size = Pt(8.8)
            r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        for ri, rv in enumerate(rows):
            row = tbl.rows[ri + 1]
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for ci in range(len(headers)):
                c = row.cells[ci]
                c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                if ri % 2 == 1:
                    c._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F4F7FA"/>'))
                p = c.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if ci in right_set else WD_ALIGN_PARAGRAPH.LEFT
                r = p.add_run(str(rv[ci] if ci < len(rv) else ""))
                r.font.name = "Times New Roman"
                r.font.size = Pt(8.5)
        doc.add_paragraph().paragraph_format.space_after = Pt(2)

    _add_h(f"BÁO CÁO KIỂM TOÁN PHƯƠNG ÁN SAN TẢI HẠ THẾ 0.4KV — {st['ten_tba']} ({st['ma_diem_do']})", size=14.5, center=True)
    _add_p(f"Sđm = {st['sdm']} kVA | XT: {st['xt']} | cosφ = {plan.get('cosphi_a')} | k_kcb = {plan.get('k_kcb_a')} | MAX = {st['cur_kva']} kVA ({st['cur_pct']}%) | P95 = {st.get('typical_kva')} kVA ({st.get('typical_pct')}%)", "Thông số nguồn: ")
    _add_p(f"A_TBA = {ec.get('tba_kwh', 0)} kWh | ∑A_KH = {ec.get('cust_kwh', 0)} kWh | Khép kín = {ec.get('closure_pct', 0)}% ({plan.get('doxa2_actual_count')}/{plan.get('total_cust_count')} KH) | auto_scale_kp = {plan.get('auto_scale_kp')}", "Kiểm toán đo đếm: ")

    if sc:
        _add_h(f"1. KẾT LUẬN & DIỄN GIẢI PHƯƠNG ÁN #{sc.get('rank', 1)} — {sc.get('priority_label', '')}", size=12.0)
        _add_p(exp.get("verdict", ""), "Khuyến nghị vận hành: ")
        _add_p(exp.get("summary_text", ""), "Phân tích vật lý & VT-12: ")
        if st.get("is_one_day_spike"):
            _add_p(f"Phụ tải đỉnh {st['cur_kva']} kVA cao gấp >1.8 lần phụ tải đặc trưng {st.get('typical_kva')} kVA — cần kiểm tra tránh đầu tư/san tải theo đỉnh đột biến 1 ngày.", "Cảnh báo đỉnh ngắn hạn: ")
        for w_line in (exp.get("warnings") or []):
            _add_p(w_line, "Lưu ý kỹ thuật: ")
        for st_line in (exp.get("steps") or []):
            _add_p(st_line, "• ")

        _add_h("2. ĐỐI CHIẾU HIỆU QUẢ TOÀN CỤM (TRƯỚC → SAU SAN TẢI)", size=12.0)
        sb_rows = []
        for s in (sc.get("station_breakdown") or []):
            sb_rows.append([
                f"{s['ten_tba']} ({'Nguồn' if s['role']=='source' else 'Nhận'})",
                s.get("cosphi", ""),
                s.get("k_kcb", ""),
                f"{s['before_kva']} → {s['after_kva']} / {s['sdm_kva']}",
                f"{s['before_pct']}% → {s['after_pct']}%",
                f"{s['vdrop_before_pct']}% → {s['vdrop_after_pct']}%",
                f"{s['grid_loss_before_kw']} → {s['grid_loss_after_kw']}",
                f"{s['mba_cu_before_kw']} → {s['mba_cu_after_kw']}",
            ])
        _add_table(
            ["Trạm biến áp", "cosφ", "k_kcb", "Tải kVA (Trước→Sau)", "% MBA", "ΔU_max", "ΔP lưới (kW)", "ΔP Cu MBA (kW)"],
            sb_rows,
            right_cols={1, 2, 3, 4, 5, 6, 7},
        )

    _add_h(f"3. TOÀN BỘ ĐOẠN DÂY TRẠM NGUỒN {st['ten_tba']} (TRƯỚC → SAU)", size=12.0)
    ea_rows = [
        [
            idx + 1, e["from"], e["to"], e["feeder"], e["wire_type"], e["wire_source"],
            e["length_m"], f"{e['i_before']} → {e['i_after']}", f"{e['loading_before']}% → {e['loading_after']}%",
            f"{e['vdrop_before']}% → {e['vdrop_after']}%", "Đã cắt chuyển" if e["is_removed"] else "Vận hành",
        ]
        for idx, e in enumerate(detail_data.get("edges_a_comparison") or [])
    ]
    _add_table(
        ["STT", "Từ cột", "Đến cột", "Lộ", "Loại dây", "Nguồn dây", "Dài (m)", "Dòng I (A)", "% Tải", "ΔU nút (%)", "Trạng thái"],
        ea_rows,
        right_cols={0, 6, 7, 8, 9},
    )

    for eb in (detail_data.get("edges_b_comparisons") or []):
        _add_h(f"4. TOÀN BỘ ĐOẠN DÂY TRẠM NHẬN {eb['ten_tba']} (TRƯỚC → SAU)", size=12.0)
        eb_rows = [
            [
                idx + 1, e["from"], e["to"], e["feeder"], e["wire_type"], e["wire_source"],
                e["length_m"], f"{e['i_before']} → {e['i_after']}", f"{e['loading_before']}% → {e['loading_after']}%",
                f"{e['vdrop_before']}% → {e['vdrop_after']}%",
            ]
            for idx, e in enumerate(eb.get("edges") or [])
        ]
        _add_table(
            ["STT", "Từ cột", "Đến cột", "Lộ", "Loại dây", "Nguồn dây", "Dài (m)", "Dòng I (A)", "% Tải", "ΔU nút (%)"],
            eb_rows,
            right_cols={0, 6, 7, 8, 9},
        )

    t_custs = detail_data.get("transferred_customers") or []
    _add_h(f"5. DANH SÁCH ĐẦY ĐỦ {len(t_custs)} KHÁCH HÀNG ĐƯỢC CẮT CHUYỂN", size=12.0)
    cu_rows = [
        [
            idx + 1, cu["ma_kh"], cu["ten_kh"], cu["so_cot"], cu["pha"], cu["loai_cong_to"],
            cu["kwh_ky"], cu["p_avg_kw"], cu["p_max_kw"], cu["cut_pole"], cu["tie_label"], cu["target_name"],
        ]
        for idx, cu in enumerate(t_custs)
    ]
    _add_table(
        ["STT", "Mã ĐĐ", "Tên khách hàng", "Cột", "Pha", "Công tơ", "kWh kỳ", "P_avg", "P_max", "Cắt tại", "Cầu nối", "Trạm nhận"],
        cu_rows,
        right_cols={0, 6, 7, 8},
    )

    dom_list = (plan.get("cluster_saturation_fallback") or {}).get("domino_plans") or []
    if dom_list:
        _add_h("6. PHƯƠNG ÁN BẮC CẦU BẬC 2 — HIỆU ỨNG DOMINO (B → C → A → B)", size=12.0)
        dom_rows = [
            [
                idx + 1,
                f"Cắt {dm['step1_cut_b']} ({dm['step1_kva']} kVA): {dm['relay_b_name']} ({dm['step1_tie_b']}) ↔ {dm['target_c_name']} ({dm['step1_tie_c']}, {dm['step1_dist_m']}m)",
                f"Cắt {dm['step2_cut_a']} ({dm['step2_kva']} kVA): {st['ten_tba']} ({dm['step2_tie_a']}) ↔ {dm['relay_b_name']} ({dm['step2_tie_b']}, {dm['step2_dist_m']}m)",
                f"{dm['a_before_pct']}% → {dm['a_after_pct']}%",
                f"{dm['b_before_pct']}% → {dm['b_after_pct']}% (ΔU {dm.get('b_vdrop_after_pct', 0)}%)",
                f"{dm['c_before_pct']}% → {dm['c_after_pct']}% (ΔU {dm.get('c_vdrop_after_pct', 0)}%)",
                f"{dm.get('domino_loss_saved_kw', 0):+.3f} kW / {dm.get('domino_vt12_kwh_year', 0):+.1f} kWh",
            ]
            for idx, dm in enumerate(dom_list)
        ]
        _add_table(
            ["#", "Bước 1: B → C", "Bước 2: A → B", "Trạm A", "Trạm B (Đệm)", "Trạm C (Nhận)", "ΔP / VT-12 (3 trạm)"],
            dom_rows,
            right_cols={0, 6},
        )

    fb_doc = plan.get("cluster_saturation_fallback") or {}
    dm_doc = fb_doc.get("decision_matrix") or []
    if dm_doc:
        _add_h("7. MA TRẬN SO SÁNH & ĐỀ XUẤT ĐẦU TƯ BỔ SUNG (KỸ THUẬT + CAPEX)", size=12.0)
        if fb_doc.get("spike_advisory"):
            doc.add_paragraph(f"CẢNH BÁO: {fb_doc['spike_advisory']}")
        dm_rows = [
            [
                f"#{m.get('rank')}",
                m.get("name"),
                f"Đạt ({m.get('a_after_pct')}%)" if m.get("solves_overload") else f"Chưa ({m.get('a_after_pct')}%)",
                f"<=5% ({m.get('vdrop_after_pct')}%)" if m.get("solves_vdrop_5") else (f"<=10% ({m.get('vdrop_after_pct')}%)" if m.get("solves_vdrop_10") else f">10% ({m.get('vdrop_after_pct')}%)"),
                f"{m.get('annual_saved_kwh', 0):+.1f} kWh",
                f"~{m.get('capex_mil')} tr" if m.get("capex_mil") is not None else "—",
                f"~{m.get('payback_years')} năm" if m.get("payback_years") else "—",
            ]
            for m in dm_doc
        ]
        _add_table(
            ["Hạng", "Phương án", "Quá tải", "Độ sụt áp", "Điện năng năm", "CAPEX", "Hoàn vốn"],
            dm_rows,
            right_cols={4, 5, 6},
        )
        cuh_doc = fb_doc.get("conductor_upgrade_hint")
        if cuh_doc and cuh_doc.get("top_spans"):
            doc.add_paragraph("Khoảng cột nút cổ chai ưu tiên thay dây trước: " + " | ".join(cuh_doc["top_spans"]))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
