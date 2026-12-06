"""0.4kV Visual Repair Studio Engine: schema v2 overrides, 4-layer diagnostics, hard guards & atomic commit."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.db.database import get_conn, log_audit
from app.services.lv_conductor_resolver import normalize_wire_type, save_span_wire_overrides_batch
from app.services.ttht_sync import haversine_km

_PY_LAT_MIN, _PY_LAT_MAX = 12.5, 14.2
_PY_LON_MIN, _PY_LON_MAX = 108.5, 109.9
_SXKD_KEYWORDS = ("SX", "KD", "BƠM", "BOM", "CN")


def resolve_effective_pole_source_code(conn: Any, ma_diem_do: str) -> str:
    """If `ma_diem_do` has 0 rows in `ttht_lv_poles`, resolve mapped sibling code via `ttht_station_mapping`/`ttht_all_substations`."""
    code = (ma_diem_do or "").strip()
    if not code or conn is None:
        return code
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM ttht_lv_poles WHERE ma_diem_do=?", (code,)).fetchone()[0]
        if cnt > 0:
            return code
        g_row = conn.execute("SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
        ttht_code = (g_row["ttht_ma_tram"] or "").strip() if g_row else ""
        if not ttht_code:
            m_row = conn.execute("SELECT ttht_ma_tram FROM ttht_station_mapping WHERE ma_diem_do=? ORDER BY updated_at DESC LIMIT 1", (code,)).fetchone()
            ttht_code = (m_row["ttht_ma_tram"] or "").strip() if m_row else ""
        if ttht_code:
            alt = conn.execute(
                "SELECT DISTINCT ma_diem_do FROM ttht_lv_poles WHERE ttht_ma_tram=? AND ma_diem_do!=? LIMIT 1",
                (ttht_code, code),
            ).fetchone()
            if alt and alt[0]:
                return str(alt[0]).strip()
            alt2 = conn.execute(
                "SELECT matched_ma_diem_do FROM ttht_all_substations WHERE ttht_ma_tram=? AND COALESCE(matched_ma_diem_do,'')!=? LIMIT 1",
                (ttht_code, code),
            ).fetchone()
            if alt2 and alt2[0]:
                alt_cnt = conn.execute("SELECT COUNT(*) FROM ttht_lv_poles WHERE ma_diem_do=?", (alt2[0],)).fetchone()[0]
                if alt_cnt > 0:
                    return str(alt2[0]).strip()
    except Exception:
        pass
    return code


def load_station_poles_and_loads(conn: Any, ma_diem_do: str) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], str]:
    """Load `(poles, loads, source_code)` honoring mapped sibling TTHT codes when primary has 0 poles."""
    eff_code = resolve_effective_pole_source_code(conn, ma_diem_do)
    poles = [dict(r) for r in conn.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (eff_code,)).fetchall()]
    loads = {r["so_cot"]: dict(r) for r in conn.execute("SELECT * FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (eff_code,)).fetchall()}
    return poles, loads, eff_code


def ensure_repair_tables(conn: Any) -> None:
    """Idempotently ensure all 0.4kV Repair Studio tables exist even on older remote snapshots."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS lv_topology_overrides (
            ma_diem_do TEXT PRIMARY KEY,
            override_json TEXT NOT NULL,
            note TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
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
        CREATE TABLE IF NOT EXISTS lv_diagnostic_index (
            ma_diem_do TEXT PRIMARY KEY,
            ten_tba TEXT DEFAULT '',
            xt TEXT DEFAULT '',
            has_poles INTEGER DEFAULT 0,
            warn_topo_cnt INTEGER DEFAULT 0,
            warn_wire_cnt INTEGER DEFAULT 0,
            vdrop_mismatch_cnt INTEGER DEFAULT 0,
            max_obs_err_pct REAL DEFAULT 0.0,
            orphan_cust_cnt INTEGER DEFAULT 0,
            overlap_pole_cnt INTEGER DEFAULT 0,
            gps_outlier_cnt INTEGER DEFAULT 0,
            has_override INTEGER DEFAULT 0,
            is_stale_override INTEGER DEFAULT 0,
            is_verified_clean INTEGER DEFAULT 0,
            top_codes_json TEXT DEFAULT '[]',
            updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lv_topology_revisions (
            rev_id INTEGER PRIMARY KEY AUTOINCREMENT,
            ma_diem_do TEXT NOT NULL,
            version INTEGER NOT NULL,
            before_json TEXT NOT NULL,
            after_json TEXT NOT NULL,
            span_before_json TEXT DEFAULT '[]',
            span_after_json TEXT DEFAULT '[]',
            author TEXT DEFAULT 'admin',
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )


def calc_customer_load_weight(so_pha: Any, gia_dien: Any) -> Tuple[float, bool]:
    """Canonical EVN customer weight rule shared between TTHT sync and customer remap."""
    try:
        pha = int(so_pha or 1)
    except (TypeError, ValueError):
        pha = 1
    gia = str(gia_dien or "").upper()
    is_sx = any(k in gia for k in _SXKD_KEYWORDS)
    if pha >= 3:
        return (3.5 + (1.5 if is_sx else 0.0), is_sx)
    return (1.0 + (0.8 if is_sx else 0.0), is_sx)


def compute_raw_ttht_hash(poles: List[Dict[str, Any]]) -> str:
    """Stable SHA-1 fingerprint of raw TTHT poles/edges for drift & auto-retire checks."""
    rows = []
    for p in poles:
        sc = str(p.get("so_cot") or "").strip().upper()
        if not sc:
            continue
        lat = round(float(p["lat"]), 6) if p.get("lat") not in (None, "") else 0.0
        lon = round(float(p["lon"]), 6) if p.get("lon") not in (None, "") else 0.0
        rows.append((
            sc,
            str(p.get("feeder") or "").strip().upper(),
            lat,
            lon,
            str(p.get("lk_next") or "").strip().upper(),
            str(p.get("lk_prev") or "").strip().upper(),
            str(p.get("lk_type") or "").strip().upper(),
        ))
    rows.sort()
    payload = json.dumps(rows, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _norm_pair(u: Any, v: Any) -> Optional[Tuple[str, str]]:
    a = str(u or "").strip().upper()
    b = str(v or "").strip().upper()
    if not a or not b or a == b:
        return None
    return (a, b)


def _norm_edge_key(u: Any, v: Any) -> Optional[Tuple[str, str]]:
    pair = _norm_pair(u, v)
    if not pair:
        return None
    return (pair[0], pair[1]) if pair[0] <= pair[1] else (pair[1], pair[0])


def parse_topo_override(raw: Any) -> Dict[str, Any]:
    """Normalize v1/v2 `lv_topology_overrides` payload into canonical v2 dict."""
    obj: Dict[str, Any] = {}
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw) or {}
        except Exception:
            obj = {}
    elif isinstance(raw, dict):
        obj = dict(raw)

    tba_coords = None
    tc = obj.get("tba_coords")
    if isinstance(tc, dict) and tc.get("lat") not in (None, "") and tc.get("lon") not in (None, ""):
        try:
            tba_coords = {"lat": float(tc["lat"]), "lon": float(tc["lon"])}
        except (TypeError, ValueError):
            tba_coords = None

    phase_mode = str(obj.get("phase_mode_override") or "auto").strip().upper()
    if phase_mode not in ("AUTO", "1P", "3P"):
        phase_mode = "AUTO"

    feeder_wires: Dict[str, str] = {}
    for k, v in (obj.get("feeder_wire_overrides") or {}).items():
        fk = str(k or "").strip().upper()
        fv = str(v or "").strip().upper()
        if fk and fv:
            feeder_wires[fk] = normalize_wire_type(fv) if fv != "AUTO" else "AUTO"

    pole_feeders: Dict[str, str] = {}
    for k, v in (obj.get("pole_feeders") or {}).items():
        pk = str(k or "").strip().upper()
        vals = [x.strip().upper() for x in str(v or "").split(",") if x.strip()]
        if pk and vals:
            pole_feeders[pk] = ",".join(vals)

    added_poles: List[Dict[str, Any]] = []
    seen_added: Set[str] = set()
    for ap in (obj.get("added_poles") or []):
        if not isinstance(ap, dict):
            continue
        sc = str(ap.get("so_cot") or "").strip().upper()
        if not sc or sc in seen_added:
            continue
        try:
            lat_a = float(ap["lat"]) if ap.get("lat") not in (None, "") else None
            lon_a = float(ap["lon"]) if ap.get("lon") not in (None, "") else None
        except (TypeError, ValueError):
            lat_a, lon_a = None, None
        fd_a = str(ap.get("feeder") or "").strip().upper()
        added_poles.append({"so_cot": sc, "feeder": fd_a, "lat": lat_a, "lon": lon_a, "lk_type": str(ap.get("lk_type") or "P").strip().upper() or "P"})
        seen_added.add(sc)

    deleted_poles = sorted({str(x or "").strip().upper() for x in (obj.get("deleted_poles") or []) if str(x or "").strip()})

    merged_poles: Dict[str, str] = {}
    for k, v in (obj.get("merged_poles") or {}).items():
        src = str(k or "").strip().upper()
        dst = str(v or "").strip().upper()
        if src and dst and src != dst:
            merged_poles[src] = dst

    pole_coords: Dict[str, Dict[str, float]] = {}
    for k, v in (obj.get("pole_coords") or {}).items():
        pk = str(k or "").strip().upper()
        if pk and isinstance(v, dict) and v.get("lat") not in (None, "") and v.get("lon") not in (None, ""):
            try:
                pole_coords[pk] = {"lat": float(v["lat"]), "lon": float(v["lon"])}
            except (TypeError, ValueError):
                pass

    def _clean_pairs(items: Any) -> List[List[str]]:
        out: List[List[str]] = []
        seen: Set[Tuple[str, str]] = set()
        for pair in (items or []):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            ek = _norm_edge_key(pair[0], pair[1])
            p = _norm_pair(pair[0], pair[1])
            if ek and p and ek not in seen:
                seen.add(ek)
                out.append([p[0], p[1]])
        return out

    cust_map: Dict[str, str] = {}
    for k, v in (obj.get("customer_pole_map") or {}).items():
        ddo = str(k or "").strip()
        sc_t = str(v or "").strip().upper()
        if ddo and sc_t:
            cust_map[ddo] = sc_t

    dismissed = sorted({str(x or "").strip() for x in (obj.get("dismissed_anomalies") or []) if str(x or "").strip()})

    return {
        "schema_version": 2,
        "version": int(obj.get("version") or (1 if obj else 0)),
        "base_ttht_hash": str(obj.get("base_ttht_hash") or "").strip(),
        "root_pole": str(obj.get("root_pole") or "").strip().upper(),
        "tba_coords": tba_coords,
        "phase_mode_override": phase_mode.lower() if phase_mode == "AUTO" else phase_mode,
        "feeder_wire_overrides": feeder_wires,
        "pole_feeders": pole_feeders,
        "added_poles": added_poles,
        "deleted_poles": deleted_poles,
        "merged_poles": merged_poles,
        "pole_coords": pole_coords,
        "connect_edges": _clean_pairs(obj.get("connect_edges")),
        "remove_edges": _clean_pairs(obj.get("remove_edges")),
        "open_switches": _clean_pairs(obj.get("open_switches")),
        "customer_pole_map": cust_map,
        "dismissed_anomalies": dismissed,
        "_note": str(obj.get("_note") or ""),
        "_updated_at": str(obj.get("_updated_at") or ""),
    }


def has_meaningful_topo_override(ov: Dict[str, Any]) -> bool:
    if not ov:
        return False
    return any([
        bool(ov.get("root_pole")),
        bool(ov.get("tba_coords")),
        str(ov.get("phase_mode_override") or "auto").lower() != "auto",
        bool(ov.get("feeder_wire_overrides")),
        bool(ov.get("pole_feeders")),
        bool(ov.get("added_poles")),
        bool(ov.get("deleted_poles")),
        bool(ov.get("merged_poles")),
        bool(ov.get("pole_coords")),
        bool(ov.get("connect_edges")),
        bool(ov.get("remove_edges")),
        bool(ov.get("open_switches")),
        bool(ov.get("customer_pole_map")),
        bool(ov.get("dismissed_anomalies")),
    ])


def _is_valid_tuy_an_coord(lat: float, lon: float, poles: Optional[List[Dict[str, Any]]] = None) -> bool:
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    if _PY_LAT_MIN <= lat <= _PY_LAT_MAX and _PY_LON_MIN <= lon <= _PY_LON_MAX:
        return True
    if poles:
        pts = [(float(p["lat"]), float(p["lon"])) for p in poles if p.get("lat") not in (None, "") and p.get("lon") not in (None, "")]
        if pts:
            clat = sum(x[0] for x in pts) / len(pts)
            clon = sum(x[1] for x in pts) / len(pts)
            return haversine_km(lat, lon, clat, clon) <= 2.0
    return False


def resolve_effective_station_poles_and_loads(
    conn: Any,
    ma_diem_do: str,
    raw_poles: List[Dict[str, Any]],
    raw_loads: Dict[str, Dict[str, Any]],
    station_lat: Optional[float],
    station_lon: Optional[float],
    topo_ov: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], Optional[float], Optional[float], List[str], List[str]]:
    """Stage 1 normalization shared by `_build_lv_tree_and_bfs`, neighbor discovery, and evaluators.

    Returns: `(eff_poles, eff_loads, eff_lat, eff_lon, naming_errors, stale_notes)`.
    """
    from app.services.lv_transfer import resolve_station_04kv_gps
    eff_lat, eff_lon = resolve_station_04kv_gps(raw_poles, station_lat, station_lon)
    tba_c = topo_ov.get("tba_coords")
    if isinstance(tba_c, dict) and _is_valid_tuy_an_coord(tba_c["lat"], tba_c["lon"], raw_poles):
        eff_lat = float(tba_c["lat"])
        eff_lon = float(tba_c["lon"])

    if not has_meaningful_topo_override(topo_ov):
        return list(raw_poles), {k: dict(v) for k, v in raw_loads.items()}, eff_lat, eff_lon, [], []

    naming_errors: List[str] = []
    stale_notes: List[str] = []
    pole_by_code: Dict[str, Dict[str, Any]] = {}
    for p in raw_poles:
        sc = str(p.get("so_cot") or "").strip().upper()
        if not sc:
            continue
        p_cp = dict(p)
        p_cp["so_cot"] = sc
        pole_by_code[sc] = p_cp

    existing_raw_set = set(pole_by_code.keys())

    # 1) added_poles
    for ap in (topo_ov.get("added_poles") or []):
        sc = str(ap.get("so_cot") or "").strip().upper()
        if not sc or "$" in sc:
            naming_errors.append(f"Tên cột mới không hợp lệ (trống hoặc chứa '$'): {ap.get('so_cot')}")
            continue
        if sc in existing_raw_set:
            naming_errors.append(f"Cột thêm '{sc}' đã tồn tại trên TTHT.")
            continue
        alat, alon = ap.get("lat"), ap.get("lon")
        if alat is not None and alon is not None and not _is_valid_tuy_an_coord(float(alat), float(alon), raw_poles):
            naming_errors.append(f"Tọa độ cột thêm '{sc}' ngoài vùng Phú Yên / Tuy An.")
            continue
        pole_by_code[sc] = {
            "ma_diem_do": ma_diem_do,
            "so_cot": sc,
            "feeder": str(ap.get("feeder") or "").strip().upper(),
            "lat": float(alat) if alat is not None else None,
            "lon": float(alon) if alon is not None else None,
            "lk_next": "",
            "lk_prev": "",
            "lk_type": str(ap.get("lk_type") or "P").strip().upper() or "P",
            "_is_added": True,
        }

    # 2) pole_coords
    for sc, co in (topo_ov.get("pole_coords") or {}).items():
        if sc not in pole_by_code:
            stale_notes.append(f"pole_coords:{sc} không còn trên TTHT")
            continue
        if _is_valid_tuy_an_coord(co["lat"], co["lon"], list(pole_by_code.values())):
            pole_by_code[sc]["lat"] = float(co["lat"])
            pole_by_code[sc]["lon"] = float(co["lon"])
        else:
            naming_errors.append(f"Tọa độ mới của cột '{sc}' nằm ngoài phạm vi hợp lệ.")

    # 3) merged_poles (redirect references src -> dst and sum/move loads later)
    merged_map: Dict[str, str] = {}
    for src, dst in (topo_ov.get("merged_poles") or {}).items():
        if src not in pole_by_code or dst not in pole_by_code:
            stale_notes.append(f"merged_poles:{src}->{dst} thiếu cột")
            continue
        if src == dst:
            continue
        merged_map[src] = dst

    def _redirect_refs(ref_str: str) -> str:
        if not ref_str:
            return ""
        out_r = []
        for tok in str(ref_str).split("$"):
            t = tok.strip().upper()
            if not t:
                continue
            t = merged_map.get(t, t)
            if t not in out_r:
                out_r.append(t)
        return "$".join(out_r)

    for src, dst in merged_map.items():
        sp_obj = pole_by_code[src]
        dp_obj = pole_by_code[dst]
        for fld in ("lk_next", "lk_prev"):
            combined = _redirect_refs("$".join(x for x in (dp_obj.get(fld) or "", sp_obj.get(fld) or "") if x))
            tokens = [t for t in combined.split("$") if t and t != dst]
            dp_obj[fld] = "$".join(tokens)
        del pole_by_code[src]
        for p_o in pole_by_code.values():
            for fld in ("lk_next", "lk_prev"):
                p_o[fld] = _redirect_refs(p_o.get(fld) or "")

    # 4) Rebuild loads with merged_poles + customer_pole_map (using canonical weight rule)
    eff_loads: Dict[str, Dict[str, Any]] = {
        (merged_map.get(k, k)): dict(v)
        for k, v in raw_loads.items()
    }
    # Merge raw_loads entries if both src and dst existed in raw_loads
    if merged_map:
        agg_merged: Dict[str, Dict[str, Any]] = {}
        for k, v in raw_loads.items():
            dk = merged_map.get(k, k)
            cur_d = agg_merged.setdefault(dk, {"ma_diem_do": ma_diem_do, "so_cot": dk, "cust_1p": 0, "cust_3p": 0, "cust_sxkd": 0, "load_weight": 0.0, "ma_lo": v.get("ma_lo") or ""})
            cur_d["cust_1p"] += int(v.get("cust_1p") or 0)
            cur_d["cust_3p"] += int(v.get("cust_3p") or 0)
            cur_d["cust_sxkd"] += int(v.get("cust_sxkd") or 0)
            cur_d["load_weight"] = round(float(cur_d["load_weight"]) + float(v.get("load_weight") or 0.0), 2)
        eff_loads = agg_merged

    cust_map = topo_ov.get("customer_pole_map") or {}
    if (cust_map or merged_map) and conn is not None and ma_diem_do:
        try:
            cust_rows = conn.execute(
                "SELECT ma_ddo, so_cot, so_pha, gia_dien, ma_lo FROM ttht_lv_customers WHERE ma_diem_do=?",
                (ma_diem_do,),
            ).fetchall()
            if cust_rows:
                rebuilt_loads: Dict[str, Dict[str, Any]] = {}
                for cr in cust_rows:
                    ddo = str(cr["ma_ddo"] or "").strip()
                    orig_sc = str(cr["so_cot"] or "").strip().upper()
                    target_sc = cust_map.get(ddo, orig_sc)
                    target_sc = merged_map.get(target_sc, target_sc)
                    if not target_sc:
                        continue
                    w_val, is_sx = calc_customer_load_weight(cr["so_pha"], cr["gia_dien"])
                    agg = rebuilt_loads.setdefault(
                        target_sc,
                        {"ma_diem_do": ma_diem_do, "so_cot": target_sc, "cust_1p": 0, "cust_3p": 0, "cust_sxkd": 0, "load_weight": 0.0, "ma_lo": cr["ma_lo"] or ""},
                    )
                    if int(cr["so_pha"] or 1) >= 3:
                        agg["cust_3p"] += 1
                    else:
                        agg["cust_1p"] += 1
                    if is_sx:
                        agg["cust_sxkd"] += 1
                    agg["load_weight"] = round(float(agg["load_weight"]) + w_val, 2)
                eff_loads = rebuilt_loads
        except Exception:
            pass

    # 5) deleted_poles (Load Preservation Guard applied cleanly)
    for dsc in (topo_ov.get("deleted_poles") or []):
        if dsc in merged_map:
            continue
        if dsc not in pole_by_code:
            stale_notes.append(f"deleted_poles:{dsc} không còn trên TTHT")
            continue
        ld_d = eff_loads.get(dsc) or {}
        if int(ld_d.get("cust_1p") or 0) + int(ld_d.get("cust_3p") or 0) > 0:
            naming_errors.append(f"Không thể xóa cột '{dsc}' vì còn khách hàng; hãy gán lại KH hoặc Gộp cột trước.")
            continue
        del pole_by_code[dsc]
        eff_loads.pop(dsc, None)
        for p_o in pole_by_code.values():
            for fld in ("lk_next", "lk_prev"):
                p_o[fld] = "$".join(t for t in (p_o.get(fld) or "").split("$") if t.strip() and t.strip().upper() != dsc)

    return list(pole_by_code.values()), eff_loads, eff_lat, eff_lon, naming_errors, stale_notes


