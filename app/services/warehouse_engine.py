import json
import math
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn
from app.services.bronze_store import read_bronze_range, save_bronze_batch
from app.services.grid_math import (
    DMT_478_TAN_CODES,
    _classify_mcb,
    _classify_smax,
    _f,
    _load_master_lookups,
    _median_threshold,
    _parse_ts,
    calc_i0_3ph as _calc_i0_3ph,
    compute_health_score_v2 as _compute_health_score_v2,
    is_valid_curr as _is_valid_curr,
    is_valid_lv_volt as _is_valid_lv_volt,
    load_asset_history_map,
    median_pos as _median_pos,
    resolve_asset_on_date,
)


def _init_hourly() -> List[float]:
    return [0.0] * 24


def ingest_daily_warehouse(
    dspm_catalog: List[Dict[str, Any]],
    spider_catalog: List[Dict[str, Any]],
    dspm_op: Dict[str, List[Dict[str, Any]]],
    dspm_a30: Dict[str, List[Dict[str, Any]]],
    spider_tsvh: Dict[str, List[Dict[str, Any]]],
    save_bronze: bool = True,
) -> Dict[str, Any]:
    """
    Bronze -> Silver -> Gold pipeline:
    1. Persist raw EVN payloads losslessly to monthly Parquet (Bronze) when enabled.
    2. Transform into sanitized daily aggregated records using SCD Type 2 effective master data.
    3. Track completeness_pct and exact simultaneous peak-unbalance instant (time_io_max).
    """
    bronze_stats: Dict[str, Any] = {}
    if save_bronze:
        bronze_stats = save_bronze_batch(dspm_op, dspm_a30, spider_tsvh)

    tba_map, idm_map, _, xt_list = _load_master_lookups()
    hist_map = load_asset_history_map()
    spider_meta = {str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip(): x for x in spider_catalog}

    # 1. Group DSPM A30 by (code, stat_date) with median spike protection
    a30_daily: Dict[Tuple[str, str], List[float]] = {}  # [pg, pn, qg, qn, spikes]
    for code, rows in dspm_a30.items():
        rows_list = rows or []
        p_g_lim = _median_threshold([_f(r.get("IMPORTKW")) or 0.0 for r in rows_list], 100000.0, 25.0)
        p_n_lim = _median_threshold([_f(r.get("EXPORTKW")) or 0.0 for r in rows_list], 100000.0, 25.0)
        q_g_lim = _median_threshold([_f(r.get("C1")) or 0.0 for r in rows_list], 5000.0, 30.0)
        q_n_lim = _median_threshold([_f(r.get("C2")) or 0.0 for r in rows_list], 5000.0, 30.0)
        for r in rows_list:
            d = str(r.get("NGAY") or r.get("STARTDATE") or "")[:10]
            if len(d) != 10:
                continue
            v_g = _f(r.get("IMPORTKW")) or 0.0
            v_n = _f(r.get("EXPORTKW")) or 0.0
            v_qg = _f(r.get("C1")) or 0.0
            v_qn = _f(r.get("C2")) or 0.0
            sp = 0
            if v_g > p_g_lim: v_g = 0.0; sp = 1
            if v_n > p_n_lim: v_n = 0.0; sp = 1
            if v_qg > q_g_lim or (v_qg > 5000.0 and v_qg > 50.0 * max(v_g, 10.0)): v_qg = 0.0; sp = 1
            if v_qn > q_n_lim or (v_qn > 5000.0 and v_qn > 50.0 * max(v_g, v_n, 10.0)): v_qn = 0.0; sp = 1
            acc = a30_daily.setdefault((code, d), [0.0, 0.0, 0.0, 0.0, 0])
            acc[0] += v_g; acc[1] += v_n; acc[2] += v_qg; acc[3] += v_qn; acc[4] += sp

    conn = get_conn()
    try:
        cur = conn.cursor()
        daily_rows_saved = 0

        # 2. Group DSPM Operating by (code, stat_date)
        all_dspm_codes = set(dspm_op.keys()) | {c for c, _ in a30_daily.keys()}
        for code in all_dspm_codes:
            op_rows_all = dspm_op.get(code) or []
            med_i_dspm = _median_pos(
                [v for r in op_rows_all for v in (_f(r.get("A_A_EX")), _f(r.get("A_B_EX")), _f(r.get("A_C_EX"))) if v]
            )

            by_day: Dict[str, List[Dict[str, Any]]] = {}
            for r in op_rows_all:
                dt = _parse_ts(r.get("NGAYGIO") or r.get("TIME"))
                if dt:
                    by_day.setdefault(dt.strftime("%Y-%m-%d"), []).append(r)

            days_for_code = set(by_day.keys()) | {d for c, d in a30_daily.keys() if c == code}
            for d in days_for_code:
                master = resolve_asset_on_date(code, d, tba_map, hist_map)
                sdm = master.get("sdm")
                tai_san = master.get("tai_san") or ("Đầu nguồn" if code.startswith(("CT08", "PC08AA")) else "Khác")
                idm = idm_map.get(("3 pha", float(sdm))) if sdm else None

                rows = by_day.get(d, [])
                va_max = vb_max = vc_max = va_min = vb_min = vc_min = 0.0
                ia_max = ib_max = ic_max = sum_ia = sum_ib = sum_ic = 0.0
                cnt_i = 0
                p_max = q_at_pmax = s_max = 0.0
                time_u = time_i = time_s = time_io_max = ""
                ia_at_iomax = ib_at_iomax = ic_at_iomax = 0.0
                valid_i3 = over15 = overload_smp = full_smp = overvolt_smp = 0
                sev_ov_smp = underv_smp = io_real_cnt = io_over15_real = sensor_faults = 0
                io_sim_max = sim_io_val_max = 0.0
                hourly_s = _init_hourly()
                real_thresh_i = max(10.0, (idm * 0.15) if idm else 10.0)

                for r in rows:
                    dt = _parse_ts(r.get("NGAYGIO") or r.get("TIME"))
                    ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                    va, vb, vc = _f(r.get("V_AD")), _f(r.get("V_BD")), _f(r.get("V_CD"))
                    ia_r, ib_r, ic_r = _f(r.get("A_A_EX")), _f(r.get("A_B_EX")), _f(r.get("A_C_EX"))

                    # Voltage bounds & anomaly check
                    u_ok = all(v is None or v == 0 or _is_valid_lv_volt(v, tai_san) for v in (va, vb, vc))
                    if not u_ok:
                        sensor_faults += 1
                        va = vb = vc = None
                    if va is not None:
                        if va > va_max: va_max = va
                        if va > 50 and (va_min == 0 or va < va_min): va_min = va
                    if vb is not None:
                        if vb > vb_max: vb_max = vb
                        if vb > 50 and (vb_min == 0 or vb < vb_min): vb_min = vb
                    if vc is not None:
                        if vc > vc_max: vc_max = vc
                        if vc > 50 and (vc_min == 0 or vc < vc_min): vc_min = vc

                    # Current spike filter
                    i_ok = all(x is None or _is_valid_curr(x, idm, med_i_dspm) for x in (ia_r, ib_r, ic_r))
                    if not i_ok:
                        sensor_faults += 1
                        ia = ib = ic = None
                    else:
                        ia, ib, ic = ia_r, ib_r, ic_r

                    if tai_san != "Đầu nguồn" and u_ok:
                        u_hi = max(va or 0, vb or 0, vc or 0)
                        active_u = [v for v in (va, vb, vc) if v and v > 50]
                        u_lo = min(active_u) if active_u else 0
                        if u_hi > 418:
                            overvolt_smp += 1
                        if u_hi > 437:
                            sev_ov_smp += 1
                        if u_lo > 50 and u_lo < 342 and max(ia or 0, ib or 0, ic or 0) >= 5.0:
                            underv_smp += 1

                    if ia is not None and ia > ia_max: ia_max = ia
                    if ib is not None and ib > ib_max: ib_max = ib
                    if ic is not None and ic > ic_max: ic_max = ic
                    if ia is not None and ib is not None and ic is not None and (ia + ib + ic) > 0:
                        sum_ia += ia; sum_ib += ib; sum_ic += ic; cnt_i += 1
                        valid_i3 += 1
                        io_val, pct = _calc_i0_3ph(ia, ib, ic)
                        if pct > 15.0:
                            over15 += 1
                        if max(ia, ib, ic) >= real_thresh_i:
                            io_real_cnt += 1
                            if pct > 15.0:
                                io_over15_real += 1
                            if pct > io_sim_max:
                                io_sim_max = pct
                                sim_io_val_max = io_val
                                time_io_max = ts
                                ia_at_iomax, ib_at_iomax, ic_at_iomax = round(ia, 2), round(ib, 2), round(ic, 2)

                    ap = _f(r.get("AP_T"))
                    rp = _f(r.get("RP_T")) or 0.0
                    if ap is not None and ap > 0:
                        s_cur = math.sqrt(ap * ap + rp * rp)
                        if sdm and s_cur > sdm * 4.0 and s_cur > 1000.0:
                            sensor_faults += 1
                            continue
                        if dt:
                            hr = dt.hour
                            if s_cur > hourly_s[hr]:
                                hourly_s[hr] = round(s_cur, 2)
                        if sdm and sdm > 0:
                            if s_cur >= sdm: overload_smp += 1
                            if s_cur >= sdm * 0.8: full_smp += 1
                        if ap > p_max:
                            p_max = ap; q_at_pmax = rp; s_max = round(s_cur, 2); time_s = ts

                abs_u = max(va_max, vb_max, vc_max)
                abs_i = max(ia_max, ib_max, ic_max)
                for r in rows:
                    ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                    if not time_u and abs_u > 0 and abs_u in (_f(r.get("V_AD")), _f(r.get("V_BD")), _f(r.get("V_CD"))):
                        time_u = ts
                    if not time_i and abs_i > 0 and abs_i in (_f(r.get("A_A_EX")), _f(r.get("A_B_EX")), _f(r.get("A_C_EX"))):
                        time_i = ts

                has_tsvh = len(rows) > 0
                has_a30 = (code, d) in a30_daily
                io_max, io_pct = _calc_i0_3ph(ia_max, ib_max, ic_max)
                pg, pn, qg, qn, sp = a30_daily.get((code, d), [0.0, 0.0, 0.0, 0.0, 0])
                comp_pct = min(100.0, round((len(rows) / 48.0) * 100.0, 1)) if has_tsvh else (100.0 if pg > 0 else 0.0)

                row_vals = (
                    d, "DSPM", code,
                    round(va_max, 2), round(vb_max, 2), round(vc_max, 2),
                    round(va_min, 2), round(vb_min, 2), round(vc_min, 2), time_u,
                    round(ia_max, 2), round(ib_max, 2), round(ic_max, 2),
                    round(sum_ia, 2), round(sum_ib, 2), round(sum_ic, 2), cnt_i, time_i,
                    round(p_max, 2), round(q_at_pmax, 2), round(s_max, 2), time_s,
                    io_max, io_pct, valid_i3, over15,
                    overload_smp, full_smp, overvolt_smp, len(rows),
                    round(pg, 2), round(pn, 2), round(qg, 2), round(qn, 2), int(sp),
                    json.dumps(hourly_s),
                    underv_smp, sev_ov_smp, round(pg, 2),
                    io_real_cnt, io_over15_real, round(io_sim_max, 2), sensor_faults,
                    comp_pct, round(sim_io_val_max, 2), round(io_sim_max, 2), time_io_max,
                    ia_at_iomax, ib_at_iomax, ic_at_iomax,
                    json.dumps(_summarize_dspm_day_cspk(rows)) if rows else "",
                )

                # Merge-safe UPSERT: partial retries never wipe out existing TSVH or A30 data
                if has_tsvh and has_a30:
                    conflict_set = """
                        va_max=excluded.va_max, vb_max=excluded.vb_max, vc_max=excluded.vc_max,
                        va_min=excluded.va_min, vb_min=excluded.vb_min, vc_min=excluded.vc_min, time_u_max=excluded.time_u_max,
                        ia_max=excluded.ia_max, ib_max=excluded.ib_max, ic_max=excluded.ic_max,
                        sum_ia=excluded.sum_ia, sum_ib=excluded.sum_ib, sum_ic=excluded.sum_ic, cnt_i=excluded.cnt_i, time_i_max=excluded.time_i_max,
                        p_max=excluded.p_max, q_at_pmax=excluded.q_at_pmax, s_max=excluded.s_max, time_s_max=excluded.time_s_max,
                        io_max=excluded.io_max, io_pct_at_max=excluded.io_pct_at_max, valid_i3_cnt=excluded.valid_i3_cnt, over15_cnt=excluded.over15_cnt,
                        overload_samples=excluded.overload_samples, full_load_samples=excluded.full_load_samples, overvolt_samples=excluded.overvolt_samples, total_samples=excluded.total_samples,
                        p_giao=excluded.p_giao, p_nhan=excluded.p_nhan, q_giao=excluded.q_giao, q_nhan=excluded.q_nhan,
                        spikes_filtered=excluded.spikes_filtered, hourly_s_json=excluded.hourly_s_json,
                        undervolt_samples=excluded.undervolt_samples, severe_overvolt_samples=excluded.severe_overvolt_samples, p_kwh_est=excluded.p_kwh_est,
                        io_real_cnt=excluded.io_real_cnt, io_over15_real=excluded.io_over15_real, io_pct_sim_max=excluded.io_pct_sim_max, sensor_fault_cnt=excluded.sensor_fault_cnt,
                        completeness_pct=excluded.completeness_pct, simultaneous_io_max=excluded.simultaneous_io_max, simultaneous_io_pct_max=excluded.simultaneous_io_pct_max,
                        time_io_max=excluded.time_io_max, ia_at_iomax=excluded.ia_at_iomax, ib_at_iomax=excluded.ib_at_iomax, ic_at_iomax=excluded.ic_at_iomax,
                        cspk_bronze_json=excluded.cspk_bronze_json
                    """
                elif has_tsvh:
                    conflict_set = """
                        va_max=excluded.va_max, vb_max=excluded.vb_max, vc_max=excluded.vc_max,
                        va_min=excluded.va_min, vb_min=excluded.vb_min, vc_min=excluded.vc_min, time_u_max=excluded.time_u_max,
                        ia_max=excluded.ia_max, ib_max=excluded.ib_max, ic_max=excluded.ic_max,
                        sum_ia=excluded.sum_ia, sum_ib=excluded.sum_ib, sum_ic=excluded.sum_ic, cnt_i=excluded.cnt_i, time_i_max=excluded.time_i_max,
                        p_max=excluded.p_max, q_at_pmax=excluded.q_at_pmax, s_max=excluded.s_max, time_s_max=excluded.time_s_max,
                        io_max=excluded.io_max, io_pct_at_max=excluded.io_pct_at_max, valid_i3_cnt=excluded.valid_i3_cnt, over15_cnt=excluded.over15_cnt,
                        overload_samples=excluded.overload_samples, full_load_samples=excluded.full_load_samples, overvolt_samples=excluded.overvolt_samples, total_samples=excluded.total_samples,
                        hourly_s_json=excluded.hourly_s_json,
                        undervolt_samples=excluded.undervolt_samples, severe_overvolt_samples=excluded.severe_overvolt_samples,
                        io_real_cnt=excluded.io_real_cnt, io_over15_real=excluded.io_over15_real, io_pct_sim_max=excluded.io_pct_sim_max, sensor_fault_cnt=excluded.sensor_fault_cnt,
                        completeness_pct=excluded.completeness_pct, simultaneous_io_max=excluded.simultaneous_io_max, simultaneous_io_pct_max=excluded.simultaneous_io_pct_max,
                        time_io_max=excluded.time_io_max, ia_at_iomax=excluded.ia_at_iomax, ib_at_iomax=excluded.ib_at_iomax, ic_at_iomax=excluded.ic_at_iomax,
                        cspk_bronze_json=excluded.cspk_bronze_json
                    """
                else:
                    conflict_set = """
                        p_giao=excluded.p_giao, p_nhan=excluded.p_nhan, q_giao=excluded.q_giao, q_nhan=excluded.q_nhan,
                        spikes_filtered=excluded.spikes_filtered, p_kwh_est=excluded.p_kwh_est,
                        completeness_pct=MAX(tba_daily_stats.completeness_pct, excluded.completeness_pct)
                    """

                cur.execute(
                    f"""
                    INSERT INTO tba_daily_stats (
                        stat_date, he_thong, ma_diem_do,
                        va_max, vb_max, vc_max, va_min, vb_min, vc_min, time_u_max,
                        ia_max, ib_max, ic_max, sum_ia, sum_ib, sum_ic, cnt_i, time_i_max,
                        p_max, q_at_pmax, s_max, time_s_max,
                        io_max, io_pct_at_max, valid_i3_cnt, over15_cnt,
                        overload_samples, full_load_samples, overvolt_samples, total_samples,
                        p_giao, p_nhan, q_giao, q_nhan, spikes_filtered, hourly_s_json,
                        undervolt_samples, severe_overvolt_samples, p_kwh_est,
                        io_real_cnt, io_over15_real, io_pct_sim_max, sensor_fault_cnt,
                        completeness_pct, simultaneous_io_max, simultaneous_io_pct_max, time_io_max,
                        ia_at_iomax, ib_at_iomax, ic_at_iomax, cspk_bronze_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(stat_date, he_thong, ma_diem_do) DO UPDATE SET {conflict_set}
                    """,
                    row_vals,
                )
                daily_rows_saved += 1

        # 3. Group RF SPIDER by (code, stat_date)
        for code, rows in spider_tsvh.items():
            meta = spider_meta.get(code, {})
            hsn_meta = _f(meta.get("HSN") or meta.get("hsn")) or 1.0

            rows_list = rows or []
            med_i_rf = _median_pos(
                [v * hsn_meta for r in rows_list for v in (_f(r.get("CUR_PHASE_A")), _f(r.get("CUR_PHASE_B")), _f(r.get("CUR_PHASE_C"))) if v]
            )

            by_day: Dict[str, List[Tuple[datetime, Dict[str, Any]]]] = {}
            for r in rows_list:
                dt = _parse_ts(r.get("NGAYGIO") or r.get("TIME"))
                if dt:
                    by_day.setdefault(dt.strftime("%Y-%m-%d"), []).append((dt, r))

            for d, day_items in by_day.items():
                day_items.sort(key=lambda x: x[0])
                master = resolve_asset_on_date(code, d, tba_map, hist_map)
                sdm = master.get("sdm")
                tai_san = master.get("tai_san") or "Ngành điện"
                hsn = _f(master.get("hsn")) or hsn_meta
                idm = idm_map.get(("3 pha", float(sdm))) if sdm else None

                va_max = vb_max = vc_max = va_min = vb_min = vc_min = 0.0
                ia_max = ib_max = ic_max = sum_ia = sum_ib = sum_ic = 0.0
                cnt_i = 0
                p_max = s_max_raw = sum_p_samples = 0.0
                cnt_p_samples = 0
                time_u = time_i = time_s = time_io_max = ""
                ia_at_iomax = ib_at_iomax = ic_at_iomax = 0.0
                valid_i3 = over15 = overload_smp = full_smp = overvolt_smp = 0
                sev_ov_smp = underv_smp = io_real_cnt = io_over15_real = sensor_faults = 0
                io_sim_max = sim_io_val_max = 0.0
                hourly_s = _init_hourly()
                q_pts: List[Tuple[datetime, float, float]] = []
                real_thresh_i = max(10.0, (idm * 0.15) if idm else 10.0)

                for dt, r in day_items:
                    ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                    va, vb, vc = _f(r.get("VOL_PHASE_A")), _f(r.get("VOL_PHASE_B")), _f(r.get("VOL_PHASE_C"))
                    if not all(v is None or v == 0 or _is_valid_lv_volt(v, tai_san) for v in (va, vb, vc)):
                        sensor_faults += 1
                        va = vb = vc = None

                    if va is not None:
                        if va > va_max: va_max = va
                        if va > 50 and (va_min == 0 or va < va_min): va_min = va
                    if vb is not None:
                        if vb > vb_max: vb_max = vb
                        if vb > 50 and (vb_min == 0 or vb < vb_min): vb_min = vb
                    if vc is not None:
                        if vc > vc_max: vc_max = vc
                        if vc > 50 and (vc_min == 0 or vc < vc_min): vc_min = vc

                    ia_r, ib_r, ic_r = _f(r.get("CUR_PHASE_A")), _f(r.get("CUR_PHASE_B")), _f(r.get("CUR_PHASE_C"))
                    ia = ia_r * hsn if ia_r is not None else None
                    ib = ib_r * hsn if ib_r is not None else None
                    ic = ic_r * hsn if ic_r is not None else None
                    if not all(x is None or _is_valid_curr(x, idm, med_i_rf) for x in (ia, ib, ic)):
                        sensor_faults += 1
                        ia = ib = ic = None

                    u_hi = max(va or 0, vb or 0, vc or 0)
                    active_u = [v for v in (va, vb, vc) if v and v > 50]
                    u_lo = min(active_u) if active_u else 0
                    if u_hi > 242:
                        overvolt_smp += 1
                    if u_hi > 253:
                        sev_ov_smp += 1
                    if u_lo > 50 and u_lo < 198 and max(ia or 0, ib or 0, ic or 0) >= 5.0:
                        underv_smp += 1

                    if ia is not None and (ia / hsn) > ia_max: ia_max = ia / hsn
                    if ib is not None and (ib / hsn) > ib_max: ib_max = ib / hsn
                    if ic is not None and (ic / hsn) > ic_max: ic_max = ic / hsn
                    if ia is not None and ib is not None and ic is not None and (ia + ib + ic) > 0:
                        sum_ia += ia; sum_ib += ib; sum_ic += ic; cnt_i += 1
                        valid_i3 += 1
                        io_val, pct = _calc_i0_3ph(ia, ib, ic)
                        if pct > 15.0:
                            over15 += 1
                        if max(ia, ib, ic) >= real_thresh_i:
                            io_real_cnt += 1
                            if pct > 15.0:
                                io_over15_real += 1
                            if pct > io_sim_max:
                                io_sim_max = pct
                                sim_io_val_max = io_val
                                time_io_max = ts
                                ia_at_iomax, ib_at_iomax, ic_at_iomax = round(ia, 2), round(ib, 2), round(ic, 2)

                    pa = _f(r.get("ACTIVE_POWER_PHASE_A")) or 0.0
                    pb = _f(r.get("ACTIVE_POWER_PHASE_B")) or 0.0
                    pc = _f(r.get("ACTIVE_POWER_PHASE_C")) or 0.0
                    tot_p = pa + pb + pc
                    if tot_p > p_max:
                        p_max = tot_p
                    sum_p_samples += tot_p * hsn
                    cnt_p_samples += 1

                    ca, cb, cc = _f(r.get("COSPHI_PHASE_A")), _f(r.get("COSPHI_PHASE_B")), _f(r.get("COSPHI_PHASE_C"))
                    tot_s = sum(pv / cv for pv, cv in ((pa, ca), (pb, cb), (pc, cc)) if cv and abs(cv) > 0.01)
                    s_h = tot_s * hsn
                    if s_h == 0.0 and max(ia or 0, ib or 0, ic or 0) >= 3.0:
                        nz_v = [v for v in (va, vb, vc) if v and v > 50.0]
                        if nz_v:
                            v_ref = sum(nz_v) / len(nz_v)
                            s_h = (
                                (va if (va and va > 50) else v_ref) * (ia or 0)
                                + (vb if (vb and vb > 50) else v_ref) * (ib or 0)
                                + (vc if (vc and vc > 50) else v_ref) * (ic or 0)
                            ) / 1000.0
                            tot_s = s_h / max(1.0, hsn)
                    if sdm and s_h > sdm * 4.0 and s_h > 1000.0:
                        sensor_faults += 1
                        continue

                    if s_h > hourly_s[dt.hour]:
                        hourly_s[dt.hour] = round(s_h, 2)
                    if sdm and sdm > 0:
                        if s_h >= sdm: overload_smp += 1
                        if s_h >= sdm * 0.8: full_smp += 1
                    if tot_s > s_max_raw:
                        s_max_raw = tot_s; time_s = ts

                    qg_v = _f(r.get("VC") or r.get("C1") or r.get("QGIAO"))
                    qn_v = _f(r.get("EX_VC") or r.get("C2") or r.get("QNHAN"))
                    if qg_v is not None or qn_v is not None:
                        q_pts.append((dt, qg_v or 0.0, qn_v or 0.0))

                for dt, r in day_items:
                    ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                    if not time_u and max(va_max, vb_max, vc_max) > 0:
                        if any(v and abs(v - max(va_max, vb_max, vc_max)) < 0.01 for v in (_f(r.get("VOL_PHASE_A")), _f(r.get("VOL_PHASE_B")), _f(r.get("VOL_PHASE_C")))):
                            time_u = ts
                    if not time_i and max(ia_max, ib_max, ic_max) > 0:
                        if any(v and abs(v - max(ia_max, ib_max, ic_max)) < 0.01 for v in (_f(r.get("CUR_PHASE_A")), _f(r.get("CUR_PHASE_B")), _f(r.get("CUR_PHASE_C")))):
                            time_i = ts

                ia_h, ib_h, ic_h = round(ia_max * hsn, 2), round(ib_max * hsn, 2), round(ic_max * hsn, 2)
                io_max, io_pct = _calc_i0_3ph(ia_h, ib_h, ic_h)
                qg_day = qn_day = 0.0
                q_cap = max(1500.0, float(sdm or 250.0) * 24.0 * 1.25)
                if len(q_pts) >= 2:
                    dt_h = (q_pts[-1][0] - q_pts[0][0]).total_seconds() / 3600.0
                    if dt_h >= 2.0:
                        raw_qg = round(max(0.0, (q_pts[-1][1] - q_pts[0][1]) / dt_h) * hsn * 24.0, 2)
                        raw_qn = round(max(0.0, (q_pts[-1][2] - q_pts[0][2]) / dt_h) * hsn * 24.0, 2)
                        if raw_qg <= q_cap:
                            qg_day = raw_qg
                        else:
                            sensor_faults += 1
                        if raw_qn <= q_cap:
                            qn_day = raw_qn
                        else:
                            sensor_faults += 1

                p_kwh_day = round((sum_p_samples / max(1, cnt_p_samples)) * 24.0, 2) if cnt_p_samples else 0.0
                comp_pct = min(100.0, round((len(day_items) / 4.0) * 100.0, 1)) if day_items else 0.0

                cur.execute(
                    """
                    INSERT OR REPLACE INTO tba_daily_stats (
                        stat_date, he_thong, ma_diem_do,
                        va_max, vb_max, vc_max, va_min, vb_min, vc_min, time_u_max,
                        ia_max, ib_max, ic_max, sum_ia, sum_ib, sum_ic, cnt_i, time_i_max,
                        p_max, s_max, time_s_max,
                        io_max, io_pct_at_max, valid_i3_cnt, over15_cnt,
                        overload_samples, full_load_samples, overvolt_samples, total_samples,
                        p_giao, p_nhan, q_giao, q_nhan, hourly_s_json,
                        undervolt_samples, severe_overvolt_samples, p_kwh_est,
                        io_real_cnt, io_over15_real, io_pct_sim_max, sensor_fault_cnt,
                        completeness_pct, simultaneous_io_max, simultaneous_io_pct_max, time_io_max,
                        ia_at_iomax, ib_at_iomax, ic_at_iomax
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        d, "RF", code,
                        round(va_max, 2), round(vb_max, 2), round(vc_max, 2),
                        round(va_min, 2), round(vb_min, 2), round(vc_min, 2), time_u,
                        ia_h, ib_h, ic_h, round(sum_ia, 2), round(sum_ib, 2), round(sum_ic, 2), cnt_i, time_i,
                        round(p_max * hsn, 2), round(s_max_raw * hsn, 2), time_s,
                        io_max, io_pct, valid_i3, over15,
                        overload_smp, full_smp, overvolt_smp, len(day_items),
                        0.0, 0.0, qg_day, qn_day, json.dumps(hourly_s),
                        underv_smp, sev_ov_smp, p_kwh_day,
                        io_real_cnt, io_over15_real, round(io_sim_max, 2), sensor_faults,
                        comp_pct, round(sim_io_val_max, 2), round(io_sim_max, 2), time_io_max,
                        ia_at_iomax, ib_at_iomax, ic_at_iomax,
                    ),
                )
                daily_rows_saved += 1

        # 4. Populate feeder_daily_stats with ĐMT 478_TAN solar compensation per day
        all_a30_days = sorted({d for _, d in a30_daily.keys()})
        feeder_rows_saved = 0
        for d in all_a30_days:
            dmt_pn = sum(a30_daily.get((c, d), [0, 0, 0, 0, 0])[1] for c in DMT_478_TAN_CODES)
            for entry in xt_list:
                code = entry["ma_diem_do"]
                vals = a30_daily.get((code, d))
                if not vals:
                    continue
                pg, pn, qg, qn, _ = vals
                if code == "CT0802008":
                    pg = round(max(0.0, pg + dmt_pn - pn), 2)
                cur.execute(
                    """
                    INSERT OR REPLACE INTO feeder_daily_stats (stat_date, xt, ma_diem_do, p_giao, p_nhan, q_giao, q_nhan)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (d, entry["xt"], code, round(pg, 2), round(pn, 2), round(qg, 2), round(qn, 2)),
                )
                feeder_rows_saved += 1

        conn.commit()
        invalidate_warehouse_cache()
        return {"daily_rows": daily_rows_saved, "feeder_daily_rows": feeder_rows_saved, "bronze": bronze_stats}
    except Exception:
        conn.rollback()
        raise
    finally:
        from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()


