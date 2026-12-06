"""4-Tier LV Conductor Cross-Section Resolution Engine.

Priority tiers (highest to lowest):
  1. Tier 1: Per-span GIS overrides (`lv_span_wire_overrides`) or explicit UI `feeder_wires`.
  2. Tier 2: Official per-feeder wire table imported from BM2 2027 (`lv_bm2_feeder_wires`).
  3. Tier 3: Voltage-drop calibration from Doxa2 TSVH (`ΔU = U_TBA - U_KH`).
  4. Tier 4: Current-based classification (`Imax` & lateral branch rule) + Sensitivity Band.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn

DEFAULT_BM2_XLSX_PATH = (
    r"C:\Users\mrthu\OneDrive\Máy tính\Project PSSAdept-TTĐN 2027"
    r"\TÍNH TOÁN HẠ ÁP 2027\BIEU MAU 2-TTDN HA-2027-full.xlsx"
)

# Conductor electrical parameters at 20°C (R1, X1 in Ohm/km, ampacity in A) from BM2 2027 + PTI pti.con
# Note: LV grid max single-line ABC cross-section is ABC95; higher capacity feeders use 2 parallel lines
# (ABC95_50, ABC95_70, ABC95_95) whose equivalent Z_eq = Z1*Z2/(Z1+Z2).
CONDUCTOR_SPECS: Dict[str, Dict[str, Any]] = {
    "ABC120": {"r1": 0.253, "x1": 0.085, "ampacity": 260.0, "material": "Al"},
    "ABC95": {"r1": 0.352, "x1": 0.087, "ampacity": 225.0, "material": "Al"},
    "ABC70": {"r1": 0.443, "x1": 0.090, "ampacity": 185.0, "material": "Al"},
    "ABC50": {"r1": 0.641, "x1": 0.095, "ampacity": 150.0, "material": "Al"},
    "AV-120": {"r1": 0.246, "x1": 0.345, "ampacity": 225.0, "material": "Al"},
    "AV-95": {"r1": 0.311, "x1": 0.356, "ampacity": 190.0, "material": "Al"},
    "AV-70": {"r1": 0.413, "x1": 0.365, "ampacity": 160.0, "material": "Al"},
    "AV-50": {"r1": 0.575, "x1": 0.376, "ampacity": 125.0, "material": "Al"},
    "CV-95": {"r1": 0.193, "x1": 0.080, "ampacity": 245.0, "material": "Cu"},
    "CV-70": {"r1": 0.268, "x1": 0.085, "ampacity": 205.0, "material": "Cu"},
}


def _build_parallel_spec(w1: str, w2: str) -> Dict[str, Any]:
    """Compute equivalent 20°C impedance and thermal ampacity of two parallel 3-phase lines."""
    s1, s2 = CONDUCTOR_SPECS[w1], CONDUCTOR_SPECS[w2]
    z1 = complex(s1["r1"], s1["x1"])
    z2 = complex(s2["r1"], s2["x1"])
    z_sum = z1 + z2
    z_eq = (z1 * z2) / z_sum
    # Current splits inversely to |Z|: I1 = I_tot * |Z2|/|Z1+Z2|, I2 = I_tot * |Z1|/|Z1+Z2|
    amp_eq = min(
        s1["ampacity"] * abs(z_sum) / max(abs(z2), 1e-6),
        s2["ampacity"] * abs(z_sum) / max(abs(z1), 1e-6),
    )
    return {
        "r1": round(z_eq.real, 4),
        "x1": round(z_eq.imag, 4),
        "ampacity": round(amp_eq, 1),
        "material": s1["material"],
        "parallel_of": (w1, w2),
    }


CONDUCTOR_SPECS["ABC95_50"] = _build_parallel_spec("ABC95", "ABC50")
CONDUCTOR_SPECS["ABC95_70"] = _build_parallel_spec("ABC95", "ABC70")
CONDUCTOR_SPECS["ABC95_95"] = _build_parallel_spec("ABC95", "ABC95")

AUTO_ABC_CANDIDATES: Tuple[str, ...] = ("ABC95_95", "ABC95_70", "ABC95_50", "ABC95", "ABC70", "ABC50")


def normalize_wire_type(raw: str, default: str = "ABC70") -> str:
    """Normalize BM2/Excel/UI wire labels like 'ABC4X95', '95_70', '2xABC95', 'AV-70' into CONDUCTOR_SPECS keys."""
    if not raw:
        return default
    s = re.sub(r"\s+", "", str(raw).strip().upper())
    if s in CONDUCTOR_SPECS:
        return s

    # Parallel 2-line reinforced feeders: 95_95, 95/70, 95+50, 2xABC95, ABC95_70
    m_par = re.search(r"(?:2X|2\*)(?:ABC)?95", s)
    if m_par:
        return "ABC95_95"
    m_par2 = re.search(r"95[_\-/+](?:ABC)?(95|70|50)", s)
    if m_par2:
        cand = f"ABC95_{m_par2.group(1)}"
        if cand in CONDUCTOR_SPECS:
            return cand

    # ABC4X120 / ABC-4X95 / ABC 4x70 / V-ABC95
    m_abc = re.search(r"ABC(?:4X|3X|\-)?(\d+)", s)
    if m_abc:
        cand = f"ABC{m_abc.group(1)}"
        if cand in CONDUCTOR_SPECS:
            return cand

    # AV-120 / AV95 / A-70 / A50
    m_av = re.search(r"A[V\-]?(\d+)", s)
    if m_av and not s.startswith("ABC"):
        cand = f"AV-{m_av.group(1)}"
        if cand in CONDUCTOR_SPECS:
            return cand

    # CV-95 / CV70 / C-70
    m_cv = re.search(r"CV\-?(\d+)", s)
    if m_cv:
        cand = f"CV-{m_cv.group(1)}"
        if cand in CONDUCTOR_SPECS:
            return cand

    # Pure section number fallback
    m_num = re.search(r"(120|95|70|50)", s)
    if m_num:
        cand = f"ABC{m_num.group(1)}"
        if cand in CONDUCTOR_SPECS:
            return cand

    return default


def import_bm2_feeder_wires(
    xlsx_path: str = DEFAULT_BM2_XLSX_PATH,
    conn: Any = None,
) -> Dict[str, Any]:
    """Import per-feeder LV wire types from BM2 2027 Excel (sheet 'Q I') into `lv_bm2_feeder_wires`."""
    if not os.path.exists(xlsx_path):
        raise FileNotFoundError(f"Không tìm thấy file BM2: {xlsx_path}")

    import openpyxl  # imported lazily to avoid startup overhead when unused

    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    if "Q I" not in wb.sheetnames:
        wb.close()
        raise ValueError(f"File {xlsx_path} không có sheet 'Q I'")

    ws = wb["Q I"]
    rows_to_upsert: List[Tuple[str, str, str, str, float, str, str, str]] = []
    now = datetime.now().isoformat(timespec="seconds")
    source_name = os.path.basename(xlsx_path)

    cur_tram = ""
    cur_name = ""
    for r in ws.iter_rows(min_row=7, values_only=True):
        if not r or len(r) < 8:
            continue
        tram_cell = str(r[1]).strip().upper() if r[1] is not None else ""
        name_cell = str(r[2]).strip() if r[2] is not None else ""
        if tram_cell:
            cur_tram = tram_cell
        if name_cell:
            cur_name = name_cell

        feeder_raw = str(r[6]).strip().upper() if r[6] is not None else ""
        wire_raw = str(r[7]).strip() if r[7] is not None else ""
        if not cur_tram or not feeder_raw or not wire_raw:
            continue

        feeder = feeder_raw if feeder_raw in {"A", "B", "C", "D", "E", "F"} else feeder_raw[:4]
        wire_norm = normalize_wire_type(wire_raw, default="")
        if not wire_norm:
            continue

        try:
            length_km = float(r[8]) if len(r) > 8 and r[8] is not None else 0.0
        except (TypeError, ValueError):
            length_km = 0.0

        rows_to_upsert.append(
            (cur_tram, feeder, wire_norm, wire_raw, round(length_km, 4), cur_name, source_name, now)
        )

    wb.close()

    own_conn = conn is None
    db = conn or get_conn()
    try:
        db.executemany(
            """
            INSERT INTO lv_bm2_feeder_wires
                (ttht_ma_tram, feeder, wire_type, raw_wire_type, length_km, station_name, source_file, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ttht_ma_tram, feeder) DO UPDATE SET
                wire_type=excluded.wire_type,
                raw_wire_type=excluded.raw_wire_type,
                length_km=excluded.length_km,
                station_name=excluded.station_name,
                source_file=excluded.source_file,
                updated_at=excluded.updated_at
            """,
            rows_to_upsert,
        )
        if own_conn:
            db.commit()
    finally:
        if own_conn:
            db.close()

    unique_trams = len({row[0] for row in rows_to_upsert})
    return {
        "rows_imported": len(rows_to_upsert),
        "stations_count": unique_trams,
        "source_file": source_name,
    }


def _ensure_tables(conn: Any) -> None:
    """Ensure resolver tables exist even on lightweight/in-memory connections."""
    conn.executescript(
        """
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
        """
    )


def ensure_bm2_loaded(conn: Any) -> int:
    """Auto-load BM2 feeder wire table once if `lv_bm2_feeder_wires` is empty and file exists."""
    _ensure_tables(conn)
    cnt_row = conn.execute("SELECT COUNT(*) AS cnt FROM lv_bm2_feeder_wires").fetchone()
    cnt = int(cnt_row["cnt"]) if cnt_row else 0
    if cnt == 0 and os.path.exists(DEFAULT_BM2_XLSX_PATH):
        res = import_bm2_feeder_wires(DEFAULT_BM2_XLSX_PATH, conn=conn)
        conn.commit()
        return int(res.get("rows_imported", 0))
    return cnt


def _normalize_bm2_feeder(raw_fd: str) -> Optional[str]:
    """Map BM2 feeder labels ('N1', 'N2', 'NR A', 'N3-C'...) to canonical feeder letters ('A', 'B', 'C', 'D')."""
    import re
    s = (raw_fd or "").strip().upper()
    if not s:
        return None
    if s in ("A", "B", "C", "D"):
        return s
    # Explicit letter like 'NR A', 'N-A2', 'N3-C', 'NRA3', 'A8', 'A2,N'
    cleaned = re.sub(r"^NR\s*", "", s)
    m_let = re.search(r"(?<![A-Z])([ABCD])(?:\d|,|$|\b)", cleaned)
    if m_let:
        return m_let.group(1)
    # Numbered branches N1->A, N2->B, N3->C, N4->D (used in ~176 TBAs in BM2 2027)
    m_n = re.match(r"^N(\d)", s)
    if m_n:
        idx = int(m_n.group(1))
        if 1 <= idx <= 4:
            return chr(ord("A") + idx - 1)
    return s


def get_bm2_station_wires(conn: Any, ttht_ma_tram: str) -> Dict[str, Dict[str, Any]]:
    """Fetch `{feeder: {wire_type, raw_wire_type, length_km}}` for a station from BM2 table."""
    if not ttht_ma_tram:
        return {}
    ensure_bm2_loaded(conn)
    rows = conn.execute(
        """
        SELECT feeder, wire_type, raw_wire_type, length_km, source_file
        FROM lv_bm2_feeder_wires
        WHERE UPPER(ttht_ma_tram) = ?
        """,
        (ttht_ma_tram.strip().upper(),),
    ).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    # Sort so exact 'A/B/C/D' and 'N1..N4' take precedence over 'NR A' / sub-branch entries
    def _bm2_prio(r_it: Any) -> Tuple[int, float]:
        raw_u = str(r_it["feeder"] or "").strip().upper()
        p = 0 if raw_u in ("A", "B", "C", "D") else (1 if raw_u in ("N1", "N2", "N3", "N4") else 2)
        return (p, -float(r_it["length_km"] or 0.0))

    for r in sorted(rows, key=_bm2_prio):
        canon = _normalize_bm2_feeder(str(r["feeder"] or ""))
        if not canon:
            continue
        if canon not in out:
            out[canon] = {
                "wire_type": r["wire_type"],
                "raw_wire_type": r["raw_wire_type"],
                "length_km": float(r["length_km"] or 0.0),
                "source_file": r["source_file"],
            }
    return out


def get_cad_span_wires(conn: Any, ma_diem_do: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Return {(u, v): {wire_type, raw_wire, is_2wire, is_av, feeder}} extracted from LV CAD DWG."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    try:
        rows = conn.execute(
            "SELECT u_pole, v_pole, feeder, wire_type, raw_wire, is_2wire, is_av FROM lv_cad_span_wires WHERE ma_diem_do = ?",
            (ma_diem_do.strip(),),
        ).fetchall()
    except Exception:
        return out
    for r in rows:
        u = str(r["u_pole"] or "").strip().upper()
        v = str(r["v_pole"] or "").strip().upper()
        wt = normalize_wire_type(r["wire_type"], default="ABC70")
        info = {
            "wire_type": wt,
            "raw_wire": str(r["raw_wire"] or wt),
            "is_2wire": bool(r["is_2wire"]),
            "is_av": bool(r["is_av"]),
            "feeder": str(r["feeder"] or "").strip().upper(),
        }
        out[(u, v)] = info
        out[(v, u)] = info
    return out


def get_wire_triangulation(conn: Any, ma_diem_do: str) -> Dict[str, Dict[str, Any]]:
    """Return {feeder: {grade, recommended_wire, cad_trunk_wire, has_scl_done, scl_wires, note}}."""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        rows = conn.execute(
            "SELECT feeder, grade, recommended_wire, cad_trunk_wire, has_scl_done, scl_wires, note FROM lv_wire_triangulation WHERE ma_diem_do = ?",
            (ma_diem_do.strip(),),
        ).fetchall()
    except Exception:
        return out
    for r in rows:
        fd = str(r["feeder"] or "").strip().upper()
        if fd:
            out[fd] = dict(r)
    return out


def get_span_wire_overrides(conn: Any, ma_diem_do: str) -> Dict[Tuple[str, str], str]:
    """Return {(pole_from, pole_to): wire_type} manual overrides for a station."""
    _ensure_tables(conn)
    rows = conn.execute(
        "SELECT pole_from, pole_to, wire_type FROM lv_span_wire_overrides WHERE ma_diem_do = ?",
        (ma_diem_do.strip(),),
    ).fetchall()
    out: Dict[Tuple[str, str], str] = {}
    for r in rows:
        u = str(r["pole_from"]).strip()
        v = str(r["pole_to"]).strip()
        w = normalize_wire_type(r["wire_type"], default="ABC70")
        out[(u, v)] = w
    return out


def _sync_span_wires_firebase(db: Any, code: str) -> None:
    """Mirror per-station span wire overrides to Firebase RTDB so edits persist across Vercel restarts."""
    try:
        from app.db.firebase_sync import fb_delete_record, fb_is_enabled, fb_put_record
        if not fb_is_enabled():
            return
        rows = db.execute(
            "SELECT pole_from, pole_to, wire_type, note, updated_at FROM lv_span_wire_overrides WHERE ma_diem_do=? ORDER BY pole_from, pole_to",
            (code,),
        ).fetchall()
        if not rows:
            fb_delete_record("lv_span_wire_overrides", code)
            return
        fb_put_record("lv_span_wire_overrides", code, {
            "ma_diem_do": code,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "spans": [
                {
                    "pole_from": r["pole_from"] if isinstance(r, dict) else r[0],
                    "pole_to": r["pole_to"] if isinstance(r, dict) else r[1],
                    "wire_type": r["wire_type"] if isinstance(r, dict) else r[2],
                    "note": (r["note"] if isinstance(r, dict) else r[3]) or "",
                    "updated_at": (r["updated_at"] if isinstance(r, dict) else r[4]) or "",
                }
                for r in rows
            ],
        })
    except Exception:
        pass


def save_span_wire_overrides_batch(
    ma_diem_do: str,
    spans: List[Tuple[str, str]],
    wire_type: str,
    note: str = "",
    reset_all: bool = False,
    conn: Any = None,
) -> Dict[str, Any]:
    """Persist or clear Tier 1 wire overrides for a batch of spans (or reset_all for a station)."""
    code = ma_diem_do.strip()
    own_conn = conn is None
    db = conn or get_conn()
    try:
        _ensure_tables(db)
        if reset_all:
            cur = db.execute("DELETE FROM lv_span_wire_overrides WHERE ma_diem_do=?", (code,))
            if own_conn:
                db.commit()
            _sync_span_wires_firebase(db, code)
            return {"status": "reset_all", "ma_diem_do": code, "count": int(cur.rowcount or 0)}

        clean_spans = [(str(u).strip(), str(v).strip()) for u, v in spans if str(u).strip() and str(v).strip()]
        if not clean_spans:
            return {"status": "noop", "ma_diem_do": code, "count": 0}

        if not wire_type or wire_type.strip().upper() == "AUTO":
            for u, v in clean_spans:
                db.execute(
                    """
                    DELETE FROM lv_span_wire_overrides
                    WHERE ma_diem_do=? AND ((pole_from=? AND pole_to=?) OR (pole_from=? AND pole_to=?))
                    """,
                    (code, u, v, v, u),
                )
            if own_conn:
                db.commit()
            _sync_span_wires_firebase(db, code)
            return {"status": "deleted", "ma_diem_do": code, "count": len(clean_spans)}

        norm_w = normalize_wire_type(wire_type, default="ABC70")
        now = datetime.now().isoformat(timespec="seconds")
        db.executemany(
            """
            INSERT INTO lv_span_wire_overrides (ma_diem_do, pole_from, pole_to, wire_type, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ma_diem_do, pole_from, pole_to) DO UPDATE SET
                wire_type=excluded.wire_type,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            [(code, u, v, norm_w, note, now) for u, v in clean_spans],
        )
        if own_conn:
            db.commit()
        _sync_span_wires_firebase(db, code)
        return {
            "status": "saved",
            "ma_diem_do": code,
            "wire_type": norm_w,
            "count": len(clean_spans),
        }
    finally:
        if own_conn:
            db.close()