def compute_overlap_clusters(poles: List[Dict[str, Any]], threshold_m: float = 2.0) -> List[Dict[str, Any]]:
    """Detect co-located poles (< 2.0m apart) needing Auto-Spiderfy / Overlap Picker on map."""
    pts = [p for p in poles if p.get("lat") not in (None, "") and p.get("lon") not in (None, "")]
    n = len(pts)
    adj: Dict[int, List[int]] = defaultdict(list)
    for i in range(n):
        la1, lo1 = float(pts[i]["lat"]), float(pts[i]["lon"])
        for j in range(i + 1, n):
            la2, lo2 = float(pts[j]["lat"]), float(pts[j]["lon"])
            if abs(la1 - la2) > 0.0001 or abs(lo1 - lo2) > 0.0001:
                continue
            d_m = haversine_km(la1, lo1, la2, lo2) * 1000.0
            if d_m < threshold_m:
                adj[i].append(j)
                adj[j].append(i)
    vis: Set[int] = set()
    clusters: List[Dict[str, Any]] = []
    for i in range(n):
        if i in vis or i not in adj:
            continue
        comp = []
        q = [i]
        vis.add(i)
        while q:
            u = q.pop()
            comp.append(u)
            for v in adj[u]:
                if v not in vis:
                    vis.add(v)
                    q.append(v)
        names = sorted(str(pts[k]["so_cot"]) for k in comp)
        clusters.append({
            "poles": names,
            "lat": round(sum(float(pts[k]["lat"]) for k in comp) / len(comp), 7),
            "lon": round(sum(float(pts[k]["lon"]) for k in comp) / len(comp), 7),
        })
    return clusters


