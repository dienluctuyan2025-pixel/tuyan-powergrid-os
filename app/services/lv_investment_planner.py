"""0.4 kV Distribution Network Investment Planning & Financial Appraisal Engine (ĐTXD 2028+).

Combines real Doxa2 telemetry, TTHT 0.4 kV topology, complex BFS (`lv_transfer.py`),
and EVNCPC techno-economic appraisal (Suất đầu tư + 15-year NPV / B/C / FIRR / Thv).
"""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from app.db.database import get_conn
from app.services.capacity_planner import _lookup_spec as _mba_lookup_spec
from app.services.lv_conductor_resolver import CONDUCTOR_SPECS
from app.services.lv_transfer import (
    DEFAULT_VT12_RATIOS,
    VT12_SLOTS,
    _build_lv_tree_and_bfs,
    _calc_mba_vroot_pu,
    _calc_vt12_annual_kwh,
    _format_tba_display_name,
    _load_station_1p_map,
    _load_station_cosphi,
    _load_station_cutoff_dates,
    _load_station_imbalance,
    _load_station_p95_peak,
    _load_station_peaks,
    _load_vt12_ratios,
    _resolve_rolling_30d_window,
    _run_radial_bfs,
)
from app.services.ttht_sync import haversine_km

# Reference unit costs calibrated from CÔNG TRÌNH MẪU 1..5 (TAP 3.pdf) & v17.xlsx (million VND, pre-VAT/incl. indirects)
INVESTMENT_UNIT_COSTS: Dict[str, Any] = {
    "new_tba_base_tr": {100: 360.0, 160: 430.0, 250: 520.0, 400: 680.0, 630: 880.0},
    "upgrade_mba_tr": {100: 185.0, 160: 245.0, 250: 315.0, 400: 440.0, 630: 590.0},
    "mv_new_per_km_tr": 620.0,       # 22kV overhead spur to new TBA
    "lv_new_per_km_tr": 480.0,       # 0.4kV XDM ABC
    "lv_recond_per_km_tr": 290.0,    # 0.4kV reconductoring / 2nd circuit (ABC95 baseline)
    "lv_recond_by_wire_tr": {"ABC50": 185.0, "ABC70": 235.0, "ABC95": 290.0, "ABC120": 345.0},
    "indirect_factor": 1.21,         # GPMB + QLDA + TV + Khác + Dự phòng (~21% per Mẫu 1..2)
    "om_rate": 0.02,                 # Annual O&M = 2.0% of CAPEX (Mẫu 2 Phụ lục IV)
    "discount_rate": 0.0526,         # ~5.26%/yr real discount rate (Mẫu 2 Phụ lục IV)
    "project_life_years": 15,        # 15-year horizon (1 construction + 14 operating years)
    "buy_price_vnd_kwh": 1684.0,     # EVNCPC wholesale purchase price (Mẫu 2)
    "sell_price_vnd_kwh": 2206.0,    # EVNCPC retail avg price (Mẫu 2)
    "price_esc_buy": 0.0245,         # Annual escalation of buy price
    "price_esc_sell": 0.0495,        # Annual escalation of sell price
    "load_growth_rate": 0.05,        # Annual load growth (~5%/yr -> 2029 horizon)
}


_MV_NODES_CACHE: Dict[str, List[Tuple[float, float]]] = {}
_SCREEN_RESULT_CACHE: Dict[Tuple[float, float, float], Dict[str, Any]] = {}


def invalidate_lv_investment_cache(ma_diem_do: str = "") -> None:
    """Clear in-memory screening cache when 0.4kV topology/conductors change."""
    _SCREEN_RESULT_CACHE.clear()


def _load_mv_line_nodes(xt_raw: str) -> List[Tuple[float, float]]:
    """Load real 22kV line node coordinates (WGS84) from mv_22kv_snapshot.json for accurate MV spur distance."""
    xt_key = (xt_raw or "").strip().upper().replace("/", "")
    if not xt_key:
        return []
    if not _MV_NODES_CACHE:
        snap_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data_static", "mv_22kv_snapshot.json")
        if os.path.exists(snap_path):
            try:
                with open(snap_path, "r", encoding="utf-8") as f:
                    snap = json.load(f)
                det = snap.get("feeder_details") or {}
                for fk, fobj in det.items():
                    pts: List[Tuple[float, float]] = []
                    seen: Set[Tuple[int, int]] = set()
                    for seg in fobj.get("map_segments") or []:
                        for lat_k, lon_k in (("lat1", "lon1"), ("lat2", "lon2")):
                            la, lo = seg.get(lat_k), seg.get(lon_k)
                            if la is not None and lo is not None:
                                rk = (int(round(float(la) * 1e5)), int(round(float(lo) * 1e5)))
                                if rk not in seen:
                                    seen.add(rk)
                                    pts.append((float(la), float(lo)))
                    _MV_NODES_CACHE[fk.upper().replace("/", "")] = pts
            except Exception:
                pass
    return _MV_NODES_CACHE.get(xt_key, [])