def save_span_wire_override(
    ma_diem_do: str,
    pole_from: str,
    pole_to: str,
    wire_type: str,
    note: str = "",
) -> Dict[str, Any]:
    """Persist or delete (if wire_type empty/'AUTO') a Tier 1 per-span GIS wire override."""
    res = save_span_wire_overrides_batch(
        ma_diem_do=ma_diem_do,
        spans=[(pole_from, pole_to)],
        wire_type=wire_type,
        note=note,
    )
    res["pole_from"] = pole_from.strip()
    res["pole_to"] = pole_to.strip()
    return res


def classify_wire_by_current(i_amp: float, is_lateral: bool = False) -> str:
    """Tier 4 fallback: classify conductor cross-section by operating current & branch role.

    Max single-line LV ABC cable is ABC95; higher trunk currents use 2 parallel lines
    (ABC95_50, ABC95_70, ABC95_95).
    """
    if is_lateral:
        if i_amp <= 100.0:
            return "ABC50"
        if i_amp <= 160.0:
            return "ABC70"
        return "ABC95"
    if i_amp > 380.0:
        return "ABC95_95"
    if i_amp > 320.0:
        return "ABC95_70"
    if i_amp > 210.0:
        return "ABC95_50"
    if i_amp > 150.0:
        return "ABC95"
    if i_amp > 95.0:
        return "ABC70"
    return "ABC50"


