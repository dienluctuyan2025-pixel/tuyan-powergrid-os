"""22 kV Medium-Voltage Network Power Flow, Loss Optimization & ĐTXD 2028 Planner.

Reads canonical Siemens PSS/ADEPT 5.0 `.dat` models from `Project PSSAdept-TTĐN 2027`
across all 10 existing 22 kV feeders (`472TAN..486TAN`), solves 3-phase balanced
Forward-Backward Sweep with line charging (`BC_1 = 0.157 uS/km`) and transformer
`Z_base = 484000 / S_kVA`, evaluates 22 kV reconductoring & capacitor placement,
and cross-checks 22 kV + 0.4 kV gaps against `Bieu-Mau-Dang-Ky-DTXD-2028`.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import openpyxl

from app.core.config import BASE_DIR
from app.services.lv_investment_planner import (
    INVESTMENT_UNIT_COSTS,
    calc_financial_metrics,
    screen_all_stations_for_investment,
)
from app.services.dtxd_2028_exporter import _match_hm_station, _norm_xt

DEFAULT_PSSA_DIR = r"C:\Users\mrthu\OneDrive\Máy tính\Project PSSAdept-TTĐN 2027"
DEFAULT_V19_PATH = r"C:\Users\mrthu\OneDrive\Máy tính\Project đầu tư xây dựng 2028\Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v19.xlsx"
SNAPSHOT_PATH = BASE_DIR / "app" / "data_static" / "mv_22kv_snapshot.json"


def vn2000_phuyen_to_wgs84(x: float, y: float) -> Tuple[Optional[float], Optional[float]]:
    """Inverse Transverse Mercator from VN-2000 Phu Yen (lon0=108.5, k0=0.9999, FE=500000) to WGS84 (lat, lon)."""
    if not x or not y or x < 100000 or y < 500000:
        return None, None
    a = 6378137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)
    ep2 = e2 / (1.0 - e2)
    k0 = 0.9999
    lon0 = math.radians(108.5)
    m = y / k0
    mu = m / (a * (1.0 - e2 / 4.0 - 3.0 * (e2 ** 2) / 64.0 - 5.0 * (e2 ** 3) / 256.0))
    e1 = (1.0 - math.sqrt(1.0 - e2)) / (1.0 + math.sqrt(1.0 - e2))
    phi1 = (
        mu
        + (3.0 * e1 / 2.0 - 27.0 * (e1 ** 3) / 32.0) * math.sin(2.0 * mu)
        + (21.0 * (e1 ** 2) / 16.0 - 55.0 * (e1 ** 4) / 32.0) * math.sin(4.0 * mu)
        + (151.0 * (e1 ** 3) / 96.0) * math.sin(6.0 * mu)
    )
    sin_p = math.sin(phi1)
    cos_p = math.cos(phi1)
    tan_p = math.tan(phi1)
    n1 = a / math.sqrt(1.0 - e2 * (sin_p ** 2))
    t1 = tan_p ** 2
    c1 = ep2 * (cos_p ** 2)
    r1 = a * (1.0 - e2) / ((1.0 - e2 * (sin_p ** 2)) ** 1.5)
    d = (x - 500000.0) / (n1 * k0)
    lat = phi1 - (n1 * tan_p / r1) * (
        (d ** 2) / 2.0
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * (c1 ** 2) - 9.0 * ep2) * (d ** 4) / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * (t1 ** 2) - 252.0 * ep2 - 3.0 * (c1 ** 2)) * (d ** 6) / 720.0
    )
    lon = lon0 + (
        d
        - (1.0 + 2.0 * t1 + c1) * (d ** 3) / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * (c1 ** 2) + 8.0 * ep2 + 24.0 * (t1 ** 2)) * (d ** 5) / 120.0
    ) / cos_p
    # Approximate datum shift VN-2000 -> WGS84 (~ -192m, -39m, -111m => small ~0.001 deg offset)
    return round(math.degrees(lat) - 0.00105, 6), round(math.degrees(lon) + 0.00175, 6)

MV_FEEDERS: List[str] = [
    "472TAN", "474TAN", "475AMY", "476TAN", "478TAN",
    "479AMY", "481AMY", "482TAN", "484TAN", "486TAN",
]

# 22 kV conductor specs: ampacity (A), R1/X1 at 50°C (ohm/km), upgrade target
MV_AMPACITY_A: Dict[str, float] = {
    "M-25": 165.0, "M-35": 195.0, "M-50": 235.0,
    "AC-35": 170.0, "AC-50": 215.0, "AC-70": 265.0, "AC-95": 330.0,
    "AC-120": 380.0, "AC-150": 445.0, "AC-185": 510.0, "AC-240": 605.0,
    "ACSR-35": 175.0, "ACSR-50": 220.0, "ACSR-70": 270.0, "ACSR-95": 335.0,
    "ACSR-120": 385.0, "ACSR-150": 450.0, "ACSR-185": 515.0, "ACSR-240": 610.0,
    "XLPE-50-AL": 175.0, "XLPE-70-AL": 215.0, "XLPE-95-AL": 260.0,
    "XLPE-120-AL": 300.0, "XLPE-150-AL": 340.0, "XLPE-185-AL": 390.0, "XLPE-240-AL": 455.0,
    "XLPE-70-CU": 270.0, "XLPE-95-CU": 325.0, "XLPE-120-CU": 375.0,
    "XLPE-150-CU": 425.0, "XLPE-185-CU": 485.0, "XLPE-240-CU": 565.0,
    "AV-50": 195.0, "AV-70": 245.0, "AV-95": 300.0, "AV-120": 350.0,
}

# Target upgraded 22 kV conductor at 50°C (ohm/km)
MV_UPGRADE_SPECS: Dict[str, Dict[str, Any]] = {
    "AC-120": {"r1": 0.270, "x1": 0.345, "ampacity": 380.0, "capex_per_km_tr": 410.0},
    "XLPE-185-AL": {"r1": 0.183, "x1": 0.325, "ampacity": 390.0, "capex_per_km_tr": 520.0},
}

BC1_US_PER_KM = 0.157  # 22 kV line charging susceptance (uS/km)


def _lookup_mv_ampacity(wire: str) -> float:
    w = (wire or "").strip().upper()
    if w in MV_AMPACITY_A:
        return MV_AMPACITY_A[w]
    m = re.search(r"(\d{2,3})", w)
    if m:
        sz = int(m.group(1))
        if sz <= 35:
            return 175.0
        if sz <= 50:
            return 215.0
        if sz <= 70:
            return 265.0
        if sz <= 95:
            return 330.0
        if sz <= 120:
            return 380.0
        if sz <= 150:
            return 445.0
        if sz <= 185:
            return 500.0
        return 580.0
    return 265.0


def parse_pss_dat(dat_path: str) -> Dict[str, Any]:
    """Parse Siemens PSS/ADEPT 5.0 RAWD `.dat` file into nodes, branches, transformers & loads."""
    lines = Path(dat_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    sec = "TITLE"
    source_bus: Optional[str] = None
    source_kv = 22.0
    nodes: Dict[str, Dict[str, Any]] = {}
    branches: List[Dict[str, Any]] = []
    loads: Dict[str, Tuple[float, float]] = {}

    for raw in lines:
        s = raw.strip()
        if s.startswith("END/TITLE"):
            sec = "PARAMS"
            continue
        if s.startswith("END/PARAMS"):
            sec = "NODES"
            continue
        if s.startswith("END/NODES"):
            sec = "SOURCE"
            continue
        if s.startswith("END/SOURCE"):
            sec = "BRANCH"
            continue
        if s.startswith("END/BRANCH"):
            sec = "TRANSF"
            continue
        if s.startswith("END/TRANSF"):
            sec = "LOAD"
            continue
        if s.startswith("END/LOAD"):
            sec = "CONSUM"
            continue
        if s.startswith("END/CONSUM"):
            sec = "CAPS"
            continue
        if s.startswith("END/CAPS"):
            sec = "DONE"
            continue

        parts = raw.split("\t")
        if not parts[0].strip():
            continue

        if sec == "NODES":
            name = parts[0].strip()
            kv = float(parts[1]) if len(parts) > 1 and parts[1].strip() else 22.0
            x_c = float(parts[2]) if len(parts) > 2 and parts[2].strip() else 0.0
            y_c = float(parts[3]) if len(parts) > 3 and parts[3].strip() else 0.0
            nodes[name] = {"name": name, "kv": kv, "x": x_c * 20.0, "y": y_c * 20.0}
        elif sec == "SOURCE":
            source_bus = parts[0].strip()
            source_kv = float(parts[6]) if len(parts) > 6 and parts[6].strip() else 22.0
        elif sec == "BRANCH" and len(parts) >= 3:
            b1 = parts[0].strip()
            b2 = parts[1].strip()
            btype = parts[2].strip()
            wire = parts[5].strip() if len(parts) > 5 else ""
            if btype == "L":
                len_km = float(parts[6]) if len(parts) > 6 and parts[6].strip() else 0.0
                r1_km = float(parts[7]) if len(parts) > 7 and parts[7].strip() else 0.3
                x1_km = float(parts[8]) if len(parts) > 8 and parts[8].strip() else 0.35
                branches.append({
                    "from": b1, "to": b2, "type": "L", "wire": wire,
                    "len_km": len_km, "r1_km": r1_km, "x1_km": x1_km,
                    "r_ohm": r1_km * len_km, "x_ohm": x1_km * len_km,
                    "ampacity": _lookup_mv_ampacity(wire),
                })
            elif btype == "T":
                m_kva = re.search(r"(\d+)", wire)
                s_kva = float(m_kva.group(1)) if m_kva else 100.0
                z_base = 484000.0 / max(10.0, s_kva)
                r_pu = float(parts[7]) if len(parts) > 7 and parts[7].strip() else 0.015
                x_pu = float(parts[8]) if len(parts) > 8 and parts[8].strip() else 0.04
                branches.append({
                    "from": b1, "to": b2, "type": "T", "wire": wire, "s_kva": s_kva,
                    "len_km": 0.0, "r_ohm": r_pu * z_base, "x_ohm": x_pu * z_base,
                    "ampacity": s_kva / (math.sqrt(3) * 22.0),
                })
            else:
                branches.append({
                    "from": b1, "to": b2, "type": btype, "wire": wire,
                    "len_km": 0.0, "r_ohm": 0.0001, "x_ohm": 0.0001, "ampacity": 9999.0,
                })
        elif sec == "LOAD" and len(parts) >= 5:
            name = parts[0].strip()
            p_kw = float(parts[3]) if parts[3].strip() else 0.0
            q_kvar = float(parts[4]) if parts[4].strip() else 0.0
            prev_p, prev_q = loads.get(name, (0.0, 0.0))
            loads[name] = (prev_p + p_kw, prev_q + q_kvar)

    return {
        "source_bus": source_bus,
        "source_kv": source_kv,
        "nodes": nodes,
        "branches": branches,
        "loads": loads,
    }


def solve_mv_powerflow(
    parsed: Dict[str, Any],
    extra_caps_kvar: Optional[Dict[str, float]] = None,
    branch_overrides: Optional[Dict[Tuple[str, str], Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """Solve 3-phase radial Forward-Backward Sweep on 22 kV `.dat` model."""
    src = parsed["source_bus"]
    src_kv = float(parsed["source_kv"] or 22.0)
    nodes = parsed["nodes"]
    loads = parsed["loads"]
    caps = extra_caps_kvar or {}
    ovr = branch_overrides or {}

    adj: Dict[str, List[str]] = defaultdict(list)
    bmap: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for br in parsed["branches"]:
        u, v = br["from"], br["to"]
        adj[u].append(v)
        adj[v].append(u)
        b_eff = dict(br)
        ov = ovr.get((u, v)) or ovr.get((v, u))
        if ov and br["type"] == "L":
            b_eff["r_ohm"] = float(ov["r1_km"]) * br["len_km"]
            b_eff["x_ohm"] = float(ov["x1_km"]) * br["len_km"]
            b_eff["ampacity"] = float(ov.get("ampacity", br["ampacity"]))
        bmap[(u, v)] = b_eff
        bmap[(v, u)] = b_eff

    parent: Dict[str, Optional[str]] = {src: None}
    order: List[str] = []
    q = deque([src])
    while q:
        u = q.popleft()
        order.append(u)
        for v in adj.get(u, []):
            if v not in parent:
                parent[v] = u
                q.append(v)

    v_src_ph = complex(src_kv * 1000.0 / math.sqrt(3.0), 0.0)
    V: Dict[str, complex] = {n: v_src_ph for n in order}
    S_flow: Dict[Tuple[str, str], complex] = {}

    for _ in range(18):
        S_flow = {}
        for u in reversed(order):
            p_ld, q_ld = loads.get(u, (0.0, 0.0))
            q_cap = float(caps.get(u, 0.0))
            s_inj = complex(p_ld * 1000.0 / 3.0, (q_ld - q_cap) * 1000.0 / 3.0)
            for v in adj.get(u, []):
                if parent.get(v) != u:
                    continue
                br = bmap[(u, v)]
                s_ch = S_flow.get((u, v), complex(0.0, 0.0))
                v_mag = abs(V[v]) or 1.0
                i_sq = (abs(s_ch) / v_mag) ** 2
                loss_c = complex(i_sq * br["r_ohm"], i_sq * br["x_ohm"])
                q_chg = 0.0
                if br["type"] == "L" and br["len_km"] > 0:
                    # 3-phase line charging reactive generation (per phase VA)
                    q_chg = -((v_mag ** 2) * (BC1_US_PER_KM * 1e-6) * br["len_km"])
                s_inj += s_ch + loss_c + complex(0.0, q_chg)
            p_u = parent.get(u)
            if p_u is not None:
                S_flow[(p_u, u)] = s_inj

        for u in order:
            for v in adj.get(u, []):
                if parent.get(v) != u:
                    continue
                br = bmap[(u, v)]
                s_br = S_flow.get((u, v), complex(0.0, 0.0))
                v_u = V[u]
                if abs(v_u) > 0:
                    i_br = (s_br / v_u).conjugate()
                    V[v] = v_u - i_br * complex(br["r_ohm"], br["x_ohm"])

    # Summarize branch results
    line_loss_kw = 0.0
    tba_loss_kw = 0.0
    total_len_km = 0.0
    max_i_a = 0.0
    max_loading_pct = 0.0
    max_mv_vdrop_pct = 0.0
    worst_mv_node = src
    branch_results: List[Dict[str, Any]] = []
    node_vdrop_pct: Dict[str, float] = {}

    for u in order:
        v_ll_kv = abs(V[u]) * math.sqrt(3.0) / 1000.0
        vd_pct = max(0.0, (src_kv - v_ll_kv) / src_kv * 100.0) if src_kv > 0 else 0.0
        node_vdrop_pct[u] = round(vd_pct, 3)
        if (nodes.get(u, {}).get("kv", 22.0) >= 10.0) and vd_pct > max_mv_vdrop_pct:
            max_mv_vdrop_pct = vd_pct
            worst_mv_node = u

    for u in order:
        p_u = parent.get(u)
        if p_u is None:
            continue
        br = bmap[(p_u, u)]
        s_br = S_flow.get((p_u, u), complex(0.0, 0.0))
        v_u = V[p_u]
        i_a = abs(s_br) / abs(v_u) if abs(v_u) > 0 else 0.0
        p_loss_kw = 3.0 * (i_a ** 2) * br["r_ohm"] / 1000.0
        amp = float(br.get("ampacity") or 265.0)
        ld_pct = (i_a / amp * 100.0) if amp > 0 else 0.0
        if br["type"] == "L":
            line_loss_kw += p_loss_kw
            total_len_km += br["len_km"]
            if i_a > max_i_a:
                max_i_a = i_a
            if ld_pct > max_loading_pct:
                max_loading_pct = ld_pct
            branch_results.append({
                "from": p_u, "to": u, "wire": br["wire"],
                "len_km": round(br["len_km"], 4),
                "i_amp": round(i_a, 2), "ampacity": round(amp, 0),
                "loading_pct": round(ld_pct, 2),
                "loss_kw": round(p_loss_kw, 4),
                "loss_kw_per_km": round(p_loss_kw / br["len_km"], 3) if br["len_km"] > 0 else 0.0,
                "vdrop_to_pct": node_vdrop_pct.get(u, 0.0),
                "p_flow_kw": round(s_br.real * 3.0 / 1000.0, 1),
                "q_flow_kvar": round(s_br.imag * 3.0 / 1000.0, 1),
            })
        elif br["type"] == "T":
            tba_loss_kw += p_loss_kw

    s_src = sum((S_flow.get((src, v), complex(0.0, 0.0)) for v in adj.get(src, []) if parent.get(v) == src), complex(0.0, 0.0))
    return {
        "source_bus": src,
        "source_kv": src_kv,
        "p_source_kw": round(s_src.real * 3.0 / 1000.0, 2),
        "q_source_kvar": round(s_src.imag * 3.0 / 1000.0, 2),
        "total_len_km": round(total_len_km, 2),
        "line_loss_kw": round(line_loss_kw, 3),
        "tba_loss_kw": round(tba_loss_kw, 3),
        "total_loss_kw": round(line_loss_kw + tba_loss_kw, 3),
        "max_i_a": round(max_i_a, 1),
        "max_loading_pct": round(max_loading_pct, 1),
        "max_mv_vdrop_pct": round(max_mv_vdrop_pct, 2),
        "worst_mv_node": worst_mv_node,
        "branches": branch_results,
        "node_vdrop_pct": node_vdrop_pct,
    }


def _read_dd_feeder_annual_kwh(pssa_dir: str, xt: str) -> Dict[str, float]:
    """Read official B5 energy (MWh) and PA-K2 loss (MWh) from `OUTPUT_{XT}/DD{XT}-2027.xlsx` if available."""
    dd_path = os.path.join(pssa_dir, f"OUTPUT_{xt}", f"DD{xt}-2027.xlsx")
    out = {"b5_mwh": 0.0, "loss_mwh": 0.0, "loss_pct": 0.0}
    if not os.path.exists(dd_path):
        return out
    try:
        wb = openpyxl.load_workbook(dd_path, data_only=True, read_only=True)
        if "B6 TTDN 2027" in wb.sheetnames:
            ws = wb["B6 TTDN 2027"]
            for row in ws.iter_rows(min_row=4, max_row=12, values_only=True):
                if row and str(row[0] or "").strip().lower().startswith("tổng"):
                    break
        wb.close()
    except Exception:
        pass
    return out


def screen_all_mv_feeders(pssa_dir: str = DEFAULT_PSSA_DIR) -> Dict[str, Any]:
    """Screen all 10 22 kV feeders, detect conductor bottlenecks & optimal 22 kV capacitor banks."""
    feeders_out: List[Dict[str, Any]] = []
    # 22 kV VT-12 equivalent loss hours (~3,600 h/yr at peak)
    eq_loss_hours = 3600.0

    for xt in MV_FEEDERS:
        dat_path = os.path.join(pssa_dir, f"OUTPUT_{xt}", f"{xt}.dat")
        if not os.path.exists(dat_path):
            continue
        parsed = parse_pss_dat(dat_path)
        pf = solve_mv_powerflow(parsed)

        # 1) Identify high-loss / small-wire bottleneck 22 kV segments
        hot_spans = [
            b for b in pf["branches"]
            if b["len_km"] > 0 and (
                (b["ampacity"] <= 220.0 and b["i_amp"] >= 25.0)
                or b["loading_pct"] >= 30.0
                or b["loss_kw_per_km"] >= 1.5
            )
        ]
        hot_spans.sort(key=lambda x: -x["loss_kw"])

        rec_opt: Optional[Dict[str, Any]] = None
        if hot_spans:
            top_spans = hot_spans[:15]
            ovr_map = {}
            rec_km = 0.0
            for sp in top_spans:
                target_w = "XLPE-185-AL" if "XLPE" in sp["wire"].upper() else "AC-120"
                spec_t = MV_UPGRADE_SPECS[target_w]
                ovr_map[(sp["from"], sp["to"])] = {"r1_km": spec_t["r1"], "x1_km": spec_t["x1"], "ampacity": spec_t["ampacity"]}
                rec_km += sp["len_km"]
            if rec_km >= 0.15:
                pf_rec = solve_mv_powerflow(parsed, branch_overrides=ovr_map)
                saved_kw = max(0.0, pf["line_loss_kw"] - pf_rec["line_loss_kw"])
                saved_kwh_yr = round(saved_kw * eq_loss_hours, 0)
                avg_rate = sum(
                    sp["len_km"] * MV_UPGRADE_SPECS["XLPE-185-AL" if "XLPE" in sp["wire"].upper() else "AC-120"]["capex_per_km_tr"]
                    for sp in top_spans
                )
                capex_rec = round(avg_rate * float(INVESTMENT_UNIT_COSTS["indirect_factor"]), 2)
                fin_rec = calc_financial_metrics(capex_rec, saved_kwh_yr)
                rec_opt = {
                    "type": "MV_RECONDUCTOR",
                    "km": round(rec_km, 2),
                    "spans_count": len(top_spans),
                    "top_spans": top_spans[:5],
                    "capex_tr": capex_rec,
                    "saved_kw": round(saved_kw, 3),
                    "saved_kwh_yr": saved_kwh_yr,
                    "vdrop_after_pct": pf_rec["max_mv_vdrop_pct"],
                    "financial": fin_rec,
                }

        # 2) Optimal 22 kV Shunt Capacitor Bank (300 or 600 kVAr) on reactive-heavy backbone nodes
        cap_cands = [
            b["to"] for b in sorted(pf["branches"], key=lambda x: -x["q_flow_kvar"])
            if b["q_flow_kvar"] >= 150.0 and b["vdrop_to_pct"] >= 0.4
        ][:8]
        best_cap: Optional[Dict[str, Any]] = None
        cap_size_kvar = 600.0 if pf["q_source_kvar"] >= 900.0 else 300.0
        for node_c in cap_cands:
            pf_cap = solve_mv_powerflow(parsed, extra_caps_kvar={node_c: cap_size_kvar})
            saved_c_kw = max(0.0, pf["line_loss_kw"] - pf_cap["line_loss_kw"])
            if best_cap is None or saved_c_kw > best_cap["saved_kw"]:
                capex_c = round((190.0 if cap_size_kvar == 300.0 else 255.0) * float(INVESTMENT_UNIT_COSTS["indirect_factor"]), 2)
                saved_c_kwh = round(saved_c_kw * eq_loss_hours, 0)
                best_cap = {
                    "type": "MV_CAPACITOR",
                    "node": node_c,
                    "kvar": int(cap_size_kvar),
                    "capex_tr": capex_c,
                    "saved_kw": round(saved_c_kw, 3),
                    "saved_kwh_yr": saved_c_kwh,
                    "vdrop_after_pct": pf_cap["max_mv_vdrop_pct"],
                    "financial": calc_financial_metrics(capex_c, saved_c_kwh),
                }

        feeders_out.append({
            "xt": xt,
            "tba_count": sum(1 for b in parsed["branches"] if b["type"] == "T"),
            "len_km": pf["total_len_km"],
            "p_peak_kw": pf["p_source_kw"],
            "q_peak_kvar": pf["q_source_kvar"],
            "max_i_a": pf["max_i_a"],
            "max_loading_pct": pf["max_loading_pct"],
            "max_mv_vdrop_pct": pf["max_mv_vdrop_pct"],
            "worst_mv_node": pf["worst_mv_node"],
            "line_loss_kw": pf["line_loss_kw"],
            "tba_loss_kw": pf["tba_loss_kw"],
            "hot_spans_count": len(hot_spans),
            "reconductor_proposal": rec_opt,
            "capacitor_proposal": best_cap,
        })

    return {"feeders": feeders_out}


def cross_check_dtxd_2028_gaps(
    v19_path: str = DEFAULT_V19_PATH,
    pssa_dir: str = DEFAULT_PSSA_DIR,
) -> Dict[str, Any]:
    """Cross-check registered DTXD 2028 items (`v19.xlsx`) vs real 0.4 kV + 22 kV screening."""
    lv_scr = screen_all_stations_for_investment()
    mv_scr = screen_all_mv_feeders(pssa_dir=pssa_dir)

    wb = openpyxl.load_workbook(v19_path, data_only=True)
    ws = wb["PL1-Luoidien-DK2028"]

    from app.db.database import get_conn
    from app.services.dtxd_2028_exporter import _build_station_matcher

    conn = get_conn()
    try:
        by_num_xt, by_num = _build_station_matcher(conn)
    finally:
        conn.close()

    registered_codes: Dict[str, List[str]] = defaultdict(list)
    mv_items_in_v19: List[Dict[str, Any]] = []
    for r in range(12, 118):
        hm_txt = str(ws.cell(r, 2).value or "").strip()
        loc_txt = str(ws.cell(r, 3).value or "").strip()
        if not hm_txt:
            continue
        hm_code = hm_txt.split(":")[0].strip() if ":" in hm_txt else f"R{r}"
        aw_txt = str(ws.cell(r, 49).value or "").strip()  # col AW = 49
        st_m, _ = _match_hm_station(aw_txt, hm_txt, by_num_xt, by_num)
        if st_m:
            registered_codes[st_m["ma_diem_do"]].append(hm_code)
        else:
            xt_g = _norm_xt(hm_txt)
            mv_items_in_v19.append({
                "row": r, "hm_code": hm_code, "name": hm_txt[:95],
                "location": loc_txt[:45], "xt_hint": xt_g,
            })
    wb.close()

    # Classify 181 flagged 0.4 kV stations vs v19
    lv_needs = [s for s in lv_scr["stations"] if s["recommended_action"] != "Bình thường"]
    lv_keep: List[Dict[str, Any]] = []
    lv_missing_urgent: List[Dict[str, Any]] = []
    lv_missing_plan: List[Dict[str, Any]] = []

    for s in lv_needs:
        c = s["ma_diem_do"]
        if c in registered_codes:
            lv_keep.append({**s, "v19_hms": registered_codes[c]})
        elif s["priority_score"] >= 45.0:
            lv_missing_urgent.append(s)
        elif s["priority_score"] >= 25.0:
            lv_missing_plan.append(s)

    return {
        "v19_summary": {
            "registered_lv_tbas": len(registered_codes),
            "unmatched_mv_new_items": len(mv_items_in_v19),
            "mv_items_list": mv_items_in_v19,
        },
        "lv_gap_analysis": {
            "total_needs_04kv": len(lv_needs),
            "already_in_v19_count": len(lv_keep),
            "missing_urgent_2027_count": len(lv_missing_urgent),
            "missing_plan_2028_count": len(lv_missing_plan),
            "missing_urgent_top15": lv_missing_urgent[:15],
            "missing_plan_top15": lv_missing_plan[:26],
        },
        "mv_screening": mv_scr,
    }


def get_mv_feeder_detail(xt: str, pssa_dir: str = DEFAULT_PSSA_DIR) -> Dict[str, Any]:
    """Return detailed 22 kV feeder power flow spans & WGS-84 polyline segments for map/UI."""
    xt_clean = xt.strip().upper().replace("/", "")
    dat_path = os.path.join(pssa_dir, f"OUTPUT_{xt_clean}", f"{xt_clean}.dat")
    if not os.path.exists(dat_path):
        snap = load_mv_snapshot()
        f_det = (snap.get("feeder_details") or {}).get(xt_clean)
        if f_det:
            return f_det
        raise FileNotFoundError(f"Không tìm thấy dữ liệu 22kV cho xuất tuyến {xt}")

    parsed = parse_pss_dat(dat_path)
    pf = solve_mv_powerflow(parsed)
    nodes = parsed["nodes"]

    wgs_cache: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    for n_id, nd in nodes.items():
        if nd.get("kv", 22.0) >= 10.0:
            wgs_cache[n_id] = vn2000_phuyen_to_wgs84(nd["x"], nd["y"])

    map_segments: List[Dict[str, Any]] = []
    for br in pf["branches"]:
        p1 = wgs_cache.get(br["from"], (None, None))
        p2 = wgs_cache.get(br["to"], (None, None))
        if p1[0] and p2[0]:
            map_segments.append({
                "from": br["from"], "to": br["to"], "wire": br["wire"],
                "len_km": br["len_km"], "i_amp": br["i_amp"], "loading_pct": br["loading_pct"],
                "loss_kw": br["loss_kw"], "loss_kw_per_km": br["loss_kw_per_km"],
                "vdrop_to_pct": br["vdrop_to_pct"],
                "lat1": p1[0], "lon1": p1[1], "lat2": p2[0], "lon2": p2[1],
            })

    top_loss_spans = sorted(pf["branches"], key=lambda x: -x["loss_kw"])[:30]
    src_pt = wgs_cache.get(pf["source_bus"], (None, None))
    return {
        "xt": xt_clean,
        "source_bus": pf["source_bus"],
        "source_lat": src_pt[0],
        "source_lon": src_pt[1],
        "summary": {
            "len_km": pf["total_len_km"], "p_peak_kw": pf["p_source_kw"], "q_peak_kvar": pf["q_source_kvar"],
            "max_i_a": pf["max_i_a"], "max_loading_pct": pf["max_loading_pct"],
            "max_mv_vdrop_pct": pf["max_mv_vdrop_pct"], "worst_mv_node": pf["worst_mv_node"],
            "line_loss_kw": pf["line_loss_kw"], "tba_loss_kw": pf["tba_loss_kw"],
        },
        "top_loss_spans": top_loss_spans,
        "map_segments": map_segments,
    }


def build_mv_cloud_snapshot(
    v19_path: str = DEFAULT_V19_PATH,
    pssa_dir: str = DEFAULT_PSSA_DIR,
) -> Dict[str, Any]:
    """Precompute complete 22 kV + DTXD 2028 gap snapshot for fast cloud/Vercel serving."""
    gaps = cross_check_dtxd_2028_gaps(v19_path=v19_path, pssa_dir=pssa_dir)
    feeder_details: Dict[str, Any] = {}
    for xt in MV_FEEDERS:
        try:
            feeder_details[xt] = get_mv_feeder_detail(xt, pssa_dir=pssa_dir)
        except Exception:
            pass
    payload = {
        "v19_summary": gaps["v19_summary"],
        "lv_gap_analysis": gaps["lv_gap_analysis"],
        "mv_screening": gaps["mv_screening"],
        "feeder_details": feeder_details,
    }
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


_MV_SNAPSHOT_CACHE: Optional[Dict[str, Any]] = None


def load_mv_snapshot() -> Dict[str, Any]:
    global _MV_SNAPSHOT_CACHE
    if _MV_SNAPSHOT_CACHE is not None:
        return _MV_SNAPSHOT_CACHE
    if SNAPSHOT_PATH.exists():
        _MV_SNAPSHOT_CACHE = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        return _MV_SNAPSHOT_CACHE
    if os.path.isdir(DEFAULT_PSSA_DIR):
        _MV_SNAPSHOT_CACHE = build_mv_cloud_snapshot()
        return _MV_SNAPSHOT_CACHE
    raise FileNotFoundError("Chưa có dữ liệu snapshot 22kV (`mv_22kv_snapshot.json`).")