def recompute_gold_from_bronze(start_date: str, end_date: str) -> Dict[str, Any]:
    """Recompute Silver/Gold daily tables completely offline from saved Bronze Parquet files."""
    dspm_op = read_bronze_range("tsvh_dspm", start_date, end_date)
    dspm_a30 = read_bronze_range("a30_dspm", start_date, end_date)
    spider_tsvh = read_bronze_range("tsvh_rf", start_date, end_date)
    if not dspm_op and not dspm_a30 and not spider_tsvh:
        return {"recomputed": False, "daily_rows": 0, "feeder_daily_rows": 0, "message": "Chưa có dữ liệu Bronze Parquet trong khoảng ngày này."}

    conn = get_conn()
    d_row = conn.execute("SELECT data_json FROM evn_catalog_cache WHERE app_name='DSPM'").fetchone()
    s_row = conn.execute("SELECT data_json FROM evn_catalog_cache WHERE app_name='RF_DAUNGUON'").fetchone()
    from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()
    dspm_cat = json.loads(d_row["data_json"]) if d_row else []
    spider_cat = json.loads(s_row["data_json"]) if s_row else []

    res = ingest_daily_warehouse(dspm_cat, spider_cat, dspm_op, dspm_a30, spider_tsvh, save_bronze=False)
    return {"recomputed": True, **res}


def get_warehouse_coverage() -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute(
        "SELECT MIN(stat_date) as min_d, MAX(stat_date) as max_d, COUNT(DISTINCT stat_date) as days, COUNT(*) as total_rows FROM tba_daily_stats"
    ).fetchone()
    from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()
    return dict(row) if row else {"min_d": None, "max_d": None, "days": 0, "total_rows": 0}


from collections import OrderedDict

_WH_MEM_CACHE: "OrderedDict[Tuple[Any, ...], Any]" = OrderedDict()
_WH_CACHE_MAX = 32


def _cache_set(key: Tuple[Any, ...], val: Any) -> Any:
    _WH_MEM_CACHE[key] = val
    _WH_MEM_CACHE.move_to_end(key)
    while len(_WH_MEM_CACHE) > _WH_CACHE_MAX:
        _WH_MEM_CACHE.popitem(last=False)
    return val


def invalidate_warehouse_cache() -> None:
    """Clear in-memory analytics cache after sync, master edit, or CSPK action update."""
    _WH_MEM_CACHE.clear()