def calibrate_wire_by_vdrop(
    downstream_p_kw: float,
    total_length_km: float,
    measured_vdrop_v: float,
    cos_phi: float = 0.90,
) -> Optional[str]:
    """Tier 3: select standard ABC (or 2-line parallel ABC95_*) whose radial ΔU best matches measured ΔU (Volts)."""
    if measured_vdrop_v < 3.0 or downstream_p_kw <= 1.0 or total_length_km <= 0.01:
        return None

    # Equivalent distributed factor (~0.65 of concentrated end load) at 3P 0.4kV, 50°C Al
    tan_phi = (1.0 - cos_phi * cos_phi) ** 0.5 / max(cos_phi, 0.5)
    best_wire: Optional[str] = None
    best_err = 1e9
    for cand in AUTO_ABC_CANDIDATES:
        spec = CONDUCTOR_SPECS[cand]
        r50 = spec["r1"] * 1.1209
        x1 = spec["x1"]
        # ΔU_LL (V) ≈ 1000 * P(kW) * (R + X*tanφ) * L_eff / 400V
        l_eff = total_length_km * 0.65
        du_calc = (downstream_p_kw * (r50 + x1 * tan_phi) * l_eff) / 0.400
        err = abs(du_calc - measured_vdrop_v)
        if err < best_err:
            best_err = err
            best_wire = cand
    return best_wire


