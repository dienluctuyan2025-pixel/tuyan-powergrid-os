"""Fetch actual customer meter loads (kWh, P_avg, P_max) from doxa2.cpc.vn using PSSAdept Riemann logic."""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn, log_audit
from app.services.evn_fetcher import EvnFetcherService
from app.services.lv_transfer import _extract_feeder_name, sync_lv_topology_for_station

# Bump whenever Doxa2 sync gains new fields/tables (v3 = RFSPIDER ACTIVE_POWER + master_tba.hsn scaling + 1P TBAs)
CURRENT_LV_SYNC_VER = 3


def _parse_ts(val: Any) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def _to_f(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        v = float(val)
        return v if abs(v) < 1e9 else None
    except (TypeError, ValueError):
        return None


def extract_customer_metrics(rows: List[Dict[str, Any]], target_hours: float = 168.0) -> Optional[Dict[str, Any]]:
    """Compute actual kWh_period, p_avg_kw, and p_max_kw from doxa2 RFSPIDER/DSPM meter readings."""
    if not rows:
        return None
    parsed: List[Tuple[datetime, Dict[str, Any]]] = []
    for r in rows:
        dt = _parse_ts(r.get("NGAYGIO") or r.get("NgayGio") or r.get("ngayGio"))
        if dt is not None:
            parsed.append((dt, r))
    if not parsed:
        return None
    # Mandatory chronological sort (PSSAdept V4.8 safeguard)
    parsed.sort(key=lambda x: x[0])

    kwh_pts: List[Tuple[datetime, float]] = []
    p_inst_list: List[float] = []
    md_list: List[float] = []
    for dt, r in parsed:
        imp = _to_f(r.get("IMPORT_KWH") if "IMPORT_KWH" in r else (r.get("IMPORTKWH") if "IMPORTKWH" in r else r.get("PGIAO")))
        if imp is not None and imp >= 0:
            kwh_pts.append((dt, imp))
        # Instantaneous power without double-summing P_TONG + PA/PB/PC
        p_tong = _to_f(r.get("P_TONG") if "P_TONG" in r else r.get("AP_T"))
        if p_tong is not None and 0 <= p_tong < 50000:
            p_inst_list.append(p_tong / 1000.0 if p_tong > 500 else p_tong)
        else:
            pa = _to_f(r.get("ACTIVE_POWER_PHASE_A"))
            pb = _to_f(r.get("ACTIVE_POWER_PHASE_B"))
            pc = _to_f(r.get("ACTIVE_POWER_PHASE_C"))
            if any(x is not None for x in (pa, pb, pc)):
                p_sum = sum(x for x in (pa, pb, pc) if x is not None and 0 <= x < 50000)
                p_inst_list.append(p_sum / 1000.0 if p_sum > 500 else p_sum)
            else:
                pmx = _to_f(r.get("PMAX"))
                if pmx is not None and 0 <= pmx < 50000:
                    p_inst_list.append(pmx / 1000.0 if pmx > 500 else pmx)
        for mk in ("MD_VALUE_1", "MD_VALUE_2", "MD_VALUE_3"):
            mv = _to_f(r.get(mk))
            if mv is not None and 0 < mv < 50000:
                md_list.append(mv / 1000.0 if mv > 200 else mv)

    p_max_obs = 0.0
    if p_inst_list:
        med_p = median(p_inst_list)
        clean_p = [x for x in p_inst_list if med_p <= 0 or x <= max(med_p * 5.0, 20.0)]
        p_max_obs = max(clean_p) if clean_p else max(p_inst_list)
    if md_list:
        med_m = median(md_list)
        clean_m = [x for x in md_list if med_m <= 0 or x <= max(med_m * 4.0, 20.0)]
        if clean_m:
            p_max_obs = max(p_max_obs, max(clean_m))

    kwh_period = 0.0
    p_avg_kw = 0.0
    if len(kwh_pts) >= 2:
        # Riemann unrolling with 72-point lookahead + dynamic spike guard (PSSAdept-6)
        clean_pts: List[Tuple[datetime, float]] = []
        run_max = -1.0
        for i, (dt, val) in enumerate(kwh_pts):
            if val < run_max:
                look = [v for _, v in kwh_pts[i : min(len(kwh_pts), i + 72)]]
                if look and max(look) >= run_max * 0.95:
                    continue
            else:
                run_max = val
            clean_pts.append((dt, val))

        if len(clean_pts) >= 2:
            acc = 0.0
            prev_dt, prev_v = clean_pts[0]
            for dt, v in clean_pts[1:]:
                dt_cycles = max(1.0, (dt - prev_dt).total_seconds() / 1800.0)
                thresh_dyn = max(100.0, 50.0 * dt_cycles)
                diff = v - prev_v
                if 0 <= diff <= thresh_dyn:
                    acc += diff
                elif diff < -10.0:
                    acc += min(v, thresh_dyn)  # meter replacement / rollover
                prev_dt, prev_v = dt, v
            span_h = max(1.0, (clean_pts[-1][0] - clean_pts[0][0]).total_seconds() / 3600.0)
            p_avg_kw = acc / span_h
            kwh_period = p_avg_kw * max(1.0, target_hours)

    if p_avg_kw > 0:
        # Physical sanity cap on p_max_obs against p_avg_kw (prevents W/kW or glitch spikes)
        if p_max_obs > max(p_avg_kw * 8.0, 6.0):
            if p_max_obs / 1000.0 >= p_avg_kw * 0.8:
                p_max_obs = p_max_obs / 1000.0
            else:
                p_max_obs = p_avg_kw * 3.0
        if p_max_obs <= 0:
            _, hspt_est = lookup_hspt(p_avg_kw * 720.0, so_pha=1)
            p_max_obs = p_avg_kw / hspt_est
        elif p_max_obs < p_avg_kw:
            p_max_obs = p_avg_kw * 1.5

    if kwh_period <= 0 and p_max_obs <= 0:
        return None

    return {
        "kwh_period": round(kwh_period, 2),
        "p_avg_kw": round(p_avg_kw, 3),
        "p_max_kw": round(max(p_max_obs, 0.05), 3),
        "is_actual": 1,
    }


# IEEE Std C57.91 / CIGRE WG C6.19 Load Factor table from PSSAdept-6
HSPT_TABLE: List[Tuple[int, float, float, str]] = [
    (1, 100.0, 0.25, "Sinh hoạt ≤100 kWh"),
    (1, 300.0, 0.30, "Sinh hoạt 100–300 kWh"),
    (1, 700.0, 0.35, "Sinh hoạt 300–700 kWh"),
    (1, 999999.0, 0.40, "Sinh hoạt >700 kWh"),
    (3, 999999.0, 0.50, "KD/SX 3 pha"),
]


def lookup_hspt(monthly_kwh: float, so_pha: int = 1) -> Tuple[str, float]:
    """Return (group_label, hspt_load_factor) matching PSSAdept-6 HSPT_TABLE."""
    pha = 3 if int(so_pha or 1) >= 3 else 1
    for t_pha, kwh_max, hspt, label in HSPT_TABLE:
        if t_pha == pha and monthly_kwh <= kwh_max:
            return label, hspt
    return ("KD/SX 3 pha", 0.50) if pha == 3 else ("Sinh hoạt >700 kWh", 0.40)


def sync_lv_with_doxa2(
    ma_diem_do: str,
    start_date: str = "",
    end_date: str = "",
    madviqly: str = "PC08EE",
    include_neighbors: bool = True,
    skip_ttht: bool = False,
) -> Dict[str, Any]:
    """Sync LV topology from TTHT + actual customer meter kWh/P_max from doxa2.cpc.vn."""
    code = (ma_diem_do or "").strip()
    if not code:
        raise ValueError("Thiếu mã điểm đo TBA")

    # 1. Sync TTHT LV poles & customer list (can skip when TTHT just synced in batch)
    ttht_ma_tram = ""
    topo_res: Dict[str, Any] = {"pole_count": 0}
    if not skip_ttht:
        topo_res = sync_lv_topology_for_station(code, madviqly=madviqly)
        ttht_ma_tram = topo_res.get("ttht_ma_tram") or ""
    else:
        conn_tt = get_conn()
        try:
            r_tt = conn_tt.execute(
                "SELECT ttht_ma_tram FROM ttht_tba_gis WHERE ma_diem_do=?",
                (code,),
            ).fetchone()
            if r_tt and r_tt["ttht_ma_tram"]:
                ttht_ma_tram = str(r_tt["ttht_ma_tram"]).strip()
            r_pc = conn_tt.execute(
                "SELECT COUNT(*) FROM ttht_lv_poles WHERE ma_diem_do=?",
                (code,),
            ).fetchone()
            topo_res["pole_count"] = int(r_pc[0] or 0) if r_pc else 0
        finally:
            conn_tt.close()

    end_dt = datetime.strptime(end_date[:10], "%Y-%m-%d").replace(hour=23, minute=59) if end_date else datetime.now()
    start_dt = datetime.strptime(start_date[:10], "%Y-%m-%d") if start_date else (end_dt - timedelta(days=30))
    target_hours = max(24.0, (end_dt - start_dt).total_seconds() / 3600.0)

    conn = get_conn()
    try:
        custs = [
            dict(r)
            for r in conn.execute("SELECT * FROM ttht_lv_customers WHERE ma_diem_do=?", (code,)).fetchall()
        ]
    finally:
        conn.close()

    fetcher = EvnFetcherService()

    # 2. Fetch ALL customer meter readings in 1 single bulk call via /api/cso-tsvh/chiso!
    cso_by_ddo: Dict[str, Dict[str, Any]] = {}
    if ttht_ma_tram:
        import urllib.parse
        end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%S")
        cso_path = (
            f"/api/cso-tsvh/chiso?AppName=RFSPIDER"
            f"&maDonViData={urllib.parse.quote(madviqly)}&MaDonVi={urllib.parse.quote(madviqly)}"
            f"&MaTram={urllib.parse.quote(ttht_ma_tram)}&SoGia=ALL"
            f"&NgayGio={urllib.parse.quote(end_iso)}&TrangThaiOnline=ALL"
        )
        cso_rows = []
        for _try in range(2):
            try:
                cso_raw = fetcher.get_json(cso_path, timeout=45)
                cso_rows = cso_raw if isinstance(cso_raw, list) else (cso_raw.get("Data") or cso_raw.get("result") or [])
                if cso_rows:
                    break
            except Exception:
                pass
        if not cso_rows and custs:
            has_3p_or_dspm = any(
                int(c.get("so_pha") or 1) >= 3
                or any(k in (c.get("loai_cto") or "").upper() for k in ("PB3FA", "ELSTER", "A1700", "LANDIS", "GENIUS", "EDMI", "DT-03"))
                for c in custs
            )
            if not has_3p_or_dspm:
                raise RuntimeError(
                    f"Không lấy được dữ liệu đo đếm Doxa2 (/api/cso-tsvh/chiso) cho trạm {code} ({ttht_ma_tram}). "
                    f"Vui lòng kiểm tra kết nối/token Doxa2 và thử lại cho đến khi lấy được dữ liệu thật!"
                )
        for cr in cso_rows:
            md = (cr.get("MaDiemDo") or "").strip()
            if not md:
                continue
            bcs = str(cr.get("Rfspider_LoaiBcs") or "").strip().upper()
            if bcs in ("VC", "VN", "VP"):
                continue
            prev_cr = cso_by_ddo.get(md)
            if prev_cr is None:
                cso_by_ddo[md] = cr
            else:
                # For NHIEUGIA (multi-tariff) meters returning multiple rows (SG/KT/TONG/BT/CD/TD), prefer SG/KT/TONG or highest active kWh
                prev_bcs = str(prev_cr.get("Rfspider_LoaiBcs") or "").strip().upper()
                cur_is_tot = bcs in ("SG", "KT", "TONG")
                prev_is_tot = prev_bcs in ("SG", "KT", "TONG")
                cur_sl = _to_f(cr.get("Rfspider_SanLuongMoi")) or max(0.0, (_to_f(cr.get("Rfspider_ChiSoMoi")) or 0.0) - (_to_f(cr.get("Rfspider_ChiSoCu")) or 0.0))
                prev_sl = _to_f(prev_cr.get("Rfspider_SanLuongMoi")) or max(0.0, (_to_f(prev_cr.get("Rfspider_ChiSoMoi")) or 0.0) - (_to_f(prev_cr.get("Rfspider_ChiSoCu")) or 0.0))
                if (cur_is_tot and not prev_is_tot) or (cur_is_tot == prev_is_tot and cur_sl > prev_sl):
                    cso_by_ddo[md] = cr

    # 3. Also fetch TSVH for 3P/industrial meters + representative 1P meters along each feeder (head/mid/tail) for ΔU regression
    tsvh_set = {
        c["ma_ddo"] for c in custs
        if c.get("ma_ddo") and (int(c.get("so_pha") or 1) >= 3 or "80" in (c.get("loai_cto") or "").upper() or "03" in (c.get("loai_cto") or "").upper())
    }
    by_fd_custs: Dict[str, List[Tuple[int, str, str]]] = {}
    for c in custs:
        ddo_c = c.get("ma_ddo") or ""
        sc_c = (c.get("so_cot") or "").strip().upper()
        fd_c = _extract_feeder_name(sc_c)
        if not ddo_c or fd_c in ("TBA_TU", ""):
            continue
        import re as _re_dd
        m_num = _re_dd.search(r"(\d+)", sc_c)
        p_rank = int(m_num.group(1)) if m_num else 0
        by_fd_custs.setdefault(fd_c, []).append((p_rank, sc_c, ddo_c))
    for fd_c, items_fd in by_fd_custs.items():
        items_fd.sort()
        n_it = len(items_fd)
        pick_idxs = sorted(set([0, n_it // 3, (2 * n_it) // 3, n_it - 1]))
        for idx_p in pick_idxs:
            tsvh_set.add(items_fd[idx_p][2])
    tsvh_ddos = sorted(tsvh_set)
    dspm_cust_ddos = [
        c["ma_ddo"] for c in custs
        if c.get("ma_ddo") and (
            any(k in (c.get("loai_cto") or "").upper() for k in ("PB3FA", "ELSTER", "A1700", "LANDIS", "GENIUS", "EDMI"))
            or c["ma_ddo"] not in cso_by_ddo
        )
        and int(c.get("so_pha") or 1) >= 3
    ]
    rf_data = fetcher.fetch_spider_tsvh(tsvh_ddos, start_dt, end_dt) if tsvh_ddos else {}
    dspm_cust_data = fetcher.fetch_dspm_operating(dspm_cust_ddos, start_dt, end_dt) if dspm_cust_ddos else {}
    dspm_cso_by_ddo: Dict[str, Dict[str, Any]] = {}
    if dspm_cust_ddos:
        try:
            dspm_cso_raw = fetcher.get_json(
                f"/api/cso-tsvh/chiso?AppName=DSPM&maDonViData={urllib.parse.quote(madviqly)}&MaDonVi={urllib.parse.quote(madviqly)}&MaTram=ALL&SoGia=ALL&NgayGio={urllib.parse.quote(end_iso)}&TrangThaiOnline=ALL",
                timeout=30,
            )
            dspm_rows = dspm_cso_raw if isinstance(dspm_cso_raw, list) else (dspm_cso_raw.get("Data") or dspm_cso_raw.get("result") or [])
            for dr in dspm_rows:
                md_d = (dr.get("MaDiemDo") or "").strip()
                if md_d:
                    dspm_cso_by_ddo[md_d] = dr
        except Exception:
            pass
    tba_op_rows = fetcher.fetch_dspm_operating([code], start_dt, end_dt).get(code, []) if tsvh_ddos else []
    if not tba_op_rows and tsvh_ddos:
        # Support 203 RFSPIDER TBAs: fetch TBA hourly TSVH and normalize VOL_PHASE_A/B/C & AP_T
        rf_tba_rows = fetcher.fetch_spider_tsvh([code], start_dt, end_dt).get(code, [])
        if rf_tba_rows:
            hsn_db, sdm_db = 1.0, 100.0
            try:
                conn_h = get_conn()
                try:
                    rm_h = conn_h.execute("SELECT hsn, sdm FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
                    if rm_h:
                        hsn_db = float(rm_h["hsn"] or 1.0)
                        sdm_db = float(rm_h["sdm"] or 100.0)
                finally:
                    conn_h.close()
            except Exception:
                pass
            raw_norm: List[Tuple[Any, Optional[float], Optional[float], Optional[float], float, bool]] = []
            for rr in rf_tba_rows:
                va = _to_f(rr.get("VOL_PHASE_A") or rr.get("V_A"))
                vb = _to_f(rr.get("VOL_PHASE_B") or rr.get("V_B"))
                vc = _to_f(rr.get("VOL_PHASE_C") or rr.get("V_C"))
                apt = _to_f(rr.get("AP_T") or rr.get("P_TONG") or rr.get("IMPORTKW"))
                used_tu_ti = False
                if apt is None or apt <= 0.05:
                    pa = _to_f(rr.get("ACTIVE_POWER_PHASE_A") or rr.get("P_PHASE_A")) or 0.0
                    pb = _to_f(rr.get("ACTIVE_POWER_PHASE_B") or rr.get("P_PHASE_B")) or 0.0
                    pc = _to_f(rr.get("ACTIVE_POWER_PHASE_C") or rr.get("P_PHASE_C")) or 0.0
                    if pa + pb + pc > 0.05:
                        apt = pa + pb + pc
                if apt is None or apt <= 0.05:
                    ia = _to_f(rr.get("CUR_PHASE_A") or rr.get("CURRENT_PHASE_A") or rr.get("I_A")) or 0.0
                    ib = _to_f(rr.get("CUR_PHASE_B") or rr.get("CURRENT_PHASE_B") or rr.get("I_B")) or 0.0
                    ic = _to_f(rr.get("CUR_PHASE_C") or rr.get("CURRENT_PHASE_C") or rr.get("I_C")) or 0.0
                    tu_ex = _to_f(rr.get("TU_EX") or rr.get("HS_TU")) or 1.0
                    ti_ex = _to_f(rr.get("TI_EX") or rr.get("HS_TI")) or 1.0
                    hsn_t = max(1.0, tu_ex * ti_ex)
                    if hsn_t > 1.0:
                        used_tu_ti = True
                    if ia + ib + ic > 0.1:
                        apt = ((ia * (va or 230.0) + ib * (vb or 230.0) + ic * (vc or 230.0)) * hsn_t * 0.92) / 1000.0
                if max(va or 0.0, vb or 0.0, vc or 0.0) > 150.0 and (apt or 0.0) > 0.05:
                    raw_norm.append((rr.get("NGAYGIO") or rr.get("TIME"), va, vb, vc, float(apt or 0.0), used_tu_ti))
            max_apt_raw = max([x[4] for x in raw_norm], default=0.0)
            need_hsn_scale = hsn_db > 1.0 and max_apt_raw > 0.0 and max_apt_raw < max(6.0, sdm_db * 0.08)
            norm_tba_rows: List[Dict[str, Any]] = []
            for ng, va, vb, vc, apt, used_tu_ti in raw_norm:
                apt_scaled = apt * (hsn_db if (need_hsn_scale and not used_tu_ti) else 1.0)
                if apt_scaled > 1.0:
                    norm_tba_rows.append({"NGAYGIO": ng, "V_A": va or 0.0, "V_B": vb or 0.0, "V_C": vc or 0.0, "AP_T": apt_scaled})
            tba_op_rows = norm_tba_rows
    if custs and not cso_by_ddo and not dspm_cso_by_ddo and not any(dspm_cust_data.values()) and not any(rf_data.values()) and not tba_op_rows:
        raise RuntimeError(
            f"Không lấy được dữ liệu đo đếm Doxa2 (RFSPIDER/DSPM) cho trạm {code} ({ttht_ma_tram}). "
            f"Vui lòng kiểm tra kết nối/token Doxa2 và thử lại cho đến khi lấy được dữ liệu thật!"
        )

    actual_map: Dict[str, Dict[str, Any]] = {}
    anomalies: List[Dict[str, Any]] = []
    sx_vals: List[float] = []
    sh_vals: List[float] = []
    for c in custs:
        ddo = c["ma_ddo"]
        so_pha = int(c.get("so_pha") or 1)
        met = extract_customer_metrics(rf_data.get(ddo) or [], target_hours=target_hours)
        is_dspm_met = False
        if not met and dspm_cust_data.get(ddo):
            met = extract_customer_metrics(dspm_cust_data.get(ddo) or [], target_hours=target_hours)
            is_dspm_met = bool(met)
        cr = cso_by_ddo.get(ddo) or dspm_cso_by_ddo.get(ddo)
        hsn = 1.0
        sl_moi = None
        sl_1 = None
        if cr:
            cs_cu = _to_f(cr.get("Rfspider_ChiSoCu"))
            cs_moi = _to_f(cr.get("Rfspider_ChiSoMoi"))
            sl_moi = _to_f(cr.get("Rfspider_SanLuongMoi"))
            sl_1 = _to_f(cr.get("Rfspider_SanLuong1"))
            hsn_raw = _to_f(cr.get("HSN")) or _to_f(cr.get("Rfspider_HsNhan"))
            hsn = hsn_raw if (hsn_raw is not None and hsn_raw > 0) else 1.0

            if cs_moi is not None and cs_cu is not None and cs_moi < cs_cu and (sl_moi is None or sl_moi <= 0):
                anomalies.append(
                    {
                        "ma_ddo": ddo,
                        "so_cot": (c.get("so_cot") or "").strip().upper(),
                        "type": "REVERSED_CTI_OR_ROLLBACK",
                        "chi_so_cu": cs_cu,
                        "chi_so_moi": cs_moi,
                    }
                )

        if hsn == 1.0 and is_dspm_met and dspm_cust_data.get(ddo):
            d_row0 = dspm_cust_data[ddo][0]
            tu_ex = _to_f(d_row0.get("TU_EX")) or (_to_f(cr.get("TU_EX")) if cr else None) or 1.0
            ti_ex = _to_f(d_row0.get("TI_EX")) or (_to_f(cr.get("TI_EX")) if cr else None) or 1.0
            if tu_ex > 0 and ti_ex > 0 and tu_ex * ti_ex > 1.0:
                hsn = tu_ex * ti_ex

        if met and hsn != 1.0:
            # Apply CT/VT multiplier to raw TSVH secondary readings unless already scaled
            ref_kwh = sl_moi or sl_1 or 0.0
            if is_dspm_met:
                # For DSPM: IMPORTKWH is secondary (needs HSN), while AP_T is primary kW
                if met["kwh_period"] > 0 and met["p_avg_kw"] > 0 and met["p_max_kw"] > met["p_avg_kw"] * max(2.0, hsn * 0.2):
                    met["kwh_period"] = round(met["kwh_period"] * hsn, 2)
                    met["p_avg_kw"] = round(met["p_avg_kw"] * hsn, 3)
                elif ref_kwh <= 0:
                    met["kwh_period"] = round(met["kwh_period"] * hsn, 2)
                    met["p_avg_kw"] = round(met["p_avg_kw"] * hsn, 3)
            elif ref_kwh <= 0 or met["kwh_period"] < ref_kwh * 0.5:
                met["kwh_period"] = round(met["kwh_period"] * hsn, 2)
                met["p_avg_kw"] = round(met["p_avg_kw"] * hsn, 3)
                met["p_max_kw"] = round(met["p_max_kw"] * hsn, 3)

        if cr and not met:
                sl_moi_eff = sl_moi if (sl_moi is not None and sl_moi > 0) else (
                    (cs_moi - cs_cu) * hsn if (cs_moi is not None and cs_cu is not None and cs_moi > cs_cu) else 0.0
                )
                if sl_1 is not None and sl_1 > 0 and (sl_moi_eff <= 0 or sl_moi_eff < sl_1 * 0.35):
                    # New billing cycle just started (<35% of last full month): use full prior month sl_1
                    monthly_kwh = sl_1
                elif sl_moi_eff > 0:
                    monthly_kwh = sl_moi_eff
                elif sl_1 is not None and sl_1 > 0:
                    monthly_kwh = sl_1
                else:
                    monthly_kwh = 0.0
                if monthly_kwh > 0:
                    p_avg = monthly_kwh / 720.0
                    kwh_p = p_avg * target_hours
                    _, hspt = lookup_hspt(monthly_kwh, so_pha=so_pha)
                    p_max = max(0.05, p_avg / hspt)
                    met = {
                        "kwh_period": round(kwh_p, 2),
                        "p_avg_kw": round(p_avg, 3),
                        "p_max_kw": round(p_max, 3),
                        "is_actual": 1,
                    }
        if met:
            actual_map[ddo] = met
            gia = (c.get("gia_dien") or "").upper()
            if any(k in gia for k in ("SX", "KD", "BƠM", "BOM", "CN")):
                sx_vals.append(met["p_max_kw"])
            else:
                sh_vals.append(met["p_max_kw"])

    avg_sx = sum(sx_vals) / len(sx_vals) if sx_vals else 3.5
    avg_sh = sum(sh_vals) / len(sh_vals) if sh_vals else 1.2

    conn = get_conn()
    try:
        now = datetime.now().isoformat(timespec="seconds")
        sd_str = start_dt.strftime("%Y-%m-%d")
        ed_str = end_dt.strftime("%Y-%m-%d")
        # Energy-conserving cap: ensure estimated (is_actual=0) customers never exceed remaining TBA kWh
        actual_kwh_sum = sum(m["kwh_period"] for m in actual_map.values())
        tba_period_kwh = 0.0
        try:
            r_tk = conn.execute(
                "SELECT SUM(COALESCE(p_giao, 0)) AS tot_p FROM tba_daily_stats WHERE ma_diem_do=? AND stat_date>=? AND stat_date<=?",
                (code, sd_str, ed_str),
            ).fetchone()
            if r_tk and float(r_tk["tot_p"] or 0.0) > 0:
                tba_period_kwh = float(r_tk["tot_p"])
        except Exception:
            pass
        est_rows_raw = []
        est_kwh_raw_sum = 0.0
        for c in custs:
            ddo = c["ma_ddo"]
            if ddo not in actual_map:
                gia = (c.get("gia_dien") or "").upper()
                is_sx = any(k in gia for k in ("SX", "KD", "BƠM", "BOM", "CN"))
                p_max_raw = avg_sx if is_sx else avg_sh
                p_avg_raw = p_max_raw / 2.2
                kwh_raw = p_avg_raw * target_hours
                est_kwh_raw_sum += kwh_raw
                est_rows_raw.append((ddo, p_max_raw, p_avg_raw, kwh_raw))
        est_scale = 1.0
        if tba_period_kwh > 0 and est_kwh_raw_sum > 0:
            rem_kwh = max(0.05 * tba_period_kwh, tba_period_kwh * 0.96 - actual_kwh_sum)
            if est_kwh_raw_sum > rem_kwh:
                est_scale = rem_kwh / est_kwh_raw_sum
        est_by_ddo = {
            ddo: (round(kwh_r * est_scale, 2), round(p_avg_r * est_scale, 3), round(p_max_r * est_scale, 3))
            for ddo, p_max_r, p_avg_r, kwh_r in est_rows_raw
        }

        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM lv_customer_loads WHERE ma_diem_do=?", (code,))
        pole_weights: Dict[str, float] = {}

        for c in custs:
            ddo = c["ma_ddo"]
            sc = (c.get("so_cot") or "").strip().upper()
            met = actual_map.get(ddo)
            if met:
                kwh_p, p_avg, p_max, is_act = met["kwh_period"], met["p_avg_kw"], met["p_max_kw"], 1
            else:
                kwh_p, p_avg, p_max = est_by_ddo.get(ddo, (0.0, 0.0, 0.0))
                is_act = 0

            conn.execute(
                """
                INSERT OR REPLACE INTO lv_customer_loads(
                    ma_diem_do, ma_ddo, so_cot, start_date, end_date, kwh_period, p_avg_kw, p_max_kw, is_actual, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, ddo, sc, sd_str, ed_str, kwh_p, p_avg, p_max, is_act, now),
            )
            if sc:
                pole_weights[sc] = pole_weights.get(sc, 0.0) + p_max

        for sc, w in pole_weights.items():
            conn.execute(
                "UPDATE ttht_lv_pole_loads SET load_weight=?, updated_at=? WHERE ma_diem_do=? AND so_cot=?",
                (round(w, 3), now, code, sc),
            )

        # Compute & persist physical ΔU observations per feeder from matched TBA vs Customer TSVH (30-day peak)
        p_tba_peak = max([_to_f(r.get("AP_T")) or 0.0 for r in tba_op_rows], default=0.0)
        try:
            stat_row = conn.execute(
                """
                SELECT MAX(p_max) AS pm, MAX(s_max) AS sm
                FROM tba_daily_stats
                WHERE ma_diem_do=?
                  AND stat_date >= date('now', '-30 day')
                """,
                (code,),
            ).fetchone()
            if stat_row:
                pm_val = float(stat_row["pm"] or 0.0)
                sm_val = float(stat_row["sm"] or 0.0) * 0.92
                p_tba_peak = max(p_tba_peak, pm_val, sm_val)
        except Exception:
            pass
        if p_tba_peak <= 10.0:
            st_r = conn.execute("SELECT sdm FROM master_tba WHERE ma_diem_do=?", (code,)).fetchone()
            p_tba_peak = float(st_r["sdm"] or 100.0) * 0.85 if st_r else 100.0
        vdrop_obs = compute_feeder_vdrop_from_tsvh(tba_op_rows, custs, rf_data, p_tba_peak)
        pole_vdrop_obs = compute_pole_vdrop_from_tsvh(tba_op_rows, custs, rf_data, p_tba_peak)
        conn.execute(
            """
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
            )
            """
        )
        conn.execute("DELETE FROM lv_feeder_vdrop_obs WHERE ma_diem_do=?", (code,))
        for fd, ob in vdrop_obs.items():
            conn.execute(
                """
                INSERT INTO lv_feeder_vdrop_obs
                    (ma_diem_do, feeder, vdrop_peak_pct, vdrop_sample_v, tba_kw_at_sample, sample_pole, sample_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, fd, ob["vdrop_peak_pct"], ob["vdrop_sample_v"], ob["tba_kw_at_sample"], ob["sample_pole"], ob["sample_count"], now),
            )
        conn.execute(
            """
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
            )
            """
        )
        conn.execute("DELETE FROM lv_pole_vdrop_obs WHERE ma_diem_do=?", (code,))
        for (fd_p, sc_p), obp in pole_vdrop_obs.items():
            conn.execute(
                """
                INSERT INTO lv_pole_vdrop_obs
                    (ma_diem_do, feeder, so_cot, vdrop_peak_pct, vdrop_sample_v, tba_kw_at_sample, sample_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, fd_p, sc_p, obp["vdrop_peak_pct"], obp["vdrop_sample_v"], obp["tba_kw_at_sample"], obp["sample_count"], now),
            )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lv_doxa_sync_log (
                ma_diem_do TEXT PRIMARY KEY,
                sync_ver INTEGER DEFAULT 0,
                updated_at TEXT DEFAULT '',
                actual_count INTEGER DEFAULT 0,
                pole_vdrop_count INTEGER DEFAULT 0,
                feeder_vdrop_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'ok'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO lv_doxa_sync_log
                (ma_diem_do, sync_ver, updated_at, actual_count, pole_vdrop_count, feeder_vdrop_count, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ma_diem_do) DO UPDATE SET
                sync_ver=excluded.sync_ver,
                updated_at=excluded.updated_at,
                actual_count=excluded.actual_count,
                pole_vdrop_count=excluded.pole_vdrop_count,
                feeder_vdrop_count=excluded.feeder_vdrop_count,
                status=excluded.status
            """,
            (code, CURRENT_LV_SYNC_VER, now, len(actual_map), len(pole_vdrop_obs), len(vdrop_obs), "ok"),
        )

        log_audit(
            "LV_DOXA2_SYNC",
            code,
            {
                "sync_ver": CURRENT_LV_SYNC_VER,
                "total_customers": len(custs),
                "actual_doxa2": len(actual_map),
                "reversed_cti_count": len(anomalies),
                "vdrop_feeders": list(vdrop_obs.keys()),
                "pole_vdrop_count": len(pole_vdrop_obs),
                "start_date": sd_str,
                "end_date": ed_str,
            },
            conn=conn,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    neighbors_synced: List[Dict[str, Any]] = []
    if include_neighbors:
        try:
            from app.services.ttht_sync import haversine_km
            conn_nb = get_conn()
            try:
                lv_coords: Dict[str, Tuple[float, float]] = {}
                try:
                    for r_lv in conn_nb.execute(
                        "SELECT ma_diem_do, lat, lon FROM ttht_lv_poles WHERE lk_type IN ('SPUBLIC','SPRIVATE') AND lat IS NOT NULL AND lon IS NOT NULL"
                    ).fetchall():
                        if r_lv["ma_diem_do"] not in lv_coords:
                            lv_coords[r_lv["ma_diem_do"]] = (float(r_lv["lat"]), float(r_lv["lon"]))
                except Exception:
                    pass

                gis_coords: Dict[str, Tuple[float, float]] = {}
                for gr in conn_nb.execute("SELECT ma_diem_do, lat, lon FROM ttht_tba_gis WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall():
                    gis_coords[gr["ma_diem_do"]] = (float(gr["lat"]), float(gr["lon"]))
                for _mc, (_tlat, _tlon) in lv_coords.items():
                    gis_coords[_mc] = (_tlat, _tlon)

                ga_coord = gis_coords.get(code)
                nb_cands: List[Tuple[float, str]] = []
                if ga_coord:
                    for nb_mc, (nlat, nlon) in gis_coords.items():
                        if nb_mc == code:
                            continue
                        dm = haversine_km(ga_coord[0], ga_coord[1], nlat, nlon) * 1000.0
                        if dm <= 1000.0:
                            nb_cands.append((dm, nb_mc))
                    nb_cands.sort(key=lambda x: x[0])
            finally:
                conn_nb.close()
            for _, nb_code in nb_cands[:3]:
                try:
                    nb_res = sync_lv_with_doxa2(
                        nb_code, start_date=start_date, end_date=end_date, madviqly=madviqly, include_neighbors=False
                    )
                    neighbors_synced.append({
                        "ma_diem_do": nb_code,
                        "actual_doxa2_count": nb_res.get("actual_doxa2_count", 0),
                        "customer_count": nb_res.get("customer_count", 0),
                        "vdrop_feeders": list((nb_res.get("vdrop_obs") or {}).keys()),
                    })
                except Exception:
                    pass
        except Exception:
            pass

    return {
        "success": True,
        "ma_diem_do": code,
        "pole_count": topo_res["pole_count"],
        "customer_count": len(custs),
        "actual_doxa2_count": len(actual_map),
        "reversed_cti_count": len(anomalies),
        "vdrop_obs": vdrop_obs,
        "neighbors_synced": neighbors_synced,
        "anomalies": anomalies[:20],
        "start_date": sd_str,
        "end_date": ed_str,
    }


def _collect_vdrop_samples_from_tsvh(
    tba_op_rows: List[Dict[str, Any]],
    custs: List[Dict[str, Any]],
    rf_data: Dict[str, List[Dict[str, Any]]],
    p_peak_kw: float,
) -> Dict[str, List[Tuple[float, float, float, str]]]:
    """Collect matched TBA vs Customer voltage drop samples (prefer peak load >=35% peak)."""
    if not tba_op_rows or not rf_data or p_peak_kw <= 3.0:
        return {}

    tba_by_hr: Dict[str, Tuple[float, float, float, float]] = {}
    tba_high_hr: Dict[str, Tuple[float, float, float, float]] = {}
    min_sample_kw = max(2.0, min(12.0, p_peak_kw * 0.20))
    min_high_kw = max(3.5, p_peak_kw * 0.35)
    for r in tba_op_rows:
        ng = str(r.get("NGAYGIO") or "")[:13]
        va = _to_f(r.get("V_A")) or 0.0
        vb = _to_f(r.get("V_B")) or 0.0
        vc = _to_f(r.get("V_C")) or 0.0
        apt = _to_f(r.get("AP_T")) or 0.0
        if ng and max(va, vb, vc) > 150.0 and apt >= min_sample_kw:
            tba_by_hr[ng] = (va, vb, vc, apt)
            if apt >= min_high_kw:
                tba_high_hr[ng] = (va, vb, vc, apt)

    use_map = tba_high_hr if len(tba_high_hr) >= 6 else tba_by_hr
    if not use_map:
        return {}

    samples_by_fd: Dict[str, List[Tuple[float, float, float, str]]] = {}
    for c in custs:
        ddo = c.get("ma_ddo") or ""
        sc = (c.get("so_cot") or "").strip().upper()
        fd = _extract_feeder_name(sc)
        if not sc or fd == "TBA_TU" or (len(sc) >= 2 and sc[:2] in {"AB", "AC", "AD", "BC", "BD", "CD"}):
            continue
        rows = rf_data.get(ddo) or []
        for r in rows:
            ng = str(r.get("NGAYGIO") or "")[:13]
            if ng not in use_map:
                ng_map = tba_by_hr if ng in tba_by_hr and len(tba_high_hr) < 6 else None
                if ng_map is None:
                    continue
                ta, tb, tc, apt = ng_map[ng]
            else:
                ta, tb, tc, apt = use_map[ng]
            t_map = {"A": ta, "B": tb, "C": tc}
            t_vals = [v for v in (ta, tb, tc) if v > 150.0]
            tba_spread_v = (max(t_vals) - min(t_vals)) if len(t_vals) >= 2 else 0.0
            is_1p_cust_row = (_to_f(r.get("VOL_PHASE_B")) or 0.0) <= 150.0 and (_to_f(r.get("VOL_PHASE_C")) or 0.0) <= 150.0
            # Skip cross-phase pollution when 1P meter (always logs in VOL_PHASE_A) sits on a >=10V unbalanced TBA
            if is_1p_cust_row and tba_spread_v >= 10.0:
                continue
            # Reject extreme low-load linear extrapolation (> 4.0x) that blows up +/-1.5V noise
            if apt <= 0.5 or (p_peak_kw / apt) > 4.0:
                continue
            for ph in ("A", "B", "C"):
                ta_ph = t_map[ph]
                if ta_ph <= 150.0:
                    continue
                vc = _to_f(r.get(f"VOL_PHASE_{ph}"))
                if vc is None or vc <= 150.0:
                    continue
                dv_v = ta_ph - vc
                if 1.0 <= dv_v <= 45.0:
                    scaled_pct = (dv_v / 230.0) * 100.0 * (p_peak_kw / apt)
                    if 0.4 <= scaled_pct <= 25.0:
                        samples_by_fd.setdefault(fd, []).append((scaled_pct, dv_v, apt, sc))
    return samples_by_fd


def compute_feeder_vdrop_from_tsvh(
    tba_op_rows: List[Dict[str, Any]],
    custs: List[Dict[str, Any]],
    rf_data: Dict[str, List[Dict[str, Any]]],
    p_peak_kw: float,
) -> Dict[str, Dict[str, Any]]:
    """Compute scaled peak-load voltage drop (%) per feeder from matched TBA & customer TSVH voltages."""
    from statistics import median

    samples_by_fd = _collect_vdrop_samples_from_tsvh(tba_op_rows, custs, rf_data, p_peak_kw)
    out: Dict[str, Dict[str, Any]] = {}
    for fd, pts in samples_by_fd.items():
        if not pts:
            continue
        pct_med = float(median([p[0] for p in pts]))
        dv_med = float(median([p[1] for p in pts]))
        ap_med = float(median([p[2] for p in pts]))
        best_pole = max(pts, key=lambda x: (len(x[3]), x[0]))[3]
        out[fd] = {
            "vdrop_peak_pct": round(pct_med, 2),
            "vdrop_sample_v": round(dv_med, 2),
            "tba_kw_at_sample": round(ap_med, 1),
            "sample_pole": best_pole,
            "sample_count": len(pts),
        }
    return out


def compute_pole_vdrop_from_tsvh(
    tba_op_rows: List[Dict[str, Any]],
    custs: List[Dict[str, Any]],
    rf_data: Dict[str, List[Dict[str, Any]]],
    p_peak_kw: float,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Compute scaled peak-load voltage drop (%) per (feeder, pole) for multi-point regression."""
    from statistics import median

    samples_by_fd = _collect_vdrop_samples_from_tsvh(tba_op_rows, custs, rf_data, p_peak_kw)
    by_pole: Dict[Tuple[str, str], List[Tuple[float, float, float]]] = {}
    for fd, pts in samples_by_fd.items():
        for spct, dv, apt, sc in pts:
            by_pole.setdefault((fd, sc), []).append((spct, dv, apt))

    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for key, ppts in by_pole.items():
        if len(ppts) < 2:
            continue
        out[key] = {
            "vdrop_peak_pct": round(float(median([p[0] for p in ppts])), 2),
            "vdrop_sample_v": round(float(median([p[1] for p in ppts])), 2),
            "tba_kw_at_sample": round(float(median([p[2] for p in ppts])), 1),
            "sample_count": len(ppts),
        }
    return out


def sync_all_lv_doxa2_customers(
    madviqly: str = "PC08EE",
    max_workers: int = 6,
    only_stale_hours: float = 0.0,
    progress_cb: Any = None,
) -> Dict[str, Any]:
    """Batch-sync actual customer meter kWh/Pmax/U from Doxa2 for all LV stations concurrently."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT p.ma_diem_do,
                   COALESCE(s.sync_ver, 0) AS sync_ver,
                   COALESCE(NULLIF(s.updated_at, ''), MAX(l.updated_at), '') AS last_upd
            FROM ttht_lv_poles p
            LEFT JOIN lv_doxa_sync_log s ON s.ma_diem_do = p.ma_diem_do
            LEFT JOIN lv_customer_loads l ON l.ma_diem_do = p.ma_diem_do
            GROUP BY p.ma_diem_do
            ORDER BY p.ma_diem_do
            """
        ).fetchall()
    finally:
        conn.close()

    now_dt = datetime.now()
    targets: List[str] = []
    for r in rows:
        ma = r["ma_diem_do"]
        sv = int(r["sync_ver"] or 0)
        if only_stale_hours > 0 and sv >= CURRENT_LV_SYNC_VER and r["last_upd"]:
            try:
                dt_upd = datetime.strptime(str(r["last_upd"])[:19], "%Y-%m-%dT%H:%M:%S")
                if (now_dt - dt_upd).total_seconds() < only_stale_hours * 3600.0:
                    continue
            except Exception:
                pass
        targets.append(ma)

    total = len(targets)
    ok_count = 0
    failed: List[Dict[str, str]] = []
    if total == 0:
        return {"total": len(rows), "synced": 0, "skipped_fresh": len(rows), "failed_count": 0, "failed": []}

    def _run_one(ma_code: str) -> Tuple[str, Optional[str]]:
        for attempt in range(2):
            try:
                sync_lv_with_doxa2(
                    ma_code,
                    madviqly=madviqly,
                    include_neighbors=False,
                    skip_ttht=True,
                )
                return ma_code, None
            except Exception as ex:
                if attempt == 1:
                    return ma_code, str(ex)
        return ma_code, "Unknown error"

    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_run_one, c) for c in targets]
        for fut in as_completed(futs):
            ma_code, err = fut.result()
            done += 1
            if err is None:
                ok_count += 1
            else:
                failed.append({"ma_diem_do": ma_code, "error": err[:160]})
            if progress_cb and (done % 25 == 0 or done == total):
                try:
                    progress_cb(done, total, ok_count, len(failed))
                except Exception:
                    pass

    return {
        "total": len(rows),
        "attempted": total,
        "synced": ok_count,
        "failed_count": len(failed),
        "failed": failed[:25],
        "updated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%S"),
    }