def _summarize_dspm_day_cspk(rows_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute compact daily CSPK/hardware-fault counters from 30-min DSPM rows for Silver storage."""
    ns = ss = ps = 0.0
    nc = sc = pc = 0
    rev_hrs: set[int] = set()
    pa = ov = ht = fa = fb = fc = 0
    rp_n = 0
    rp_s = rp_s2 = 0.0
    ap_min: Optional[float] = None
    ap_max: Optional[float] = None
    prev_sign = 0

    for r in rows_list:
        ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
        if len(ts) < 13 or not ts[11:13].isdigit():
            continue
        hr = int(ts[11:13])
        ra, rb, rc = _f(r.get("RP_A")), _f(r.get("RP_B")), _f(r.get("RP_C"))
        rp_t = _f(r.get("RP_T"))
        if rp_t is None and (ra is not None or rb is not None or rc is not None):
            rp_t = (ra or 0.0) + (rb or 0.0) + (rc or 0.0)
        ap_t = _f(r.get("AP_T"))
        v_hi = max([v for v in (_f(r.get("V_AD")), _f(r.get("V_BD")), _f(r.get("V_CD"))) if v and v < 700] or [0.0])

        if rp_t is not None:
            rp_n += 1
            rp_s += rp_t
            rp_s2 += rp_t * rp_t
            if rp_t < -2.0:
                rev_hrs.add(hr)
                if v_hi > 418.0:
                    ov += 1
            sign = 1 if rp_t > 5.0 else (-1 if rp_t < -5.0 else 0)
            if sign != 0 and prev_sign != 0 and sign != prev_sign:
                ht += 1
            if sign != 0:
                prev_sign = sign
            if hr in (0, 1, 2, 3, 4, 5, 22, 23):
                ns += rp_t; nc += 1
            elif hr in (9, 10, 11, 12, 13, 14):
                ss += rp_t; sc += 1
            elif hr in (17, 18, 19, 20, 21):
                ps += rp_t; pc += 1

        if ap_t is not None:
            ap_min = ap_t if ap_min is None or ap_t < ap_min else ap_min
            ap_max = ap_t if ap_max is None or ap_t > ap_max else ap_max

        if ra is not None and rb is not None and rc is not None:
            if ra > 3.0 and rb < -1.5 and rc < -1.5:
                fa += 1
            elif rb > 3.0 and ra < -1.5 and rc < -1.5:
                fb += 1
            elif rc > 3.0 and ra < -1.5 and rb < -1.5:
                fc += 1

        pfs = [_f(r.get("PF_A")), _f(r.get("PF_B")), _f(r.get("PF_C"))]
        if (ap_t or 0.0) >= 10.0 and all(p is not None for p in pfs):
            neg = sum(1 for p in pfs if p < -0.1)
            pos = sum(1 for p in pfs if p > 0.7)
            if neg >= 1 and pos >= 1:
                pa += 1

    return {
        "ns": round(ns, 2), "nc": nc, "ss": round(ss, 2), "sc": sc, "ps": round(ps, 2), "pc": pc,
        "rh": sorted(rev_hrs), "pa": pa, "ov": ov, "ht": ht, "fa": fa, "fb": fb, "fc": fc,
        "rpn": rp_n, "rps": round(rp_s, 2), "rps2": round(rp_s2, 2),
        "apmin": round(ap_min, 2) if ap_min is not None else None,
        "apmax": round(ap_max, 2) if ap_max is not None else None,
    }


def _ensure_cspk_silver_backfilled(start_date: str, end_date: str, conn: Any) -> bool:
    """One-time backfill of cspk_bronze_json for historical DSPM Silver rows missing it."""
    missing = conn.execute(
        """
        SELECT stat_date, ma_diem_do FROM tba_daily_stats
        WHERE he_thong='DSPM' AND stat_date>=? AND stat_date<=?
          AND (cspk_bronze_json IS NULL OR cspk_bronze_json='')
        """,
        (start_date, end_date),
    ).fetchall()
    if not missing:
        return False
    dates = [r[0] for r in missing]
    codes = list({r[1] for r in missing})
    dspm_by_code = read_bronze_range("tsvh_dspm", min(dates), max(dates), codes=codes)
    updates = []
    seen_pairs: set[Tuple[str, str]] = set()
    for code, rows_list in dspm_by_code.items():
        by_day: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows_list:
            ts = str(row.get("NGAYGIO") or row.get("TIME") or "")
            if len(ts) >= 10:
                by_day.setdefault(ts[:10], []).append(row)
        for d, d_rows in by_day.items():
            seen_pairs.add((d, code))
            updates.append((json.dumps(_summarize_dspm_day_cspk(d_rows)), d, code))
    for d, code in missing:
        if (d, code) not in seen_pairs:
            updates.append(("{}", d, code))
    if updates:
        conn.executemany(
            "UPDATE tba_daily_stats SET cspk_bronze_json=? WHERE stat_date=? AND he_thong='DSPM' AND ma_diem_do=?",
            updates,
        )
        conn.commit()
    return bool(updates)


def _warehouse_cache_sig(conn: Any = None) -> Tuple[Any, ...]:
    """Compute lightweight cache signature from Bronze mtimes and SQLite row state."""
    close_conn = False
    if conn is None:
        conn = get_conn()
        close_conn = True
    try:
        t_cnt = conn.execute("SELECT COUNT(*), MAX(stat_date) FROM tba_daily_stats").fetchone()
        m_cnt = conn.execute("SELECT COUNT(*) FROM master_tba").fetchone()
        a_max = conn.execute("SELECT COUNT(*), MAX(updated_at) FROM cspk_tba_actions").fetchone()
        return (
            t_cnt[0] if t_cnt else 0,
            t_cnt[1] if t_cnt else "",
            m_cnt[0] if m_cnt else 0,
            a_max[0] if a_max else 0,
            a_max[1] if a_max else "",
        )
    finally:
        if close_conn:
            from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()


def _aggregate_tba_q_from_silver(daily_rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Aggregate per-substation CSPK regimes & hardware fault indicators directly from Silver cspk_bronze_json."""
    acc: Dict[str, Dict[str, Any]] = {}
    for row in daily_rows:
        if row.get("he_thong") != "DSPM":
            continue
        raw_j = row.get("cspk_bronze_json") or ""
        if not raw_j:
            continue
        try:
            d = json.loads(raw_j)
        except Exception:
            continue
        code = row["ma_diem_do"]
        st = acc.setdefault(code, {
            "ns": 0.0, "nc": 0, "ss": 0.0, "sc": 0, "ps": 0.0, "pc": 0,
            "rh": set(), "pa": 0, "ov": 0, "ht": 0, "fa": 0, "fb": 0, "fc": 0,
            "rpn": 0, "rps": 0.0, "rps2": 0.0, "apmin": None, "apmax": None, "days": 0,
        })
        st["days"] += 1
        st["ns"] += d.get("ns") or 0.0; st["nc"] += d.get("nc") or 0
        st["ss"] += d.get("ss") or 0.0; st["sc"] += d.get("sc") or 0
        st["ps"] += d.get("ps") or 0.0; st["pc"] += d.get("pc") or 0
        st["rh"].update(d.get("rh") or [])
        st["pa"] += d.get("pa") or 0
        st["ov"] += d.get("ov") or 0
        st["ht"] += d.get("ht") or 0
        st["fa"] += d.get("fa") or 0; st["fb"] += d.get("fb") or 0; st["fc"] += d.get("fc") or 0
        st["rpn"] += d.get("rpn") or 0
        st["rps"] += d.get("rps") or 0.0
        st["rps2"] += d.get("rps2") or 0.0
        amn, amx = d.get("apmin"), d.get("apmax")
        if amn is not None and (st["apmin"] is None or amn < st["apmin"]):
            st["apmin"] = amn
        if amx is not None and (st["apmax"] is None or amx > st["apmax"]):
            st["apmax"] = amx

    out: Dict[str, Dict[str, Any]] = {}
    for code, st in acc.items():
        nq = round(st["ns"] / st["nc"], 1) if st["nc"] else None
        sq = round(st["ss"] / st["sc"], 1) if st["sc"] else None
        pq = round(st["ps"] / st["pc"], 1) if st["pc"] else None
        ph_map = {"A": st["fa"], "B": st["fb"], "C": st["fc"]}
        best_ph, best_cnt = max(ph_map.items(), key=lambda kv: kv[1])
        cap_phase_fault = f"Nghi đứt chì tụ Pha {best_ph}" if best_cnt >= 4 else ""
        stuck_contactor = False
        rpn = st["rpn"]
        if len(st["rh"]) >= 20 and rpn >= 20 and st["apmin"] is not None and st["apmax"] is not None:
            mean_rp = st["rps"] / rpn
            var_rp = max(0.0, (st["rps2"] / rpn) - (mean_rp * mean_rp))
            if mean_rp <= -5.0 and math.sqrt(var_rp) <= 3.0 and (st["apmax"] - st["apmin"]) >= 15.0:
                stuck_contactor = True
        cap_hunting = (st["ht"] / max(1, st["days"])) >= 6.0
        out[code] = {
            "night_q_kvar": nq, "solar_q_kvar": sq, "peak_q_kvar": pq,
            "rev_hours": len(st["rh"]), "pf_asym": st["pa"] >= 3,
            "cap_phase_fault": cap_phase_fault,
            "cap_overvolt_hours": round(st["ov"] * 0.5, 1),
            "stuck_contactor": stuck_contactor,
            "cap_hunting": cap_hunting,
        }
    return out


def query_period_analytics(
    start_date: str,
    end_date: str,
    he_thong: Optional[str] = None,
    xt: Optional[str] = None,
    tai_san: Optional[str] = None,
    search: Optional[str] = None,
    view_mode: str = "active",
) -> Dict[str, Any]:
    """
    Engineering-grade multi-period aggregation (1D/1W/1M/1Q/1Y) with historical outlier protection,
    simultaneous/average real-load Io%, 4-tier voltage (including undervoltage), %Q/P RF CSPK,
    Action Queue categorization, and recalibrated Health Score.
    """
    ck = ("analytics", start_date, end_date, he_thong, xt, tai_san, search, view_mode, _warehouse_cache_sig())
    if ck in _WH_MEM_CACHE:
        _WH_MEM_CACHE.move_to_end(ck)
        return _WH_MEM_CACHE[ck]
    tba_map, idm_map, bu_set, _ = _load_master_lookups()
    hist_map = load_asset_history_map()
    conn = get_conn()
    _ensure_cspk_silver_backfilled(start_date, end_date, conn)
    sql = "SELECT * FROM tba_daily_stats WHERE stat_date >= ? AND stat_date <= ?"
    params: List[Any] = [start_date, end_date]
    if he_thong:
        sql += " AND he_thong = ?"
        params.append(he_thong)
    sql += " ORDER BY stat_date ASC"
    daily_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    tba_q_prof = _aggregate_tba_q_from_silver(daily_rows)
    evn_phase_map: Dict[str, str] = {}
    evn_name_map: Dict[str, str] = {}
    evn_addr_map: Dict[str, str] = {}
    for _, dj in conn.execute("SELECT app_name, data_json FROM evn_catalog_cache").fetchall():
        for cat_item in json.loads(dj or "[]"):
            m_code = str(cat_item.get("MaDiemDo") or "").strip()
            if not m_code:
                continue
            ten_dd = unicodedata.normalize("NFC", " ".join(str(cat_item.get("TenDiemDo") or "").split()))
            if ten_dd and m_code not in evn_name_map:
                evn_name_map[m_code] = ten_dd
            addr_dd = str(cat_item.get("DiaChi") or "").strip()
            if addr_dd and m_code not in evn_addr_map:
                evn_addr_map[m_code] = addr_dd
            sp = cat_item.get("Rfspider_SoPhase")
            lct = str(cat_item.get("LoaiCto") or "").upper()
            if sp == 1 or lct.startswith("DT01"):
                evn_phase_map[m_code] = "1 pha"
            elif sp == 3 or lct.startswith(("DT03", "DTS", "ELSTER", "LANDIS")):
                evn_phase_map[m_code] = "3 pha"
    cspk_actions_map: Dict[str, Dict[str, Any]] = {}
    try:
        for ar in conn.execute("SELECT * FROM cspk_tba_actions").fetchall():
            cspk_actions_map[ar["ma_diem_do"]] = dict(ar)
    except Exception:
        pass
    from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()

    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in daily_rows:
        grouped.setdefault((r["he_thong"], r["ma_diem_do"]), []).append(r)

    items: List[Dict[str, Any]] = []
    q_filter = (search or "").strip().lower()

    for (sys_name, code), d_rows in grouped.items():
        master = resolve_asset_on_date(code, end_date, tba_map, hist_map)
        ten_dstb = master.get("ten_tba") or tba_map.get(code, {}).get("ten_tba") or code
        tba_xt = master.get("ma_phu") or ""
        m_xt = master.get("xt") or (tba_xt.replace(" ", "/") if ("TAN" in tba_xt or "AMY" in tba_xt) else "")
        m_ts = master.get("tai_san") or ("Đầu nguồn" if code.startswith(("CT08", "PC08AA")) else "Khác")
        sdm = master.get("sdm")

        master_row = tba_map.get(code) or {}
        vflags = {f.strip() for f in (master_row.get("verified_flags") or "").split(",") if f.strip()}
        evn_ten = evn_name_map.get(code, "")
        cur_ten = unicodedata.normalize("NFC", " ".join((ten_dstb or "").split()))
        master_warns: List[str] = []
        if not master_row or master_row.get("status") == "auto_new":
            master_warns.append("Mới Doxa2")
        if (not m_xt or not sdm) and m_ts != "Đầu nguồn":
            master_warns.append("Thiếu XT/Sđm")
        if (evn_name_map and code not in evn_name_map) or master_row.get("status") == "inactive_on_evn":
            master_warns.append("Ngừng Doxa2")
        if "name_ok" not in vflags and evn_ten and cur_ten and cur_ten.lower() not in evn_ten.lower():
            master_warns.append("Khác tên Doxa2")

        if xt and m_xt != xt:
            continue
        if tai_san and m_ts != tai_san:
            continue
        if q_filter and q_filter not in f"{code} {ten_dstb} {tba_xt} {m_xt}".lower():
            continue

        days_total = len(d_rows)
        # Filter extreme legacy register spikes per day against station's median
        med_i = _median_pos([max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0) for r in d_rows])
        idm_3 = idm_map.get(("3 pha", float(sdm))) if sdm else None
        i_cap = max(3000.0, (idm_3 * 6.0) if idm_3 else 3000.0, (med_i * 15.0) if med_i > 1 else 3000.0)

        sensor_fault_days = sum(1 for r in d_rows if (r.get("sensor_fault_cnt") or 0) > 0)
        clean_i_rows = []
        for r in d_rows:
            day_imax = max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0)
            if day_imax > i_cap:
                sensor_fault_days += 1
            else:
                clean_i_rows.append(r)

        if not clean_i_rows:
            clean_i_rows = d_rows

        # Voltage clean aggregation (ignoring legacy >700V LV spikes)
        def _v_clean(v: Optional[float]) -> float:
            if not v or (m_ts != "Đầu nguồn" and v > 700.0):
                return 0.0
            return float(v)

        va_max = max(_v_clean(r["va_max"]) for r in d_rows)
        vb_max = max(_v_clean(r["vb_max"]) for r in d_rows)
        vc_max = max(_v_clean(r["vc_max"]) for r in d_rows)
        u_peak_row = max(d_rows, key=lambda r: max(_v_clean(r["va_max"]), _v_clean(r["vb_max"]), _v_clean(r["vc_max"])))
        time_u_max = u_peak_row.get("time_u_max") or u_peak_row["stat_date"]

        nz_va = [r["va_min"] for r in d_rows if 50 < (r.get("va_min") or 0) <= (60000 if m_ts == "Đầu nguồn" else 700)]
        nz_vb = [r["vb_min"] for r in d_rows if 50 < (r.get("vb_min") or 0) <= (60000 if m_ts == "Đầu nguồn" else 700)]
        nz_vc = [r["vc_min"] for r in d_rows if 50 < (r.get("vc_min") or 0) <= (60000 if m_ts == "Đầu nguồn" else 700)]
        va_min = min(nz_va) if nz_va else 0.0
        vb_min = min(nz_vb) if nz_vb else 0.0
        vc_min = min(nz_vc) if nz_vc else 0.0
        u_max_all = max(va_max, vb_max, vc_max)
        nz_mins = [v for v in (va_min, vb_min, vc_min) if v > 50]
        u_min_raw = min(nz_mins) if nz_mins else 0.0
        outage_lo = 260.0 if sys_name == "DSPM" else 150.0
        op_mins = [v for v in nz_mins if m_ts == "Đầu nguồn" or v >= outage_lo]
        u_min_all = min(op_mins) if op_mins else u_min_raw
        has_outage_dip = bool(m_ts != "Đầu nguồn" and u_min_raw > 50 and u_min_raw < outage_lo)
        delta_u = round(max(0.0, u_max_all - u_min_all), 1) if (u_max_all > 0 and u_min_all > 0) else 0.0

        def _day_p_s(r: Dict[str, Any]) -> Tuple[float, float]:
            p_raw = float(r.get("p_max") or 0.0)
            s_raw = float(r.get("s_max") or 0.0)
            if s_raw > 0:
                return p_raw, s_raw
            va_d = _v_clean(r.get("va_max"))
            vb_d = _v_clean(r.get("vb_max"))
            vc_d = _v_clean(r.get("vc_max"))
            day_i_max = max(r.get("ia_max") or 0, r.get("ib_max") or 0, r.get("ic_max") or 0)
            nz_v = [v for v in (va_d, vb_d, vc_d) if v > 50.0]
            if day_i_max > i_cap or day_i_max < 3.0 or not nz_v:
                return p_raw, s_raw
            v_ref = sum(nz_v) / len(nz_v)
            ia_d = float(r.get("ia_max") or 0.0)
            ib_d = float(r.get("ib_max") or 0.0)
            ic_d = float(r.get("ic_max") or 0.0)
            if sys_name == "RF" or max(nz_v) <= 290.0:
                s_est = round((
                    (va_d if va_d > 50 else v_ref) * ia_d
                    + (vb_d if vb_d > 50 else v_ref) * ib_d
                    + (vc_d if vc_d > 50 else v_ref) * ic_d
                ) / 1000.0, 2)
            else:
                s_est = round((v_ref * (ia_d + ib_d + ic_d) / math.sqrt(3.0)) / 1000.0, 2)
            p_est = p_raw if p_raw > 0 else round(s_est * 0.9, 2)
            return p_est, s_est

        # Independent 30-day peak per winding phase for thermal overload monitoring + peak day for balanced avg
        ia_peak_row = max(clean_i_rows, key=lambda r: (r["ia_max"] or 0))
        ib_peak_row = max(clean_i_rows, key=lambda r: (r["ib_max"] or 0))
        ic_peak_row = max(clean_i_rows, key=lambda r: (r["ic_max"] or 0))
        i_peak_row = max(clean_i_rows, key=lambda r: max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0))
        ia_max = round(ia_peak_row["ia_max"] or 0, 2)
        ib_max = round(ib_peak_row["ib_max"] or 0, 2)
        ic_max = round(ic_peak_row["ic_max"] or 0, 2)
        day_ia_max = ia_peak_row["stat_date"]
        day_ib_max = ib_peak_row["stat_date"]
        day_ic_max = ic_peak_row["stat_date"]
        time_i_max = i_peak_row.get("time_i_max") or i_peak_row["stat_date"]

        ps_by_day = [(_day_p_s(r), r) for r in d_rows]
        p_max = max((ps[0] for ps, _ in ps_by_day), default=0.0)
        s_peak_ps, s_peak_row = max(ps_by_day, key=lambda x: x[0][1])
        p_at_smax = round(s_peak_ps[0], 2)
        s_max = round(s_peak_ps[1], 2)
        time_s_max = s_peak_row.get("time_s_max") or s_peak_row["stat_date"]

        q_raw_peak = s_peak_row.get("q_at_pmax")
        if q_raw_peak is not None and abs(float(q_raw_peak)) > 0:
            q_at_smax = round(float(q_raw_peak), 2)
        elif s_max > p_at_smax > 0:
            q_at_smax = round(math.sqrt(max(0.0, s_max * s_max - p_at_smax * p_at_smax)), 2)
        else:
            q_at_smax = 0.0
        cosphi_peak = min(1.0, round(p_at_smax / s_max, 2)) if (s_max > 0 and p_at_smax > 0) else None

        s_vals = [ps[1] for ps, _ in ps_by_day if ps[1] > 0]
        s_avg_peak = round(sum(s_vals) / len(s_vals), 2) if s_vals else 0.0
        load_factor_pct = round((s_avg_peak / s_max) * 100.0, 1) if s_max > 0 else 0.0

        trend_pct: Optional[float] = None
        if len(s_vals) >= 4:
            mid = len(s_vals) // 2
            h1 = sum(s_vals[:mid]) / mid
            h2 = sum(s_vals[mid:]) / (len(s_vals) - mid)
            if h1 > 0:
                trend_pct = round(((h2 - h1) / h1) * 100.0, 1)

        hr_sum = [0.0] * 24
        hr_cnt = [0] * 24
        hr_full_days = [0] * 24
        hr_over_days = [0] * 24
        for r in d_rows:
            if r.get("hourly_s_json"):
                arr = json.loads(r["hourly_s_json"])
                for h_i, hv in enumerate(arr[:24]):
                    if hv > 0:
                        hr_sum[h_i] += hv
                        hr_cnt[h_i] += 1
                        if sdm and sdm > 0:
                            if hv >= sdm * 0.8:
                                hr_full_days[h_i] += 1
                            if hv >= sdm:
                                hr_over_days[h_i] += 1
        hr_avg = [round(hr_sum[i] / hr_cnt[i], 2) if hr_cnt[i] else 0.0 for i in range(24)]
        peak_hour = max(range(24), key=lambda h: hr_avg[h]) if any(hr_avg) else None
        if peak_hour is None and time_s_max:
            ts_dt = _parse_ts(time_s_max)
            if ts_dt is not None:
                peak_hour = ts_dt.hour
        peak_repeat_hour = max(range(24), key=lambda h: (hr_full_days[h], hr_avg[h])) if any(hr_full_days) else None
        peak_repeat_days = hr_full_days[peak_repeat_hour] if peak_repeat_hour is not None else 0
        ref_hr = peak_repeat_hour if peak_repeat_hour is not None else peak_hour
        if ref_hr is None:
            peak_band = ""
        elif ref_hr in (9, 10, 11):
            peak_band = "Cao điểm sáng (09h–12h)"
        elif ref_hr in (17, 18, 19, 20):
            peak_band = "Cao điểm tối (17h–21h)"
        elif ref_hr >= 22 or ref_hr <= 4:
            peak_band = "Thấp điểm đêm (22h–05h)"
        else:
            peak_band = "Giờ bình thường"

        if code in evn_phase_map:
            loai_mba = evn_phase_map[code]
        elif sys_name == "RF" and sum(1 for v in (va_max, vb_max, vc_max) if v > 50.0) == 1:
            loai_mba = "1 pha"
        else:
            loai_mba = "3 pha"
        idm = idm_map.get((loai_mba, float(sdm))) if sdm else None
        if not idm and sdm and float(sdm) > 0:
            idm = round(float(sdm) * 1000.0 / (230.0 if loai_mba == "1 pha" else (math.sqrt(3.0) * 400.0)), 2)
        i_max_3 = max(ia_max, ib_max, ic_max)
        i_min_3 = min(ia_max, ib_max, ic_max)
        i_pct = round((i_max_3 / idm) * 100.0, 1) if (idm and idm > 0) else None
        if loai_mba == "1 pha":
            i_max_phase = "1 Pha"
            i_avg_3 = i_max_3
        else:
            if ia_max >= ib_max and ia_max >= ic_max:
                i_max_phase = "Pha A"
            elif ib_max >= ic_max:
                i_max_phase = "Pha B"
            else:
                i_max_phase = "Pha C"
            i_avg_3 = round(((i_peak_row["ia_max"] or 0) + (i_peak_row["ib_max"] or 0) + (i_peak_row["ic_max"] or 0)) / 3.0, 2)
        i_avg_pct = round((i_avg_3 / idm) * 100.0, 1) if (idm and idm > 0) else None
        real_load_unb = i_max_3 >= max(10.0, (idm * 0.05) if idm else 10.0)

        # True period-average 3-phase currents vs peak-day simultaneous 3-phase currents
        tot_cnt_i = sum((r["cnt_i"] or 0) for r in clean_i_rows)
        if tot_cnt_i > 0 and loai_mba == "3 pha":
            avg_ia = round(sum((r["sum_ia"] or 0) for r in clean_i_rows) / tot_cnt_i, 2)
            avg_ib = round(sum((r["sum_ib"] or 0) for r in clean_i_rows) / tot_cnt_i, 2)
            avg_ic = round(sum((r["sum_ic"] or 0) for r in clean_i_rows) / tot_cnt_i, 2)
            io_avg, io_pct_avg = _calc_i0_3ph(avg_ia, avg_ib, avg_ic)
        else:
            avg_ia = avg_ib = avg_ic = 0.0
            io_avg, io_pct_avg = 0.0, 0.0

        # Simultaneous peak Io and Io% from same-timestamp 3-phase readings (fallback to cross-phase peak)
        sim_best_row = max(clean_i_rows, key=lambda r: (r.get("simultaneous_io_pct_max") or r.get("io_pct_sim_max") or 0.0))
        sim_io_pct = round(float(sim_best_row.get("simultaneous_io_pct_max") or sim_best_row.get("io_pct_sim_max") or 0.0), 2)
        sim_io_val = round(float(sim_best_row.get("simultaneous_io_max") or 0.0), 2)
        ia_sim = round(float(sim_best_row.get("ia_at_iomax") or 0.0), 2)
        ib_sim = round(float(sim_best_row.get("ib_at_iomax") or 0.0), 2)
        ic_sim = round(float(sim_best_row.get("ic_at_iomax") or 0.0), 2)
        if max(ia_sim, ib_sim, ic_sim) <= 0:
            ia_sim = round(float(sim_best_row.get("ia_max") or 0.0), 2)
            ib_sim = round(float(sim_best_row.get("ib_max") or 0.0), 2)
            ic_sim = round(float(sim_best_row.get("ic_max") or 0.0), 2)
        i_avg_unb = max(ia_sim, ib_sim, ic_sim) if loai_mba == "1 pha" else round((ia_sim + ib_sim + ic_sim) / 3.0, 2)
        if loai_mba == "1 pha":
            io_max, io_pct = 0.0, 0.0
        elif sim_io_pct > 0:
            io_pct = sim_io_pct
            io_max = sim_io_val if sim_io_val > 0 else _calc_i0_3ph(ia_max, ib_max, ic_max)[0]
        else:
            io_max, io_pct = _calc_i0_3ph(ia_max, ib_max, ic_max)

        phase_loss_days = sum(
            1 for r in clean_i_rows
            if loai_mba == "3 pha"
            and max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0) >= 15.0
            and min(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0) < max(1.5, max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0) * 0.03)
        )
        suspected_phase_loss = bool(
            loai_mba == "3 pha"
            and real_load_unb
            and (i_min_3 < max(1.5, i_max_3 * 0.03) or phase_loss_days > 0)
        )

        # Time ratio >15% preferring loaded intervals when recorded
        sum_real_i = sum((r.get("io_real_cnt") or 0) for r in clean_i_rows)
        sum_real_o15 = sum((r.get("io_over15_real") or 0) for r in clean_i_rows)
        if loai_mba == "1 pha":
            ty_le_io_15 = 0.0
        elif sum_real_i > 0:
            ty_le_io_15 = round((sum_real_o15 / sum_real_i) * 100.0, 2)
        else:
            sum_valid = sum((r["valid_i3_cnt"] or 0) for r in clean_i_rows)
            sum_over15 = sum((r["over15_cnt"] or 0) for r in clean_i_rows)
            ty_le_io_15 = round((sum_over15 / sum_valid) * 100.0, 2) if sum_valid > 0 else 0.0

        if loai_mba == "1 pha":
            dg_mcb = "MBA 1 pha"
        elif not real_load_unb:
            dg_mcb = "Không tải / Rỗng"
        elif suspected_phase_loss:
            dg_mcb = "Nghi mất pha / Hỏng TI"
        else:
            dg_mcb = _classify_mcb(io_pct)

        load_reduction_pct = round(max(0.0, i_pct - i_avg_pct), 1) if (loai_mba == "3 pha" and i_pct is not None and i_avg_pct is not None) else 0.0
        if loai_mba == "1 pha" or not real_load_unb:
            unb_pattern = ""
            unb_priority_score = 0.0
        else:
            if io_pct_avg > 30.0 and ty_le_io_15 >= 50.0:
                unb_pattern = "Lệch kinh niên 24/7"
            elif io_pct > 30.0:
                unb_pattern = "Lệch giờ cao điểm"
            else:
                unb_pattern = "Nhẹ / Ổn định"
            tier_bonus = 1000.0 if (i_pct is not None and i_pct >= 100.0) else (400.0 if (i_pct is not None and i_pct >= 85.0) else 0.0)
            unb_priority_score = round(tier_bonus + io_max * (1.0 + (i_pct or 0.0) / 100.0), 2)

        days_overload = sum(1 for ps, _ in ps_by_day if sdm and ps[1] >= sdm)
        days_full_load = sum(1 for ps, _ in ps_by_day if sdm and ps[1] >= sdm * 0.8)
        freq_day_pct = round((days_full_load / days_total) * 100.0, 1) if days_total > 0 else 0.0

        max_streak_full = cur_streak_full = 0
        max_streak_overload = cur_streak_over = 0
        prev_full_dt = prev_over_dt = None
        for ps, r in ps_by_day:
            cur_d = datetime.strptime(r["stat_date"], "%Y-%m-%d").date()
            if sdm and ps[1] >= sdm * 0.8:
                cur_streak_full = (cur_streak_full + 1) if (prev_full_dt and (cur_d - prev_full_dt).days == 1) else 1
                prev_full_dt = cur_d
                if cur_streak_full > max_streak_full:
                    max_streak_full = cur_streak_full
            else:
                cur_streak_full = 0
                prev_full_dt = None
            if sdm and ps[1] >= sdm:
                cur_streak_over = (cur_streak_over + 1) if (prev_over_dt and (cur_d - prev_over_dt).days == 1) else 1
                prev_over_dt = cur_d
                if cur_streak_over > max_streak_overload:
                    max_streak_overload = cur_streak_over
            else:
                cur_streak_over = 0
                prev_over_dt = None

        tot_smp = sum((r.get("total_samples") or 0) for r in d_rows)
        full_smp_tot = sum((r.get("full_load_samples") or 0) for r in d_rows)
        over_smp_tot = sum((r.get("overload_samples") or 0) for r in d_rows)
        freq_sample_pct = round((full_smp_tot / tot_smp) * 100.0, 1) if tot_smp > 0 else 0.0
        freq_overload_pct = round((over_smp_tot / tot_smp) * 100.0, 1) if tot_smp > 0 else 0.0

        # 4-tier voltage day counts per Điều 6 Thông tư 05/2025/TT-BCT (0.38kV = 380V/220V)
        u_nom = 380.0 if sys_name == "DSPM" else 220.0
        u_mode = "Áp dây (380V)" if sys_name == "DSPM" else ("Áp 1P (220V)" if loai_mba == "1 pha" else "Áp pha (220V)")
        u_dev_pct = round(((u_max_all - u_nom) / u_nom) * 100.0, 1) if (m_ts != "Đầu nguồn" and 0 < u_max_all <= 700) else None
        active_vmax = [v for v in (va_max, vb_max, vc_max) if v > 50]
        u_spread = round(max(active_vmax) - min(active_vmax), 1) if (m_ts != "Đầu nguồn" and loai_mba == "3 pha" and len(active_vmax) >= 2) else 0.0
        neutral_shift_flag = bool(u_spread >= (85.0 if sys_name == "DSPM" else 50.0))

        hi_sev = 437.0 if sys_name == "DSPM" else 253.0
        hi_mild = 418.0 if sys_name == "DSPM" else 242.0
        days_severe_overvolt = sum(
            1 for r in d_rows
            if m_ts != "Đầu nguồn" and ((r.get("severe_overvolt_samples") or 0) > 0 or max(_v_clean(r["va_max"]), _v_clean(r["vb_max"]), _v_clean(r["vc_max"])) > hi_sev)
        )
        days_overvolt = sum(
            1 for r in d_rows
            if m_ts != "Đầu nguồn" and ((r["overvolt_samples"] or 0) > 0 or max(_v_clean(r["va_max"]), _v_clean(r["vb_max"]), _v_clean(r["vc_max"])) > hi_mild)
        )
        # Only count true undervoltage under load (I >= 5A), NOT power-outage / no-load dips
        days_undervolt = sum(
            1 for r in d_rows
            if m_ts != "Đầu nguồn" and (r.get("undervolt_samples") or 0) > 0
        )
        days_unbalance = sum(1 for r in clean_i_rows if (r.get("io_over15_real") or r["over15_cnt"] or 0) > 0)

        mang_tai_pct, dg_smax = _classify_smax(s_max, sdm, m_ts)
        # Detect meter power-channel anomaly (has substantial current >=15A but Smax == 0)
        sensor_fault_flag = sensor_fault_days > 0 or (s_max == 0.0 and i_max_3 >= 15.0)
        if s_max == 0.0 and i_max_3 >= 15.0:
            dg_smax = "Lỗi kênh P công tơ"

        days_i_overload = 0
        max_streak_i = cur_streak_i = 0
        prev_i_dt = None
        if idm and idm > 0:
            for r in sorted(clean_i_rows, key=lambda x: x["stat_date"]):
                cur_d = datetime.strptime(r["stat_date"], "%Y-%m-%d").date()
                d_imax = max(r["ia_max"] or 0, r["ib_max"] or 0, r["ic_max"] or 0)
                if d_imax >= idm:
                    days_i_overload += 1
                    cur_streak_i = (cur_streak_i + 1) if (prev_i_dt and (cur_d - prev_i_dt).days == 1) else 1
                    prev_i_dt = cur_d
                    if cur_streak_i > max_streak_i:
                        max_streak_i = cur_streak_i
                else:
                    cur_streak_i = 0
                    prev_i_dt = None
        freq_i_pct = round((days_i_overload / days_total) * 100.0, 1) if days_total > 0 else 0.0
        if days_i_overload == 0:
            recurrence_i_level = "Không quá tải dòng"
        elif freq_i_pct >= 50.0 or max_streak_i >= 5:
            recurrence_i_level = "Lặp lại thường xuyên"
        elif days_i_overload >= 3 or max_streak_i >= 2:
            recurrence_i_level = "Lặp lại định kỳ"
        else:
            recurrence_i_level = "Đột biến đơn lẻ"

        single_phase_overload = bool(
            m_ts != "Đầu nguồn"
            and loai_mba == "3 pha"
            and i_pct is not None
            and i_pct >= 100.0
            and i_avg_pct is not None
            and i_avg_pct < 100.0
            and real_load_unb
        )
        i_s_mismatch = bool(mang_tai_pct is not None and i_pct is not None and (mang_tai_pct - i_pct > 20.0))

        if m_ts == "Đầu nguồn":
            qt_cd = "Đầu nguồn / XT"
        elif not idm:
            qt_cd = "Công tơ KH"
        elif i_pct is not None and i_pct >= 100.0:
            qt_cd = "Quá tải 1 pha (Lệch pha)" if single_phase_overload else "Quá tải cuộn dây"
        elif i_max_3 < 1.0:
            qt_cd = "Không tải / Mất dòng"
        else:
            qt_cd = "Bình thường"

        if m_ts == "Đầu nguồn" or u_max_all > 1000:
            dg_u = "Trung/Cao áp (22kV+)"
        elif days_severe_overvolt > 0:
            dg_u = "Quá áp cực đoan (>+15%)"
        elif days_undervolt > 0:
            dg_u = "Thấp áp giờ tải (<-10%)"
        elif days_overvolt > 0:
            dg_u = "Cao áp (+10–15%)"
        else:
            dg_u = "Bình thường"

        # CSPK across the period (% Q/P for BOTH DSPM and RF, with physical register-spike guard for RF)
        pg = round(sum((r["p_giao"] or 0) for r in d_rows), 2)
        pn = round(sum((r["p_nhan"] or 0) for r in d_rows), 2)
        spikes = sum((r["spikes_filtered"] or 0) for r in d_rows)
        if sys_name == "RF":
            q_cap = max(1500.0, float(sdm or 250.0) * 24.0 * 1.25)
            qg_vals, qn_vals = [], []
            for r in d_rows:
                v_qg, v_qn = (r["q_giao"] or 0), (r["q_nhan"] or 0)
                if v_qg <= q_cap:
                    qg_vals.append(v_qg)
                else:
                    spikes += 1
                if v_qn <= q_cap:
                    qn_vals.append(v_qn)
                else:
                    spikes += 1
            qg = round(sum(qg_vals), 2)
            qn = round(sum(qn_vals), 2)
        else:
            qg = round(sum((r["q_giao"] or 0) for r in d_rows), 2)
            qn = round(sum((r["q_nhan"] or 0) for r in d_rows), 2)

        qn_avg_d = qn / max(1, days_total)
        qg_avg_d = qg / max(1, days_total)
        if sys_name == "DSPM":
            if pg >= 50.0 * days_total:
                thieu_q = round((qg / pg) * 100.0, 2)
                du_q = round((qn / pg) * 100.0, 2)
                if du_q > 2.0 and qn >= qg * 0.5:
                    tt_cspk = "Dư bù"
                elif thieu_q > 19.0:
                    tt_cspk = "Thiếu bù"
                elif du_q > 2.0:
                    tt_cspk = "Dư bù"
                else:
                    tt_cspk = "Bình thường"
            elif qn_avg_d >= 50.0:
                thieu_q = round((qg / max(100.0, pg)) * 100.0, 1)
                du_q = round((qn / max(100.0, pg)) * 100.0, 1)
                tt_cspk = "Dư bù"
            elif qg_avg_d >= 50.0:
                thieu_q = round((qg / max(100.0, pg)) * 100.0, 1)
                du_q = 0.0
                tt_cspk = "Thiếu bù"
            else:
                thieu_q = du_q = 0.0
                tt_cspk = "Bình thường"
        else:
            p_est_tot = sum((r.get("p_kwh_est") or ((r["p_max"] or 0) * 10.0)) for r in d_rows)
            if p_est_tot >= 50.0 * days_total:
                thieu_q = round((qg / p_est_tot) * 100.0, 2)
                du_q = round((qn / p_est_tot) * 100.0, 2)
                tt_cspk = (
                    "Dư bù" if (du_q > 2.0 and qn_avg_d > 10.0)
                    else ("Thiếu bù" if (thieu_q > 19.0 and qg_avg_d > 20.0) else "Bình thường")
                )
            else:
                thieu_q = round(qg_avg_d, 2)
                du_q = round(qn_avg_d, 2)
                tt_cspk = "Bình thường"

        cosphi_ky: Optional[float] = None
        if pg >= 50.0 * days_total:
            q_net_ky = qg - qn
            s_ky = math.sqrt(pg * pg + q_net_ky * q_net_ky)
            if s_ky > 0:
                cosphi_ky = min(1.0, round(pg / s_ky, 2))

        vi_tri = "Có dàn bù" if code in bu_set else "Cần kiểm tra lại"

        # Per-TBA reactive power engineering metrics (ΔQ kVar, freed kVA, ΔP loss reduction %, 3-regime, T2-6 vs T7-CN, 3-day drift)
        qn_kvar_avg = round(qn / max(1, days_total * 24), 1)
        wd_qns, we_qns = [], []
        for dr in d_rows:
            try:
                is_we = datetime.strptime(dr["stat_date"][:10], "%Y-%m-%d").weekday() >= 5
                v_qn = (dr.get("q_nhan") or 0.0) / 24.0
                if sys_name == "RF" and v_qn * 24.0 > max(1500.0, float(sdm or 250.0) * 24.0 * 1.25):
                    continue
                (we_qns if is_we else wd_qns).append(v_qn)
            except Exception:
                pass
        tba_wd_qn = round(sum(wd_qns) / len(wd_qns), 1) if wd_qns else 0.0
        tba_we_qn = round(sum(we_qns) / len(we_qns), 1) if we_qns else 0.0
        tba_weekend_spike = bool(tba_we_qn >= 5.0 and tba_we_qn > tba_wd_qn * 1.35)

        tba_drift = ""
        if sys_name == "DSPM" and len(d_rows) >= 7:
            b_rows, r3_rows = d_rows[:-3], d_rows[-3:]
            b_pg = sum(x.get("p_giao") or 0 for x in b_rows)
            b_qg = sum(x.get("q_giao") or 0 for x in b_rows)
            b_qn = sum(x.get("q_nhan") or 0 for x in b_rows)
            r_pg = sum(x.get("p_giao") or 0 for x in r3_rows)
            r_qg = sum(x.get("q_giao") or 0 for x in r3_rows)
            r_qn = sum(x.get("q_nhan") or 0 for x in r3_rows)
            b_cos = round(b_pg / math.sqrt(b_pg * b_pg + (b_qg - b_qn) ** 2), 2) if b_pg > 100 else None
            r_cos = round(r_pg / math.sqrt(r_pg * r_pg + (r_qg - r_qn) ** 2), 2) if r_pg > 50 else None
            if b_cos is not None and r_cos is not None and b_cos >= 0.92 and r_cos < 0.85 and (r_qg / 3.0) > max(50.0, (b_qg / len(b_rows)) * 1.5):
                tba_drift = f"Tụt cosφ ({b_cos}→{r_cos})"
            elif (b_qn / len(b_rows)) < 80.0 and (r_qn / 3.0) >= 240.0:
                tba_drift = f"Mới phát ngược ({round(r_qn / 72.0, 1)} kVar)"

        qp = tba_q_prof.get(code, {})
        tba_nq = qp.get("night_q_kvar")
        tba_sq = qp.get("solar_q_kvar")
        tba_pq = qp.get("peak_q_kvar")
        tba_rev_h = qp.get("rev_hours", 0)
        tba_pf_asym = bool(qp.get("pf_asym", False))
        cap_phase_fault = qp.get("cap_phase_fault", "")
        cap_overvolt_hours = qp.get("cap_overvolt_hours", 0.0)
        stuck_contactor = bool(qp.get("stuck_contactor", False))
        cap_hunting = bool(qp.get("cap_hunting", False))

        # Daily violation frequency & max streak for CSPK
        cspk_bad_days = 0
        cspk_streak = 0
        cur_streak = 0
        for dr in d_rows:
            d_pg = (dr.get("p_giao") or 0.0) if sys_name == "DSPM" else (dr.get("p_kwh_est") or ((dr.get("p_max") or 0.0) * 10.0))
            d_qg = dr.get("q_giao") or 0.0
            d_qn = dr.get("q_nhan") or 0.0
            is_bad = bool((d_pg >= 50.0 and (d_qn > d_pg * 0.02 or d_qg > d_pg * 0.19)) or d_qn >= 50.0)
            if is_bad:
                cspk_bad_days += 1
                cur_streak += 1
                if cur_streak > cspk_streak:
                    cspk_streak = cur_streak
            else:
                cur_streak = 0

        meter_q_dead = bool(pg >= 500.0 and qg == 0.0 and qn == 0.0 and m_ts not in ("Đầu nguồn", "Đo ghi ranh giới"))
        idle_q_noise = bool(code not in bu_set and tt_cspk == "Dư bù" and qn_kvar_avg < 3.0 and i_max_3 < 2.0)
        kh_penalty_pct = round((0.90 / cosphi_ky - 1.0) * 100.0, 1) if (m_ts != "Ngành điện" and cosphi_ky is not None and 0 < cosphi_ky < 0.90) else 0.0

        act_row = cspk_actions_map.get(code, {})
        workflow_status = act_row.get("workflow_status") or "Chưa xử lý"
        cap_config = act_row.get("cap_config") or ""
        action_note = act_row.get("action_note") or ""
        action_date = act_row.get("action_date") or ""
        evn_dia_chi = evn_addr_map.get(code) or ""

        cspk_kvar_delta = 0.0
        cspk_freed_kva = 0.0
        cspk_loss_drop_pct = 0.0
        if m_ts in ("Đầu nguồn", "Đo ghi ranh giới"):
            cspk_diag = "Đầu nguồn / Ranh giới"
        elif meter_q_dead:
            cspk_diag = "Mất kênh đo Q"
        elif tt_cspk == "Dư bù":
            est_cut = max(5.0, round(qn_kvar_avg / 5.0) * 5.0)
            cspk_kvar_delta = -est_cut
            if idle_q_noise:
                cspk_diag = "Non tải / Nhiễu điểm 0"
            elif code not in bu_set and sys_name == "DSPM" and qn >= 2000:
                cspk_diag = "Tụ chưa khai báo Master"
            elif (u_dev_pct or 0) > 10.0:
                cspk_diag = "Dư Q + Quá áp"
            else:
                cspk_diag = "Dư Q phát ngược"
        elif tt_cspk == "Thiếu bù":
            p_kw_ref = p_at_smax or p_max or 0.0
            cos_ref = cosphi_peak or cosphi_ky or 0.85
            tan_ref = math.tan(math.acos(max(0.5, min(0.99, cos_ref))))
            cspk_kvar_delta = float(max(10, round(max(0.0, p_kw_ref * (tan_ref - 0.426)) / 5.0) * 5))
            if s_max and s_max > 0 and p_kw_ref > 0:
                s_after = p_kw_ref / 0.92
                cspk_freed_kva = round(max(0.0, s_max - s_after), 1)
            if cos_ref < 0.92:
                cspk_loss_drop_pct = round(max(0.0, (1.0 - (cos_ref / 0.92) ** 2) * 100.0), 1)
            if code in bu_set and (cosphi_ky is not None and cosphi_ky < 0.88) and qn < 50:
                cspk_diag = "Tụ nghi sự cố"
            elif (days_undervolt or 0) > 0 or (mang_tai_pct or 0) >= 80.0 or (i_pct or 0) >= 85.0:
                cspk_diag = "Thiếu Q + Tải cao/Áp thấp"
            else:
                cspk_diag = "Thiếu bù"
        elif code in bu_set and (cosphi_ky is not None and cosphi_ky < 0.88) and qn < 50 and pg > 500:
            cspk_diag = "Tụ nghi sự cố"
        else:
            cspk_diag = "Bình thường"

        # Action priority score (0-100) for CSPK field dispatch
        prio = 0.0
        if cspk_diag == "Dư Q + Quá áp":
            prio += 45 + min(25, cap_overvolt_hours * 0.5) + min(20, qn_kvar_avg * 0.6)
        elif cspk_diag in ("Tụ nghi sự cố", "Thiếu Q + Tải cao/Áp thấp"):
            prio += 50 + min(25, (mang_tai_pct or 0) * 0.25) + min(15, cspk_freed_kva * 0.5)
        elif cspk_diag == "Tụ chưa khai báo Master":
            prio += 35 + min(25, qn_kvar_avg * 0.6)
        elif cspk_diag in ("Dư Q phát ngược", "Thiếu bù"):
            prio += 20 + min(20, abs(cspk_kvar_delta) * 0.5)
        if cap_phase_fault:
            prio += 25
        if stuck_contactor or cap_hunting:
            prio += 15
        if tba_drift:
            prio += 15
        if meter_q_dead:
            prio += 30
        cspk_priority_score = min(100, round(prio))
        if m_ts == "Đầu nguồn":
            recurrence_level = "Đầu nguồn"
        elif days_full_load == 0:
            if mang_tai_pct is not None and mang_tai_pct < 20.0 and days_total >= 5:
                recurrence_level = "Non tải dài hạn"
            else:
                recurrence_level = "Không chạm ≥80%"
        elif freq_day_pct >= 50.0 or max_streak_full >= 5 or days_overload >= 3 or freq_sample_pct >= 15.0:
            recurrence_level = "Lặp lại thường xuyên"
        elif days_full_load >= 3 or max_streak_full >= 2 or freq_day_pct >= 15.0:
            recurrence_level = "Lặp lại định kỳ"
        else:
            recurrence_level = "Đột biến đơn lẻ"

        expected_days = max(1, (datetime.strptime(end_date, "%Y-%m-%d").date() - datetime.strptime(start_date, "%Y-%m-%d").date()).days + 1)

        health_score, risk_level, issue_type, action_group, recs = _compute_health_score_v2(
            m_ts, mang_tai_pct, days_total, days_overload, days_full_load,
            i_pct, days_severe_overvolt, days_overvolt, days_undervolt,
            io_pct, real_load_unb, suspected_phase_loss, single_phase_overload, sensor_fault_flag, tt_cspk,
        )

        items.append({
            "he_thong": sys_name,
            "ma_diem_do": code,
            "ten_dstb": ten_dstb,
            "evn_ten": evn_ten,
            "master_warns": master_warns,
            "tba_xt": tba_xt,
            "xt": m_xt,
            "tai_san": m_ts,
            "loai_mba": loai_mba,
            "sdm": sdm,
            "idm": idm,
            "days_total": days_total,
            "expected_days": expected_days,
            "days_overload": days_overload,
            "days_full_load": days_full_load,
            "freq_day_pct": freq_day_pct,
            "max_streak_full": max_streak_full,
            "max_streak_overload": max_streak_overload,
            "freq_sample_pct": freq_sample_pct,
            "freq_overload_pct": freq_overload_pct,
            "peak_repeat_hour": peak_repeat_hour,
            "peak_repeat_days": peak_repeat_days,
            "peak_band": peak_band,
            "recurrence_level": recurrence_level,
            "days_overvolt": days_overvolt,
            "days_severe_overvolt": days_severe_overvolt,
            "days_undervolt": days_undervolt,
            "days_unbalance": days_unbalance,
            "va_max": round(va_max, 2), "vb_max": round(vb_max, 2), "vc_max": round(vc_max, 2),
            "va_min": round(va_min, 2), "vb_min": round(vb_min, 2), "vc_min": round(vc_min, 2),
            "u_max_all": round(u_max_all, 1), "u_nom": u_nom, "u_mode": u_mode,
            "u_dev_pct": u_dev_pct, "u_spread": u_spread,
            "neutral_shift_flag": neutral_shift_flag, "has_outage_dip": has_outage_dip,
            "u_min": round(u_min_all, 1), "delta_u": delta_u,
            "time_u_max": time_u_max, "danh_gia_u": dg_u,
            "ia_max": ia_max, "ib_max": ib_max, "ic_max": ic_max,
            "day_ia_max": day_ia_max, "day_ib_max": day_ib_max, "day_ic_max": day_ic_max,
            "i_max_3": round(i_max_3, 2), "i_max_phase": i_max_phase,
            "i_avg_3": i_avg_3, "i_avg_pct": i_avg_pct,
            "days_i_overload": days_i_overload, "freq_i_pct": freq_i_pct,
            "max_streak_i": max_streak_i, "recurrence_i_level": recurrence_i_level,
            "i_s_mismatch": i_s_mismatch,
            "time_i_max": time_i_max, "i_pct": i_pct, "qua_tai_cuon_day": qt_cd,
            "single_phase_overload": single_phase_overload,
            "sensor_fault": sensor_fault_flag,
            "p_max": round(p_max, 2), "p_at_smax": p_at_smax, "q_at_smax": q_at_smax,
            "cosphi": cosphi_peak, "cosphi_ky": cosphi_ky,
            "s_max": s_max, "s_avg_peak": s_avg_peak,
            "load_factor_pct": load_factor_pct, "trend_smax_pct": trend_pct,
            "peak_hour": peak_hour, "time_s_max": time_s_max,
            "mang_tai_pct": mang_tai_pct, "danh_gia_smax": dg_smax,
            "io_max": io_max, "io_pct": io_pct, "io_pct_avg": io_pct_avg,
            "avg_ia": avg_ia, "avg_ib": avg_ib, "avg_ic": avg_ic,
            "completeness_pct": round(sum((r.get("completeness_pct") or (100.0 if (r.get("total_samples") or 0) >= 4 else 0.0)) for r in d_rows) / max(1, days_total), 1),
            "ia_sim": ia_sim, "ib_sim": ib_sim, "ic_sim": ic_sim, "i_avg_unb": i_avg_unb,
            "simultaneous_io_pct_max": max((r.get("simultaneous_io_pct_max") or r.get("io_pct_sim_max") or 0.0) for r in clean_i_rows),
            "time_io_max": max(clean_i_rows, key=lambda r: (r.get("simultaneous_io_pct_max") or r.get("io_pct_sim_max") or 0.0)).get("time_io_max") or "",
            "suspected_phase_loss": suspected_phase_loss,
            "ty_le_io_15": ty_le_io_15, "danh_gia_mcb": dg_mcb,
            "unb_priority_score": unb_priority_score, "unb_pattern": unb_pattern,
            "load_reduction_pct": load_reduction_pct, "phase_loss_days": phase_loss_days,
            "p_giao_tong": pg, "p_nhan_tong": pn, "q_giao_tong": qg, "q_nhan_tong": qn,
            "qn_kvar_avg": qn_kvar_avg, "cspk_kvar_delta": cspk_kvar_delta,
            "cspk_freed_kva": cspk_freed_kva, "cspk_loss_drop_pct": cspk_loss_drop_pct, "cspk_diag": cspk_diag,
            "tba_wd_qn": tba_wd_qn, "tba_we_qn": tba_we_qn, "tba_weekend_spike": tba_weekend_spike,
            "tba_drift": tba_drift, "tba_nq": tba_nq, "tba_sq": tba_sq, "tba_pq": tba_pq,
            "tba_rev_h": tba_rev_h, "tba_pf_asym": tba_pf_asym,
            "cap_phase_fault": cap_phase_fault, "cap_overvolt_hours": cap_overvolt_hours,
            "stuck_contactor": stuck_contactor, "cap_hunting": cap_hunting,
            "cspk_bad_days": cspk_bad_days, "cspk_streak": cspk_streak,
            "meter_q_dead": meter_q_dead, "idle_q_noise": idle_q_noise, "kh_penalty_pct": kh_penalty_pct,
            "cspk_priority_score": cspk_priority_score, "evn_dia_chi": evn_dia_chi,
            "workflow_status": workflow_status, "cap_config": cap_config,
            "action_note": action_note, "action_date": action_date,
            "thieu_q_pct": thieu_q, "du_q_pct": du_q, "tinh_trang_cspk": tt_cspk, "vi_tri_bu": vi_tri,
            "spikes_filtered": spikes,
            "health_score": health_score, "risk_level": risk_level,
            "issue_type": issue_type, "action_group": action_group, "recommendations": recs,
        })
        evaluate_station_remediations(items[-1], d_rows, rem_map.get(code, {}), sdm, idm, end_date, view_mode=view_mode)

    rem_summary = {
        "passed": sum(1 for x in items if x.get("rem_overall_status") == "passed"),
        "partial": sum(1 for x in items if x.get("rem_overall_status") == "partial"),
        "failed": sum(1 for x in items if x.get("rem_overall_status") in ("failed", "relapsed")),
        "signal_lost": sum(1 for x in items if x.get("rem_overall_status") == "signal_lost"),
        "planned": sum(1 for x in items if x.get("rem_overall_status") in ("planned", "planned_overdue")),
        "overdue": sum(1 for x in items if x.get("rem_overall_status") == "planned_overdue"),
        "waiting_data": sum(1 for x in items if x.get("rem_overall_status") == "waiting_data"),
        "auto_hints": sum(1 for x in items if x.get("rem_auto_hint")),
    }
    items.sort(key=lambda x: (x["health_score"], -(x["mang_tai_pct"] or 0)))
    res = {"start_date": start_date, "end_date": end_date, "count": len(items), "remediation_summary": rem_summary, "items": items}
    return _cache_set(ck, res)