def compute_feeder_radii_and_lengths(
    tree: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute exact path-along-poles electrical radius (m) per feeder and deduplicated physical LV length (km)."""
    ctx = tree.get("_bfs_ctx") or {}
    orders = ctx.get("orders") or {}
    span_km_map = ctx.get("span_km_map") or {}
    pole_map = tree.get("pole_map") or {}

    feeder_radii_m: Dict[str, float] = {}
    feeder_furthest_pole: Dict[str, str] = {}
    seen_phys_edges: Set[Tuple[str, str]] = set()
    total_lv_km = 0.0

    for fd, order in orders.items():
        if fd == "TBA_TU":
            continue
        dist_m_by_pole: Dict[str, float] = {}
        max_r = 0.0
        far_pole = ""
        for cur, par, _ in order:
            l_km = float(span_km_map.get((fd, cur), span_km_map.get(cur, 0.04)))
            if par and par in dist_m_by_pole:
                d_cur = dist_m_by_pole[par] + l_km * 1000.0
            else:
                d_cur = l_km * 1000.0
            dist_m_by_pole[cur] = d_cur
            if d_cur > max_r:
                max_r = d_cur
                far_pole = cur
            if par and par in pole_map and cur in pole_map:
                ek = tuple(sorted((par, cur)))
                if ek not in seen_phys_edges:
                    seen_phys_edges.add(ek)
                    total_lv_km += l_km
        if order:
            feeder_radii_m[fd] = round(max_r, 0)
            feeder_furthest_pole[fd] = far_pole

    ordered_radii = [feeder_radii_m[k] for k in sorted(feeder_radii_m.keys())]
    return {
        "feeder_radii_m": feeder_radii_m,
        "radii_list_m": ordered_radii,
        "feeder_furthest_pole": feeder_furthest_pole,
        "max_radius_m": max(ordered_radii, default=0.0),
        "total_lv_km": round(total_lv_km, 3),
    }


def load_annual_energy_metrics(
    conn: Any,
    code: str,
    sdm_kva: float,
    start_date: str = "",
    end_date: str = "",
) -> Dict[str, Any]:
    """Compute real annualized TBA metered input (kWh/yr) & customer billed kWh/yr from Doxa2."""
    cust_kwh_period = 0.0
    cust_count = 0
    cust_3p_count = 0
    eff_sd, eff_ed = start_date, end_date
    period_days = 30

    rc = conn.execute(
        "SELECT COUNT(*) AS cnt, "
        "SUM(CASE WHEN COALESCE(is_actual,1)=1 THEN COALESCE(kwh_period,0) ELSE 0 END) AS ck_act, "
        "MIN(NULLIF(start_date,'')) AS c_sd, MAX(NULLIF(end_date,'')) AS c_ed "
        "FROM lv_customer_loads WHERE ma_diem_do=?",
        (code,),
    ).fetchone()
    if rc:
        cust_count = int(rc["cnt"] or 0)
        cust_kwh_period = float(rc["ck_act"] or 0.0)
        if rc["c_sd"] and rc["c_ed"]:
            eff_sd, eff_ed = str(rc["c_sd"])[:10], str(rc["c_ed"])[:10]
            try:
                d0 = datetime.strptime(eff_sd, "%Y-%m-%d")
                d1 = datetime.strptime(eff_ed, "%Y-%m-%d")
                period_days = max(1, (d1 - d0).days + 1)
            except Exception:
                period_days = 30

    r_ttht_c = conn.execute(
        "SELECT COUNT(*) AS cnt, SUM(CASE WHEN COALESCE(so_pha,1)=3 THEN 1 ELSE 0 END) AS c3 "
        "FROM ttht_lv_customers WHERE ma_diem_do=?",
        (code,),
    ).fetchone()
    if r_ttht_c and int(r_ttht_c["cnt"] or 0) > cust_count:
        cust_count = int(r_ttht_c["cnt"] or 0)
    if r_ttht_c:
        cust_3p_count = int(r_ttht_c["c3"] or 0)

    where = "WHERE ma_diem_do=?"
    params: List[Any] = [code]
    if eff_sd and eff_ed:
        where += " AND stat_date>=? AND stat_date<=?"
        params.extend([eff_sd, eff_ed])
    rows_pg = conn.execute(
        f"SELECT COALESCE(p_giao,0) AS pg, COALESCE(s_max,0) AS sm FROM tba_daily_stats {where}",
        tuple(params),
    ).fetchall()
    days_tba = len(rows_pg)
    tba_kwh_period = 0.0
    if days_tba > 0:
        pg_vals = [float(x["pg"] or 0.0) for x in rows_pg]
        pos_vals = sorted(v for v in pg_vals if v > 0)
        med_pg = pos_vals[len(pos_vals) // 2] if pos_vals else 0.0
        valid_pg = []
        for x in rows_pg:
            pg_v = float(x["pg"] or 0.0)
            sm_v = float(x["sm"] or 0.0)
            phys_cap = max(sm_v, sdm_kva, 20.0) * 24.5
            if pg_v <= 0 or pg_v > phys_cap or (med_pg > 10.0 and pg_v > med_pg * 6.0):
                continue
            valid_pg.append(pg_v)
        if valid_pg:
            tba_kwh_period = (sum(valid_pg) / len(valid_pg)) * period_days

    ann_factor = 365.0 / float(max(1, period_days))
    tba_kwh_yr = round(tba_kwh_period * ann_factor, 0)
    cust_kwh_yr = round(cust_kwh_period * ann_factor, 0)
    loss_kwh_yr = round(tba_kwh_yr - cust_kwh_yr, 0) if (tba_kwh_yr > 0 and cust_kwh_yr > 0) else 0.0
    loss_pct = round((loss_kwh_yr / tba_kwh_yr) * 100.0, 2) if (tba_kwh_yr > 0 and cust_kwh_yr > 0) else 0.0
    return {
        "period_days": period_days,
        "tba_kwh_yr": tba_kwh_yr,
        "cust_kwh_yr": cust_kwh_yr,
        "loss_kwh_yr": loss_kwh_yr,
        "loss_pct": loss_pct,
        "cust_count": cust_count,
        "cust_3p_count": cust_3p_count,
        "has_energy_closure": bool(tba_kwh_yr > 0 and cust_kwh_yr > 0 and 0.0 <= loss_pct <= 25.0),
    }


def calc_financial_metrics(
    capex_tr: float,
    saved_loss_kwh_yr: float,
    extra_sales_kwh_yr: float = 0.0,
    reliability_benefit_tr_yr: float = 0.0,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute 15-year NPV (Tr.đ), B/C ratio, FIRR (%), and Payback period (years) per Mẫu 2 TAP 3."""
    p = {**INVESTMENT_UNIT_COSTS, **(params or {})}
    capex = max(0.0, float(capex_tr or 0.0))
    if capex <= 0:
        return {"npv_tr": 0.0, "bc_ratio": 0.0, "irr_pct": 0.0, "payback_years": 0.0, "is_feasible": False}

    n_yrs = int(p.get("project_life_years", 15))
    r_disc = float(p.get("discount_rate", 0.0526))
    om_tr = capex * float(p.get("om_rate", 0.02))
    p_buy0 = float(p.get("buy_price_vnd_kwh", 1684.0))
    p_sell0 = float(p.get("sell_price_vnd_kwh", 2206.0))
    esc_buy = float(p.get("price_esc_buy", 0.0245))
    esc_sell = float(p.get("price_esc_sell", 0.0495))
    g_load = float(p.get("load_growth_rate", 0.05))

    cashflows: List[float] = [-capex]
    pv_benefit = 0.0
    pv_cost = capex
    cum_cf = -capex
    payback_yr: Optional[float] = None

    for t in range(1, n_yrs + 1):
        p_buy_t = p_buy0 * ((1.0 + esc_buy) ** t)
        p_sell_t = p_sell0 * ((1.0 + esc_sell) ** t)
        growth_mult = min(1.8, (1.0 + g_load) ** min(t - 1, 10))
        # Saved grid loss reduces wholesale purchase; relieved bottleneck unlocks growing retail sales margin
        loss_ben_tr = (max(0.0, saved_loss_kwh_yr) * p_buy_t) / 1e6
        sales_margin_tr = (max(0.0, extra_sales_kwh_yr) * growth_mult * max(0.0, p_sell_t - p_buy_t)) / 1e6
        ben_t = loss_ben_tr + sales_margin_tr + float(reliability_benefit_tr_yr or 0.0)
        cost_t = om_tr
        net_t = ben_t - cost_t
        cashflows.append(net_t)

        disc = (1.0 + r_disc) ** t
        pv_benefit += ben_t / disc
        pv_cost += cost_t / disc

        prev_cum = cum_cf
        cum_cf += net_t
        if payback_yr is None and cum_cf >= 0 and net_t > 0:
            payback_yr = (t - 1) + abs(prev_cum) / net_t

    npv_tr = pv_benefit - pv_cost
    bc_ratio = (pv_benefit / pv_cost) if pv_cost > 0 else 0.0

    # Bisection for IRR in [-0.50, 2.00]
    def _npv_at(rate: float) -> float:
        return sum(cf / ((1.0 + rate) ** idx) for idx, cf in enumerate(cashflows))

    irr_pct = 0.0
    if _npv_at(0.0) > 0:
        lo, hi = 0.0, 2.0
        for _ in range(48):
            mid = 0.5 * (lo + hi)
            if _npv_at(mid) > 0:
                lo = mid
            else:
                hi = mid
        irr_pct = round(0.5 * (lo + hi) * 100.0, 2)

    cum_list: List[float] = []
    run_c = 0.0
    for cf_v in cashflows:
        run_c += cf_v
        cum_list.append(round(run_c, 2))

    return {
        "npv_tr": round(npv_tr, 2),
        "bc_ratio": round(bc_ratio, 2),
        "irr_pct": irr_pct,
        "payback_years": round(payback_yr, 2) if payback_yr is not None else None,
        "pv_benefit_tr": round(pv_benefit, 2),
        "pv_cost_tr": round(pv_cost, 2),
        "is_feasible": bool(npv_tr > 0 and bc_ratio > 1.0),
        "cashflow_summary": {
            "om_yr_tr": round(om_tr, 2),
            "yr1_loss_ben_tr": round((max(0.0, saved_loss_kwh_yr) * p_buy0 * (1.0 + esc_buy)) / 1e6, 2),
            "yr1_sales_ben_tr": round((max(0.0, extra_sales_kwh_yr) * max(0.0, p_sell0 * (1.0 + esc_sell) - p_buy0 * (1.0 + esc_buy))) / 1e6, 2),
            "yr1_net_tr": round(cashflows[1], 2) if len(cashflows) > 1 else 0.0,
            "yr15_net_tr": round(cashflows[-1], 2) if len(cashflows) > 1 else 0.0,
        },
        "cashflow_series": [
            {"year": idx, "net_tr": round(cashflows[idx], 2), "cum_tr": cum_list[idx]}
            for idx in range(len(cashflows))
        ],
    }


def _resolve_reconductor_step(old_wire: str, target_wire: str) -> Tuple[str, str, str, bool]:
    """Return (effective_new_wire, added_cable_type, construction_method, is_adding_parallel_circuit)."""
    ow = (old_wire or "ABC70").strip().upper()
    tw = (target_wire or "ABC95_70").strip().upper()
    if "_" in tw:
        add_main = tw.split("_")[0]
        if ow in ("ABC50", "AV-50"):
            return f"{add_main}_50" if f"{add_main}_50" in CONDUCTOR_SPECS else tw, add_main, f"Giữ {ow} hiện hữu, kéo mạch 2 {add_main} song song", True
        if ow in ("ABC70", "AV-70"):
            return f"{add_main}_70" if f"{add_main}_70" in CONDUCTOR_SPECS else tw, add_main, f"Giữ {ow} hiện hữu, kéo mạch 2 {add_main} song song", True
        if ow in ("ABC95", "AV-95"):
            return f"{add_main}_95" if f"{add_main}_95" in CONDUCTOR_SPECS else tw, add_main, f"Giữ {ow} hiện hữu, kéo mạch 2 {add_main} song song", True
        if ow == "ABC95_50" and tw in ("ABC95_70", "ABC95_95"):
            rep_w = tw.split("_")[1]
            rep_lbl = f"ABC{rep_w}"
            return tw, rep_lbl, f"Giữ mạch ABC95, tháo mạch ABC50 thay bằng {rep_lbl}", False
        if ow == "ABC95_70" and tw == "ABC95_95":
            return "ABC95_95", "ABC95", "Giữ mạch ABC95, tháo mạch ABC70 thay bằng ABC95", False
    return tw, tw, f"Tháo dây {ow}, thay mới {tw}", False


def _select_standard_mba_size(req_kva: float, is_1p: bool = False) -> int:
    """Pick smallest standard EVNCPC distribution transformer keeping target <= 75% loading."""
    sizes = (25, 50) if is_1p else (100, 160, 250, 400, 630)
    for sz in sizes:
        if req_kva <= 0.75 * sz:
            return sz
    return sizes[-1]


def _compute_inv_db_rev(conn: Any) -> str:
    """Lightweight fingerprint of DB tables affecting 0.4kV screening so frozen snapshots auto-expire cleanly."""
    parts = []
    for tbl, col in (
        ("ttht_tba_gis", "updated_at"),
        ("ttht_lv_poles", "updated_at"),
        ("lv_topology_overrides", "updated_at"),
        ("lv_span_wire_overrides", "updated_at"),
        ("tba_daily_stats", "stat_date"),
    ):
        try:
            val = conn.execute(f"SELECT COALESCE(MAX({col}), '') FROM {tbl}").fetchone()[0]
            cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            parts.append(f"{tbl}:{cnt}:{val}")
        except Exception:
            parts.append(f"{tbl}:err")
    return "|".join(parts)


def _topo_rev_prefix(rev: str) -> str:
    """Extract the first 4 topology/override components of db_rev (ignoring daily tba_daily_stats growth)."""
    parts = [p for p in str(rev or "").split("|") if not p.startswith("tba_daily_stats:")]
    return "|".join(parts)


def _load_cached_inv_snapshot(conn: Any, snap_p: str) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute("SELECT value_json FROM app_settings WHERE key='lv_investment_screen_snapshot'").fetchone()
        if row and row[0]:
            d = json.loads(row[0])
            if isinstance(d, dict) and d.get("stations"):
                return d
    except Exception:
        pass
    if os.path.exists(snap_p):
        try:
            with open(snap_p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("stations"):
                return d
        except Exception:
            pass
    return None


def screen_all_stations_for_investment(
    load_limit_pct: float = 80.0,
    radius_limit_m: float = 600.0,
    vdrop_limit_pct: float = 5.0,
    force_recompute: bool = False,
) -> Dict[str, Any]:
    """Screen all active public substations against 2-Gui-DV engineering & TTĐN thresholds."""
    cache_key = (round(float(load_limit_pct), 2), round(float(radius_limit_m), 1), round(float(vdrop_limit_pct), 2))
    if not force_recompute and cache_key in _SCREEN_RESULT_CACHE:
        return _SCREEN_RESULT_CACHE[cache_key]
    if not force_recompute and cache_key == (80.0, 600.0, 5.0):
        snap_p = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data_static", "lv_investment_screen_snapshot.json")
        try:
            c_chk = get_conn()
            try:
                from app.services.lv_repair_engine import ensure_repair_tables
                ensure_repair_tables(c_chk)
                snap_data = _load_cached_inv_snapshot(c_chk, snap_p)
                cur_rev = _compute_inv_db_rev(c_chk) if snap_data else ""
                snap_rev = (snap_data.get("db_rev") or "") if snap_data else ""
                snap_is_fresh = bool(snap_rev and (
                    snap_rev == cur_rev
                    or (os.getenv("VERCEL") and _topo_rev_prefix(snap_rev) == _topo_rev_prefix(cur_rev))
                ))
                ov_codes = {
                    r[0]
                    for q in (
                        "SELECT ma_diem_do FROM lv_topology_overrides",
                        "SELECT DISTINCT ma_diem_do FROM lv_span_wire_overrides",
                        "SELECT ma_diem_do FROM ttht_station_mapping",
                    )
                    for r in c_chk.execute(q).fetchall()
                    if r[0]
                } if snap_is_fresh else set()
            finally:
                c_chk.close()
            if snap_is_fresh and snap_data:
                if not ov_codes:
                    _SCREEN_RESULT_CACHE[cache_key] = snap_data
                    return snap_data
                patched_st = []
                for st_it in snap_data["stations"]:
                    mc = st_it.get("ma_diem_do")
                    if mc in ov_codes:
                        try:
                            ev_ov = evaluate_tba_investment(mc)
                            s_ev = ev_ov.get("station") or {}
                            st_copy = dict(st_it)
                            for kf in ("max_radius_m", "feeder_radii_m", "total_lv_km", "max_vdrop_pct", "bfs_loss_kw"):
                                if kf in s_ev:
                                    st_copy[kf] = s_ev[kf]
                            st_copy["vdrop_violation"] = float(st_copy.get("max_vdrop_pct") or 0.0) > float(vdrop_limit_pct)
                            st_copy["radius_violation"] = float(st_copy.get("max_radius_m") or 0.0) > float(radius_limit_m)
                            patched_st.append(st_copy)
                            continue
                        except Exception:
                            pass
                    patched_st.append(st_it)
                out_snap = dict(snap_data)
                out_snap["stations"] = patched_st
                _SCREEN_RESULT_CACHE[cache_key] = out_snap
                return out_snap
        except Exception:
            pass
    conn = get_conn()
    try:
        cur_db_rev = _compute_inv_db_rev(conn)
        eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        cutoffs = _load_station_cutoff_dates(conn)
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT m.ma_diem_do, m.ten_tba, m.xt, m.sdm, g.lat, g.lon, g.ttht_ma_tram, g.so_cot, g.ttht_ten_tram "
                "FROM master_tba m LEFT JOIN ttht_tba_gis g ON g.ma_diem_do=m.ma_diem_do "
                "WHERE m.status='active' AND m.tai_san='Ngành điện' AND COALESCE(m.doi_tuong,'SPUBLIC')!='SPRIVATE'"
            ).fetchall()
        ]
        poles_by_st: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in conn.execute("SELECT ma_diem_do, so_cot, feeder, lat, lon, lk_prev, lk_next, lk_type FROM ttht_lv_poles").fetchall():
            poles_by_st[r["ma_diem_do"]].append(dict(r))
        from app.services.lv_transfer import resolve_station_04kv_gps
        for st_r in rows:
            p_st_list = poles_by_st.get(st_r["ma_diem_do"]) or []
            if p_st_list:
                st_r["lat"], st_r["lon"] = resolve_station_04kv_gps(p_st_list, st_r.get("lat"), st_r.get("lon"))
        sdm_map = {r["ma_diem_do"]: float(r["sdm"] or 0.0) for r in rows}
        is1p_map = _load_station_1p_map(conn, sdm_map)
        loads_by_st: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
        for r in conn.execute("SELECT * FROM ttht_lv_pole_loads").fetchall():
            loads_by_st[r["ma_diem_do"]][r["so_cot"]] = dict(r)

        from app.services.lv_repair_engine import ensure_repair_tables
        ensure_repair_tables(conn)
        items: List[Dict[str, Any]] = []
        summary = {"total_active": len(rows), "with_lv_grid": 0, "overloaded": 0, "radius_violation": 0, "vdrop_violation": 0, "high_loss": 0, "needs_investment": 0}

        for st in rows:
            c = st["ma_diem_do"]
            sdm = float(st["sdm"] or 0.0)
            if sdm <= 0:
                continue
            s_max = float(peaks.get(c, 0.0))
            is_1p = is1p_map.get(c, False)
            sd_c = eff_sd
            if cutoffs.get(c) and cutoffs[c] > sd_c:
                sd_c = cutoffs[c]
            cosphi = _load_station_cosphi(conn, c, sd_c, eff_ed)
            p_max_kw = round(s_max * cosphi, 1)
            load_pct = round((s_max / sdm) * 100.0, 1) if sdm > 0 else 0.0

            k_kcb, _ = _load_station_imbalance(conn, c, sd_c, eff_ed)
            if is_1p:
                k_kcb = 1.0
            energy = load_annual_energy_metrics(conn, c, sdm, sd_c, eff_ed)

            from app.services.lv_repair_engine import load_station_poles_and_loads, parse_topo_override
            poles = poles_by_st.get(c) or []
            loads_c = loads_by_st.get(c, {})
            if not poles:
                poles, loads_c, _ = load_station_poles_and_loads(conn, c)
            ov_row_inv = conn.execute("SELECT override_json FROM lv_topology_overrides WHERE ma_diem_do=?", (c,)).fetchone()
            has_added_p = bool(ov_row_inv and parse_topo_override(ov_row_inv["override_json"]).get("added_poles"))
            max_rad_m = 0.0
            feeder_radii_m: Dict[str, float] = {}
            total_lv_km = 0.0
            max_vdrop = 0.0
            loss_kw = 0.0
            bfs_loss_yr = 0.0

            if (poles or has_added_p) and s_max > 0:
                summary["with_lv_grid"] += 1
                p95 = _load_station_p95_peak(conn, c, sd_c, eff_ed) or s_max
                vt12 = _load_vt12_ratios(conn, c, sd_c, eff_ed, ref_peak_kva=s_max)
                tree = _build_lv_tree_and_bfs(
                    poles, loads_c, s_max, st["lat"], st["lon"],
                    CONDUCTOR_SPECS["ABC70"], cosfi=cosphi, branch_spec=CONDUCTOR_SPECS["ABC50"],
                    conn=conn, ma_diem_do=c, ttht_ma_tram=st["ttht_ma_tram"] or "",
                    k_kcb=k_kcb, vdrop_cal_kva=p95, station_sdm_kva=sdm,
                    is_single_phase_station=is_1p,
                )
                geom = compute_feeder_radii_and_lengths(tree)
                max_rad_m = geom["max_radius_m"]
                feeder_radii_m = geom["feeder_radii_m"]
                total_lv_km = geom["total_lv_km"]
                max_vdrop = float(tree.get("max_vdrop_before_pct") or 0.0)
                loss_kw = float(tree.get("total_loss_before_kw") or 0.0)
                _, dpk, _ = _mba_lookup_spec(sdm)
                mba_cu_kw = dpk * ((s_max / sdm) ** 2)
                bfs_loss_yr = _calc_vt12_annual_kwh(loss_kw + mba_cu_kw, vt12)

            ov_flag = load_pct >= load_limit_pct
            rad_flag = max_rad_m > radius_limit_m
            vd_flag = max_vdrop > vdrop_limit_pct
            l_pct = energy["loss_pct"] if energy["has_energy_closure"] else (
                round((bfs_loss_yr / energy["tba_kwh_yr"]) * 100.0, 2) if energy["tba_kwh_yr"] > 0 else 0.0
            )
            l_kwh = energy["loss_kwh_yr"] if energy["has_energy_closure"] else round(bfs_loss_yr, 0)
            hl_flag = bool(
                (l_pct >= 5.0 and l_kwh >= 10000.0)
                or (l_pct >= 3.5 and l_kwh >= 20000.0)
                or (l_pct >= 3.0 and l_kwh >= 30000.0)
            )
            if ov_flag:
                summary["overloaded"] += 1
            if rad_flag:
                summary["radius_violation"] += 1
            if vd_flag:
                summary["vdrop_violation"] += 1
            if hl_flag:
                summary["high_loss"] += 1

            needs_inv = bool(ov_flag or rad_flag or vd_flag or hl_flag)
            if needs_inv:
                summary["needs_investment"] += 1
                rec = "Theo dõi / Nâng dây"
                est_capex_tr = 280.0
                if poles and s_max > 0:
                    try:
                        ev_c = evaluate_tba_investment(c)
                        r_type = ev_c.get("recommended_option_type")
                        ex_d = ev_c.get("executive_direction") or ""
                        r_opt = next((o for o in (ev_c.get("options") or []) if o.get("type") == r_type), None)
                        if ex_d.startswith("ƯU TIÊN 0 ĐỒNG"):
                            rec = "San tải 0 đồng (Tab 9)"
                            est_capex_tr = 0.0
                        elif r_type == "NEW_TBA":
                            rec = "Cấy mới TBA"
                            est_capex_tr = float(r_opt.get("capex_tr") or 720.0) if r_opt else 720.0
                        elif r_type == "HYBRID":
                            rec = "Cấy TBA + Nâng dây"
                            est_capex_tr = float(r_opt.get("capex_tr") or 800.0) if r_opt else 800.0
                        elif r_type == "RECONDUCTOR":
                            rec = "Nâng tiết diện / Kéo mạch 2"
                            est_capex_tr = float(r_opt.get("capex_tr") or 300.0) if r_opt else 300.0
                        elif r_type == "UPGRADE_MBA":
                            rec = "Nâng công suất MBA"
                            est_capex_tr = float(r_opt.get("capex_tr") or 280.0) if r_opt else 280.0
                    except Exception:
                        if ov_flag and (rad_flag or vd_flag):
                            rec, est_capex_tr = "Cấy mới TBA", 750.0
                        elif rad_flag or vd_flag:
                            rec, est_capex_tr = ("Cấy mới TBA", 720.0) if max_rad_m > radius_limit_m * 1.15 else ("Nâng tiết diện / Kéo mạch 2", 350.0)
                        elif ov_flag:
                            rec, est_capex_tr = "Nâng công suất MBA", 300.0
                        else:
                            rec, est_capex_tr = "Nâng tiết diện / Kéo mạch 2", 280.0
                else:
                    if ov_flag:
                        rec, est_capex_tr = "Nâng công suất MBA", 300.0
            else:
                rec = "Bình thường"
                est_capex_tr = 0.0

            prio_score = (
                (40.0 if load_pct >= 100.0 else (20.0 if ov_flag else 0.0))
                + min(30.0, max(0.0, (max_rad_m - 400.0) / 25.0))
                + min(25.0, max(0.0, (max_vdrop - 4.0) * 3.0))
                + (20.0 if hl_flag else 0.0)
            )

            items.append({
                "ma_diem_do": c,
                "ten_tba": _format_tba_display_name(st["ten_tba"] or c, st),
                "xt": st["xt"] or "",
                "sdm_kva": sdm,
                "is_1p": is_1p,
                "s_max_kva": round(s_max, 1),
                "p_max_kw": p_max_kw,
                "cosphi": cosphi,
                "load_pct": load_pct,
                "pole_count": len(poles),
                "total_lv_km": total_lv_km,
                "max_radius_m": max_rad_m,
                "feeder_radii_m": feeder_radii_m,
                "max_vdrop_pct": round(max_vdrop, 2),
                "loss_kw": round(loss_kw, 3),
                "bfs_loss_kwh_yr": round(bfs_loss_yr, 0),
                "cust_count": energy["cust_count"],
                "tba_kwh_yr": energy["tba_kwh_yr"],
                "cust_kwh_yr": energy["cust_kwh_yr"],
                "loss_kwh_yr": l_kwh,
                "loss_pct": l_pct,
                "flags": {
                    "overloaded": ov_flag,
                    "radius": rad_flag,
                    "vdrop": vd_flag,
                    "high_loss": hl_flag,
                },
                "recommended_action": rec,
                "est_capex_tr": est_capex_tr,
                "priority_score": round(prio_score, 1),
            })

        items.sort(key=lambda x: (-x["priority_score"], -x["load_pct"], -x["max_radius_m"]))
        portfolio_buckets: Dict[str, Dict[str, Any]] = {}
        tier_counts = {"urgent_2027": 0, "plan_2028": 0, "watch_2029": 0}
        total_est_capex_tr = 0.0
        for it in items:
            act = it["recommended_action"]
            if act == "Bình thường":
                continue
            b = portfolio_buckets.setdefault(act, {"action": act, "count": 0, "est_capex_tr": 0.0})
            b["count"] += 1
            b["est_capex_tr"] = round(b["est_capex_tr"] + float(it.get("est_capex_tr") or 0.0), 1)
            total_est_capex_tr += float(it.get("est_capex_tr") or 0.0)
            if it["priority_score"] >= 45.0:
                tier_counts["urgent_2027"] += 1
            elif it["priority_score"] >= 20.0:
                tier_counts["plan_2028"] += 1
            else:
                tier_counts["watch_2029"] += 1

        res_payload = {
            "db_rev": cur_db_rev,
            "summary": summary,
            "portfolio_summary": {
                "total_est_capex_ty": round(total_est_capex_tr / 1000.0, 2),
                "by_action": sorted(portfolio_buckets.values(), key=lambda x: -x["count"]),
                "tiers": tier_counts,
            },
            "stations": items,
        }
        _SCREEN_RESULT_CACHE[cache_key] = res_payload
        if cache_key == (80.0, 600.0, 5.0) and not os.getenv("VERCEL"):
            try:
                conn.execute(
                    "INSERT INTO app_settings(key, value_json) VALUES('lv_investment_screen_snapshot', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                    (json.dumps(res_payload, ensure_ascii=False),),
                )
                conn.commit()
            except Exception:
                pass
        return res_payload
    finally:
        conn.close()