def _bbox_for_nodes(nodes: Iterable[str], pole_map: Dict[str, Dict[str, Any]]) -> Optional[List[List[float]]]:
    lats, lons = [], []
    for sc in nodes:
        p = pole_map.get(sc)
        if p and p.get("lat") not in (None, "") and p.get("lon") not in (None, ""):
            lats.append(float(p["lat"]))
            lons.append(float(p["lon"]))
    if not lats:
        return None
    pad = 0.00025
    return [[min(lats) - pad, min(lons) - pad], [max(lats) + pad, max(lons) + pad]]


def build_unmatched_customer_diagnostics(
    unmatched_customers: List[Dict[str, Any]],
    pole_map: Dict[str, Dict[str, Any]],
    dismissed_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Build structured diagnostic items for unmatched CMIS customers (Txxx vs branch poles)."""
    if not unmatched_customers:
        return []
    dismissed = dismissed_ids or set()
    out: List[Dict[str, Any]] = []
    txxx = [u for u in unmatched_customers if re.match(r"^T\d+", str(u.get("so_cot_cmis") or ""), re.IGNORECASE)]
    branch_u = [u for u in unmatched_customers if u not in txxx]
    if txxx:
        out.append({
            "id": "UNMATCHED_CUST:T_HUB",
            "layer": "L4_CMIS",
            "code": "UNMATCHED_CUSTOMER_POLES",
            "severity": "warning",
            "title": f"{len(txxx)} KH gắn mã tủ/trạm ({', '.join(sorted({x['so_cot_cmis'] for x in txxx})[:3])}) chưa khớp tên cột gốc",
            "diagnosis_hint": "Gắn 1 chạm toàn bộ nhóm KH mã Txxx này về Cột Gốc TBA.",
            "focus_nodes": [],
            "focus_edges": [],
            "suggested_edges": [],
            "bbox": None,
            "actions": [{"type": "remap_cust_to_root", "label": "📌 Gắn về Cột Gốc TBA", "ma_ddos": [x["ma_ddo"] for x in txxx]}],
            "dismissible": False,
            "dismissed": "UNMATCHED_CUST:T_HUB" in dismissed,
        })
    if branch_u:
        focus = [c for u in branch_u for c in (u.get("suggested_poles") or [])[:1]]
        out.append({
            "id": "UNMATCHED_CUST:BRANCH",
            "layer": "L4_CMIS",
            "code": "UNMATCHED_CUSTOMER_POLES",
            "severity": "warning",
            "title": f"{len(branch_u)} KH ở cột nhánh thiếu trên TTHT ({', '.join(sorted({x['so_cot_cmis'] for x in branch_u})[:4])})",
            "diagnosis_hint": "Gắn vào cột tiền tố gần nhất hoặc thêm nhanh cột mới nối vào nhánh.",
            "focus_nodes": focus,
            "focus_edges": [],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes(focus, pole_map),
            "actions": [],
            "dismissible": False,
            "dismissed": "UNMATCHED_CUST:BRANCH" in dismissed,
        })
    return out


def build_structured_diagnostics(
    *,
    ma_diem_do: str,
    pole_map: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, Any]],
    poles_detail: List[Dict[str, Any]],
    topology_anomalies: List[Dict[str, Any]],
    disconnected_bridges: List[Dict[str, Any]],
    chord_loop_edges: List[Dict[str, Any]],
    tie_switches: List[Dict[str, Any]],
    wire_crossings: List[Dict[str, Any]],
    fold_backs: List[Dict[str, Any]],
    vdrop_obs_points: List[Dict[str, Any]],
    unmatched_customers: List[Dict[str, Any]],
    station_lat: Optional[float],
    station_lon: Optional[float],
    stale_notes: Optional[List[str]] = None,
    dismissed_ids: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Build actionable `diagnostic_items[]` with coordinates/bbox/actions and filter dismissed items."""
    dismissed = dismissed_ids or set()
    items: List[Dict[str, Any]] = []

    def _push(item: Dict[str, Any]) -> None:
        if item["id"] in dismissed:
            item["dismissed"] = True
        else:
            item["dismissed"] = False
        items.append(item)

    # 1. Disconnected islands + bridge candidates + catch-all for any unbridged disconnected pole
    covered_disc: Set[str] = set()
    if disconnected_bridges:
        for idx, br in enumerate(disconnected_bridges):
            nodes = [br["from"], br["to"]]
            covered_disc.update(nodes)
            _push({
                "id": f"DISC:{br['from']}-{br['to']}",
                "layer": "L1_TOPOLOGY",
                "code": "DISCONNECTED_POLES",
                "severity": "warning" if (br.get("cluster_kva", 0) > 0 or br.get("cluster_poles", 0) >= 2) else "info",
                "title": f"Đứt mạch {br.get('cluster_poles', 1)} cột ({br.get('cluster_kva', 0)} kVA) tại {br['to']}",
                "diagnosis_hint": f"Cột {br['to']} chưa nối dây về nguồn TBA nên {br.get('cluster_kva', 0)} kVA chưa được cấp điện. Gợi ý nối {br['from']} ↔ {br['to']} ({br.get('dist_m')}m).",
                "focus_nodes": nodes,
                "focus_edges": [[br["from"], br["to"]]],
                "suggested_edges": [[br["from"], br["to"]]],
                "bbox": _bbox_for_nodes(nodes, pole_map),
                "actions": [{"type": "connect_edge", "label": f"⚡ Nối {br['from']} ↔ {br['to']}", "from": br["from"], "to": br["to"]}],
                "dismissible": False,
            })
    unbridged_disc = [
        p for p in poles_detail
        if p.get("is_disconnected") and p.get("so_cot") not in covered_disc
    ]
    if unbridged_disc:
        u_names = [str(p["so_cot"]) for p in unbridged_disc]
        u_kva = round(sum(float(p.get("own_kva") or 0.0) for p in unbridged_disc), 2)
        _push({
            "id": f"DISC:UNBRIDGED:{'+'.join(u_names[:4])}",
            "layer": "L1_TOPOLOGY",
            "code": "DISCONNECTED_POLES",
            "severity": "warning" if (u_kva > 0 or len(u_names) >= 2) else "info",
            "title": f"Đứt mạch {len(u_names)} cột ({u_kva} kVA): {', '.join(u_names[:4])}",
            "diagnosis_hint": "Các cột này trên TTHT chưa có liên kết về lưới chính TBA (vượt >150m hoặc thiếu tọa độ). Dùng 'Vẽ dây nối' hoặc kiểm tra lại cột cha.",
            "focus_nodes": u_names[:6],
            "focus_edges": [],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes(u_names[:6], pole_map),
            "actions": [],
            "dismissible": False,
        })

    # 2. Fake tie loops & chord loops (can be deleted OR marked Open Switch NO)
    for ts in tie_switches:
        u, v = ts.get("from", ""), ts.get("to", "")
        if not (u and v) or ts.get("is_open_switch"):
            continue
        _push({
            "id": f"TIE:{min(u,v)}-{max(u,v)}",
            "layer": "L1_TOPOLOGY",
            "code": "FAKE_TIE_LOOP",
            "severity": "warning",
            "title": f"Liên kết vòng giữa 2 lộ: {u} ↔ {v} ({ts.get('feeders', '')})",
            "diagnosis_hint": "Nếu thực tế có dây dự phòng để hở -> chọn Đặt Điểm mở (NO); nếu TTHT nhập sai -> chọn Xóa liên kết.",
            "focus_nodes": [u, v],
            "focus_edges": [[u, v]],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes([u, v], pole_map),
            "actions": [
                {"type": "mark_open_switch", "label": "🔓 Đặt Điểm mở (NO)", "from": u, "to": v},
                {"type": "remove_edge", "label": "✂️ Xóa liên kết", "from": u, "to": v},
            ],
            "dismissible": True,
        })

    for ch in chord_loop_edges:
        u, v = ch.get("from", ""), ch.get("to", "")
        if not (u and v):
            continue
        _push({
            "id": f"CHORD:{min(u,v)}-{max(u,v)}",
            "layer": "L1_TOPOLOGY",
            "code": "TTHT_CHORD_LOOP",
            "severity": "warning",
            "title": f"Cạnh nối vòng kín TTHT: {u} ↔ {v} ({ch.get('length_m', '?')}m)",
            "diagnosis_hint": "Loại bỏ cạnh khép vòng giả hoặc đánh dấu lèo hở NO nếu là cầu liên lạc dự phòng.",
            "focus_nodes": [u, v],
            "focus_edges": [[u, v]],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes([u, v], pole_map),
            "actions": [
                {"type": "remove_edge", "label": "✂️ Xóa cạnh vòng", "from": u, "to": v},
                {"type": "mark_open_switch", "label": "🔓 Đặt Điểm mở (NO)", "from": u, "to": v},
            ],
            "dismissible": True,
        })

    # 3. Wire crossings (1-Click Uncross!)
    for cr in wire_crossings:
        u1, v1, u2, v2 = cr["u1"], cr["v1"], cr["u2"], cr["v2"]
        nodes = [u1, v1, u2, v2]
        _push({
            "id": f"CROSS:{u1}-{v1}x{u2}-{v2}",
            "layer": "L2_GEOMETRY",
            "code": "WIRE_CROSSING",
            "severity": "warning",
            "title": f"Dây cắt chéo: {u1}–{v1} × {u2}–{v2}",
            "diagnosis_hint": "Kiểm tra nhảy thứ tự cột hoặc sai GPS 2 cột. Có thể Gỡ chéo 1 chạm.",
            "focus_nodes": nodes,
            "focus_edges": [[u1, v1], [u2, v2]],
            "suggested_edges": [[u1, u2], [v1, v2]],
            "bbox": _bbox_for_nodes(nodes, pole_map),
            "actions": [
                {"type": "uncross_rewire", "label": f"🔀 Gỡ chéo ({u1}–{u2} & {v1}–{v2})", "remove": [[u1, v1], [u2, v2]], "connect": [[u1, u2], [v1, v2]]},
                {"type": "swap_gps", "label": f"📍 Hoán đổi GPS {v1} ↔ {u2}", "pole_a": v1, "pole_b": u2},
            ],
            "dismissible": True,
        })

    # 4. Sharp fold-backs
    for fb in fold_backs:
        piv, n1, n2, ang = fb["pivot"], fb["n1"], fb["n2"], fb["angle_deg"]
        nodes = [piv, n1, n2]
        _push({
            "id": f"FOLD:{piv}:{min(n1,n2)}->{max(n1,n2)}",
            "layer": "L2_GEOMETRY",
            "code": "SHARP_FOLD_BACK",
            "severity": "warning",
            "title": f"Đoạn gập góc nhọn {ang:.1f}° tại {piv} ({n1} vs {n2})",
            "diagnosis_hint": "Nếu đi chung dọc lề đường thực tế -> Đánh dấu hợp lệ; nếu nhảy cóc thứ tự -> Gỡ & nối lại.",
            "focus_nodes": nodes,
            "focus_edges": [[piv, n1], [piv, n2]],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes(nodes, pole_map),
            "actions": [
                {"type": "remove_edge", "label": f"✂️ Cắt {piv}–{n2}", "from": piv, "to": n2},
            ],
            "dismissible": True,
        })

    # 5. Overlap clusters (< 2.0m) & GPS Cluster Offset vs Isolated GPS Outlier
    overlaps = compute_overlap_clusters(list(pole_map.values()), threshold_m=2.0)
    for ovc in overlaps:
        pnames = ovc["poles"]
        _push({
            "id": f"OVERLAP:{'+'.join(pnames)}",
            "layer": "L2_GEOMETRY",
            "code": "OVERLAP_POLES",
            "severity": "info",
            "title": f"{len(pnames)} cột trùng tọa độ GPS (<2m): {', '.join(pnames)}",
            "diagnosis_hint": "Hai ghim cột nằm chồng khít lên nhau trên bản đồ (đã tách nhẹ để bấm chọn). Nếu là 1 cột ghi nhầm 2 tên -> Bấm Gộp; nếu là 2 cột riêng -> Dời tọa độ.",
            "focus_nodes": pnames,
            "focus_edges": [],
            "suggested_edges": [],
            "bbox": _bbox_for_nodes(pnames, pole_map),
            "actions": ([{"type": "merge_poles", "label": f"🔗 Gộp {pnames[1]} → {pnames[0]}", "src": pnames[1], "dst": pnames[0]}] if len(pnames) >= 2 else []),
            "dismissible": True,
        })

    if station_lat and station_lon:
        far_poles = []
        near_min = 999999.0
        for sc, p in pole_map.items():
            if p.get("lat") and p.get("lon"):
                dm = haversine_km(float(station_lat), float(station_lon), float(p["lat"]), float(p["lon"])) * 1000.0
                if dm < near_min:
                    near_min = dm
                if dm > 1500.0:
                    far_poles.append((sc, round(dm, 1)))
        if far_poles:
            if near_min > 300.0 and len(far_poles) >= max(3, int(len(pole_map) * 0.7)):
                all_p = [sc for sc in pole_map]
                _push({
                    "id": "GPS_CLUSTER_OFFSET",
                    "layer": "L2_GEOMETRY",
                    "code": "GPS_CLUSTER_OFFSET",
                    "severity": "warning",
                    "title": f"Lệch ghim TBA khỏi toàn bộ cụm cột ({round(near_min,0):.0f}m – {far_poles[0][1]:.0f}m)",
                    "diagnosis_hint": "Cả lưới cột lệch xa tọa độ trạm trên ttht_tba_gis. Dời ghim TBA về đầu cụm cột.",
                    "focus_nodes": [sc for sc, _ in far_poles[:6]],
                    "focus_edges": [],
                    "suggested_edges": [],
                    "bbox": _bbox_for_nodes(all_p[:20], pole_map),
                    "actions": [{"type": "snap_tba_to_cluster", "label": "📍 Dời ghim TBA về cụm cột"}],
                    "dismissible": False,
                })
            else:
                for sc, dm in far_poles[:5]:
                    _push({
                        "id": f"GPS_OUTLIER:{sc}",
                        "layer": "L2_GEOMETRY",
                        "code": "GPS_OUTLIER_POLE",
                        "severity": "warning",
                        "title": f"Cột {sc} lệch GPS bất thường ({dm:.0f}m khỏi TBA)",
                        "diagnosis_hint": "Sai tọa độ đơn lẻ trên TTHT. Kéo lại ghim cột hoặc chọn điểm nối lân cận.",
                        "focus_nodes": [sc],
                        "focus_edges": [],
                        "suggested_edges": [],
                        "bbox": _bbox_for_nodes([sc], pole_map),
                        "actions": [{"type": "drag_pole_gps", "label": f"📍 Kéo sửa GPS cột {sc}", "so_cot": sc}],
                        "dismissible": False,
                    })

    # 6. Physics VDROP_OBS_MISMATCH root-cause split (Phú Cần 1 vs Hà Yến 2)
    bad_obs = [pt for pt in vdrop_obs_points if abs(float(pt.get("diff_pct") or 0.0)) >= 2.5]
    if bad_obs:
        by_fd: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for pt in bad_obs:
            by_fd[str(pt.get("feeder") or "")].append(pt)
        for fd, pts_fd in by_fd.items():
            pts_fd.sort(key=lambda x: -abs(float(x.get("diff_pct") or 0.0)))
            worst = pts_fd[0]
            root_pts = [pt for pt in vdrop_obs_points if pt.get("feeder") == fd and int(pt.get("depth") or 99) <= 5 and abs(float(pt.get("diff_pct") or 0.0)) >= 2.0]
            is_root_cause = bool(root_pts)
            focus_n = [p["so_cot"] for p in pts_fd[:4]]
            _push({
                "id": f"VDROP_OBS:{fd}:{worst['so_cot']}",
                "layer": "L3_PHYSICS",
                "code": "VDROP_OBS_MISMATCH",
                "severity": "warning",
                "title": f"Lộ {fd} lệch sụt áp thực đo tại {worst['so_cot']}: BFS {worst['bfs_pct']}% vs Đo xa {worst['obs_pct']}% (lệch {worst['diff_pct']:+.2f}%)",
                "diagnosis_hint": (
                    "Lệch ngay từ cột gần nguồn (depth <= 5): kiểm tra Cột Gốc TBA / GPS đầu nguồn / công suất hoặc số pha."
                    if is_root_cause else
                    f"Lệch dồn cuối nhánh tới {worst['so_cot']}: kiểm tra lại cỡ dây đoạn nhánh rẽ hoặc cân pha."
                ),
                "focus_nodes": focus_n,
                "focus_edges": [],
                "suggested_edges": [],
                "bbox": _bbox_for_nodes(focus_n, pole_map),
                "actions": [{"type": "inspect_feeder_wires", "label": f"🧵 Kiểm tra dây Lộ {fd}", "feeder": fd}],
                "dismissible": True,
            })

    # 7. Unmatched CMIS customers split (Txxx vs branch)
    for uc_item in build_unmatched_customer_diagnostics(unmatched_customers, pole_map, dismissed):
        _push(uc_item)

    if stale_notes:
        _push({
            "id": "STALE_OVERRIDE",
            "layer": "L1_TOPOLOGY",
            "code": "STALE_OVERRIDE",
            "severity": "warning",
            "title": f"Có {len(stale_notes)} đính chính cũ trỏ vào cột TTHT đã thay đổi",
            "diagnosis_hint": "; ".join(stale_notes[:3]),
            "focus_nodes": [],
            "focus_edges": [],
            "suggested_edges": [],
            "bbox": None,
            "actions": [],
            "dismissible": False,
        })

    # Keep active (non-dismissed) warnings synced back to legacy `topology_anomalies` codes too
    filtered_items = [it for it in items if not it.get("dismissed")]
    return items, filtered_items


def evaluate_hard_guards(
    *,
    ma_diem_do: str,
    raw_poles: List[Dict[str, Any]],
    topo_ov: Dict[str, Any],
    tree_res: Optional[Dict[str, Any]] = None,
    naming_errors: Optional[List[str]] = None,
    neighbor_is_1p: Optional[bool] = None,
) -> Dict[str, Any]:
    """Evaluate all 5 physical & operational Hard Guards before Preview response or Commit."""
    code = (ma_diem_do or "").strip()
    errs: List[str] = []
    if not code:
        errs.append("Mã điểm đo TBA đang trống — phải ánh xạ mã TTHT/CMIS trước khi lưu đính chính.")
    for ne in (naming_errors or []):
        errs.append(ne)

    # Loop Guard: check if user's `connect_edges` closes an undirected cycle inside connected tree
    loop_blocked: List[List[str]] = []
    pmap = (tree_res or {}).get("pole_map") or {str(p.get("so_cot") or "").upper(): p for p in raw_poles}
    rm_set = {_norm_edge_key(u, v) for u, v in (topo_ov.get("remove_edges") or [])}
    op_set = {_norm_edge_key(u, v) for u, v in (topo_ov.get("open_switches") or [])}
    uf = {sc: sc for sc in pmap}

    def _find(x: str) -> str:
        while uf.get(x, x) != x:
            uf[x] = uf.get(uf[x], uf[x])
            x = uf[x]
        return x

    def _union(a: str, b: str) -> bool:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            uf[ra] = rb
            return True
        return False

    for p in pmap.values():
        sc = str(p.get("so_cot") or "").upper()
        for f_lk in ("lk_next", "lk_prev"):
            for ref in (p.get(f_lk) or "").split("$"):
                rs = ref.strip().upper()
                if rs in pmap and rs != sc:
                    ek = _norm_edge_key(sc, rs)
                    if ek not in rm_set and ek not in op_set:
                        _union(sc, rs)
    for pair in (topo_ov.get("connect_edges") or []):
        u, v = pair[0], pair[1]
        if u in pmap and v in pmap and u != v:
            if not _union(u, v):
                loop_blocked.append([u, v])
    if loop_blocked:
        errs.append(f"Loop Guard: Nối {', '.join(f'{a}↔{b}' for a, b in loop_blocked)} tạo mạch vòng kín — hãy đặt làm Điểm mở (NO) thay vì nối cứng.")

    island_kva = float((tree_res or {}).get("disconnected_kva") or 0.0)
    island_cnt = len((tree_res or {}).get("island_poles") or [])
    phase_ok = True
    if tree_res is not None and not tree_res.get("is_single_phase") and neighbor_is_1p:
        phase_ok = False
        errs.append("Phase Lock Guard: Cấm chuyển tải nhánh 3 pha 400V sang Trạm Nhận 1 pha 230V.")

    return {
        "ok": len(errs) == 0,
        "errors": errs,
        "loop_blocked": loop_blocked,
        "island_kva": round(island_kva, 2),
        "island_pole_cnt": island_cnt,
        "phase_ok": phase_ok,
    }


def generate_ttht_action_checklist(topo_ov: Dict[str, Any], span_wires: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Convert overrides into actionable field-update instructions for TTHT Web / CMIS team."""
    out: List[Dict[str, str]] = []
    if topo_ov.get("root_pole"):
        out.append({"target": "TTHT Web", "pole": topo_ov["root_pole"], "action": f"Đặt cột {topo_ov['root_pole']} làm cột gốc đầu nguồn TBA (TBA_TU)."})
    if topo_ov.get("tba_coords"):
        tc = topo_ov["tba_coords"]
        out.append({"target": "TTHT Web", "pole": "TBA", "action": f"Cập nhật tọa độ TBA về ({tc['lat']:.6f}, {tc['lon']:.6f})."})
    for ap in (topo_ov.get("added_poles") or []):
        out.append({"target": "TTHT Web", "pole": ap["so_cot"], "action": f"Vẽ bổ sung cột {ap['so_cot']} (Lộ {ap.get('feeder') or '?'}) tại ({ap.get('lat')}, {ap.get('lon')})."})
    for src, dst in (topo_ov.get("merged_poles") or {}).items():
        out.append({"target": "TTHT Web", "pole": src, "action": f"Xóa cột trùng tọa độ {src}, gộp liên kết & khách hàng về {dst}."})
    for dsc in (topo_ov.get("deleted_poles") or []):
        out.append({"target": "TTHT Web", "pole": dsc, "action": f"Xóa cột ảo/không tồn tại {dsc}."})
    for sc, co in (topo_ov.get("pole_coords") or {}).items():
        out.append({"target": "TTHT Web", "pole": sc, "action": f"Dời ghim GPS cột {sc} về ({co['lat']:.6f}, {co['lon']:.6f})."})
    for sc, fd_str in (topo_ov.get("pole_feeders") or {}).items():
        out.append({"target": "TTHT Web", "pole": sc, "action": f"Cập nhật lộ qua cột {sc} thành [{fd_str}]."})
    for u, v in (topo_ov.get("remove_edges") or []):
        out.append({"target": "TTHT Web", "pole": u, "action": f"Gỡ liên kết LK_COT1/LK_COT3 sai giữa {u} và {v}."})
    for u, v in (topo_ov.get("connect_edges") or []):
        out.append({"target": "TTHT Web", "pole": u, "action": f"Nối bổ sung LK_COT1 từ {u} → {v}."})
    for u, v in (topo_ov.get("open_switches") or []):
        out.append({"target": "TTHT Web", "pole": u, "action": f"Đánh dấu Điểm mở lèo hở thường trực (NO) tại {u} ↔ {v}."})
    for ddo, sc_t in (topo_ov.get("customer_pole_map") or {}).items():
        out.append({"target": "CMIS / TTHT KH", "pole": sc_t, "action": f"Sửa SO_COT của công tơ {ddo} thành {sc_t}."})
    for sw in (span_wires or []):
        out.append({"target": "BM2 / GIS Dây", "pole": f"{sw.get('pole_from')}→{sw.get('pole_to')}", "action": f"Cập nhật tiết diện dây đoạn {sw.get('pole_from')}–{sw.get('pole_to')} thành {sw.get('wire_type')}."})
    return out


def reconcile_overrides_with_ttht(conn: Any, ma_diem_do: str) -> Dict[str, Any]:
    """After TTHT sync writes fresh poles, retire matched overrides and flag missing poles as stale."""
    ensure_repair_tables(conn)
    code = (ma_diem_do or "").strip()
    row = conn.execute("SELECT override_json, note, updated_at FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
    if not row or not row["override_json"]:
        return {"had_override": False, "auto_retired": False, "stale_count": 0}
    ov = parse_topo_override(row["override_json"])
    raw_poles = [dict(r) for r in conn.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (code,)).fetchall()]
    new_hash = compute_raw_ttht_hash(raw_poles)
    pmap = {str(p.get("so_cot") or "").upper(): p for p in raw_poles if p.get("so_cot")}
    raw_edges: Set[Tuple[str, str]] = set()
    for p in raw_poles:
        sc = str(p.get("so_cot") or "").upper()
        for f in ("lk_next", "lk_prev"):
            for ref in (p.get(f) or "").split("$"):
                ek = _norm_edge_key(sc, ref)
                if ek:
                    raw_edges.add(ek)

    retired_items: List[str] = []
    # Retire connect_edges now present in raw TTHT edges; retire remove_edges now gone from TTHT
    kept_connect = []
    for u, v in (ov.get("connect_edges") or []):
        ek = _norm_edge_key(u, v)
        if ek and ek in raw_edges:
            retired_items.append(f"connect:{u}-{v}")
        else:
            kept_connect.append([u, v])
    ov["connect_edges"] = kept_connect

    kept_remove = []
    for u, v in (ov.get("remove_edges") or []):
        ek = _norm_edge_key(u, v)
        if ek and ek not in raw_edges:
            retired_items.append(f"remove:{u}-{v}")
        else:
            kept_remove.append([u, v])
    ov["remove_edges"] = kept_remove

    kept_added = []
    for ap in (ov.get("added_poles") or []):
        if ap["so_cot"] in pmap:
            retired_items.append(f"added_pole:{ap['so_cot']}")
        else:
            kept_added.append(ap)
    ov["added_poles"] = kept_added

    _, _, _, _, _, stale_notes = resolve_effective_station_poles_and_loads(
        conn, code, raw_poles, {}, None, None, ov
    )
    ov["base_ttht_hash"] = new_hash
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not has_meaningful_topo_override(ov):
        conn.execute("DELETE FROM lv_topology_overrides WHERE ma_diem_do=?", (code,))
        return {"had_override": True, "auto_retired": True, "retired_items": retired_items, "stale_count": 0}
    conn.execute(
        "UPDATE lv_topology_overrides SET override_json=?, updated_at=? WHERE ma_diem_do=?",
        (json.dumps(ov, ensure_ascii=False), now_iso, code),
    )
    return {"had_override": True, "auto_retired": False, "retired_items": retired_items, "stale_count": len(stale_notes)}


def _sync_fb_override_and_revisions(conn: Any, code: str, ov_json: Optional[str], note: str, now_iso: str) -> bool:
    """Push `lv_topology_overrides`, `lv_span_wire_overrides`, and last 5 revisions to Firebase RTDB; bump `_meta/rev`."""
    from app.db.firebase_sync import fb_delete_record, fb_is_enabled, fb_put_json, fb_put_record

    if not fb_is_enabled():
        return False
    ok = True
    if ov_json is None:
        ok = ok and fb_delete_record("lv_topology_overrides", code)
    else:
        ok = ok and fb_put_record("lv_topology_overrides", code, {
            "ma_diem_do": code,
            "override_json": ov_json,
            "note": note,
            "updated_at": now_iso,
        })
    try:
        revs = [
            dict(r)
            for r in conn.execute(
                "SELECT rev_id, ma_diem_do, version, before_json, after_json, span_before_json, span_after_json, author, note, created_at "
                "FROM lv_topology_revisions WHERE ma_diem_do=? ORDER BY rev_id DESC LIMIT 5",
                (code,),
            ).fetchall()
        ]
        ok = ok and fb_put_record("lv_topology_revisions", code, {"ma_diem_do": code, "revisions": revs, "updated_at": now_iso})
    except Exception:
        ok = False
    try:
        fb_put_json("ops_state/_meta/rev", {"rev": now_iso, "last_code": code})
    except Exception:
        pass
    return ok


def refresh_lv_diagnostic_index(
    conn: Any,
    ma_diem_do: str,
    commit: bool = False,
    _preloaded: Optional[Tuple[str, str, Dict[str, str], Dict[str, float]]] = None,
) -> Optional[Dict[str, Any]]:
    """Compute and upsert `lv_diagnostic_index` row for a single TBA (~20ms)."""
    from app.services.lv_transfer import (
        _build_lv_tree_and_bfs,
        _load_station_cutoff_dates,
        _load_station_k_kcb,
        _load_station_peaks,
        _resolve_rolling_30d_window,
        CONDUCTOR_SPECS,
        resolve_station_04kv_gps,
    )

    ensure_repair_tables(conn)
    code = (ma_diem_do or "").strip()
    if not code:
        return None
    st = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
    if not st:
        return None
    st_d = dict(st)
    gis = conn.execute("SELECT lat, lon, ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
    poles, loads, _ = load_station_poles_and_loads(conn, code)
    st_lat, st_lon = resolve_station_04kv_gps(
        poles,
        gis["lat"] if gis else None,
        gis["lon"] if gis else None,
    )
    if _preloaded is not None:
        eff_sd, eff_ed, cutoffs, peaks = _preloaded
    else:
        eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        cutoffs = _load_station_cutoff_dates(conn)
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
    skva = float(peaks.get(code) or st_d.get("sdm") or 50.0)

    has_poles = 1 if poles else 0
    warn_topo_cnt = 0
    warn_wire_cnt = 0
    vdrop_mismatch_cnt = 0
    max_obs_err_pct = 0.0
    orphan_cust_cnt = 0
    overlap_pole_cnt = 0
    gps_outlier_cnt = 0
    has_override = 0
    is_stale_override = 0
    top_codes: List[str] = []

    if poles:
        tree = _build_lv_tree_and_bfs(
            poles,
            loads,
            skva,
            st_lat,
            st_lon,
            CONDUCTOR_SPECS["ABC70"],
            branch_spec=CONDUCTOR_SPECS["ABC50"],
            conn=conn,
            ma_diem_do=code,
            ttht_ma_tram=(gis["ttht_ma_tram"] if gis else ""),
            k_kcb=_load_station_k_kcb(conn, code, eff_sd, eff_ed),
            station_sdm_kva=float(st_d.get("sdm") or 0.0),
        )
        items = [it for it in (tree.get("diagnostic_items") or []) if not it.get("dismissed")]
        anoms = [a for a in (tree.get("topology_anomalies") or []) if a.get("severity") == "warning"]
        for a in anoms:
            c = str(a.get("code") or "")
            if c.startswith("WIRE_"):
                warn_wire_cnt += 1
            else:
                warn_topo_cnt += 1
            if c not in top_codes:
                top_codes.append(c)
        for it in items:
            c = str(it.get("code") or "")
            if c == "VDROP_OBS_MISMATCH":
                vdrop_mismatch_cnt += 1
            elif c == "OVERLAP_POLES":
                overlap_pole_cnt += 1
            elif c in ("GPS_CLUSTER_OFFSET", "GPS_OUTLIER_POLE"):
                gps_outlier_cnt += 1
            elif c == "STALE_OVERRIDE":
                is_stale_override = 1
            if c not in top_codes and it.get("severity") == "warning":
                top_codes.append(c)
        for pt in (tree.get("vdrop_obs_points") or []):
            ae = abs(float(pt.get("diff_pct") or 0.0))
            if ae > max_obs_err_pct:
                max_obs_err_pct = round(ae, 2)
        pole_set = {str(sc).upper() for sc in (tree.get("pole_map") or {})}
        cust_map = (tree.get("topology_override") or {}).get("customer_pole_map") or {}
        for cr in conn.execute("SELECT ma_ddo, so_cot FROM ttht_lv_customers WHERE ma_diem_do=?", (code,)).fetchall():
            sc_eff = cust_map.get(str(cr["ma_ddo"] or "").strip(), str(cr["so_cot"] or "").strip().upper())
            if not sc_eff or sc_eff not in pole_set:
                orphan_cust_cnt += 1
        if orphan_cust_cnt > 0 and "UNMATCHED_CUSTOMER_POLES" not in top_codes:
            top_codes.append("UNMATCHED_CUSTOMER_POLES")
        has_override = 1 if has_meaningful_topo_override(tree.get("topology_override") or {}) else 0
    else:
        top_codes.append("NO_POLES")

    sw_cnt = conn.execute("SELECT COUNT(*) FROM lv_span_wire_overrides WHERE ma_diem_do=?", (code,)).fetchone()[0]
    if sw_cnt > 0:
        has_override = 1
    is_clean = 1 if (has_poles and warn_topo_cnt == 0 and vdrop_mismatch_cnt == 0 and orphan_cust_cnt == 0 and is_stale_override == 0) else 0
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row_obj = {
        "ma_diem_do": code,
        "ten_tba": st_d.get("ten_tba") or code,
        "xt": st_d.get("xt") or "",
        "has_poles": has_poles,
        "warn_topo_cnt": warn_topo_cnt,
        "warn_wire_cnt": warn_wire_cnt,
        "vdrop_mismatch_cnt": vdrop_mismatch_cnt,
        "max_obs_err_pct": max_obs_err_pct,
        "orphan_cust_cnt": orphan_cust_cnt,
        "overlap_pole_cnt": overlap_pole_cnt,
        "gps_outlier_cnt": gps_outlier_cnt,
        "has_override": has_override,
        "is_stale_override": is_stale_override,
        "is_verified_clean": is_clean,
        "top_codes_json": json.dumps(top_codes[:6], ensure_ascii=False),
        "updated_at": now_iso,
    }
    conn.execute(
        """
        INSERT INTO lv_diagnostic_index (
            ma_diem_do, ten_tba, xt, has_poles, warn_topo_cnt, warn_wire_cnt,
            vdrop_mismatch_cnt, max_obs_err_pct, orphan_cust_cnt, overlap_pole_cnt,
            gps_outlier_cnt, has_override, is_stale_override, is_verified_clean,
            top_codes_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ma_diem_do) DO UPDATE SET
            ten_tba=excluded.ten_tba, xt=excluded.xt, has_poles=excluded.has_poles,
            warn_topo_cnt=excluded.warn_topo_cnt, warn_wire_cnt=excluded.warn_wire_cnt,
            vdrop_mismatch_cnt=excluded.vdrop_mismatch_cnt, max_obs_err_pct=excluded.max_obs_err_pct,
            orphan_cust_cnt=excluded.orphan_cust_cnt, overlap_pole_cnt=excluded.overlap_pole_cnt,
            gps_outlier_cnt=excluded.gps_outlier_cnt, has_override=excluded.has_override,
            is_stale_override=excluded.is_stale_override, is_verified_clean=excluded.is_verified_clean,
            top_codes_json=excluded.top_codes_json, updated_at=excluded.updated_at
        """,
        (
            row_obj["ma_diem_do"], row_obj["ten_tba"], row_obj["xt"], row_obj["has_poles"],
            row_obj["warn_topo_cnt"], row_obj["warn_wire_cnt"], row_obj["vdrop_mismatch_cnt"],
            row_obj["max_obs_err_pct"], row_obj["orphan_cust_cnt"], row_obj["overlap_pole_cnt"],
            row_obj["gps_outlier_cnt"], row_obj["has_override"], row_obj["is_stale_override"],
            row_obj["is_verified_clean"], row_obj["top_codes_json"], row_obj["updated_at"],
        ),
    )
    if commit:
        conn.commit()
    return row_obj


def rebuild_all_lv_diagnostic_index(conn: Any, only_overridden: bool = False) -> int:
    """Populate/refresh `lv_diagnostic_index` for all active public TBAs (or overridden ones on Vercel cold-start)."""
    from app.services.lv_transfer import (
        _load_station_cutoff_dates,
        _load_station_peaks,
        _resolve_rolling_30d_window,
    )

    ensure_repair_tables(conn)
    if only_overridden:
        codes = sorted({
            r[0]
            for q in (
                "SELECT ma_diem_do FROM lv_topology_overrides",
                "SELECT DISTINCT ma_diem_do FROM lv_span_wire_overrides",
            )
            for r in conn.execute(q).fetchall()
            if r[0]
        })
    else:
        codes = [
            r[0]
            for r in conn.execute(
                "SELECT ma_diem_do FROM master_tba "
                "WHERE status='active' AND tai_san='Ngành điện' AND COALESCE(doi_tuong,'SPUBLIC')!='SPRIVATE' "
                "AND COALESCE(ma_diem_do,'')!=''"
            ).fetchall()
        ]
    eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
    cutoffs = _load_station_cutoff_dates(conn)
    peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
    pre = (eff_sd, eff_ed, cutoffs, peaks)
    cnt = 0
    for c in codes:
        if refresh_lv_diagnostic_index(conn, c, commit=False, _preloaded=pre):
            cnt += 1
    conn.commit()
    return cnt


def get_lv_repair_queue(filter_key: str = "all") -> Dict[str, Any]:
    """Fast (~5ms) Triage Queue query over `lv_diagnostic_index` + active stations missing `ma_diem_do`."""
    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        cnt_idx = conn.execute("SELECT COUNT(*) FROM lv_diagnostic_index").fetchone()[0]
        if cnt_idx == 0:
            rebuild_all_lv_diagnostic_index(conn, only_overridden=False)
        rows = [dict(r) for r in conn.execute("SELECT * FROM lv_diagnostic_index ORDER BY warn_topo_cnt DESC, vdrop_mismatch_cnt DESC, orphan_cust_cnt DESC, ten_tba").fetchall()]
        empty_rows = [
            {
                "id": r["id"],
                "ma_diem_do": "",
                "ma_phu": r["ma_phu"] or "",
                "ten_tba": r["ten_tba"] or "",
                "xt": r["xt"] or "",
                "has_poles": 0,
                "warn_topo_cnt": 0,
                "warn_wire_cnt": 0,
                "vdrop_mismatch_cnt": 0,
                "max_obs_err_pct": 0.0,
                "orphan_cust_cnt": 0,
                "overlap_pole_cnt": 0,
                "gps_outlier_cnt": 0,
                "has_override": 0,
                "is_stale_override": 0,
                "is_verified_clean": 0,
                "top_codes_json": '["MISSING_MA_DIEM_DO"]',
            }
            for r in conn.execute(
                "SELECT id, ma_phu, ten_tba, xt FROM master_tba "
                "WHERE status='active' AND tai_san='Ngành điện' AND COALESCE(doi_tuong,'SPUBLIC')!='SPRIVATE' "
                "AND COALESCE(ma_diem_do,'')='' ORDER BY ten_tba"
            ).fetchall()
        ]
    finally:
        conn.close()

    fk = (filter_key or "all").strip().lower()
    items = []
    counts = {
        "total": len(rows) + len(empty_rows),
        "warn_topo": sum(1 for r in rows if r["warn_topo_cnt"] > 0),
        "vdrop_mismatch": sum(1 for r in rows if r["vdrop_mismatch_cnt"] > 0),
        "vdrop_green_trap": sum(1 for r in rows if r["has_poles"] and r["warn_topo_cnt"] == 0 and r["vdrop_mismatch_cnt"] > 0),
        "orphan_cust": sum(1 for r in rows if r["orphan_cust_cnt"] > 0),
        "gps_outlier": sum(1 for r in rows if r["gps_outlier_cnt"] > 0),
        "overlap": sum(1 for r in rows if r["overlap_pole_cnt"] > 0),
        "no_poles": sum(1 for r in rows if not r["has_poles"]) + len(empty_rows),
        "verified_clean": sum(1 for r in rows if r["is_verified_clean"]),
    }

    for r in rows:
        try:
            r["top_codes"] = json.loads(r.get("top_codes_json") or "[]")
        except Exception:
            r["top_codes"] = []
        keep = True
        if fk == "warn_topo":
            keep = r["warn_topo_cnt"] > 0
        elif fk == "vdrop_mismatch":
            keep = r["vdrop_mismatch_cnt"] > 0
        elif fk == "vdrop_green_trap":
            keep = bool(r["has_poles"] and r["warn_topo_cnt"] == 0 and r["vdrop_mismatch_cnt"] > 0)
        elif fk == "orphan_cust":
            keep = r["orphan_cust_cnt"] > 0
        elif fk == "gps_outlier":
            keep = r["gps_outlier_cnt"] > 0
        elif fk == "overlap":
            keep = r["overlap_pole_cnt"] > 0
        elif fk == "no_poles":
            keep = not r["has_poles"]
        elif fk == "verified_clean":
            keep = bool(r["is_verified_clean"])
        elif fk == "needs_fix":
            keep = not r["is_verified_clean"]
        if keep:
            items.append(r)

    if fk in ("all", "no_poles", "needs_fix"):
        for er in empty_rows:
            er["top_codes"] = ["MISSING_MA_DIEM_DO"]
            items.append(er)

    return {"counts": counts, "filter": fk, "items": items}


def preview_lv_repair(
    *,
    ma_diem_do: str,
    scope: str = "single_tree",
    topo_override: Optional[Dict[str, Any]] = None,
    span_wire_overrides: Optional[List[Dict[str, str]]] = None,
    neighbor_code: Optional[str] = None,
    neighbor_topo_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Dry-run Repair Studio simulation in RAM (zero SQLite/Firebase writes)."""
    from app.services.lv_transfer import (
        _build_lv_tree_and_bfs,
        _load_station_cosphi,
        _load_station_cutoff_dates,
        _load_station_k_kcb,
        _load_station_p95_peak,
        _load_station_peaks,
        _resolve_rolling_30d_window,
        analyze_lv_transfer,
        CONDUCTOR_SPECS,
    )

    code = (ma_diem_do or "").strip()
    if not code:
        return {"ok": False, "guards": {"ok": False, "errors": ["Thiếu mã điểm đo TBA — hãy ánh xạ mã trạm trước."], "loop_blocked": [], "island_kva": 0.0, "island_pole_cnt": 0, "phase_ok": False}}

    parsed_ov = parse_topo_override(topo_override or {})
    span_map: Dict[Tuple[str, str], str] = {}
    for sp in (span_wire_overrides or []):
        u = str(sp.get("pole_from") or sp.get("from") or "").strip().upper()
        v = str(sp.get("pole_to") or sp.get("to") or "").strip().upper()
        w = str(sp.get("wire_type") or "").strip().upper()
        if u and v and w:
            span_map[(u, v)] = w
            span_map[(v, u)] = w

    extra_by_st: Dict[str, Dict[str, Any]] = {code: parsed_ov}
    if neighbor_code and neighbor_topo_override is not None:
        extra_by_st[(neighbor_code or "").strip()] = parse_topo_override(neighbor_topo_override)

    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        st_row = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
        if not st_row:
            raise ValueError(f"Không tìm thấy trạm {code}")
        st_d = dict(st_row)
        if topo_override is None:
            ov_db_row = conn.execute("SELECT override_json, note FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
            if ov_db_row and ov_db_row["override_json"]:
                parsed_ov = parse_topo_override(ov_db_row["override_json"])
                parsed_ov["_note"] = ov_db_row["note"] or ""
                extra_by_st[code] = parsed_ov
        span_list_eff: List[Dict[str, str]] = []
        if span_wire_overrides is None:
            for sr in conn.execute(
                "SELECT pole_from, pole_to, wire_type FROM lv_span_wire_overrides WHERE ma_diem_do=? ORDER BY pole_from, pole_to",
                (code,),
            ).fetchall():
                u, v, w = str(sr["pole_from"] or "").strip().upper(), str(sr["pole_to"] or "").strip().upper(), str(sr["wire_type"] or "").strip().upper()
                if u and v and w:
                    span_map[(u, v)] = w
                    span_map[(v, u)] = w
                    span_list_eff.append({"pole_from": u, "pole_to": v, "wire_type": w})
        else:
            for sp in span_wire_overrides:
                u = str(sp.get("pole_from") or sp.get("from") or "").strip().upper()
                v = str(sp.get("pole_to") or sp.get("to") or "").strip().upper()
                w = str(sp.get("wire_type") or "").strip().upper()
                if u and v and w:
                    span_list_eff.append({"pole_from": u, "pole_to": v, "wire_type": w})

        gis = conn.execute("SELECT lat, lon, ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?", (code,)).fetchone()
        raw_poles = [dict(r) for r in conn.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (code,)).fetchall()]
        raw_loads = {r["so_cot"]: dict(r) for r in conn.execute("SELECT * FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (code,)).fetchall()}
        eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        cutoffs = _load_station_cutoff_dates(conn)
        sd_a = cutoffs[code] if (cutoffs.get(code) and eff_ed and cutoffs[code] <= eff_ed and (not eff_sd or cutoffs[code] > eff_sd)) else eff_sd
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
        skva = float(peaks.get(code) or st_d.get("sdm") or 50.0)
        p95 = _load_station_p95_peak(conn, code, sd_a, eff_ed) or skva
        cosphi = _load_station_cosphi(conn, code, sd_a, eff_ed)
        kkcb = _load_station_k_kcb(conn, code, sd_a, eff_ed)
        from app.services.lv_transfer import resolve_station_04kv_gps
        lat_raw, lon_raw = resolve_station_04kv_gps(
            raw_poles,
            gis["lat"] if gis else None,
            gis["lon"] if gis else None,
        )
        ttht_tram = (gis["ttht_ma_tram"] if gis else "") or ""

        tree_before = _build_lv_tree_and_bfs(
            raw_poles, raw_loads, skva, lat_raw, lon_raw,
            CONDUCTOR_SPECS["ABC70"], cosfi=cosphi, branch_spec=CONDUCTOR_SPECS["ABC50"],
            conn=conn, ma_diem_do=code, ttht_ma_tram=ttht_tram,
            k_kcb=kkcb, vdrop_cal_kva=p95, station_sdm_kva=float(st_d.get("sdm") or 0.0),
        )
        tree_after = _build_lv_tree_and_bfs(
            raw_poles, raw_loads, skva, lat_raw, lon_raw,
            CONDUCTOR_SPECS["ABC70"], cosfi=cosphi, branch_spec=CONDUCTOR_SPECS["ABC50"],
            conn=conn, ma_diem_do=code, ttht_ma_tram=ttht_tram,
            k_kcb=kkcb, vdrop_cal_kva=p95, station_sdm_kva=float(st_d.get("sdm") or 0.0),
            extra_span_overrides=span_map,
            extra_topo_override=parsed_ov,
            extra_topo_overrides_by_station=extra_by_st,
        )
        nb_is_1p = None
        if neighbor_code:
            from app.services.lv_transfer import _is_station_1p
            nb_row = conn.execute("SELECT sdm FROM master_tba WHERE ma_diem_do=?", ((neighbor_code or "").strip(),)).fetchone()
            nb_sdm = float(nb_row["sdm"] or 0.0) if nb_row else 0.0
            nb_is_1p = _is_station_1p(conn, (neighbor_code or "").strip(), sdm_val=nb_sdm)

        # Evaluate unmatched customers & mapped customers_by_pole under patched pole set
        pole_set_after = {str(sc).upper() for sc in (tree_after.get("pole_map") or {})}
        all_pole_names = sorted(pole_set_after)
        cust_map = parsed_ov.get("customer_pole_map") or {}
        unmatched_custs = []
        customers_by_pole_out: Dict[str, List[Dict[str, Any]]] = {}
        for cr in conn.execute("SELECT ma_ddo, ten_khang, so_cot, so_pha, gia_dien FROM ttht_lv_customers WHERE ma_diem_do=?", (code,)).fetchall():
            ddo = str(cr["ma_ddo"] or "").strip()
            sc_c = cust_map.get(ddo, str(cr["so_cot"] or "").strip().upper())
            if sc_c and sc_c in pole_set_after:
                customers_by_pole_out.setdefault(sc_c, []).append({
                    "ma_ddo": ddo,
                    "ten_khang": cr["ten_khang"] or "",
                    "so_pha": int(cr["so_pha"] or 1),
                    "gia_dien": cr["gia_dien"] or "SHBT",
                })
            else:
                sugg = [p for p in all_pole_names if sc_c and (sc_c.startswith(p) or p.startswith(sc_c[:2]))][:3]
                unmatched_custs.append({
                    "ma_ddo": ddo,
                    "ten_khang": cr["ten_khang"] or "",
                    "so_cot_cmis": sc_c,
                    "so_pha": int(cr["so_pha"] or 1),
                    "suggested_poles": sugg,
                })
    finally:
        conn.close()

    guards = evaluate_hard_guards(
        ma_diem_do=code,
        raw_poles=raw_poles,
        topo_ov=parsed_ov,
        tree_res=tree_after,
        naming_errors=tree_after.get("_naming_errors"),
        neighbor_is_1p=nb_is_1p,
    )

    def _metrics(tr: Dict[str, Any]) -> Dict[str, Any]:
        obs_pts = tr.get("vdrop_obs_points") or []
        max_err = max((abs(float(p.get("diff_pct") or 0.0)) for p in obs_pts), default=0.0)
        warns = [a for a in (tr.get("topology_anomalies") or []) if a.get("severity") == "warning"]
        return {
            "vdrop_max_pct": round(float(tr.get("max_vdrop_before_pct") or 0.0), 2),
            "loss_kw": round(float(tr.get("total_loss_before_kw") or 0.0), 3),
            "obs_max_err_pct": round(max_err, 2),
            "warn_cnt": len(warns),
            "island_poles_cnt": len(tr.get("island_poles") or []),
            "disconnected_kva": round(float(tr.get("disconnected_kva") or 0.0), 2),
        }

    mb = _metrics(tree_before)
    ma = _metrics(tree_after)
    transfer_impact = None
    if (scope or "single_tree").strip().lower() == "with_transfer":
        plan = analyze_lv_transfer(
            ma_diem_do=code,
            extra_span_overrides=span_map,
            extra_topo_overrides_by_station=extra_by_st,
        )
        transfer_impact = {
            "neighbors_cnt": len(plan.get("neighbors") or []),
            "recommended_scenario": plan.get("recommended_scenario"),
            "all_scenarios_cnt": len(plan.get("all_scenarios") or []),
            "all_scenarios": (plan.get("all_scenarios") or [])[:5],
        }

    diag_items_out = list(tree_after.get("diagnostic_items") or [])
    existing_diag_ids = {it.get("id") for it in diag_items_out}
    for uc_it in build_unmatched_customer_diagnostics(
        unmatched_custs,
        tree_after.get("pole_map") or {},
        set(parsed_ov.get("dismissed_diagnostics") or []),
    ):
        if uc_it["id"] not in existing_diag_ids:
            diag_items_out.append(uc_it)

    tc_ov = parsed_ov.get("tba_coords") or {}
    eff_lat = tc_ov.get("lat") if isinstance(tc_ov, dict) and tc_ov.get("lat") else lat_raw
    eff_lon = tc_ov.get("lon") if isinstance(tc_ov, dict) and tc_ov.get("lon") else lon_raw
    sdm_v = float(st_d.get("sdm") or 0.0)
    cur_pct_v = round(skva * 100.0 / sdm_v, 1) if sdm_v > 0 else 0.0
    ov_clean = {k: v for k, v in parsed_ov.items() if not k.startswith("_")}
    overlap_clusters = compute_overlap_clusters(list((tree_after.get("pole_map") or {}).values()), threshold_m=2.0)

    return {
        "ok": guards["ok"],
        "ma_diem_do": code,
        "version": int(parsed_ov.get("version") or 0),
        "station": {
            "ma_diem_do": code,
            "ten_tba": st_d.get("ten_tba") or code,
            "xt": st_d.get("xt") or "",
            "sdm": sdm_v,
            "cur_kva": round(skva, 1),
            "cur_pct": cur_pct_v,
            "lat": eff_lat,
            "lon": eff_lon,
            "is_single_phase": bool(tree_after.get("is_single_phase")),
            "ttht_ma_tram": ttht_tram,
        },
        "topo_override": ov_clean,
        "span_wire_overrides": span_list_eff,
        "guards": guards,
        "metrics_before": mb,
        "metrics_after": ma,
        "delta": {
            "vdrop_max_pct": round(ma["vdrop_max_pct"] - mb["vdrop_max_pct"], 2),
            "loss_kw": round(ma["loss_kw"] - mb["loss_kw"], 3),
            "obs_max_err_pct": round(ma["obs_max_err_pct"] - mb["obs_max_err_pct"], 2),
            "warn_cnt": ma["warn_cnt"] - mb["warn_cnt"],
        },
        "diagnostic_items": diag_items_out,
        "unmatched_customers": unmatched_custs,
        "customers_by_pole": customers_by_pole_out,
        "overlap_clusters": overlap_clusters,
        "vdrop_obs_points": tree_after.get("vdrop_obs_points") or [],
        "ttht_action_checklist": generate_ttht_action_checklist(parsed_ov, span_list_eff),
        "tree": {
            k: v
            for k, v in tree_after.items()
            if k not in ("_bfs_ctx", "pole_subtree_by_fd") and not str(k).startswith("_")
        },
        "transfer_impact": transfer_impact,
    }


def commit_lv_repair(
    *,
    ma_diem_do: str,
    expected_version: Optional[int],
    topo_override: Optional[Dict[str, Any]],
    span_wire_overrides: Optional[List[Dict[str, str]]] = None,
    note: str = "",
    author: str = "admin",
) -> Tuple[int, Dict[str, Any]]:
    """Atomically commit v2 topology + span wires + revision history + diagnostic index + Firebase sync.

    Returns `(http_status_code, response_body)`.
    """
    code = (ma_diem_do or "").strip()
    if not code:
        return 422, {"ok": False, "detail": "Mã điểm đo trống — hãy ánh xạ mã trạm TTHT trước."}

    parsed_new = parse_topo_override(topo_override or {})
    pv = preview_lv_repair(
        ma_diem_do=code,
        scope="single_tree",
        topo_override=parsed_new,
        span_wire_overrides=span_wire_overrides,
    )
    if not pv["guards"]["ok"]:
        return 422, {"ok": False, "detail": "; ".join(pv["guards"]["errors"]), "guards": pv["guards"]}

    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    span_list_new = [
        {
            "pole_from": str(sp.get("pole_from") or sp.get("from") or "").strip().upper(),
            "pole_to": str(sp.get("pole_to") or sp.get("to") or "").strip().upper(),
            "wire_type": normalize_wire_type(str(sp.get("wire_type") or "").strip().upper()),
        }
        for sp in (span_wire_overrides or [])
        if str(sp.get("pole_from") or sp.get("from") or "").strip() and str(sp.get("pole_to") or sp.get("to") or "").strip() and str(sp.get("wire_type") or "").strip()
    ]

    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        cur_row = conn.execute("SELECT override_json, note FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
        before_ov = parse_topo_override(cur_row["override_json"]) if (cur_row and cur_row["override_json"]) else parse_topo_override({})
        cur_ver = int(before_ov.get("version") or 0)
        if expected_version is not None and int(expected_version) != cur_ver:
            conn.rollback()
            return 409, {
                "ok": False,
                "detail": f"Dữ liệu trạm vừa được người khác cập nhật (version hiện tại {cur_ver}, của bạn là {expected_version}). Hãy tải lại bản mới nhất.",
                "current_version": cur_ver,
            }

        span_before = [
            dict(r)
            for r in conn.execute("SELECT pole_from, pole_to, wire_type, note FROM lv_span_wire_overrides WHERE ma_diem_do=? ORDER BY pole_from, pole_to", (code,)).fetchall()
        ]
        raw_poles = [dict(r) for r in conn.execute("SELECT * FROM ttht_lv_poles WHERE ma_diem_do=?", (code,)).fetchall()]
        next_ver = cur_ver + 1
        parsed_new["version"] = next_ver
        parsed_new["base_ttht_hash"] = compute_raw_ttht_hash(raw_poles)
        ov_json_out: Optional[str] = None

        if has_meaningful_topo_override(parsed_new):
            ov_json_out = json.dumps({k: v for k, v in parsed_new.items() if not k.startswith("_")}, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO lv_topology_overrides (ma_diem_do, override_json, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    override_json=excluded.override_json, note=excluded.note, updated_at=excluded.updated_at
                """,
                (code, ov_json_out, note or "", now_iso),
            )
        else:
            conn.execute("DELETE FROM lv_topology_overrides WHERE ma_diem_do=?", (code,))

        if span_wire_overrides is not None:
            conn.execute("DELETE FROM lv_span_wire_overrides WHERE ma_diem_do=?", (code,))
            for sp in span_list_new:
                conn.execute(
                    "INSERT OR REPLACE INTO lv_span_wire_overrides (ma_diem_do, pole_from, pole_to, wire_type, note, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (code, sp["pole_from"], sp["pole_to"], sp["wire_type"], note or "", now_iso),
                )

        cur_rev = conn.execute(
            """
            INSERT INTO lv_topology_revisions (
                ma_diem_do, version, before_json, after_json, span_before_json, span_after_json, author, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                next_ver,
                json.dumps(before_ov, ensure_ascii=False),
                json.dumps(parsed_new, ensure_ascii=False),
                json.dumps(span_before, ensure_ascii=False),
                json.dumps(span_list_new, ensure_ascii=False),
                author or "admin",
                note or "",
                now_iso,
            ),
        )
        rev_id = int(cur_rev.lastrowid or 0)
        # Keep only the latest 10 revisions per TBA cleanly
        conn.execute(
            "DELETE FROM lv_topology_revisions WHERE ma_diem_do=? AND rev_id NOT IN ("
            "SELECT rev_id FROM lv_topology_revisions WHERE ma_diem_do=? ORDER BY rev_id DESC LIMIT 10)",
            (code, code),
        )
        refresh_lv_diagnostic_index(conn, code, commit=False)
        try:
            log_audit("LV_REPAIR_COMMIT", code, {"version": next_ver, "rev_id": rev_id, "spans": len(span_list_new)}, conn=conn)
        except Exception:
            pass
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return 500, {"ok": False, "detail": f"Lỗi ghi Atomic Repair Commit: {exc}"}
    finally:
        conn.close()

    # Sync span wires & topology overrides + revisions to Firebase RTDB cleanly
    fb_ok = True
    try:
        from app.services.lv_conductor_resolver import _sync_span_wires_firebase
        c_fb = get_conn()
        try:
            _sync_span_wires_firebase(c_fb, code)
            fb_ok = _sync_fb_override_and_revisions(c_fb, code, ov_json_out, note or "", now_iso)
        finally:
            c_fb.close()
    except Exception:
        fb_ok = False

    # Invalidate in-memory investment cache
    try:
        from app.services.lv_investment_planner import invalidate_lv_investment_cache
        invalidate_lv_investment_cache(code)
    except Exception:
        pass

    checklist = generate_ttht_action_checklist(parsed_new, span_list_new)
    return 200, {
        "ok": True,
        "ma_diem_do": code,
        "version": next_ver,
        "revision_id": rev_id,
        "synced_firebase": fb_ok,
        "auto_recomputed_investment": True,
        "ttht_action_checklist": checklist,
        "updated_at": now_iso,
    }


def rollback_lv_repair(ma_diem_do: str, rev_id: int) -> Tuple[int, Dict[str, Any]]:
    """Restore a station's topology + span wire overrides back to `before_json` of a revision."""
    code = (ma_diem_do or "").strip()
    conn = get_conn()
    try:
        ensure_repair_tables(conn)
        row = conn.execute("SELECT * FROM lv_topology_revisions WHERE ma_diem_do=? AND rev_id=?", (code, int(rev_id))).fetchone()
        if not row:
            return 404, {"ok": False, "detail": f"Không tìm thấy revision #{rev_id} của trạm {code}"}
        before_ov = json.loads(row["before_json"] or "{}")
        span_before = json.loads(row["span_before_json"] or "[]")
        cur_row = conn.execute("SELECT override_json FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
        cur_ver = int(parse_topo_override(cur_row["override_json"]).get("version") or 0) if cur_row else 0
    finally:
        conn.close()

    return commit_lv_repair(
        ma_diem_do=code,
        expected_version=cur_ver,
        topo_override=before_ov,
        span_wire_overrides=span_before,
        note=f"Khôi phục về trước Revision #{rev_id}",
        author="admin_rollback",
    )