def get_tba_360_detail(he_thong: str, ma_diem_do: str, start_date: str, end_date: str) -> Dict[str, Any]:
    """Return full daily time-series (including Umax/Umin) + 24h typical load curve + latest phase suggestion."""
    summary_res = query_period_analytics(start_date, end_date, view_mode="history")
    summary = next(
        (x for x in summary_res["items"] if x["ma_diem_do"] == ma_diem_do and x["he_thong"] == he_thong),
        None,
    )

    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM tba_daily_stats WHERE he_thong=? AND ma_diem_do=? AND stat_date>=? AND stat_date<=? ORDER BY stat_date ASC",
            (he_thong, ma_diem_do, start_date, end_date),
        ).fetchall()
    ]
    opt_row = conn.execute(
        "SELECT optimal_json FROM tba_metrics WHERE he_thong=? AND ma_diem_do=? AND optimal_json IS NOT NULL ORDER BY id DESC LIMIT 1",
        (he_thong, ma_diem_do),
    ).fetchone()
    from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()

    hr_sum = [0.0] * 24
    hr_cnt = [0] * 24
    hr_full_days = [0] * 24
    hr_over_days = [0] * 24
    daily_series = []
    sdm = summary["sdm"] if summary else None
    is_mv = (summary.get("tai_san") == "Đầu nguồn") if summary else False

    for r in rows:
        if r.get("hourly_s_json"):
            arr = json.loads(r["hourly_s_json"])
            for i, v in enumerate(arr[:24]):
                if v > 0:
                    hr_sum[i] += v
                    hr_cnt[i] += 1
                    if sdm and sdm > 0:
                        if v >= sdm * 0.8:
                            hr_full_days[i] += 1
                        if v >= sdm:
                            hr_over_days[i] += 1
        from app.services.grid_math import est_day_s
        day_smax = est_day_s(dict(r), sdm, (summary.get("loai_mba") or "3 pha") if summary else "3 pha")
        pct = round((day_smax / sdm) * 100.0, 2) if (sdm and sdm > 0 and day_smax) else 0.0
        io15_pct = round((r["over15_cnt"] / r["valid_i3_cnt"]) * 100.0, 1) if r["valid_i3_cnt"] else 0.0
        v_hi_vals = [v for v in (r["va_max"], r["vb_max"], r["vc_max"]) if v and (is_mv or v <= 700)]
        v_lo_vals = [v for v in (r.get("va_min"), r.get("vb_min"), r.get("vc_min")) if v and 50 < v <= (60000 if is_mv else 700)]
        daily_series.append({
            "date": r["stat_date"],
            "s_max": day_smax,
            "mang_tai_pct": pct,
            "ia_max": r.get("ia_max") or 0.0,
            "ib_max": r.get("ib_max") or 0.0,
            "ic_max": r.get("ic_max") or 0.0,
            "i_max": round(max(r.get("ia_max") or 0.0, r.get("ib_max") or 0.0, r.get("ic_max") or 0.0), 2),
            "io_pct": r.get("io_pct_sim_max") or r["io_pct_at_max"],
            "over15_pct": io15_pct,
            "u_max": round(max(v_hi_vals), 1) if v_hi_vals else 0.0,
            "u_min": round(min(v_lo_vals), 1) if v_lo_vals else 0.0,
            "p_giao": r["p_giao"],
            "q_giao": r["q_giao"],
            "q_nhan": r["q_nhan"],
        })

    hourly_profile = [round(hr_sum[i] / hr_cnt[i], 2) if hr_cnt[i] else 0.0 for i in range(24)]

    # Per-TBA 24h P-Q-U curve & Voltage Sensitivity ΔU/ΔQ (V/kVar) from Bronze
    cspk_24h: List[Dict[str, Any]] = []
    du_dq_v_per_kvar: Optional[float] = None
    if he_thong == "DSPM":
        b_rows = read_bronze_range("tsvh_dspm", start_date, end_date, codes=[ma_diem_do]).get(ma_diem_do, [])
        if b_rows:
            h_acc = {h: [0.0, 0.0, 0.0, 0] for h in range(24)}
            qu_pts: List[Tuple[float, float]] = []
            for br in b_rows:
                ts_b = str(br.get("NGAYGIO") or "")
                if len(ts_b) < 13 or not ts_b[11:13].isdigit():
                    continue
                hb = int(ts_b[11:13])
                ap_v = _f(br.get("AP_T")) or 0.0
                rp_v = _f(br.get("RP_T"))
                if rp_v is None:
                    ra, rb, rc = _f(br.get("RP_A")), _f(br.get("RP_B")), _f(br.get("RP_C"))
                    if ra is not None or rb is not None or rc is not None:
                        rp_v = (ra or 0.0) + (rb or 0.0) + (rc or 0.0)
                vs = [v for v in (_f(br.get("V_AD")), _f(br.get("V_BD")), _f(br.get("V_CD"))) if v and 100 < v < 700]
                u_v = (sum(vs) / len(vs)) if vs else 0.0
                if rp_v is not None and u_v > 0:
                    h_acc[hb][0] += ap_v
                    h_acc[hb][1] += rp_v
                    h_acc[hb][2] += u_v
                    h_acc[hb][3] += 1
                    qu_pts.append((rp_v, u_v))
            for hb in range(24):
                c_b = h_acc[hb][3]
                cspk_24h.append({
                    "hour": hb,
                    "p_kw": round(h_acc[hb][0] / c_b, 1) if c_b else 0.0,
                    "q_kvar": round(h_acc[hb][1] / c_b, 1) if c_b else 0.0,
                    "u_v": round(h_acc[hb][2] / c_b, 1) if c_b else 0.0,
                })
            if len(qu_pts) >= 12:
                mx = sum(p[0] for p in qu_pts) / len(qu_pts)
                my = sum(p[1] for p in qu_pts) / len(qu_pts)
                sxx = sum((p[0] - mx) ** 2 for p in qu_pts)
                if sxx > 25.0:
                    sxy = sum((p[0] - mx) * (p[1] - my) for p in qu_pts)
                    # Negative slope dU/dQ means more negative Q (reverse Q) raises voltage U
                    du_dq_v_per_kvar = round(abs(sxy / sxx), 3)

    optimal = None
    if summary and summary.get("loai_mba") == "3 pha" and (summary.get("i_avg_3") or 0) > 0:
        tgt_a = round(float(summary["i_avg_3"]), 1)
        optimal = {
            "ia": tgt_a, "ib": tgt_a, "ic": tgt_a,
            "i0_pct": 0.0,
            "timestamp": summary.get("time_io_max") or summary.get("time_i_max") or end_date,
        }
    elif opt_row and opt_row["optimal_json"]:
        optimal = json.loads(opt_row["optimal_json"])
    from app.services.remediation_service import get_remediation_history
    return {
        "summary": summary,
        "daily_series": daily_series,
        "hourly_profile": hourly_profile,
        "hourly_full_days": hr_full_days,
        "hourly_over_days": hr_over_days,
        "optimal": optimal,
        "cspk_24h": cspk_24h,
        "du_dq_v_per_kvar": du_dq_v_per_kvar,
        "remediation_history": get_remediation_history(ma_diem_do),
    }