def resolve_station_conductors(
    conn: Any,
    ma_diem_do: str,
    ttht_ma_tram: str,
    feeders: List[str],
    edges_meta: List[Dict[str, Any]],
    feeder_currents_a: Optional[Dict[str, float]] = None,
    feeder_vdrop_inputs: Optional[Dict[str, Tuple[float, float, float]]] = None,
    explicit_feeder_wires: Optional[Dict[str, str]] = None,
    default_trunk_wire: str = "ABC70",
    default_branch_wire: str = "ABC50",
    extra_span_overrides: Optional[Dict[Tuple[str, str], str]] = None,
) -> Dict[str, Any]:
    """Resolve conductor specs per feeder and per span using the 4-Tier Resolution Engine.

    Args:
        edges_meta: list of {"u": str, "v": str, "feeder": str, "is_lateral": bool, "i_amp": float}
        feeder_vdrop_inputs: optional {feeder: (downstream_p_kw, total_len_km, measured_du_v)}

    Returns:
        {
            "feeder_wire_info": {fd: {"wire_type": str, "source": str, "tier": int, "raw": str}},
            "span_wire_map": {(u, v): {"wire_type": str, "spec": dict, "source": str, "tier": int}},
            "has_tier4_estimate": bool,
        }
    """
    span_overrides = get_span_wire_overrides(conn, ma_diem_do)
    for (u_ov, v_ov), wt_ov in (extra_span_overrides or {}).items():
        u_s, v_s = (u_ov or "").strip().upper(), (v_ov or "").strip().upper()
        wt_u = (wt_ov or "").strip().upper()
        if not u_s or not v_s:
            continue
        if wt_u == "AUTO":
            span_overrides.pop((u_s, v_s), None)
            span_overrides.pop((v_s, u_s), None)
        elif wt_u:
            norm_w = normalize_wire_type(wt_u)
            span_overrides[(u_s, v_s)] = norm_w
            span_overrides[(v_s, u_s)] = norm_w
    bm2_wires = get_bm2_station_wires(conn, ttht_ma_tram)
    cad_spans = get_cad_span_wires(conn, ma_diem_do)
    tri_map = get_wire_triangulation(conn, ma_diem_do)
    _CAD_TRUSTED_GRADES = {
        "A1_TRIPLE_MATCH",
        "A2_CAD_EQ_BM2",
        "B1_CAD_DX_BEAT_BM2",
        "B2_CAD_RESCUED_TIER4_DX",
        "B3_CAD_RESCUED_TIER4",
    }
    explicit = explicit_feeder_wires or {}
    f_currents = feeder_currents_a or {}
    f_vdrops = feeder_vdrop_inputs or {}

    feeder_wire_info: Dict[str, Dict[str, Any]] = {}
    has_unverified_band = False

    for fd in sorted(set(feeders)):
        i_a = float(f_currents.get(fd, 0.0))
        cal_w: Optional[str] = None
        du_v_val = 0.0
        allow_override_bm2 = True
        if fd in f_vdrops:
            vd_item = f_vdrops[fd]
            if len(vd_item) >= 4 and vd_item[3]:
                du_v_val = float(vd_item[2])
                cal_w = str(vd_item[3])
                if len(vd_item) >= 5:
                    allow_override_bm2 = bool(vd_item[4])
            else:
                p_kw, l_km, du_v_val = vd_item[0], vd_item[1], vd_item[2]
                cal_w = calibrate_wire_by_vdrop(p_kw, l_km, du_v_val)

        tri = tri_map.get(fd) or {}
        tri_grade = str(tri.get("grade") or "")
        cad_trunk_w = str(tri.get("cad_trunk_wire") or "")

        if fd in explicit and explicit[fd]:
            w = normalize_wire_type(explicit[fd], default=default_trunk_wire)
            feeder_wire_info[fd] = {
                "wire_type": w,
                "source": "Người dùng chọn",
                "tier": 1,
                "raw": explicit[fd],
                "verified": True,
                "tri_grade": tri_grade,
            }
        elif tri_grade == "A3_UPGRADED_CONFIRMED_BM2" and fd in bm2_wires:
            w = bm2_wires[fd]["wire_type"]
            feeder_wire_info[fd] = {
                "wire_type": w,
                "source": "Đã nâng cấp sau 2022 (BM2 + Đo xa)",
                "tier": 2,
                "raw": f"BM2={w}, CAD cũ={cad_trunk_w}",
                "verified": True,
                "tri_grade": tri_grade,
            }
        elif tri_grade in _CAD_TRUSTED_GRADES and cad_trunk_w in CONDUCTOR_SPECS:
            w = normalize_wire_type(cad_trunk_w, default=default_trunk_wire)
            src_map = {
                "A1_TRIPLE_MATCH": "CAD + BM2 + Đo xa (3 nguồn)",
                "A2_CAD_EQ_BM2": "CAD = BM2 (Đồng thuận)",
                "B1_CAD_DX_BEAT_BM2": f"CAD + Đo xa xác nhận (Lệch BM2: {bm2_wires[fd]['wire_type']})" if fd in bm2_wires else "CAD + Đo xa xác nhận",
                "B2_CAD_RESCUED_TIER4_DX": "CAD cứu Tier 4 + Đo xa",
                "B3_CAD_RESCUED_TIER4": "Đồ thị CAD 2022 (Bổ sung BM2 thiếu)",
            }
            feeder_wire_info[fd] = {
                "wire_type": w,
                "source": src_map[tri_grade],
                "tier": 2,
                "raw": f"CAD={w}" + (f", ΔU={du_v_val:.1f}V" if du_v_val > 0 else ""),
                "verified": True,
                "tri_grade": tri_grade,
            }
        elif cal_w and (fd not in bm2_wires or allow_override_bm2 or bm2_wires[fd]["wire_type"] == cal_w):
            # Tier 2: Physical voltage drop from Doxa2 (multi-point slope or >=4.5% anomaly when overriding BM2)
            bm2_w = bm2_wires[fd]["wire_type"] if fd in bm2_wires else None
            if bm2_w and bm2_w == cal_w:
                src_label = "BM2 + Khớp đo xa"
            elif bm2_w:
                src_label = f"Đo xa xác nhận (Lệch BM2: {bm2_w})"
            else:
                src_label = "Khớp ΔU đo xa"
            feeder_wire_info[fd] = {
                "wire_type": cal_w,
                "source": src_label,
                "tier": 2,
                "raw": f"ΔU={du_v_val:.1f}V",
                "verified": True,
            }
        elif fd in bm2_wires:
            # Tier 3: Keep BM2 2027 reference unless Imax exceeds 90% of BM2 ampacity; never blindly downsize ABC95/120
            info = bm2_wires[fd]
            bm2_w = info["wire_type"]
            bm2_amp = float(CONDUCTOR_SPECS.get(bm2_w, CONDUCTOR_SPECS["ABC70"])["ampacity"])
            if i_a > bm2_amp * 0.90:
                w_up = classify_wire_by_current(i_a, is_lateral=False)
                feeder_wire_info[fd] = {
                    "wire_type": w_up,
                    "source": f"Kết hợp Imax (Vượt tải BM2: {bm2_w})",
                    "tier": 3,
                    "raw": f"I={i_a:.0f}A > {bm2_amp:.0f}A",
                    "verified": False,
                }
            elif cal_w:
                feeder_wire_info[fd] = {
                    "wire_type": bm2_w,
                    "source": "BM2 2027 (Áp đo xa ổn định)",
                    "tier": 2,
                    "raw": f"{info['raw_wire_type']}, ΔU={du_v_val:.1f}V",
                    "verified": True,
                }
            else:
                feeder_wire_info[fd] = {
                    "wire_type": bm2_w,
                    "source": "BM2 2027 + Imax",
                    "tier": 3,
                    "raw": f"{info['raw_wire_type']}, I={i_a:.0f}A",
                    "verified": False,
                }
            if fd != "TBA_TU" and not cal_w:
                has_unverified_band = True
        else:
            w4 = classify_wire_by_current(i_a, is_lateral=False) if i_a > 0 else default_trunk_wire
            feeder_wire_info[fd] = {
                "wire_type": w4,
                "source": "Phân cấp Imax",
                "tier": 4,
                "raw": f"I={i_a:.0f}A" if i_a > 0 else "Mặc định",
                "verified": False,
            }
            if fd != "TBA_TU":
                has_unverified_band = True

    span_wire_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    tier_counts: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    for e in edges_meta:
        u, v = e["u"], e["v"]
        fd = e.get("feeder", "A")
        is_lat = bool(e.get("is_lateral", False))
        # Tier 1: Per-span manual GIS override wins over everything (check riser_u fallback for TBA->Pole1 risers)
        ru = e.get("riser_u", "")
        ov_wire = span_overrides.get((u, v)) or span_overrides.get((v, u)) or (span_overrides.get((ru, v)) or span_overrides.get((v, ru)) if ru else None)
        if ov_wire:
            w = normalize_wire_type(ov_wire, default=default_trunk_wire)
            span_wire_map[(u, v)] = {
                "wire_type": w,
                "spec": CONDUCTOR_SPECS.get(w, CONDUCTOR_SPECS["ABC70"]),
                "source": "Chỉnh tay GIS",
                "tier": 1,
            }
            tier_counts[1] += 1
            continue

        tri_fd = tri_map.get(fd) or {}
        tri_grade_sp = str(tri_fd.get("grade") or "")
        cad_sp = cad_spans.get((u, v)) or cad_spans.get((v, u))
        if cad_sp and tri_grade_sp in _CAD_TRUSTED_GRADES and not (fd in explicit and explicit[fd]):
            w_cad = normalize_wire_type(cad_sp["wire_type"], default=default_trunk_wire)
            src_cad = "CAD chi tiết (2 dây)" if cad_sp.get("is_2wire") else (
                "CAD chi tiết (Dây trần AV)" if cad_sp.get("is_av") else "CAD chi tiết từng đoạn"
            )
            span_wire_map[(u, v)] = {
                "wire_type": w_cad,
                "spec": CONDUCTOR_SPECS.get(w_cad, CONDUCTOR_SPECS["ABC70"]),
                "source": src_cad,
                "tier": 2,
                "raw_wire": cad_sp.get("raw_wire", w_cad),
                "is_2wire": bool(cad_sp.get("is_2wire")),
            }
            tier_counts[2] += 1
            continue

        f_info = feeder_wire_info.get(fd)
        if f_info and f_info["tier"] in (1, 2, 3):
            w = f_info["wire_type"]
            src = f_info["source"]
            tier_val = f_info["tier"]
            i_span = float(e.get("i_amp", 0.0))
            if is_lat and not (fd in explicit and explicit[fd]):
                w = classify_wire_by_current(i_span, is_lateral=True) if i_span > 0 else (
                    default_branch_wire if default_branch_wire in CONDUCTOR_SPECS else "ABC50"
                )
                src = "Nhánh rẽ 1P (Imax)"
                tier_val = max(tier_val, 3)
            elif tier_val == 3 and i_span > 0:
                # Tapered feeder rule: never skip Imax per-span along the trunk!
                bm2_amp_sp = float(CONDUCTOR_SPECS.get(w, CONDUCTOR_SPECS["ABC70"])["ampacity"])
                if i_span > bm2_amp_sp * 0.90:
                    w = classify_wire_by_current(i_span, is_lateral=False)
                    src = "Kết hợp Imax (Vượt tải BM2)"
                elif i_span <= 65.0:
                    w = "ABC50"
                    src = "Vuốt cuối lộ (BM2+Imax)"
                elif i_span <= 110.0 and w in ("ABC95", "ABC120", "AV-95", "AV-120"):
                    w = "ABC70"
                    src = "Vuốt giữa lộ (BM2+Imax)"
            span_wire_map[(u, v)] = {
                "wire_type": w,
                "spec": CONDUCTOR_SPECS.get(w, CONDUCTOR_SPECS["ABC70"]),
                "source": src,
                "tier": tier_val,
            }
            tier_counts[tier_val] = tier_counts.get(tier_val, 0) + 1
            if tier_val >= 3 and fd != "TBA_TU":
                has_unverified_band = True
        else:
            i_amp = float(e.get("i_amp", f_currents.get(fd, 0.0)))
            w = classify_wire_by_current(i_amp, is_lateral=is_lat) if i_amp > 0 else (
                default_branch_wire if is_lat else default_trunk_wire
            )
            span_wire_map[(u, v)] = {
                "wire_type": w,
                "spec": CONDUCTOR_SPECS.get(w, CONDUCTOR_SPECS["ABC70"]),
                "source": "Phân cấp Imax",
                "tier": 4,
            }
            tier_counts[4] += 1
            if fd != "TBA_TU":
                has_unverified_band = True

    total_spans = sum(tier_counts.values())
    verified_spans = tier_counts[1] + tier_counts[2]
    confidence_pct = round((verified_spans / total_spans) * 100.0, 1) if total_spans > 0 else 0.0

    return {
        "feeder_wire_info": feeder_wire_info,
        "span_wire_map": span_wire_map,
        "has_tier4_estimate": has_unverified_band,
        "has_unverified_band": has_unverified_band,
        "tier_counts": tier_counts,
        "confidence_pct": confidence_pct,
    }