def evaluate_tba_investment(
    ma_diem_do: str,
    new_tba_kva: Optional[int] = None,
    split_pole: Optional[str] = None,
    reconductor_wire: str = "ABC95_70",
    load_growth_pct: float = 5.0,
    financial_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run full Before/After BFS simulation + NPV/B/C/IRR/Thv appraisal for a target substation."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo TBA")

    conn = get_conn()
    try:
        st_row = conn.execute(
            "SELECT m.*, g.lat, g.lon, g.ttht_ma_tram, g.so_cot, g.ttht_ten_tram "
            "FROM master_tba m LEFT JOIN ttht_tba_gis g ON g.ma_diem_do=m.ma_diem_do "
            "WHERE m.ma_diem_do=? AND m.status='active'",
            (code,),
        ).fetchone()
        if not st_row:
            raise ValueError(f"Không tìm thấy trạm {code}")
        st = dict(st_row)
        lv_tba_coords_ev: Dict[str, Tuple[float, float]] = {}
        try:
            for r_lv in conn.execute(
                "SELECT ma_diem_do, lat, lon FROM ttht_lv_poles WHERE lk_type IN ('SPUBLIC','SPRIVATE') AND lat IS NOT NULL AND lon IS NOT NULL"
            ).fetchall():
                if r_lv["ma_diem_do"] not in lv_tba_coords_ev:
                    lv_tba_coords_ev[r_lv["ma_diem_do"]] = (float(r_lv["lat"]), float(r_lv["lon"]))
        except Exception:
            pass
        if code in lv_tba_coords_ev:
            st["lat"], st["lon"] = lv_tba_coords_ev[code]
        sdm = float(st.get("sdm") or 0.0)

        eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        cutoffs = _load_station_cutoff_dates(conn)
        sd_c = eff_sd
        if cutoffs.get(code) and cutoffs[code] > sd_c:
            sd_c = cutoffs[code]
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
        s_max = float(peaks.get(code, 0.0))
        cosphi = _load_station_cosphi(conn, code, sd_c, eff_ed)
        k_kcb, kpw = _load_station_imbalance(conn, code, sd_c, eff_ed)
        is_1p = _load_station_1p_map(conn, {code: sdm}).get(code, False)
        if is_1p:
            k_kcb, kpw = 1.0, 1.0
        p95 = _load_station_p95_peak(conn, code, sd_c, eff_ed) or s_max
        vt12 = _load_vt12_ratios(conn, code, sd_c, eff_ed, ref_peak_kva=s_max)
        energy = load_annual_energy_metrics(conn, code, sdm, sd_c, eff_ed)

        from app.services.lv_repair_engine import load_station_poles_and_loads, parse_topo_override
        poles, loads, _ = load_station_poles_and_loads(conn, code)
        ov_ev_r = conn.execute("SELECT override_json FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
        has_added_ev = bool(ov_ev_r and parse_topo_override(ov_ev_r["override_json"]).get("added_poles"))
        if not poles and not has_added_ev:
            raise ValueError(f"Trạm {code} chưa có dữ liệu lưới cột 0.4kV để mô phỏng")

        # Neighbor san-tải feasibility (Tab 9 integration via GPS proximity <= 0.65 km + tba_adjacency)
        adj_set = {
            r[0]
            for r in conn.execute(
                "SELECT ma_diem_do_b FROM tba_adjacency WHERE ma_diem_do_a=? UNION SELECT ma_diem_do_a FROM tba_adjacency WHERE ma_diem_do_b=?",
                (code, code),
            ).fetchall()
        }
        cand_nb_rows = conn.execute(
            """
            SELECT m.ma_diem_do, m.ten_tba, m.sdm, m.xt, g.lat, g.lon
            FROM master_tba m
            JOIN ttht_tba_gis g ON g.ma_diem_do = m.ma_diem_do
            WHERE m.ma_diem_do != ? AND m.status = 'active' AND m.tai_san = 'Ngành điện'
              AND g.lat IS NOT NULL AND g.lon IS NOT NULL
            """,
            (code,),
        ).fetchall()
        adj_rows = []
        cluster_candidates: List[Dict[str, Any]] = []
        if st.get("lat") and st.get("lon"):
            for r in cand_nb_rows:
                nb_lat, nb_lon = lv_tba_coords_ev.get(r["ma_diem_do"], (float(r["lat"]), float(r["lon"])))
                dkm = haversine_km(float(st["lat"]), float(st["lon"]), nb_lat, nb_lon)
                if dkm <= 0.90 or r["ma_diem_do"] in adj_set:
                    cluster_candidates.append({
                        "ma_diem_do": r["ma_diem_do"],
                        "ten_tba": r["ten_tba"],
                        "sdm": float(r["sdm"] or 0.0),
                        "xt": r["xt"] or "",
                        "lat": float(r["lat"]),
                        "lon": float(r["lon"]),
                        "dist_orig_km": dkm,
                    })
                if dkm <= 0.65 or r["ma_diem_do"] in adj_set:
                    adj_rows.append({"neighbor_code": r["ma_diem_do"], "distance_km": dkm, "ten_tba": r["ten_tba"], "sdm": r["sdm"], "xt": r["xt"]})
            adj_rows.sort(key=lambda x: x["distance_km"])
            adj_rows = adj_rows[:5]
        nb_codes = list({r["ma_diem_do"] for r in cluster_candidates} | {r["neighbor_code"] for r in adj_rows})
        nb_peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs) if nb_codes else {}
        nb_1p = _load_station_1p_map(conn, {r["ma_diem_do"]: float(r["sdm"] or 0.0) for r in cluster_candidates}) if nb_codes else {}
        for cc in cluster_candidates:
            nsdm_c = cc["sdm"]
            npk_c = float(nb_peaks.get(cc["ma_diem_do"], 0.0))
            cc["s_max_kva"] = round(npk_c, 1)
            cc["load_pct"] = round(npk_c / nsdm_c * 100.0, 1) if nsdm_c > 0 else 0.0
            cc["is_1p"] = nb_1p.get(cc["ma_diem_do"], False)
        transfer_neighbors: List[Dict[str, Any]] = []
        for r in adj_rows:
            nc = r["neighbor_code"]
            nsdm = float(r["sdm"] or 0.0)
            if nsdm <= 0:
                continue
            if (not is_1p) and nb_1p.get(nc, False):
                continue  # Cannot transfer 3P load onto 1P neighbor
            npeak = float(nb_peaks.get(nc, 0.0))
            nload_pct = round(npeak / nsdm * 100.0, 1)
            spare_kva = round(max(0.0, 0.80 * nsdm - npeak), 1)
            if spare_kva >= 10.0:
                transfer_neighbors.append({
                    "ma_diem_do": nc,
                    "ten_tba": _format_tba_display_name(r["ten_tba"] or nc, {"xt": r["xt"]}),
                    "dist_m": round(float(r["distance_km"] or 0.0) * 1000.0, 0),
                    "sdm_kva": nsdm,
                    "load_pct": nload_pct,
                    "spare_kva": spare_kva,
                })

        # Same-XT 22kV stations + real MV line nodes from PSSAdept snapshot for realistic MV spur estimation
        mv_pts = [
            (float(r["lat"]), float(r["lon"]))
            for r in conn.execute(
                "SELECT lat, lon FROM ttht_all_substations WHERE lat IS NOT NULL AND lon IS NOT NULL AND (xuattuyen=? OR matched_ma_diem_do=?)",
                (st.get("xt") or "", code),
            ).fetchall()
        ]
        mv_pts.extend(_load_mv_line_nodes(st.get("xt") or ""))

        tree = _build_lv_tree_and_bfs(
            poles, loads, s_max, st.get("lat"), st.get("lon"),
            CONDUCTOR_SPECS["ABC70"], cosfi=cosphi, branch_spec=CONDUCTOR_SPECS["ABC50"],
            conn=conn, ma_diem_do=code, ttht_ma_tram=st.get("ttht_ma_tram") or "",
            k_kcb=k_kcb, vdrop_cal_kva=p95, station_sdm_kva=sdm,
            is_single_phase_station=is_1p,
        )
    finally:
        conn.close()

    ctx = tree["_bfs_ctx"]
    pmap = tree["pole_map"]
    geom_bef = compute_feeder_radii_and_lengths(tree)
    loss_grid_bef = float(tree["total_loss_before_kw"])
    vdrop_bef = float(tree["max_vdrop_before_pct"])
    dp0_bef, dpk_bef, _ = _mba_lookup_spec(sdm)
    mba_cu_bef = dpk_bef * ((s_max / sdm) ** 2) if sdm > 0 else 0.0
    mba_fe_kwh_yr = dp0_bef * 8760.0

    options: List[Dict[str, Any]] = []
    f_params = {**INVESTMENT_UNIT_COSTS, **(financial_params or {}), "load_growth_rate": max(0.01, float(load_growth_pct or 5.0) / 100.0)}

    # --- OPTION 1: Reconductoring / 2nd Circuit ABC (Anti-fragmentation + Scenario Classification) ---
    up_spec = CONDUCTOR_SPECS.get(reconductor_wire, CONDUCTOR_SPECS["ABC95_70"])
    up_r1 = float(up_spec.get("r1") or 999.0)
    sp_map_rec = dict(ctx["span_spec_map"])
    edge_lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    parent_lookup: Dict[Tuple[str, str], str] = {}
    target_nodes: List[Tuple[str, str]] = []
    for e in tree.get("edges") or []:
        if e.get("is_tie") or e.get("is_open_switch"):
            continue
        fd_e, fp_e, tp_e = e["feeder"], e["from"], e["to"]
        edge_lookup[(fd_e, tp_e)] = e
        parent_lookup[(fd_e, tp_e)] = fp_e
        if float(e.get("loading_pct") or 0.0) >= 55.0 or float(e.get("vdrop_to_pct") or 0.0) > 4.0:
            target_nodes.append((fd_e, tp_e))

    upgrade_keys: Set[Tuple[str, str]] = set()
    for fd_t, tp_t in target_nodes:
        cur_k = (fd_t, tp_t)
        guard = 0
        while cur_k in parent_lookup and guard < 120:
            upgrade_keys.add(cur_k)
            par_p = parent_lookup[cur_k]
            cur_k = (fd_t, par_p)
            guard += 1

    # Anti-fragmentation & Scenario detection: check whether head-of-feeder trunk is already healthy
    head_healthy_fds: Set[str] = set()
    head_root_edges: Set[Tuple[str, str]] = set()
    for fd_chk, ord_chk in (ctx.get("orders") or {}).items():
        if fd_chk == "TBA_TU" or not ord_chk:
            continue
        for cur_c, _, dpt_c in ord_chk:
            if dpt_c <= 2:
                head_root_edges.add((fd_chk, cur_c))
        head_edges = [edge_lookup.get((fd_chk, cur_c)) for cur_c, _, dpt_c in ord_chk if dpt_c <= 2 and (fd_chk, cur_c) in edge_lookup]
        if head_edges and all(
            float(he.get("loading_pct") or 0.0) < 28.0
            and float(he.get("vdrop_to_pct") or 0.0) < 1.2
            and (he.get("wire_type") or "") in ("ABC95", "ABC120", "ABC95_70", "ABC95_95")
            for he in head_edges if he
        ):
            head_healthy_fds.add(fd_chk)

    rec_km = 0.0
    seen_rec_edges: Set[Tuple[str, str]] = set()
    rec_edges_list: List[List[str]] = []
    rec_spans_raw: List[Dict[str, Any]] = []
    has_head_upgrade = False
    has_parallel_express = False
    for fd_e, to_p in upgrade_keys:
        e = edge_lookup.get((fd_e, to_p))
        if not e:
            continue
        from_p = e["from"]
        old_w_e = e.get("wire_type") or "ABC70"
        eff_new_w, added_w, method_str, is_par_step = _resolve_reconductor_step(old_w_e, reconductor_wire)
        new_sp_e = CONDUCTOR_SPECS.get(eff_new_w, up_spec)
        cur_sp = sp_map_rec.get((fd_e, to_p)) or sp_map_rec.get(to_p) or CONDUCTOR_SPECS.get(old_w_e, CONDUCTOR_SPECS["ABC70"])
        if float(new_sp_e.get("r1") or 999.0) >= float(cur_sp.get("r1") or 999.0):
            continue
        # Only upgrade spans carrying meaningful load/drop (skip 0-15A dead-end tails where upgrading saves <0.05% Vd)
        i_e_val = float(e.get("i_amp") or 0.0)
        ld_e_val = float(e.get("loading_pct") or 0.0)
        vd_e_val = float(e.get("vdrop_to_pct") or 0.0)
        if i_e_val < 18.0 and ld_e_val < 12.0:
            continue
        if fd_e in head_healthy_fds and ld_e_val < 25.0 and vd_e_val < 1.5:
            continue  # Scenario C: head trunk already healthy (>=ABC95, <28% load), upgrade bottleneck branch only
        if is_par_step:
            has_parallel_express = True
        if (fd_e, to_p) in head_root_edges:
            has_head_upgrade = True
        sp_map_rec[(fd_e, to_p)] = new_sp_e
        sp_map_rec[to_p] = new_sp_e
        rec_edges_list.append([from_p, to_p])
        ek = tuple(sorted((from_p, to_p)))
        if ek not in seen_rec_edges:
            seen_rec_edges.add(ek)
            l_m_r = float(e.get("length_m") or 40.0)
            rec_km += l_m_r / 1000.0
            wire_rate_tr = float((f_params.get("lv_recond_by_wire_tr") or {}).get(added_w, f_params["lv_recond_per_km_tr"]))
            span_dir_tr = (l_m_r / 1000.0) * wire_rate_tr
            rec_spans_raw.append({
                "feeder": fd_e,
                "from": from_p,
                "to": to_p,
                "length_m": round(l_m_r, 0),
                "old_wire": old_w_e,
                "new_wire": eff_new_w,
                "added_wire": added_w,
                "is_parallel": is_par_step,
                "method": method_str,
                "i_amp": round(i_e_val, 1),
                "vdrop_before_pct": round(vd_e_val, 2),
                "_direct_tr": span_dir_tr,
                "capex_tr": round(span_dir_tr * float(f_params["indirect_factor"]), 2),
            })
    if rec_km > 0.02:
        bfs_rec = _run_radial_bfs(
            pmap, ctx["children"], ctx["orders"], ctx["own_kva"], ctx["own_c3"],
            ctx["span_km_map"], CONDUCTOR_SPECS["ABC70"], cosfi=cosphi,
            shared_poles_map=ctx.get("shared_poles_map"), span_spec_map=sp_map_rec,
            k_kcb=k_kcb, v_root_pu=ctx["v_root_pu"], is_single_phase_station=is_1p,
        )
        aft_vd_fd = bfs_rec.get("vdrop_by_fd") or {}
        aft_vd_pole = bfs_rec.get("vdrop_by_pole") or {}
        for sp_r in rec_spans_raw:
            v_aft_val = aft_vd_fd.get((sp_r["feeder"], sp_r["to"]), aft_vd_pole.get(sp_r["to"], sp_r["vdrop_before_pct"]))
            sp_r["vdrop_after_pct"] = round(float(v_aft_val), 2)
        rec_spans_raw.sort(key=lambda x: (x["feeder"], x["vdrop_before_pct"]))

        # Group contiguous spans into Engineering Design Segments + compute multi-wire Material BOM
        rec_segments: List[Dict[str, Any]] = []
        for sp_r in rec_spans_raw:
            if (
                rec_segments
                and rec_segments[-1]["feeder"] == sp_r["feeder"]
                and rec_segments[-1]["end_pole"] == sp_r["from"]
                and rec_segments[-1]["old_wire"] == sp_r["old_wire"]
                and rec_segments[-1]["new_wire"] == sp_r["new_wire"]
            ):
                seg = rec_segments[-1]
                seg["end_pole"] = sp_r["to"]
                seg["spans_count"] += 1
                seg["length_m"] += sp_r["length_m"]
                seg["i_min_a"] = min(seg["i_min_a"], sp_r["i_amp"])
                seg["i_max_a"] = max(seg["i_max_a"], sp_r["i_amp"])
                seg["vdrop_after_end"] = sp_r["vdrop_after_pct"]
                seg["capex_tr"] = round(seg["capex_tr"] + sp_r["capex_tr"], 2)
            else:
                rec_segments.append({
                    "feeder": sp_r["feeder"],
                    "start_pole": sp_r["from"],
                    "end_pole": sp_r["to"],
                    "spans_count": 1,
                    "length_m": sp_r["length_m"],
                    "old_wire": sp_r["old_wire"],
                    "new_wire": sp_r["new_wire"],
                    "added_wire": sp_r["added_wire"],
                    "method": sp_r["method"],
                    "i_min_a": sp_r["i_amp"],
                    "i_max_a": sp_r["i_amp"],
                    "vdrop_before_start": sp_r["vdrop_before_pct"],
                    "vdrop_after_end": sp_r["vdrop_after_pct"],
                    "capex_tr": sp_r["capex_tr"],
                })

        total_m_net = sum(s["length_m"] for s in rec_spans_raw)
        n_poles_rec = len({s["from"] for s in rec_spans_raw} | {s["to"] for s in rec_spans_raw})
        n_segs = len(rec_segments)
        by_added_cable: Dict[str, float] = defaultdict(float)
        par_poles: Set[str] = set()
        for s in rec_spans_raw:
            by_added_cable[s["added_wire"]] += s["length_m"]
            if s.get("is_parallel"):
                par_poles.update((s["from"], s["to"]))
        rec_bom: List[Dict[str, Any]] = []
        for cw_k, cw_m in sorted(by_added_cable.items()):
            w_lbl = f"Cáp vặn xoắn ABC 4x{cw_k.replace('ABC', '')}" if cw_k.startswith("ABC") else cw_k
            rec_bom.append({"item": w_lbl, "unit": "m", "qty": round(cw_m * 1.05, 0), "note": f"Chiều dài tuyến {cw_m:.0f}m + 5% độ võng/đấu nối"})
        rec_bom.extend([
            {"item": "Bộ kẹp néo + khóa néo cáp ABC", "unit": "bộ", "qty": max(2, n_segs * 2), "note": "Đầu/cuối các đoạn tuyến & cột góc"},
            {"item": "Bộ kẹp treo trung gian cáp ABC", "unit": "bộ", "qty": max(0, n_poles_rec - n_segs * 2), "note": "Các cột đỡ thẳng dọc tuyến"},
            {"item": "Kẹp rẽ nhánh cách điện IPC", "unit": "cái", "qty": len(par_poles) * 4 if par_poles else max(4, n_segs * 4), "note": "Đấu lèo mạch 2 / rẽ nhánh 3P+N"},
            {"item": "Bộ tiếp địa lặp lại 0.4kV (R ≤ 10 Ω)", "unit": "bộ", "qty": max(1, int(total_m_net // 200)), "note": "Chu kỳ ~200m/điểm"},
        ])
        rec_scenario = (
            "Kịch bản B (Express Feeder / Mạch 2): Kéo mạch 2 từ Tủ tổng TBA đi song song tới nút chia tải (ưu tiên tách lèo giữa tuyến nếu cột chịu lực tốt)"
            if (has_parallel_express and has_head_upgrade)
            else (
                "Kịch bản A (Nghẽn đầu nguồn): Kéo đồng bộ từ Tủ tổng TBA tới hết đoạn trục chính mang tải cao"
                if has_head_upgrade
                else "Kịch bản C (Đầu nguồn khỏe): Không kéo lại từ TBA, chỉ thay đồng bộ trọn nhánh rẽ bị nghẽn"
            )
        )
        rec_construction_note = (
            f"{rec_scenario}. Gộp thành {n_segs} đoạn tuyến liên tục (tránh vá manh mún); kiểm tra khả năng chịu lực cột BTLT & tăng cường néo hãm tại cột đầu/cuối/góc trước khi căng mạch 2."
            if par_poles
            else f"{rec_scenario}. Gộp thành {n_segs} đoạn tuyến liên tục; cắt điện từng lộ hoặc thi công thay dây có giá đỡ tạm, thu hồi dây cũ nhập kho."
        )
        loss_rec_kw = float(bfs_rec["total_loss_kw"])
        vdrop_rec = float(bfs_rec["max_vdrop_pct"])
        saved_kw_rec = max(0.0, loss_grid_bef - loss_rec_kw)
        saved_kwh_rec = _calc_vt12_annual_kwh(saved_kw_rec, vt12)
        direct_rec = round(sum(float(sp_r.pop("_direct_tr", 0.0)) for sp_r in rec_spans_raw), 2)
        capex_rec = round(direct_rec * float(f_params["indirect_factor"]), 2)
        vd_rel_rec = max(0.0, min(1.0, (vdrop_bef - vdrop_rec) / max(0.5, vdrop_bef - 4.5))) if vdrop_bef > 5.0 else 0.0
        extra_sales_rec = (max(0.0, (s_max * 0.04) * cosphi * 3500.0) * vd_rel_rec) if vd_rel_rec > 0.05 else 0.0
        fin_rec = calc_financial_metrics(capex_rec, saved_kwh_rec, extra_sales_kwh_yr=extra_sales_rec, params=f_params)
        options.append({
            "type": "RECONDUCTOR",
            "title": f"Nâng tiết diện / Kéo mạch 2 trục chính ĐZHA ({reconductor_wire}, {rec_km:.3f} km)",
            "reconductor_scenario": rec_scenario,
            "reconductor_km": round(rec_km, 3),
            "reconductor_edges": rec_edges_list,
            "reconductor_spans": rec_spans_raw,
            "reconductor_segments": rec_segments,
            "reconductor_bom": rec_bom,
            "construction_note": rec_construction_note,
            "wire_type": reconductor_wire,
            "capex_tr": capex_rec,
            "capex_breakdown": {
                "equipment_tr": 0.0, "mv_tr": 0.0, "lv_tr": direct_rec,
                "indirect_tr": round(capex_rec - direct_rec, 2), "total_tr": capex_rec,
            },
            "before": {
                "sdm_kva": sdm, "s_max_kva": round(s_max, 1), "p_max_kw": round(s_max * cosphi, 1),
                "load_pct": round(s_max / sdm * 100.0, 1) if sdm > 0 else 0.0,
                "max_radius_m": geom_bef["max_radius_m"], "vdrop_pct": vdrop_bef, "grid_loss_kw": loss_grid_bef,
            },
            "after": {
                "sdm_kva": sdm, "s_max_kva": round(s_max, 1), "p_max_kw": round(s_max * cosphi, 1),
                "load_pct": round(s_max / sdm * 100.0, 1) if sdm > 0 else 0.0,
                "max_radius_m": geom_bef["max_radius_m"], "vdrop_pct": round(vdrop_rec, 2), "grid_loss_kw": round(loss_rec_kw, 3),
            },
            "saved_loss_kw": round(saved_kw_rec, 3),
            "saved_loss_kwh_yr": round(saved_kwh_rec, 0),
            "financial": fin_rec,
        })

    # --- OPTION 2: New Substation Splitting (Cấy mới TBA vào tâm phụ tải) ---
    cand_splits: List[Tuple[float, str, List[str], float]] = []
    sub_list_map = tree.get("pole_subtree_list") or {}
    sub_kva_map = tree.get("pole_subtree_kva") or {}
    sh_map = ctx.get("shared_poles_map") or {}

    if split_pole and split_pole in pmap:
        ds_p = sub_list_map.get(split_pole, [split_pole])
        cand_splits = [(0.0, split_pole, ds_p, float(sub_kva_map.get(split_pole, 0.0)))]
    else:
        bad_fds = {
            e["feeder"]
            for e in (tree.get("edges") or [])
            if not e.get("is_tie") and (float(e.get("vdrop_to_pct") or 0.0) > 5.0 or float(e.get("loading_pct") or 0.0) >= 55.0)
        }
        for fk, frad in (geom_bef.get("feeder_radii_m") or {}).items():
            if frad > 600.0:
                bad_fds.add(fk)
        p_fd_map = tree.get("pole_feeder") or {}
        by_fd_cands: Dict[str, List[Tuple[float, str, List[str], float]]] = defaultdict(list)
        # Dynamic balanced target cut: bring overloaded Old TBA down toward ~55% loading when possible
        target_cut_kva = max(0.30 * s_max, min(0.60 * s_max, s_max - 0.55 * sdm)) if sdm > 0 else 0.40 * s_max
        for sc_p, ds_p in sub_list_map.items():
            fd_p = p_fd_map.get(sc_p) or ""
            if fd_p == "TBA_TU" or len(ds_p) < 3:
                continue
            sk_v = float(sub_kva_map.get(sc_p, 0.0))
            if sk_v < max(10.0, 0.08 * s_max) or sk_v > 0.75 * s_max:
                continue
            score_c = abs(sk_v - target_cut_kva) + (15.0 if sc_p in sh_map else 0.0)
            by_fd_cands[fd_p].append((score_c, sc_p, ds_p, sk_v))
        # Take top 6 balanced cuts from every violating feeder first, then others
        for fd_k in sorted(by_fd_cands.keys(), key=lambda x: (0 if x in bad_fds else 1, -float((geom_bef.get("feeder_radii_m") or {}).get(x, 0.0)))):
            by_fd_cands[fd_k].sort(key=lambda x: x[0])
            cand_splits.extend(by_fd_cands[fd_k][:6])

    split_cands_meta: List[Dict[str, Any]] = [
        {"pole": sc_p, "feeder": (tree.get("pole_feeder") or {}).get(sc_p, ""), "load_kva": round(sk_v, 1), "poles_count": len(ds_p)}
        for _, sc_p, ds_p, sk_v in cand_splits[:15]
    ]

    best_new_tba: Optional[Dict[str, Any]] = None
    for _, sp_pole, ds_p, sk_new in cand_splits[:24]:
        ds_set = set(ds_p)
        rem_s_old = max(0.0, s_max - sk_new)
        new_sdm = int(new_tba_kva) if new_tba_kva else _select_standard_mba_size(sk_new, is_1p=is_1p)

        # Compute load-weighted GPS centroid of split subtree -> pick closest pole as New TBA hub
        w_sum, w_lat, w_lon = 0.0, 0.0, 0.0
        gps_ds = []
        for p_n in ds_p:
            po = pmap.get(p_n) or {}
            if po.get("lat") and po.get("lon"):
                w_n = max(0.5, float(ctx["own_kva"].get(p_n, 0.0)))
                w_sum += w_n
                w_lat += w_n * float(po["lat"])
                w_lon += w_n * float(po["lon"])
                gps_ds.append((p_n, float(po["lat"]), float(po["lon"])))
        if not gps_ds or w_sum <= 0:
            continue
        cent_lat, cent_lon = w_lat / w_sum, w_lon / w_sum
        hub_pole = min(gps_ds, key=lambda g: haversine_km(cent_lat, cent_lon, g[1], g[2]))[0]

        # 1) Remaining Old TBA grid after split
        v_root_old_aft = _calc_mba_vroot_pu(rem_s_old, sdm, cosphi)
        bfs_old_aft = _run_radial_bfs(
            pmap, ctx["children"], ctx["orders"], ctx["own_kva"], ctx["own_c3"],
            ctx["span_km_map"], CONDUCTOR_SPECS["ABC70"], cosfi=cosphi,
            excluded_nodes=ds_set, shared_poles_map=sh_map, span_spec_map=ctx["span_spec_map"],
            k_kcb=k_kcb, v_root_pu=v_root_old_aft, is_single_phase_station=is_1p,
        )
        # Remaining radius on Old TBA
        rem_max_rad = 0.0
        for fd_o, ord_o in ctx["orders"].items():
            if fd_o == "TBA_TU":
                continue
            d_m_map: Dict[str, float] = {}
            for cur_o, par_o, _ in ord_o:
                if cur_o in ds_set:
                    continue
                l_km = float(ctx["span_km_map"].get((fd_o, cur_o), ctx["span_km_map"].get(cur_o, 0.04)))
                d_o = (d_m_map[par_o] + l_km * 1000.0) if (par_o and par_o in d_m_map) else (l_km * 1000.0)
                d_m_map[cur_o] = d_o
                if d_o > rem_max_rad:
                    rem_max_rad = d_o

        # 2) New TBA grid re-rooted at hub_pole
        ds_adj: Dict[str, List[Tuple[str, float, Dict[str, Any]]]] = defaultdict(list)
        seen_ds_e: Set[Tuple[str, str]] = set()
        for fd_s, ord_s in ctx["orders"].items():
            for cur_s, par_s, _ in ord_s:
                if cur_s in ds_set and par_s in ds_set:
                    ek = tuple(sorted((cur_s, par_s)))
                    if ek in seen_ds_e:
                        continue
                    seen_ds_e.add(ek)
                    l_s = float(ctx["span_km_map"].get((fd_s, cur_s), ctx["span_km_map"].get(cur_s, 0.04)))
                    sp_s = ctx["span_spec_map"].get((fd_s, cur_s), ctx["span_spec_map"].get(cur_s, CONDUCTOR_SPECS["ABC70"]))
                    ds_adj[cur_s].append((par_s, l_s, sp_s))
                    ds_adj[par_s].append((cur_s, l_s, sp_s))

        new_orders: Dict[str, List[Tuple[str, Optional[str], int]]] = {"A": []}
        new_children: Dict[str, List[str]] = defaultdict(list)
        new_own_kva: Dict[str, float] = {}
        new_own_c3: Dict[str, int] = {}
        new_span_km: Dict[Any, float] = {}
        new_span_spec: Dict[Any, Dict[str, Any]] = {}
        new_dist_m: Dict[str, float] = {}
        q_new: deque[Tuple[str, Optional[str], int, float, Dict[str, Any]]] = deque([(hub_pole, None, 1, 0.02, CONDUCTOR_SPECS["ABC70"])])
        vis_new: Set[str] = set()
        while q_new:
            u_n, p_n, dpt_n, l_n, sp_n = q_new.popleft()
            if u_n in vis_new:
                continue
            vis_new.add(u_n)
            new_orders["A"].append((u_n, p_n, dpt_n))
            if p_n:
                new_children[p_n].append(u_n)
            new_own_kva[u_n] = float(ctx["own_kva"].get(u_n, 0.0))
            new_own_c3[u_n] = int(ctx["own_c3"].get(u_n, 0))
            new_span_km[u_n] = l_n
            new_span_spec[u_n] = sp_n
            new_dist_m[u_n] = (new_dist_m[p_n] + l_n * 1000.0) if (p_n and p_n in new_dist_m) else (l_n * 1000.0)
            for nb_n, l_edge, sp_edge in ds_adj.get(u_n, []):
                if nb_n not in vis_new:
                    q_new.append((nb_n, u_n, dpt_n + 1, l_edge, sp_edge))

        new_max_rad = max(new_dist_m.values(), default=0.0)
        v_root_new = _calc_mba_vroot_pu(sk_new, new_sdm, cosphi)
        bfs_new = _run_radial_bfs(
            pmap, new_children, new_orders, new_own_kva, new_own_c3,
            new_span_km, CONDUCTOR_SPECS["ABC70"], cosfi=cosphi,
            span_spec_map=new_span_spec, k_kcb=k_kcb, v_root_pu=v_root_new,
            is_single_phase_station=is_1p,
        )

        # Total loss delta (LV grids + MBA Cu + New MBA Fe core)
        dp0_new, dpk_new, _ = _mba_lookup_spec(new_sdm)
        mba_cu_old_aft = dpk_bef * ((rem_s_old / sdm) ** 2) if sdm > 0 else 0.0
        mba_cu_new_aft = dpk_new * ((sk_new / new_sdm) ** 2) if new_sdm > 0 else 0.0
        tot_var_bef = loss_grid_bef + mba_cu_bef
        tot_var_aft = float(bfs_old_aft["total_loss_kw"]) + float(bfs_new["total_loss_kw"]) + mba_cu_old_aft + mba_cu_new_aft
        saved_var_kw = tot_var_bef - tot_var_aft
        saved_kwh_net = _calc_vt12_annual_kwh(saved_var_kw, vt12) - (dp0_new * 8760.0)

        max_rad_aft = round(max(rem_max_rad, new_max_rad), 0)
        max_vd_aft = round(max(float(bfs_old_aft["max_vdrop_pct"]), float(bfs_new["max_vdrop_pct"])), 2)

        if mv_pts:
            nearest_mv_km = min(haversine_km(cent_lat, cent_lon, mlat, mlon) for mlat, mlon in mv_pts)
            mv_est_km = round(max(0.02, min(0.80, nearest_mv_km * 1.15)), 3)
        elif st.get("lat") and st.get("lon"):
            mv_est_km = round(max(0.05, min(0.80, haversine_km(cent_lat, cent_lon, float(st["lat"]), float(st["lon"])) * 1.15)), 3)
        else:
            mv_est_km = 0.25
        mv_snap_note = (
            f"Vị trí đặt gần trục 22kV hiện hữu (~{mv_est_km*1000:.0f}m), thuận lợi đấu nối trực tiếp giảm nhánh rẽ 22kV."
            if mv_est_km <= 0.12
            else f"Cần kéo nhánh rẽ 22kV khoảng {mv_est_km:.2f} km từ tuyến 22kV hiện hữu."
        )
        sp_po = pmap.get(sp_pole) or {}
        if sp_po.get("lat") and sp_po.get("lon") and hub_pole != sp_pole:
            lv_est_km = round(max(0.06, min(0.25, haversine_km(cent_lat, cent_lon, float(sp_po["lat"]), float(sp_po["lon"])) * 1.15)), 3)
        else:
            lv_est_km = 0.06
        base_tba_tr = float(f_params["new_tba_base_tr"].get(new_sdm, 430.0))
        mv_cost_tr = round(mv_est_km * float(f_params["mv_new_per_km_tr"]), 2)
        lv_cost_tr = round(lv_est_km * float(f_params["lv_new_per_km_tr"]), 2)
        direct_new = base_tba_tr + mv_cost_tr + lv_cost_tr
        capex_new = round(direct_new * float(f_params["indirect_factor"]), 2)
        # Incremental sales unlocked proportionally to actual bottleneck relief
        vd_rel_n = max(0.0, min(1.0, (vdrop_bef - max_vd_aft) / max(0.5, vdrop_bef - 4.5))) if vdrop_bef > 5.0 else 0.0
        ld_bef_pct = (s_max / sdm * 100.0) if sdm > 0 else 0.0
        ld_rel_n = max(0.0, min(1.0, (ld_bef_pct - (rem_s_old / sdm * 100.0)) / max(5.0, ld_bef_pct - 75.0))) if ld_bef_pct >= 80.0 else 0.0
        rel_n = max(vd_rel_n, ld_rel_n)
        extra_sales = max(0.0, (s_max * 0.05) * cosphi * 4000.0) * rel_n
        fin_new = calc_financial_metrics(capex_new, max(0.0, saved_kwh_net), extra_sales_kwh_yr=extra_sales, params=f_params)

        n_mv_poles = max(1, int(round(mv_est_km * 1000.0 / 60.0)))
        new_tba_bom = [
            {"item": f"MBA phân phối {new_sdm} kVA ({'1P 230V' if is_1p else '3P 22/0.4kV'}) + Giàn trạm/Tủ hạ áp", "unit": "trạm", "qty": 1, "note": f"Lắp đặt tại tâm phụ tải gần cột {hub_pole}"},
            {"item": "Đường dây 22kV nhánh rẽ đấu nối (Cáp bọc/ACSR + FCO + LA)", "unit": "m", "qty": round(mv_est_km * 1000.0 * 1.05, 0), "note": f"Khoảng cách ước tính tới lưới 22kV cùng XT ({mv_est_km:.2f} km) + 5%"},
            {"item": "Cột BTLT 12m/14m tuyến nhánh 22kV + xà sứ", "unit": "cột", "qty": n_mv_poles, "note": "Nhịp trung bình ~60m/cột"},
            {"item": "Cáp hạ áp xuất tuyến mới ABC 4x95 đấu vào lưới tách", "unit": "m", "qty": round(lv_est_km * 1000.0 * 1.05, 0), "note": f"Cấp điện cho vùng {len(ds_p)} cột tách từ {sp_pole}"},
            {"item": "Bộ kẹp néo cắt tách ranh giới + tiếp địa trạm (R ≤ 4 Ω)", "unit": "bộ", "qty": 2, "note": f"Cắt lèo/tách lưới vĩnh viễn tại cột {sp_pole}"},
        ]
        # Future inter-station load transfer & Tie-Point plan (for Tab 9 post-investment balancing)
        sp_fd = (tree.get("pole_feeder") or {}).get(sp_pole, "")
        sp_parent = parent_lookup.get((sp_fd, sp_pole), "")
        vd_old_at_parent = float((bfs_old_aft.get("vdrop_by_fd") or {}).get((sp_fd, sp_parent), (bfs_old_aft.get("vdrop_by_pole") or {}).get(sp_parent, 0.0))) if sp_parent else 0.0
        vd_new_at_sp = float((bfs_new.get("vdrop_by_pole") or {}).get(sp_pole, 0.0))
        old_ld_aft = round(rem_s_old / sdm * 100.0, 1) if sdm > 0 else 0.0
        new_ld_aft = round(sk_new / new_sdm * 100.0, 1) if new_sdm > 0 else 0.0
        new_spare_kva = round(max(0.0, 0.80 * new_sdm - sk_new), 1)
        old_spare_kva = round(max(0.0, 0.80 * sdm - rem_s_old), 1)
        hub_po = pmap.get(hub_pole) or {}
        h_lat = float(hub_po.get("lat") or cent_lat)
        h_lon = float(hub_po.get("lon") or cent_lon)
        cluster_relief = []
        for cc in cluster_candidates:
            if (not is_1p) and cc.get("is_1p"):
                continue
            d_hub_m = round(haversine_km(h_lat, h_lon, cc["lat"], cc["lon"]) * 1000.0, 0)
            if d_hub_m <= 480.0 and (cc["load_pct"] >= 65.0 or d_hub_m <= 350.0):
                cluster_relief.append({
                    "ma_diem_do": cc["ma_diem_do"],
                    "ten_tba": _format_tba_display_name(cc["ten_tba"] or cc["ma_diem_do"], {"xt": cc["xt"]}),
                    "dist_from_hub_m": d_hub_m,
                    "load_pct": cc["load_pct"],
                    "s_max_kva": cc["s_max_kva"],
                    "sdm_kva": cc["sdm"],
                })
        cluster_relief.sort(key=lambda x: (-x["load_pct"], x["dist_from_hub_m"]))

        tie_point_plan = {
            "tie_pole_new_side": sp_pole,
            "tie_pole_old_side": sp_parent or sp_pole,
            "feeder": sp_fd,
            "vdrop_diff_pct": round(abs(vd_old_at_parent - vd_new_at_sp), 2),
            "old_spare_after_kva": old_spare_kva,
            "new_spare_after_kva": new_spare_kva,
            "load_balance_gap_pct": round(abs(old_ld_aft - new_ld_aft), 1),
            "operation_note": (
                f"Giữ dây liên thông đặt Điểm mở thường xuyên (Tie-Point) giữa cột {sp_parent or sp_pole} (Trạm cũ, dư {old_spare_kva:.0f} kVA) "
                f"và cột {sp_pole} (Trạm mới {new_sdm} kVA, dư {new_spare_kva:.0f} kVA). Về sau có thể dịch điểm mở ±2 khoảng cột trên Tab 9 để san tải N-1 0 đồng."
            ),
        }

        new_tba_note = (
            f"Cắt tách {len(ds_p)} cột hạ lưu từ cột {sp_pole} ({sk_new:.1f} kVA) chuyển sang TBA mới {new_sdm} kVA đặt gần cột {hub_pole}. "
            f"{mv_snap_note} {tie_point_plan['operation_note']}"
        )

        cand_obj = {
            "type": "NEW_TBA",
            "title": f"Cấy mới TBA {new_sdm} kVA tại cột {hub_pole} (cắt tách tại {sp_pole}, {len(ds_p)} cột)",
            "split_pole": sp_pole,
            "hub_pole": hub_pole,
            "hub_lat": round(cent_lat, 6),
            "hub_lon": round(cent_lon, 6),
            "new_tba_sdm_kva": new_sdm,
            "split_poles_list": ds_p,
            "mv_spur_km": mv_est_km,
            "mv_snap_note": mv_snap_note,
            "tie_point_plan": tie_point_plan,
            "cluster_relief_neighbors": cluster_relief[:4],
            "design_bom": new_tba_bom,
            "construction_note": new_tba_note,
            "capex_tr": capex_new,
            "capex_breakdown": {
                "equipment_tr": round(base_tba_tr, 2), "mv_tr": mv_cost_tr, "lv_tr": lv_cost_tr,
                "indirect_tr": round(capex_new - direct_new, 2), "total_tr": capex_new,
            },
            "before": {
                "sdm_kva": sdm, "s_max_kva": round(s_max, 1), "p_max_kw": round(s_max * cosphi, 1),
                "load_pct": round(s_max / sdm * 100.0, 1) if sdm > 0 else 0.0,
                "max_radius_m": geom_bef["max_radius_m"], "vdrop_pct": vdrop_bef, "grid_loss_kw": loss_grid_bef,
            },
            "after": {
                "old_sdm_kva": sdm, "old_s_max_kva": round(rem_s_old, 1), "old_p_max_kw": round(rem_s_old * cosphi, 1),
                "old_load_pct": old_ld_aft,
                "new_sdm_kva": new_sdm, "new_s_max_kva": round(sk_new, 1), "new_p_max_kw": round(sk_new * cosphi, 1),
                "new_load_pct": new_ld_aft,
                "max_radius_m": max_rad_aft, "vdrop_pct": max_vd_aft,
                "grid_loss_kw": round(float(bfs_old_aft["total_loss_kw"]) + float(bfs_new["total_loss_kw"]), 3),
            },
            "saved_loss_kw": round(saved_var_kw, 3),
            "saved_loss_kwh_yr": round(saved_kwh_net, 0),
            "financial": fin_new,
            "_new_loss_kw": float(bfs_new["total_loss_kw"]),
            "_new_vd_pct": float(bfs_new["max_vdrop_pct"]),
            "_rank_key": (
                0 if (max_rad_aft <= 600.0 and max_vd_aft <= 5.0 and old_ld_aft <= 78.0 and new_ld_aft <= 78.0) else 1,
                0 if max_vd_aft <= 5.0 else 1,
                round(max_vd_aft, 1),
                round(max_rad_aft / 50.0),
                round(abs(old_ld_aft - new_ld_aft) / 10.0),
                -saved_kwh_net,
            ),
        }
        if best_new_tba is None or cand_obj["_rank_key"] < best_new_tba["_rank_key"]:
            best_new_tba = cand_obj

    if best_new_tba:
        new_grid_loss_h = float(best_new_tba.pop("_new_loss_kw", 0.0))
        new_grid_vd_h = float(best_new_tba.pop("_new_vd_pct", 0.0))
        best_new_tba.pop("_rank_key", None)
        options.append(best_new_tba)

        # --- OPTION 2B: HYBRID (NEW_TBA + Reconductoring remaining bottleneck feeders) ---
        if float(best_new_tba["after"]["vdrop_pct"]) > 5.0 and rec_km > 0.02:
            ds_best_set = set(best_new_tba["split_poles_list"])
            rem_rec_km = 0.0
            seen_h_e: Set[Tuple[str, str]] = set()
            sp_map_hyb = dict(ctx["span_spec_map"])
            for fd_e, to_p in upgrade_keys:
                if to_p in ds_best_set:
                    continue
                e = edge_lookup.get((fd_e, to_p))
                if not e:
                    continue
                cur_sp = sp_map_hyb.get((fd_e, to_p)) or sp_map_hyb.get(to_p) or CONDUCTOR_SPECS["ABC70"]
                if up_r1 >= float(cur_sp.get("r1") or 999.0):
                    continue
                sp_map_hyb[(fd_e, to_p)] = up_spec
                sp_map_hyb[to_p] = up_spec
                ek = tuple(sorted((e["from"], to_p)))
                if ek not in seen_h_e:
                    seen_h_e.add(ek)
                    rem_rec_km += float(e.get("length_m") or 40.0) / 1000.0
            if rem_rec_km > 0.02:
                rem_s_h = max(0.0, s_max - float(best_new_tba["after"]["new_s_max_kva"]))
                v_root_hyb = _calc_mba_vroot_pu(rem_s_h, sdm, cosphi)
                bfs_hyb_old = _run_radial_bfs(
                    pmap, ctx["children"], ctx["orders"], ctx["own_kva"], ctx["own_c3"],
                    ctx["span_km_map"], CONDUCTOR_SPECS["ABC70"], cosfi=cosphi,
                    excluded_nodes=ds_best_set, shared_poles_map=sh_map, span_spec_map=sp_map_hyb,
                    k_kcb=k_kcb, v_root_pu=v_root_hyb, is_single_phase_station=is_1p,
                )
                new_sdm_h = int(best_new_tba["new_tba_sdm_kva"])
                dp0_h, dpk_h, _ = _mba_lookup_spec(new_sdm_h)
                sk_new_h = float(best_new_tba["after"]["new_s_max_kva"])
                mba_cu_old_h = dpk_bef * ((rem_s_h / sdm) ** 2) if sdm > 0 else 0.0
                mba_cu_new_h = dpk_h * ((sk_new_h / new_sdm_h) ** 2) if new_sdm_h > 0 else 0.0
                tot_var_hyb_aft = float(bfs_hyb_old["total_loss_kw"]) + new_grid_loss_h + mba_cu_old_h + mba_cu_new_h
                saved_var_hyb_kw = (loss_grid_bef + mba_cu_bef) - tot_var_hyb_aft
                saved_kwh_hyb = _calc_vt12_annual_kwh(saved_var_hyb_kw, vt12) - (dp0_h * 8760.0)
                hyb_vd = round(max(new_grid_vd_h, float(bfs_hyb_old["max_vdrop_pct"])), 2)
                direct_rec_h = round(rem_rec_km * float(f_params["lv_recond_per_km_tr"]), 2)
                ind_rec_h = round(direct_rec_h * (float(f_params["indirect_factor"]) - 1.0), 2)
                capex_hyb = round(float(best_new_tba["capex_tr"]) + direct_rec_h * float(f_params["indirect_factor"]), 2)
                vd_rel_h = max(0.0, min(1.0, (vdrop_bef - hyb_vd) / max(0.5, vdrop_bef - 4.5))) if vdrop_bef > 5.0 else 0.0
                extra_sales_h = max(0.0, (s_max * 0.05) * cosphi * 4000.0) * vd_rel_h
                fin_hyb = calc_financial_metrics(capex_hyb, max(0.0, saved_kwh_hyb), extra_sales_kwh_yr=extra_sales_h, params=f_params)
                cb_b = best_new_tba["capex_breakdown"]
                options.append({
                    "type": "HYBRID",
                    "title": f"Kết hợp: Cấy TBA {new_sdm_h} kVA ({best_new_tba['hub_pole']}) + Nâng trục lộ còn lại ({rem_rec_km:.2f} km)",
                    "split_pole": best_new_tba["split_pole"],
                    "hub_pole": best_new_tba["hub_pole"],
                    "hub_lat": best_new_tba["hub_lat"],
                    "hub_lon": best_new_tba["hub_lon"],
                    "new_tba_sdm_kva": new_sdm_h,
                    "split_poles_list": best_new_tba["split_poles_list"],
                    "capex_tr": capex_hyb,
                    "capex_breakdown": {
                        "equipment_tr": cb_b["equipment_tr"],
                        "mv_tr": cb_b["mv_tr"],
                        "lv_tr": round(cb_b["lv_tr"] + direct_rec_h, 2),
                        "indirect_tr": round(cb_b["indirect_tr"] + ind_rec_h, 2),
                        "total_tr": capex_hyb,
                    },
                    "before": best_new_tba["before"],
                    "after": {
                        **best_new_tba["after"],
                        "vdrop_pct": hyb_vd,
                        "grid_loss_kw": round(float(bfs_hyb_old["total_loss_kw"]) + new_grid_loss_h, 3),
                    },
                    "saved_loss_kw": round(saved_var_hyb_kw, 3),
                    "saved_loss_kwh_yr": round(saved_kwh_hyb, 0),
                    "financial": fin_hyb,
                })

    # --- OPTION 3: MBA Capacity Upgrade (ONLY applicable if MBA is actually heavily loaded >= 75% AND radius <= 650m) ---
    sizes_list = (25, 50) if is_1p else (100, 160, 250, 400, 630)
    next_sizes = [sz for sz in sizes_list if sz > sdm]
    cur_load_pct = (s_max / sdm * 100.0) if sdm > 0 else 0.0
    if next_sizes and (cur_load_pct >= 75.0 or (not options)):
        up_sdm = next_sizes[0]
        dp0_up, dpk_up, _ = _mba_lookup_spec(up_sdm)
        mba_cu_up = dpk_up * ((s_max / up_sdm) ** 2) if up_sdm > 0 else 0.0
        v_root_up = _calc_mba_vroot_pu(s_max, up_sdm, cosphi)
        bfs_up = _run_radial_bfs(
            pmap, ctx["children"], ctx["orders"], ctx["own_kva"], ctx["own_c3"],
            ctx["span_km_map"], CONDUCTOR_SPECS["ABC70"], cosfi=cosphi,
            shared_poles_map=sh_map, span_spec_map=ctx["span_spec_map"],
            k_kcb=k_kcb, v_root_pu=v_root_up, is_single_phase_station=is_1p,
        )
        saved_kw_up = (loss_grid_bef + mba_cu_bef) - (float(bfs_up["total_loss_kw"]) + mba_cu_up)
        saved_kwh_up = _calc_vt12_annual_kwh(saved_kw_up, vt12) - ((dp0_up - dp0_bef) * 8760.0)
        direct_up = float(f_params["upgrade_mba_tr"].get(up_sdm, 250.0))
        capex_up = round(direct_up * float(f_params["indirect_factor"]), 2)
        extra_sales_up = max(0.0, (s_max * 0.05) * cosphi * 4000.0) if s_max / sdm >= 0.8 else 0.0
        fin_up = calc_financial_metrics(capex_up, max(0.0, saved_kwh_up), extra_sales_kwh_yr=extra_sales_up, params=f_params)
        up_bom = [
            {"item": f"MBA phân phối mới {up_sdm} kVA ({'1P' if is_1p else '3P 22/0.4kV'})", "unit": "máy", "qty": 1, "note": f"Thay thế MBA cũ {int(sdm)} kVA (thu hồi nhập kho)"},
            {"item": f"Aptomat tổng hạ áp (MCCB phù hợp {up_sdm} kVA) & Tủ phân phối", "unit": "bộ", "qty": 1, "note": "Kiểm tra dòng cắt & cáp tổng lên xuống MBA"},
            {"item": "Nhân công tháo lắp, thí nghiệm hiệu chỉnh & tiếp địa bổ sung", "unit": "gói", "qty": 1, "note": "Kiểm tra lại giá đỡ/bệ MBA hiện hữu"},
        ]
        options.append({
            "type": "UPGRADE_MBA",
            "title": f"Nâng công suất MBA {int(sdm)} → {up_sdm} kVA (lưu ý kiểm tra bán kính {geom_bef['max_radius_m']:.0f}m)",
            "new_sdm_kva": up_sdm,
            "design_bom": up_bom,
            "construction_note": f"Chỉ giải quyết quá tải thân máy ({int(sdm)} → {up_sdm} kVA); KHÔNG rút ngắn bán kính {geom_bef['max_radius_m']:.0f}m của đường dây 0.4kV.",
            "capex_tr": capex_up,
            "capex_breakdown": {
                "equipment_tr": round(direct_up, 2), "mv_tr": 0.0, "lv_tr": 0.0,
                "indirect_tr": round(capex_up - direct_up, 2), "total_tr": capex_up,
            },
            "before": {
                "sdm_kva": sdm, "s_max_kva": round(s_max, 1), "p_max_kw": round(s_max * cosphi, 1),
                "load_pct": round(s_max / sdm * 100.0, 1) if sdm > 0 else 0.0,
                "max_radius_m": geom_bef["max_radius_m"], "vdrop_pct": vdrop_bef, "grid_loss_kw": loss_grid_bef,
            },
            "after": {
                "sdm_kva": up_sdm, "s_max_kva": round(s_max, 1), "p_max_kw": round(s_max * cosphi, 1),
                "load_pct": round(s_max / up_sdm * 100.0, 1) if up_sdm > 0 else 0.0,
                "max_radius_m": geom_bef["max_radius_m"], "vdrop_pct": round(float(bfs_up["max_vdrop_pct"]), 2),
                "grid_loss_kw": round(float(bfs_up["total_loss_kw"]), 3),
            },
            "saved_loss_kw": round(saved_kw_up, 3),
            "saved_loss_kwh_yr": round(saved_kwh_up, 0),
            "financial": fin_up,
        })

    # Pick recommended optimal option (effective technical fix first, then compliance, then technical performance / NPV)
    rec_opt_type: Optional[str] = None
    if options:
        def _is_effective(o: Dict[str, Any]) -> bool:
            aft = o.get("after") or {}
            otype = o.get("type")
            rad_a = float(aft.get("max_radius_m") or 9999.0)
            vd_a = float(aft.get("vdrop_pct") or 99.0)
            ld_a = float(aft.get("old_load_pct") if otype in ("NEW_TBA", "HYBRID") else (aft.get("load_pct") or 0.0))
            if otype == "RECONDUCTOR":
                # Reconductoring cannot fix severe radius (>690m) and is useless if vdrop > 5% barely changed (<0.35%)
                if rad_a > 690.0:
                    return False
                if vdrop_bef > 5.0 and vd_a > 5.0 and (vdrop_bef - vd_a) < 0.35:
                    return False
                return True
            if otype in ("NEW_TBA", "HYBRID"):
                return (geom_bef["max_radius_m"] - rad_a) >= 60.0 or (vdrop_bef - vd_a) >= 0.4 or (cur_load_pct >= 75.0 and ld_a < 75.0)
            if otype == "UPGRADE_MBA":
                return cur_load_pct >= 75.0 and rad_a <= 650.0 and vd_a <= 5.0
            return True

        def _opt_score(o: Dict[str, Any]) -> Tuple[int, int, float, float, int, float, float]:
            aft = o.get("after") or {}
            rad_val = float(aft.get("max_radius_m") or 9999.0)
            vd_val = float(aft.get("vdrop_pct") or 99.0)
            ld_val = float(aft.get("old_load_pct") if o["type"] in ("NEW_TBA", "HYBRID") else (aft.get("load_pct") or 0.0))
            rad_ok = 0 if rad_val <= 600.0 else 1
            vd_ok = 0 if vd_val <= 5.0 else 1
            ld_ok = 0 if ld_val < 80.0 else 1
            eff_pen = 0 if _is_effective(o) else 1
            viol_cnt = rad_ok + vd_ok + ld_ok
            npv_v = float((o.get("financial") or {}).get("npv_tr") or -1e9)
            return (
                eff_pen,
                viol_cnt,
                round(vd_val, 1) if viol_cnt > 0 else 0.0,
                round(rad_val / 50.0) if viol_cnt > 0 else 0.0,
                0 if npv_v > 0 else 1,
                -npv_v,
                float(o.get("capex_tr") or 1e9),
            )

        rec_opt_type = min(options, key=_opt_score).get("type")

    # Build explicit Executive Action Plan (what to do step-by-step for this station)
    rec_o = next((o for o in options if o.get("type") == rec_opt_type), None)
    if transfer_neighbors and cur_load_pct >= 75.0 and geom_bef["max_radius_m"] <= 650.0:
        exec_dir = f"ƯU TIÊN 0 ĐỒNG: San tải qua Tab 9 sang {transfer_neighbors[0]['ten_tba']} (cách {transfer_neighbors[0]['dist_m']:.0f}m, dư {transfer_neighbors[0]['spare_kva']:.0f} kVA) trước khi đầu tư."
    elif rec_o:
        exec_dir = f"CHỐT HƯỚNG ĐTXD: {rec_o['title']} (TMĐT {rec_o['capex_tr']:.1f} Tr.đ). {'KHÔNG nâng công suất MBA cũ vì tải hiện tại chỉ ' + str(round(cur_load_pct, 1)) + '%.' if cur_load_pct < 75.0 else 'KHÔNG cần nâng công suất MBA cũ nếu đã cấy TBA tách tải.'}"
    else:
        exec_dir = "Tiếp tục theo dõi vận hành, cân pha định kỳ."

    # Per-feeder diagnostic summary (accounting both shared trunk + dedicated spans per feeder)
    pole_own_kva_map = {p_d["so_cot"]: float(p_d.get("own_kva") or 0.0) for p_d in (tree.get("poles_detail") or [])}
    pole_vd_map = {p_d["so_cot"]: float(p_d.get("vdrop_pct") or 0.0) for p_d in (tree.get("poles_detail") or [])}
    edge_i_map = {(e_d["feeder"], e_d["to"]): e_d for e_d in (tree.get("edges") or []) if not e_d.get("is_tie")}
    mult_fd = 2.0 if is_1p else (3.0 * max(1.0, float(k_kcb)))

    feeder_diagnostics: List[Dict[str, Any]] = []
    for fd_k in sorted(ctx.get("orders") or {}):
        if fd_k == "TBA_TU":
            continue
        ord_fd = ctx["orders"][fd_k]
        if not ord_fd:
            continue
        shared_km = 0.0
        own_km = 0.0
        load_fd = 0.0
        max_vd_fd = 0.0
        loss_fd = 0.0
        for cur_f, par_f, _ in ord_fd:
            l_km_f = float(ctx["span_km_map"].get((fd_k, cur_f), ctx["span_km_map"].get(cur_f, 0.04)))
            sh_cnt = len(sh_map.get(cur_f, ()))
            if sh_cnt >= 2:
                shared_km += l_km_f
                load_fd += pole_own_kva_map.get(cur_f, 0.0) / float(sh_cnt)
            else:
                own_km += l_km_f
                load_fd += pole_own_kva_map.get(cur_f, 0.0)
            max_vd_fd = max(max_vd_fd, pole_vd_map.get(cur_f, 0.0))
            ed_f = edge_i_map.get((fd_k, cur_f))
            if ed_f:
                i_e = float(ed_f.get("i_amp") or 0.0)
                r1_e = float((CONDUCTOR_SPECS.get(ed_f.get("wire_type") or "ABC70") or CONDUCTOR_SPECS["ABC70"]).get("r1") or 0.443)
                seg_loss = (mult_fd * (i_e ** 2) * (r1_e * l_km_f)) / 1000.0
                loss_fd += seg_loss / float(max(1, sh_cnt))
        feeder_diagnostics.append({
            "feeder": fd_k,
            "poles_count": len(ord_fd),
            "shared_km": round(shared_km, 3),
            "own_km": round(own_km, 3),
            "length_km": round(shared_km + own_km, 3),
            "max_radius_m": geom_bef["feeder_radii_m"].get(fd_k, 0.0),
            "load_kva": round(load_fd, 1),
            "max_vdrop_pct": round(max_vd_fd, 2),
            "loss_kw": round(loss_fd, 3),
        })

    # 2029 Forecast (3-year horizon at load_growth_pct)
    g_yr = max(0.01, float(load_growth_pct or 5.0) / 100.0)
    mult_2029 = (1.0 + g_yr) ** 3
    s_max_2029 = round(s_max * mult_2029, 1)
    load_2029 = round((s_max_2029 / sdm * 100.0), 1) if sdm > 0 else 0.0
    vdrop_2029 = round(vdrop_bef * mult_2029, 2)

    # Decision Matrix & Verdict
    criteria_matrix = []
    for o in options:
        aft = o.get("after") or {}
        fin = o.get("financial") or {}
        ld_a = float(aft.get("old_load_pct") if o["type"] in ("NEW_TBA", "HYBRID") else (aft.get("load_pct") or 0.0))
        rad_a = float(aft.get("max_radius_m") or 9999.0)
        vd_a = float(aft.get("vdrop_pct") or 99.0)
        criteria_matrix.append({
            "type": o["type"],
            "load_ok": ld_a < 80.0,
            "rad_ok": rad_a <= 600.0,
            "vdrop_ok": vd_a <= 5.0,
            "fin_ok": bool(fin.get("is_feasible")),
        })

    # Voltage drop profile along the worst feeder (distance_m vs vdrop_pct)
    worst_fd_key = max(feeder_diagnostics, key=lambda x: (x["max_vdrop_pct"], x["max_radius_m"]))["feeder"] if feeder_diagnostics else ""
    pole_vd_map = {p_d["so_cot"]: float(p_d.get("vdrop_pct") or 0.0) for p_d in (tree.get("poles_detail") or [])}
    voltage_profile: List[Dict[str, Any]] = []
    if worst_fd_key and worst_fd_key in (ctx.get("orders") or {}):
        d_acc: Dict[str, float] = {}
        for cur_v, par_v, _ in ctx["orders"][worst_fd_key]:
            l_m_v = float(ctx["span_km_map"].get((worst_fd_key, cur_v), ctx["span_km_map"].get(cur_v, 0.04))) * 1000.0
            d_acc[cur_v] = (d_acc[par_v] + l_m_v) if (par_v and par_v in d_acc) else l_m_v
            voltage_profile.append({
                "pole": cur_v,
                "dist_m": round(d_acc[cur_v], 0),
                "vdrop_pct": round(pole_vd_map.get(cur_v, 0.0), 2),
            })
        voltage_profile.sort(key=lambda x: x["dist_m"])

    return {
        "station": {
            "ma_diem_do": code,
            "ten_tba": _format_tba_display_name(st.get("ten_tba") or code, st),
            "xt": st.get("xt") or "",
            "lat": st.get("lat"),
            "lon": st.get("lon"),
            "sdm_kva": sdm,
            "is_1p": is_1p,
            "s_max_kva": round(s_max, 1),
            "p_max_kw": round(s_max * cosphi, 1),
            "cosphi": cosphi,
            "load_pct": round(s_max / sdm * 100.0, 1) if sdm > 0 else 0.0,
            "max_radius_m": geom_bef["max_radius_m"],
            "feeder_radii_m": geom_bef["feeder_radii_m"],
            "total_lv_km": geom_bef["total_lv_km"],
            "max_vdrop_pct": vdrop_bef,
            "grid_loss_kw": loss_grid_bef,
            "mba_fe_kwh_yr": round(mba_fe_kwh_yr, 0),
            **energy,
        },
        "recommended_option_type": rec_opt_type,
        "executive_direction": exec_dir,
        "split_candidates": split_cands_meta,
        "feeder_diagnostics": feeder_diagnostics,
        "transfer_feasibility": {
            "can_transfer": len(transfer_neighbors) > 0,
            "neighbors": transfer_neighbors,
        },
        "forecast_2029": {
            "growth_pct": round(g_yr * 100.0, 1),
            "s_max_2029_kva": s_max_2029,
            "load_pct_2029": load_2029,
            "vdrop_2029_pct": vdrop_2029,
            "will_overload_2029": load_2029 >= 80.0,
        },
        "criteria_matrix": criteria_matrix,
        "voltage_profile": {"feeder": worst_fd_key, "points": voltage_profile[:40]},
        "options": options,
        "edges": tree.get("edges") or [],
        "poles_detail": tree.get("poles_detail") or [],
    }


def build_lv_investment_docx_bytes(eval_data: Dict[str, Any]) -> bytes:
    """Generate an executive EVNCPC 0.4kV Investment Appraisal report (.docx)."""
    import io
    from docx import Document

    st = eval_data.get("station") or {}
    fds = eval_data.get("feeder_diagnostics") or []
    opts = eval_data.get("options") or []
    rec_type = eval_data.get("recommended_option_type")

    doc = Document()
    doc.add_heading(f"BÁO CÁO THẨM ĐỊNH ĐTXD LƯỚI HẠ ÁP 0.4kV — {st.get('ten_tba', '')}", level=1)
    doc.add_paragraph(
        f"Mã ĐĐ: {st.get('ma_diem_do', '')} | Xuất tuyến: {st.get('xt', '')} | "
        f"Sđm: {st.get('sdm_kva', 0)} kVA ({'1P 230V' if st.get('is_1p') else '3P 400V'}) | "
        f"Ngày lập: {datetime.now().strftime('%d/%m/%Y')}"
    )
    doc.add_heading("1. Hiện trạng vận hành & Chẩn đoán từng lộ", level=2)
    doc.add_paragraph(
        f"Phụ tải đỉnh 30 ngày: {st.get('s_max_kva', 0)} kVA ({st.get('load_pct', 0)}% Sđm) | "
        f"Bán kính max: {st.get('max_radius_m', 0)} m | Sụt áp cuối nguồn: {st.get('max_vdrop_pct', 0)}% | "
        f"Tổn thất lưới BFS: {st.get('grid_loss_kw', 0)} kW | Tổng chiều dài ĐZHA: {st.get('total_lv_km', 0)} km | "
        f"Số khách hàng: {st.get('cust_count', 0)}"
    )
    if fds:
        tbl_f = doc.add_table(rows=1, cols=7)
        tbl_f.style = "Table Grid"
        hdr = ["Lộ", "Số cột", "Chiều dài (km)", "Bán kính (m)", "Tải (kVA)", "Sụt áp (%)", "Tổn thất (kW)"]
        for idx, h in enumerate(hdr):
            tbl_f.rows[0].cells[idx].text = h
        for f in fds:
            row = tbl_f.add_row().cells
            row[0].text = f"Lộ {f.get('feeder', '')}"
            row[1].text = str(f.get("poles_count", 0))
            row[2].text = str(f.get("length_km", 0))
            row[3].text = str(f.get("max_radius_m", 0))
            row[4].text = str(f.get("load_kva", 0))
            row[5].text = str(f.get("max_vdrop_pct", 0))
            row[6].text = str(f.get("loss_kw", 0))

    doc.add_heading("2. So sánh Phương án Kỹ thuật & Hiệu quả Tài chính (15 năm)", level=2)
    if opts:
        tbl_o = doc.add_table(rows=1, cols=8)
        tbl_o.style = "Table Grid"
        hdr_o = ["Phương án", "TMĐT (Tr.đ)", "Bán kính sau ĐT", "Sụt áp sau ĐT", "TTĐN giảm (kWh/năm)", "NPV (Tr.đ)", "B/C", "IRR (%)"]
        for idx, h in enumerate(hdr_o):
            tbl_o.rows[0].cells[idx].text = h
        for o in opts:
            fin = o.get("financial") or {}
            aft = o.get("after") or {}
            row = tbl_o.add_row().cells
            mark = " [KHUYẾN NGHỊ]" if o.get("type") == rec_type else ""
            row[0].text = f"{o.get('title', '')}{mark}"
            row[1].text = str(o.get("capex_tr", 0))
            row[2].text = f"{aft.get('max_radius_m', 0)} m"
            row[3].text = f"{aft.get('vdrop_pct', 0)}%"
            row[4].text = str(o.get("saved_loss_kwh_yr", 0))
            row[5].text = str(fin.get("npv_tr", 0))
            row[6].text = str(fin.get("bc_ratio", 0))
            row[7].text = f"{fin.get('irr_pct', 0)}%"

    rec_opt = next((o for o in opts if o.get("reconductor_segments") or o.get("reconductor_spans")), None)
    if rec_opt:
        if rec_opt.get("reconductor_segments"):
            doc.add_heading("3. Phương án Thiết kế Nâng tiết diện theo Đoạn tuyến & Tổng hợp Vật tư", level=2)
            if rec_opt.get("construction_note"):
                doc.add_paragraph(f"Lưu ý thi công: {rec_opt['construction_note']}")
            tbl_g = doc.add_table(rows=1, cols=7)
            tbl_g.style = "Table Grid"
            for idx, h in enumerate(["Lộ", "Đoạn tuyến", "Số khoảng", "Dài (m)", "Dây cũ → Mới", "Biện pháp", "I max (A)"]):
                tbl_g.rows[0].cells[idx].text = h
            for sg in rec_opt["reconductor_segments"]:
                row = tbl_g.add_row().cells
                row[0].text = str(sg["feeder"])
                row[1].text = f"{sg['start_pole']} → {sg['end_pole']}"
                row[2].text = str(sg["spans_count"])
                row[3].text = str(sg["length_m"])
                row[4].text = f"{sg['old_wire']} → {sg['new_wire']}"
                row[5].text = str(sg["method"])
                row[6].text = str(sg["i_max_a"])
        if rec_opt.get("reconductor_bom"):
            doc.add_heading("4. Bảng Tổng hợp Vật tư Thiết kế dự kiến (BOM)", level=2)
            tbl_b = doc.add_table(rows=1, cols=4)
            tbl_b.style = "Table Grid"
            for idx, h in enumerate(["Vật tư thiết bị", "ĐVT", "Khối lượng", "Ghi chú định mức"]):
                tbl_b.rows[0].cells[idx].text = h
            for bm in rec_opt["reconductor_bom"]:
                row = tbl_b.add_row().cells
                row[0].text = str(bm["item"])
                row[1].text = str(bm["unit"])
                row[2].text = str(bm["qty"])
                row[3].text = str(bm["note"])
        if rec_opt.get("reconductor_spans"):
            doc.add_heading("5. Chi tiết từng Khoảng cột", level=2)
            tbl_s = doc.add_table(rows=1, cols=8)
            tbl_s.style = "Table Grid"
            for idx, h in enumerate(["Lộ", "Khoảng cột", "Dài (m)", "Dây cũ", "Dây mới", "Biện pháp", "I (A)", "ΔU trước→sau (%)"]):
                tbl_s.rows[0].cells[idx].text = h
            for sp in rec_opt["reconductor_spans"][:80]:
                row = tbl_s.add_row().cells
                row[0].text = str(sp.get("feeder", ""))
                row[1].text = f"{sp.get('from', '')} → {sp.get('to', '')}"
                row[2].text = str(sp.get("length_m", 0))
                row[3].text = str(sp.get("old_wire", ""))
                row[4].text = str(sp.get("new_wire", ""))
                row[5].text = str(sp.get("method", ""))
                row[6].text = str(sp.get("i_amp", 0))
                row[7].text = f"{sp.get('vdrop_before_pct', 0)} → {sp.get('vdrop_after_pct', 0)}"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