def _compute_feeder_regime_profiles(start_date: str, end_date: str, target_codes: set[str]) -> Dict[str, Dict[str, Any]]:
    """Aggregate 30-min Bronze A30 feeder data into 3 operating regimes (Night/Solar/Peak) and 24h profile."""
    if not target_codes:
        return {}
    a30_by_code = read_bronze_range("a30_dspm", start_date, end_date, codes=list(target_codes))
    if not a30_by_code:
        return {}
    buckets: Dict[str, Dict[int, List[float]]] = {}
    for code, rows_list in a30_by_code.items():
        for row in rows_list:
            ts_str = str(row.get("STARTDATE") or row.get("NGAYGIO") or "")
            if len(ts_str) < 13 or not ts_str[11:13].isdigit():
                gio = str(row.get("GIO") or "")
                if len(gio) >= 2 and gio[:2].isdigit():
                    hr = int(gio[:2])
                else:
                    continue
            else:
                hr = int(ts_str[11:13])
            b = buckets.setdefault(code, {}).setdefault(hr, [0.0, 0.0, 0.0, 0])
            b[0] += float(row.get("IMPORTKW") or 0.0)
            b[1] += float(row.get("C1") or 0.0)
            b[2] += float(row.get("C2") or 0.0)
            b[3] += 1

    out: Dict[str, Dict[str, Any]] = {}
    for code, hrs in buckets.items():
        hourly_24h = []
        for h in range(24):
            vals = hrs.get(h)
            if vals and vals[3] > 0:
                cnt = vals[3]
                # A30 intervals are 30-min kWh/kVarh -> *2 gives average kW / kVar in that hour
                hourly_24h.append({
                    "hour": h,
                    "p_kw": round((vals[0] / cnt) * 2.0, 1),
                    "qg_kvar": round((vals[1] / cnt) * 2.0, 1),
                    "qn_kvar": round((vals[2] / cnt) * 2.0, 1),
                })
            else:
                hourly_24h.append({"hour": h, "p_kw": 0.0, "qg_kvar": 0.0, "qn_kvar": 0.0})

        def _reg_avg(hr_set: set[int]) -> Tuple[float, float, float]:
            pts = [x for x in hourly_24h if x["hour"] in hr_set and (x["p_kw"] > 0 or x["qg_kvar"] > 0 or x["qn_kvar"] > 0)]
            if not pts:
                return 0.0, 0.0, 0.0
            n = len(pts)
            return (
                round(sum(x["p_kw"] for x in pts) / n, 1),
                round(sum(x["qg_kvar"] for x in pts) / n, 1),
                round(sum(x["qn_kvar"] for x in pts) / n, 1),
            )

        np_, nqg, nqn = _reg_avg({0, 1, 2, 3, 4, 5, 22, 23})
        sp_, sqg, sqn = _reg_avg({9, 10, 11, 12, 13, 14})
        pp_, pqg, pqn = _reg_avg({17, 18, 19, 20, 21})
        max_qn_pt = max(hourly_24h, key=lambda x: x["qn_kvar"])
        max_qg_pt = max(hourly_24h, key=lambda x: x["qg_kvar"])
        rev_hours = sum(1 for x in hourly_24h if x["qn_kvar"] >= 5.0)

        def _compress_hrs(h_list: List[int]) -> str:
            if not h_list:
                return ""
            ranges = []
            s_h = prev = h_list[0]
            for h in h_list[1:]:
                if h == prev + 1:
                    prev = h
                else:
                    ranges.append(f"{s_h:02d}h" if s_h == prev else f"{s_h:02d}–{prev:02d}h")
                    s_h = prev = h
            ranges.append(f"{s_h:02d}h" if s_h == prev else f"{s_h:02d}–{prev:02d}h")
            return ", ".join(ranges)

        cut_hrs = [x["hour"] for x in hourly_24h if x["qn_kvar"] >= 20.0]
        add_hrs = [x["hour"] for x in hourly_24h if x["qg_kvar"] >= 40.0]
        sched_parts = []
        if len(cut_hrs) >= 20:
            sched_parts.append("Cắt bớt tụ nền 24/24h")
        elif cut_hrs:
            sched_parts.append(f"Cắt tụ: {_compress_hrs(cut_hrs)}")
        if len(add_hrs) >= 20:
            sched_parts.append("Đóng bù nền 24/24h")
        elif add_hrs:
            sched_parts.append(f"Đóng bù: {_compress_hrs(add_hrs)}")
        opt_schedule = " • ".join(sched_parts) if sched_parts else "Giữ nguyên lịch hiện tại"
        solar_cos_trap = bool(sp_ > 0 and sqg >= 20.0 and (sp_ < np_ * 0.9 or (sqg / max(1.0, sp_)) > 0.25))

        out[code] = {
            "night_p_kw": np_, "night_qg_kvar": nqg, "night_qn_kvar": nqn,
            "solar_p_kw": sp_, "solar_qg_kvar": sqg, "solar_qn_kvar": sqn,
            "peak_p_kw": pp_, "peak_qg_kvar": pqg, "peak_qn_kvar": pqn,
            "max_qn_kvar": max_qn_pt["qn_kvar"], "peak_qn_hour": max_qn_pt["hour"],
            "max_qg_kvar": max_qg_pt["qg_kvar"], "peak_qg_hour": max_qg_pt["hour"],
            "reverse_q_hours": rev_hours, "opt_schedule": opt_schedule, "solar_cos_trap": solar_cos_trap,
            "hourly_24h": hourly_24h,
        }
    return out


def query_feeder_period(start_date: str, end_date: str, view_mode: str = "active") -> Dict[str, Any]:
    """Aggregate feeder reactive power (CSPK) operating regimes, Q-balance, and capacitor dispatch queues."""
    ck = ("feeder", start_date, end_date, view_mode, _warehouse_cache_sig())
    if ck in _WH_MEM_CACHE:
        return _WH_MEM_CACHE[ck]
    _, _, bu_set, xt_list = _load_master_lookups()
    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM feeder_daily_stats WHERE stat_date>=? AND stat_date<=? ORDER BY stat_date ASC",
            (start_date, end_date),
        ).fetchall()
    ]
    conn.close()

    by_code: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_code.setdefault(r["ma_diem_do"], []).append(r)

    regimes = _compute_feeder_regime_profiles(start_date, end_date, {e["ma_diem_do"] for e in xt_list})
    tba_items = query_period_analytics(start_date, end_date, view_mode=view_mode).get("items", [])

    # Pre-index child TBAs by feeder for Q-balance & 3-level action plans
    kids_by_xt: Dict[str, List[Dict[str, Any]]] = {}
    for x in tba_items:
        if x["tai_san"] != "Đầu nguồn" and x.get("xt"):
            kids_by_xt.setdefault(x["xt"], []).append(x)

    items = []
    tot = xau = 0
    du_q_count = thieu_q_count = mixed_count = 0
    total_kvar_cut = total_kvar_add = 0.0

    for entry in xt_list:
        code = entry["ma_diem_do"]
        xt_name = entry["xt"]
        parts = [p.strip() for p in xt_name.split("/") if p.strip()]
        base_xt = f"{parts[-2]}/{parts[-1]}" if len(parts) >= 3 else xt_name
        xt_kids = kids_by_xt.get(base_xt, [])

        d_rows = by_code.get(code, [])
        pg = round(sum(x["p_giao"] or 0 for x in d_rows), 2)
        pn = round(sum(x["p_nhan"] or 0 for x in d_rows), 2)
        qg = round(sum(x["q_giao"] or 0 for x in d_rows), 2)
        qn = round(sum(x["q_nhan"] or 0 for x in d_rows), 2)
        th = round((qg / pg) * 100.0, 2) if pg > 0 else 0.0
        du = round((qn / pg) * 100.0, 2) if pg > 0 else 0.0
        q_net = qg - qn
        cosphi_ky = round(pg / math.sqrt(pg * pg + q_net * q_net), 3) if pg > 0 else None
        dg = "Chưa có dữ liệu" if pg == 0 else ("Xấu" if (th > 19.0 or du > 1.9) else "Bình thường")
        in_kpi = bool(entry.get("stt") is not None and code not in ("CT0802011", "CT0808481"))
        if in_kpi and pg > 0:
            if dg == "Bình thường": tot += 1
            elif dg == "Xấu": xau += 1

        reg = regimes.get(code, {})
        nqn = reg.get("night_qn_kvar", 0.0)
        sqn = reg.get("solar_qn_kvar", 0.0)
        pqn = reg.get("peak_qn_kvar", 0.0)
        nqg = reg.get("night_qg_kvar", 0.0)
        sqg = reg.get("solar_qg_kvar", 0.0)
        pqg = reg.get("peak_qg_kvar", 0.0)
        pp_ = reg.get("peak_p_kw", 0.0)

        # Child Q balance (DSPM exact meters)
        kh_du_kids = sorted(
            [k for k in xt_kids if k["he_thong"] == "DSPM" and k["tai_san"] != "Ngành điện" and (k.get("du_q_pct") or 0) > 2.0 and (k.get("q_nhan_tong") or 0) >= 2000],
            key=lambda r: -(r.get("q_nhan_tong") or 0),
        )
        nd_du_kids = sorted(
            [k for k in xt_kids if k["tai_san"] == "Ngành điện" and (k.get("du_q_pct") or 0) > 2.0 and (k.get("q_nhan_tong") or 0) >= 2000 and k["he_thong"] == "DSPM"],
            key=lambda r: -(r.get("q_nhan_tong") or 0),
        )
        dead_kids = [k for k in xt_kids if k["ma_diem_do"] in bu_set and (k.get("cosphi_ky") or 1.0) < 0.88 and (k.get("q_nhan_tong") or 0) < 50 and (k.get("p_giao_tong") or 0) > 500]
        th_heavy_kids = sorted(
            [k for k in xt_kids if (k.get("thieu_q_pct") or 0) > 19.0 and ((k.get("mang_tai_pct") or 0) >= 80.0 or (k.get("i_pct") or 0) >= 85.0 or (k.get("days_undervolt") or 0) > 0)],
            key=lambda r: -(r.get("q_giao_tong") or 0),
        )

        kh_qn_sum = round(sum(k.get("q_nhan_tong") or 0 for k in xt_kids if k["he_thong"] == "DSPM" and k["tai_san"] != "Ngành điện"), 0)
        nd_qn_sum = round(sum(k.get("q_nhan_tong") or 0 for k in xt_kids if k["he_thong"] == "DSPM" and k["tai_san"] == "Ngành điện"), 0)
        mv_qn_est = round(max(0.0, qn - kh_qn_sum - nd_qn_sum), 0)

        def _tba_lbl(k: Dict[str, Any]) -> str:
            mp = (k.get("tba_xt") or "").strip()
            nm = (k.get("ten_dstb") or k.get("ma_diem_do") or "").strip()
            return f"{mp} {nm}" if (mp and mp.lower() not in nm.lower()) else nm

        # Engineering operating classification & 3-level action plan
        delta_kvar = 0.0
        is_main_xt = entry.get("stt") is not None
        if pg == 0:
            op_state = "Chưa có dữ liệu"
            dispatch_cmd = "Kiểm tra kết nối công tơ đầu nguồn"
        elif (nqn >= 20.0 and pqn >= 20.0 and nqg < 15.0 and pqg < 15.0) or (du > 3.0 and th < 10.0):
            op_state = "Dư bù phát ngược 24/24"
            est_cut = round((min(nqn, pqn) if (nqn > 0 and pqn > 0) else (qn / max(1, len(d_rows) * 24))) / 5.0) * 5
            delta_kvar = -float(max(15, est_cut))
            dispatch_cmd = f"Cắt/giảm ~{int(abs(delta_kvar))} kVar tụ bù nền"
            if is_main_xt:
                du_q_count += 1
                total_kvar_cut += abs(delta_kvar)
        elif (nqn >= 20.0 or pqn >= 20.0) and (nqg >= 20.0 or sqg >= 20.0):
            op_state = "Đảo chiều Q theo giờ"
            est_cut = round(max(nqn, pqn) / 10.0) * 10
            delta_kvar = -float(max(30, est_cut))
            dispatch_cmd = f"Chuyển tụ sang tự động (cắt ~{int(abs(delta_kvar))} kVar lúc thấp/cao điểm dư Q)"
            if is_main_xt:
                mixed_count += 1
        elif th > 19.0 or (cosphi_ky is not None and cosphi_ky < 0.92):
            op_state = "Thiếu bù (cosφ thấp)"
            p_ref = pp_ if pp_ > 0 else (pg / max(1, len(d_rows) * 24))
            q_ref = pqg if pqg > 0 else (qg / max(1, len(d_rows) * 24))
            need = max(30.0, round(max(0.0, q_ref - p_ref * 0.426) / 10.0) * 10)
            delta_kvar = float(need)
            dispatch_cmd = f"Bổ sung +{int(need)} kVar (đưa cosφ ≥0,92)"
            if is_main_xt:
                thieu_q_count += 1
                total_kvar_add += need
        elif th >= 10.0:
            op_state = "Cân bằng (Cần bù cục bộ TBA)"
            if dead_kids or th_heavy_kids:
                parts_cmd = []
                if dead_kids:
                    parts_cmd.append(f"kiểm tra {len(dead_kids)} tụ sự cố")
                if th_heavy_kids:
                    parts_cmd.append(f"bù {len(th_heavy_kids)} TBA tải cao")
                dispatch_cmd = "Tuyến đạt cosφ; " + " & ".join(parts_cmd)
            else:
                dispatch_cmd = "Duy trì chế độ vận hành hiện tại"
        else:
            op_state = "Vận hành cân bằng"
            dispatch_cmd = "Duy trì chế độ bù hiện tại"

        # 3-level detailed dispatch plan (always with T.xxx substation codes)
        mv_plan = dispatch_cmd
        if mv_qn_est >= 5000 and qn > 0:
            mv_pct = round((mv_qn_est / qn) * 100.0, 0)
            mv_plan += f" (Ước tính {int(mv_pct)}% từ Tụ Trung áp 22kV/RF: ~{int(mv_qn_est):,} kVarh)"
        if kh_du_kids:
            kh_names = ", ".join(f"{_tba_lbl(k)} ({round((k['q_nhan_tong'] or 0) / max(1, k['days_total'] * 24), 1)} kVar)" for k in kh_du_kids[:3])
            kh_plan = f"Làm việc {len(kh_du_kids)} KH phát ngược Q: {kh_names} — cài bộ ĐK tụ bù cắt tụ khi non tải"
        else:
            kh_plan = "Không có KH phát ngược Q lớn"

        tba_notes = []
        if dead_kids:
            tba_notes.append("Tụ sự cố: " + ", ".join(_tba_lbl(k) for k in dead_kids[:2]))
        if nd_du_kids:
            tba_notes.append("TBA dư Q: " + ", ".join(f"{_tba_lbl(k)} (U={k['u_max_all']}V)" for k in nd_du_kids[:2]))
        if th_heavy_kids:
            tba_notes.append("TBA thiếu Q + tải cao: " + ", ".join(f"{_tba_lbl(k)} ({k['mang_tai_pct']}%)" for k in th_heavy_kids[:2]))
        tba_plan = " | ".join(tba_notes) if tba_notes else "Các TBA con ổn định"

        last_day = d_rows[-1] if d_rows else {}
        prev_day = d_rows[-2] if len(d_rows) >= 2 else {}
        n1_pg = last_day.get("p_giao") or 0
        n2_pg = prev_day.get("p_giao") or 0

        # Weekday (T2-T6) vs Weekend (T7-CN) reverse Q & estimated Q-induced line loss (kWh)
        wd_qns, we_qns = [], []
        for dr in d_rows:
            try:
                is_we = datetime.strptime(dr["stat_date"][:10], "%Y-%m-%d").weekday() >= 5
                val_qn = (dr.get("q_nhan") or 0.0) / 24.0
                (we_qns if is_we else wd_qns).append(val_qn)
            except Exception:
                pass
        wd_qn_kvar = round(sum(wd_qns) / len(wd_qns), 1) if wd_qns else 0.0
        we_qn_kvar = round(sum(we_qns) / len(we_qns), 1) if we_qns else 0.0
        weekend_spike = bool(we_qn_kvar >= 15.0 and we_qn_kvar > wd_qn_kvar * 1.35)
        q_loss_kwh = round(pg * 0.035 * (((qg + qn) / pg) ** 2), 0) if pg > 0 else 0.0

        items.append({
            "stt": entry.get("stt"), "xt": xt_name, "ma_diem_do": code,
            "in_kpi": in_kpi, "days": len(d_rows),
            "p_giao": pg, "p_nhan": pn, "q_giao": qg, "q_nhan": qn,
            "cosphi_ky": cosphi_ky,
            "thieu_pct": th, "du_pct": du, "danh_gia": dg,
            "op_state": op_state, "delta_kvar": delta_kvar, "dispatch_cmd": dispatch_cmd,
            "kh_qn_sum": kh_qn_sum, "nd_qn_sum": nd_qn_sum, "mv_qn_est": mv_qn_est,
            "mv_plan": mv_plan, "kh_plan": kh_plan, "tba_plan": tba_plan,
            "opt_schedule": reg.get("opt_schedule", ""), "solar_cos_trap": reg.get("solar_cos_trap", False),
            "wd_qn_kvar": wd_qn_kvar, "we_qn_kvar": we_qn_kvar, "weekend_spike": weekend_spike,
            "q_loss_kwh": q_loss_kwh,
            "night_p_kw": reg.get("night_p_kw", 0.0), "night_qg_kvar": nqg, "night_qn_kvar": nqn,
            "solar_p_kw": reg.get("solar_p_kw", 0.0), "solar_qg_kvar": sqg, "solar_qn_kvar": sqn,
            "peak_p_kw": pp_, "peak_qg_kvar": pqg, "peak_qn_kvar": pqn,
            "max_qn_kvar": reg.get("max_qn_kvar", 0.0), "peak_qn_hour": reg.get("peak_qn_hour"),
            "max_qg_kvar": reg.get("max_qg_kvar", 0.0), "peak_qg_hour": reg.get("peak_qg_hour"),
            "reverse_q_hours": reg.get("reverse_q_hours", 0),
            "n1_date": last_day.get("stat_date"), "n1_p_giao": last_day.get("p_giao", 0),
            "n1_thieu": round(((last_day.get("q_giao") or 0) / n1_pg) * 100.0, 2) if n1_pg else 0.0,
            "n1_du": round(((last_day.get("q_nhan") or 0) / n1_pg) * 100.0, 2) if n1_pg else 0.0,
            "n2_date": prev_day.get("stat_date"), "n2_p_giao": prev_day.get("p_giao", 0),
            "n2_thieu": round(((prev_day.get("q_giao") or 0) / n2_pg) * 100.0, 2) if n2_pg else 0.0,
            "n2_du": round(((prev_day.get("q_nhan") or 0) / n2_pg) * 100.0, 2) if n2_pg else 0.0,
        })

    # Cross-reference substation-level reactive power queues with actionable dispatch plans & T.xxx codes
    def _full_tba_name(x: Dict[str, Any]) -> str:
        mp = (x.get("tba_xt") or "").strip()
        nm = (x.get("ten_dstb") or x.get("ma_diem_do") or "").strip()
        return f"{mp} {nm}" if (mp and mp.lower() not in nm.lower()) else nm

    overcomp_sources = []
    unreported_caps = []
    for x in tba_items:
        if x["tai_san"] not in ("Đầu nguồn", "Đo ghi ranh giới") and x["he_thong"] == "DSPM" and (x.get("du_q_pct") or 0) > 2.0 and (
            (x.get("q_nhan_tong") or 0) >= 3000 or (x.get("u_dev_pct") or 0) > 10.0
        ):
            qn_kvar = round((x.get("q_nhan_tong") or 0) / max(1, (x.get("days_total") or 1) * 24), 1)
            cut_kvar = max(5, round(qn_kvar / 5.0) * 5)
            u_txt = f"{x.get('u_max_all')}V" if (x.get("u_max_all") or 0) > 0 else "—"
            if x["tai_san"] != "Ngành điện":
                plan = f"Làm việc KH {_full_tba_name(x)}: cài bộ ĐK tụ bù cắt tụ khi non tải / giảm ~{cut_kvar} kVar (Umax={u_txt})"
            else:
                plan = f"Cắt/hạ cấp tụ bù nền ~{cut_kvar} kVar tại {_full_tba_name(x)}; kiểm tra nấc MBA nếu U > 418V"
            rec = {
                "he_thong": x["he_thong"], "ma_diem_do": x["ma_diem_do"], "tba_xt": x.get("tba_xt") or "",
                "ten_dstb": _full_tba_name(x),
                "xt": x["xt"], "tai_san": x["tai_san"], "p_giao_tong": x["p_giao_tong"],
                "q_giao_tong": x["q_giao_tong"], "q_nhan_tong": x["q_nhan_tong"], "du_q_pct": x["du_q_pct"],
                "q_nhan_kvar": qn_kvar, "cut_kvar": cut_kvar, "action_plan": plan,
                "u_max_all": x["u_max_all"], "u_dev_pct": x["u_dev_pct"], "vi_tri_bu": x["vi_tri_bu"],
            }
            overcomp_sources.append(rec)
            if x["ma_diem_do"] not in bu_set and (x.get("q_nhan_tong") or 0) >= 3000:
                unreported_caps.append({
                    **rec,
                    "action_plan": f"Master chưa khai báo dàn bù tại {_full_tba_name(x)} nhưng phát ngược {qn_kvar} kVar — kiểm tra thực tế & cập nhật Master",
                })
    overcomp_sources.sort(key=lambda r: -(r["q_nhan_tong"] or 0))
    unreported_caps.sort(key=lambda r: -(r["q_nhan_tong"] or 0))

    dead_caps = [
        {
            "he_thong": x["he_thong"], "ma_diem_do": x["ma_diem_do"], "tba_xt": x.get("tba_xt") or "",
            "ten_dstb": _full_tba_name(x),
            "xt": x["xt"], "sdm": x["sdm"], "p_giao_tong": x["p_giao_tong"],
            "q_giao_tong": x["q_giao_tong"], "q_nhan_tong": x["q_nhan_tong"],
            "cosphi_ky": x["cosphi_ky"], "danh_gia_u": x["danh_gia_u"],
            "action_plan": f"Kiểm tra hiện trường tủ bù hạ thế {_full_tba_name(x)}: aptomat/cầu chì/khởi động từ/bộ ĐK tụ bù (cosφ={x['cosphi_ky']}, Qnhận=0)",
        }
        for x in tba_items
        if x["ma_diem_do"] in bu_set and x["tai_san"] not in ("Đầu nguồn", "Đo ghi ranh giới")
        and (x.get("cosphi_ky") or 1.0) < 0.88 and (x.get("q_nhan_tong") or 0) < 50 and (x.get("p_giao_tong") or 0) > 500
    ]
    dead_caps.sort(key=lambda r: -(r["q_giao_tong"] or 0))

    undercomp_heavy = []
    for x in tba_items:
        if x["tai_san"] not in ("Đầu nguồn", "Đo ghi ranh giới") and (x.get("thieu_q_pct") or 0) > 19.0 and (
            (x.get("days_undervolt") or 0) > 0 or (x.get("mang_tai_pct") or 0) >= 80.0 or (x.get("i_pct") or 0) >= 85.0
        ):
            p_kw = x.get("p_at_smax") or x.get("p_max") or 0.0
            s_cur = x.get("s_max") or 0.0
            sdm_v = x.get("sdm") or 0.0
            cosphi_cur = x.get("cosphi") or x.get("cosphi_ky") or 0.85
            tan_cur = math.tan(math.acos(max(0.5, min(0.99, cosphi_cur))))
            kvar_need = max(10, round(max(0.0, p_kw * (tan_cur - 0.426)) / 5.0) * 5)
            i_drop_pct = round(max(0.0, (1.0 - min(1.0, cosphi_cur / 0.92)) * 100.0), 1)
            loss_drop_pct = round(max(0.0, (1.0 - min(1.0, (cosphi_cur / 0.92) ** 2)) * 100.0), 1)
            s_after = round(p_kw / 0.92, 1) if p_kw > 0 else s_cur
            freed_kva = round(max(0.0, s_cur - s_after), 1) if s_cur > 0 else 0.0
            new_load_pct = round((s_after / sdm_v) * 100.0, 1) if sdm_v > 0 and s_after > 0 else x.get("mang_tai_pct")
            plan = f"Bù hạ thế +{kvar_need} kVar tại {_full_tba_name(x)} (cosφ {cosphi_cur} → 0,92): giải phóng {freed_kva} kVA MBA (tải {x.get('mang_tai_pct')}% → {new_load_pct}%), giảm ~{loss_drop_pct}% tổn thất ΔP"
            undercomp_heavy.append({
                "he_thong": x["he_thong"], "ma_diem_do": x["ma_diem_do"], "tba_xt": x.get("tba_xt") or "",
                "ten_dstb": _full_tba_name(x),
                "xt": x["xt"], "sdm": x["sdm"], "mang_tai_pct": x["mang_tai_pct"], "new_load_pct": new_load_pct,
                "freed_kva": freed_kva, "i_pct": x["i_pct"],
                "days_undervolt": x["days_undervolt"], "thieu_q_pct": x["thieu_q_pct"],
                "q_giao_tong": x["q_giao_tong"], "cosphi_ky": x["cosphi_ky"], "kvar_need": kvar_need,
                "i_drop_pct": i_drop_pct, "loss_drop_pct": loss_drop_pct, "action_plan": plan,
            })
    undercomp_heavy.sort(key=lambda r: -(r["q_giao_tong"] or 0))

    # 5. Early Drift Anomaly Detection (Last 3 days vs prior 14-day baseline on DSPM)
    recent_anomalies: List[Dict[str, Any]] = []
    tba_by_code = {x["ma_diem_do"]: x for x in tba_items if x["tai_san"] not in ("Đầu nguồn", "Đo ghi ranh giới")}
    conn_a = get_conn()
    d_hist = conn_a.execute(
        """
        SELECT ma_diem_do, stat_date, p_giao, q_giao, q_nhan
        FROM tba_daily_stats
        WHERE he_thong='DSPM' AND stat_date>=? AND stat_date<=?
        ORDER BY stat_date ASC
        """,
        (start_date, end_date),
    ).fetchall()
    conn_a.close()
    hist_by_c: Dict[str, List[Dict[str, Any]]] = {}
    for dr in d_hist:
        hist_by_c.setdefault(dr["ma_diem_do"], []).append(dict(dr))
    for code_c, h_list in hist_by_c.items():
        if len(h_list) < 7 or code_c not in tba_by_code:
            continue
        meta = tba_by_code[code_c]
        base_days = h_list[:-3]
        rec_days = h_list[-3:]
        b_pg = sum(r["p_giao"] or 0 for r in base_days)
        b_qg = sum(r["q_giao"] or 0 for r in base_days)
        b_qn = sum(r["q_nhan"] or 0 for r in base_days)
        r_pg = sum(r["p_giao"] or 0 for r in rec_days)
        r_qg = sum(r["q_giao"] or 0 for r in rec_days)
        r_qn = sum(r["q_nhan"] or 0 for r in rec_days)
        b_cos = round(b_pg / math.sqrt(b_pg * b_pg + (b_qg - b_qn) ** 2), 3) if b_pg > 100 else None
        r_cos = round(r_pg / math.sqrt(r_pg * r_pg + (r_qg - r_qn) ** 2), 3) if r_pg > 50 else None
        b_qn_d = b_qn / max(1, len(base_days))
        r_qn_d = r_qn / 3.0
        if b_cos is not None and r_cos is not None and b_cos >= 0.92 and r_cos < 0.85 and (r_qg / 3.0) > max(50.0, (b_qg / len(base_days)) * 1.5):
            recent_anomalies.append({
                "he_thong": "DSPM", "ma_diem_do": code_c, "ten_dstb": _full_tba_name(meta),
                "xt": meta.get("xt") or "", "tai_san": meta.get("tai_san") or "",
                "kind": "Tụ nghi mới sự cố", "base_val": f"cosφ nền {b_cos}", "recent_val": f"cosφ 3n: {r_cos}",
                "action_plan": f"Cảnh báo nóng: {_full_tba_name(meta)} tụt cosφ ({b_cos} → {r_cos}) trong 3 ngày cuối — kiểm tra nhảy aptomat/đứt chì tụ",
            })
        elif b_qn_d < 80.0 and r_qn_d >= 240.0:
            recent_anomalies.append({
                "he_thong": "DSPM", "ma_diem_do": code_c, "ten_dstb": _full_tba_name(meta),
                "xt": meta.get("xt") or "", "tai_san": meta.get("tai_san") or "",
                "kind": "Mới phát ngược Q", "base_val": f"{round(b_qn_d / 24, 1)} kVar", "recent_val": f"{round(r_qn_d / 24, 1)} kVar",
                "action_plan": f"Cảnh báo nóng: {_full_tba_name(meta)} mới phát ngược {round(r_qn_d / 24, 1)} kVar trong 3 ngày gần nhất — kiểm tra bộ ĐK tụ bù",
            })

    kh = tot + xau
    diem = 2.2 if (kh > 0 and tot == kh) else (round(max(1.0, 2.0 * (1.0 + (tot - kh) / kh)), 2) if kh > 0 else 0.0)
    total_q_nhan = round(sum(x["q_nhan"] for x in items if x["stt"] is not None), 0)
    total_q_loss_kwh = round(sum(x["q_loss_kwh"] for x in items if x["stt"] is not None), 0)
    res = {
        "kpi": {
            "tot": tot, "xau": xau, "ke_hoach": kh, "diem": diem,
            "du_q_count": du_q_count, "thieu_q_count": thieu_q_count, "mixed_count": mixed_count,
            "total_q_nhan": total_q_nhan, "total_q_loss_kwh": total_q_loss_kwh,
            "total_kvar_cut": int(total_kvar_cut), "total_kvar_add": int(total_kvar_add),
            "overcomp_count": len(overcomp_sources), "dead_cap_count": len(dead_caps),
            "undercomp_heavy_count": len(undercomp_heavy), "unreported_count": len(unreported_caps),
            "anomaly_count": len(recent_anomalies),
        },
        "items": items,
        "overcomp_sources": overcomp_sources[:150],
        "dead_caps": dead_caps[:100],
        "undercomp_heavy": undercomp_heavy[:100],
        "unreported_caps": unreported_caps[:100],
        "recent_anomalies": recent_anomalies[:100],
    }
    return _cache_set(ck, res)


def get_feeder_360_detail(xt: str, start_date: str, end_date: str) -> Dict[str, Any]:
    """Drill-down from a feeder line to its daily P/Q series, 24h P/Q regime curve, and child substations."""
    _, _, _, xt_list = _load_master_lookups()
    feeder_code = next((e["ma_diem_do"] for e in xt_list if e["xt"] == xt), None)
    regimes = _compute_feeder_regime_profiles(start_date, end_date, {feeder_code} if feeder_code else set())
    hourly_24h = regimes.get(feeder_code, {}).get("hourly_24h", []) if feeder_code else []

    conn = get_conn()
    daily_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM feeder_daily_stats WHERE xt=? AND stat_date>=? AND stat_date<=? ORDER BY stat_date ASC",
            (xt, start_date, end_date),
        ).fetchall()
    ]
    from app.services.remediation_service import load_remediations_map, evaluate_station_remediations
    rem_map = load_remediations_map(conn)
    conn.close()

    daily_series = []
    for r in daily_rows:
        pg = r["p_giao"] or 0.0
        daily_series.append({
            "date": r["stat_date"],
            "p_giao": round(pg, 2),
            "q_giao": round(r["q_giao"] or 0.0, 2),
            "q_nhan": round(r["q_nhan"] or 0.0, 2),
            "thieu_pct": round(((r["q_giao"] or 0.0) / pg) * 100.0, 2) if pg > 0 else 0.0,
            "du_pct": round(((r["q_nhan"] or 0.0) / pg) * 100.0, 2) if pg > 0 else 0.0,
        })

    # Find child TBAs on this exact feeder (normalize sub-feeder names like 'MC 479 An Chấn/479/AMY' -> '479/AMY')
    parts = [p.strip() for p in xt.split("/") if p.strip()]
    base_xt = f"{parts[-2]}/{parts[-1]}" if len(parts) >= 3 else xt
    tba_res = query_period_analytics(start_date, end_date, xt=base_xt)
    child_tbas = [x for x in tba_res["items"] if x["tai_san"] != "Đầu nguồn"]
    child_tbas.sort(
        key=lambda x: (
            0 if x["tinh_trang_cspk"] == "Dư bù" else (1 if x["tinh_trang_cspk"] == "Thiếu bù" else 2),
            -(x["q_nhan_tong"] if x["tinh_trang_cspk"] == "Dư bù" else x["q_giao_tong"]),
            x["health_score"],
        )
    )
    return {"xt": xt, "daily_series": daily_series, "hourly_24h": hourly_24h, "child_tbas": child_tbas}
