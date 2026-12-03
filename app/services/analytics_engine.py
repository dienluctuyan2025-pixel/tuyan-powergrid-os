import calendar
import json
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from app.db.database import get_conn
from app.services.grid_math import (
    DMT_478_TAN_CODES,
    _calc_i0,
    _classify_mcb,
    _classify_smax,
    _f,
    _find_optimal_phase,
    _load_master_lookups,
    _median_threshold,
    _parse_ts,
)


def analyze_and_save(
    run_id: int,
    target_date: datetime,
    dspm_catalog: List[Dict[str, Any]],
    spider_catalog: List[Dict[str, Any]],
    dspm_op: Dict[str, List[Dict[str, Any]]],
    dspm_a30: Dict[str, List[Dict[str, Any]]],
    spider_tsvh: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Compute all electrical engineering metrics from EVN API payloads and persist to SQLite."""
    tba_map, idm_map, bu_set, xt_list = _load_master_lookups()

    dspm_names = {
        str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip(): str(x.get("TEN_DIEMDO") or x.get("TenDiemDo") or "")
        for x in dspm_catalog
    }
    spider_meta = {
        str(x.get("MA_DIEMDO") or x.get("MaDiemDo") or "").strip(): x
        for x in spider_catalog
    }

    # Latest completed dates relative to end_date (N-1 = yesterday if end_date is today, else end_date)
    today_str = datetime.now().strftime("%Y-%m-%d")
    if target_date.strftime("%Y-%m-%d") == today_str:
        d_n1 = (target_date - timedelta(days=1)).strftime("%Y-%m-%d")
        d_n2 = (target_date - timedelta(days=2)).strftime("%Y-%m-%d")
    else:
        d_n1 = target_date.strftime("%Y-%m-%d")
        d_n2 = (target_date - timedelta(days=1)).strftime("%Y-%m-%d")
    d_str = [d_n1, d_n2]

    # 1. Pre-aggregate DSPM A30 (kWh / kVarh) with median-based robust spike protection
    a30_totals: Dict[str, Tuple[float, float, float, float, int]] = {}
    a30_days: Dict[str, Dict[str, List[float]]] = {}
    total_spikes = 0
    for code, rows in dspm_a30.items():
        rows_list = rows or []
        p_g_lim = _median_threshold([_f(r.get("IMPORTKW")) or 0.0 for r in rows_list], 100000.0, 25.0)
        p_n_lim = _median_threshold([_f(r.get("EXPORTKW")) or 0.0 for r in rows_list], 100000.0, 25.0)
        q_g_lim = _median_threshold([_f(r.get("C1")) or 0.0 for r in rows_list], 5000.0, 30.0)
        q_n_lim = _median_threshold([_f(r.get("C2")) or 0.0 for r in rows_list], 5000.0, 30.0)

        tg = tn = pkg = pkn = 0.0
        spike_cnt = 0
        day_acc = {d: [0.0, 0.0, 0.0, 0.0] for d in d_str}
        for r in rows_list:
            v_g = _f(r.get("IMPORTKW")) or 0.0
            v_n = _f(r.get("EXPORTKW")) or 0.0
            v_qg = _f(r.get("C1")) or 0.0
            v_qn = _f(r.get("C2")) or 0.0
            has_spike = False
            if v_g > p_g_lim: v_g = 0.0; has_spike = True
            if v_n > p_n_lim: v_n = 0.0; has_spike = True
            if v_qg > q_g_lim or (v_qg > 5000.0 and v_qg > 50.0 * max(v_g, 10.0)):
                v_qg = 0.0; has_spike = True
            if v_qn > q_n_lim or (v_qn > 5000.0 and v_qn > 50.0 * max(v_g, v_n, 10.0)):
                v_qn = 0.0; has_spike = True
            if has_spike:
                spike_cnt += 1
                total_spikes += 1
            tg += v_g
            tn += v_n
            pkg += v_qg
            pkn += v_qn
            ng = str(r.get("NGAY") or r.get("STARTDATE") or "")[:10]
            if ng in day_acc:
                day_acc[ng][0] += v_g
                day_acc[ng][1] += v_n
                day_acc[ng][2] += v_qg
                day_acc[ng][3] += v_qn
        a30_totals[code] = (round(tg, 2), round(tn, 2), round(pkg, 2), round(pkn, 2), spike_cnt)
        a30_days[code] = {d: [round(x, 2) for x in vals] for d, vals in day_acc.items()}

    conn = get_conn()
    try:
        cur = conn.cursor()

        # 2. Process DSPM Operating (Function 3 + Data processing_DSPM)
        dspm_codes = sorted(set(dspm_op.keys()) | set(a30_totals.keys()))
        dspm_cspk_lookup: Dict[str, Dict[str, Any]] = {}
        for code in dspm_codes:
            rows = dspm_op.get(code) or []
            master = tba_map.get(code, {})
            ten = dspm_names.get(code) or master.get("ten_tba") or ""
            ten_dstb = master.get("ten_tba") or ""
            tba_xt = master.get("ma_phu") or ""
            xt = master.get("xt") or (tba_xt.replace(" ", "/") if ("TAN" in tba_xt or "AMY" in tba_xt) else "")
            tai_san = master.get("tai_san") or ("Đầu nguồn" if code.startswith(("CT08", "PC08AA")) else "Khác")
            sdm = master.get("sdm")
            idm = idm_map.get(("3 pha", float(sdm))) if sdm else None

            va_max = vb_max = vc_max = 0.0
            va_min = vb_min = vc_min = 0.0
            ia_max = ib_max = ic_max = 0.0
            sum_ia = sum_ib = sum_ic = 0.0
            cnt_ia = cnt_ib = cnt_ic = 0
            p_max = q_at_pmax = 0.0
            time_u_max = time_i_max = time_s_max = ""
            i_rows: List[Tuple[float, float, float, str]] = []
            over_15 = 0
            valid_i3 = 0

            for r in rows:
                ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                va, vb, vc = _f(r.get("V_AD")), _f(r.get("V_BD")), _f(r.get("V_CD"))
                if va is not None:
                    if va > va_max: va_max = va
                    if va_min == 0 or va < va_min: va_min = va
                if vb is not None:
                    if vb > vb_max: vb_max = vb
                    if vb_min == 0 or vb < vb_min: vb_min = vb
                if vc is not None:
                    if vc > vc_max: vc_max = vc
                    if vc_min == 0 or vc < vc_min: vc_min = vc

                ia, ib, ic = _f(r.get("A_A_EX")), _f(r.get("A_B_EX")), _f(r.get("A_C_EX"))
                if ia is not None:
                    if ia > ia_max: ia_max = ia
                    if ia > 0: sum_ia += ia; cnt_ia += 1
                if ib is not None:
                    if ib > ib_max: ib_max = ib
                    if ib > 0: sum_ib += ib; cnt_ib += 1
                if ic is not None:
                    if ic > ic_max: ic_max = ic
                    if ic > 0: sum_ic += ic; cnt_ic += 1

                if ia and ib and ic and ia > 0 and ib > 0 and ic > 0:
                    valid_i3 += 1
                    _, pct = _calc_i0(ia, ib, ic)
                    if pct > 15.0:
                        over_15 += 1
                    i_rows.append((ia, ib, ic, ts))

                ap = _f(r.get("AP_T"))
                rp = _f(r.get("RP_T")) or 0.0
                if ap is not None and ap > p_max:
                    p_max = ap
                    q_at_pmax = rp
                    time_s_max = ts

            abs_u = max(va_max, vb_max, vc_max)
            abs_i = max(ia_max, ib_max, ic_max)
            for r in rows:
                ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                if not time_u_max and abs_u > 0 and abs_u in (_f(r.get("V_AD")), _f(r.get("V_BD")), _f(r.get("V_CD"))):
                    time_u_max = ts
                if not time_i_max and abs_i > 0 and abs_i in (_f(r.get("A_A_EX")), _f(r.get("A_B_EX")), _f(r.get("A_C_EX"))):
                    time_i_max = ts

            ia_tb = round(sum_ia / cnt_ia, 2) if cnt_ia else 0.0
            ib_tb = round(sum_ib / cnt_ib, 2) if cnt_ib else 0.0
            ic_tb = round(sum_ic / cnt_ic, 2) if cnt_ic else 0.0
            io_max, io_pct = _calc_i0(ia_max, ib_max, ic_max)
            ty_le_15 = round((over_15 / valid_i3) * 100.0, 2) if valid_i3 else 0.0
            opt = _find_optimal_phase(i_rows, ia_tb, ib_tb, ic_tb, scale=1.0)

            s_max = round(math.sqrt(p_max * p_max + q_at_pmax * q_at_pmax), 2) if p_max > 0 else 0.0
            mang_tai_pct, dg_smax = _classify_smax(s_max, sdm, tai_san)

            # Do not evaluate 22kV/110kV medium-voltage feeders against 418V low-voltage threshold
            if tai_san == "Đầu nguồn" or abs_u > 1000.0:
                dg_u = "Trung/Cao áp (22kV+)"
            else:
                dg_u = "Điện áp max vượt 10% so với quy định" if abs_u > 418 else "Bình thường"

            if tai_san == "Đầu nguồn":
                qt_cd = "Đầu nguồn / XT"
            elif idm:
                qt_cd = "Quá tải cuộn dây" if max(ia_max, ib_max, ic_max) > idm else "Bình thường"
            else:
                qt_cd = "Công tơ KH"

            dg_mcb = _classify_mcb(io_pct)

            pg, pn, qg, qn, spike_cnt = a30_totals.get(code, (0.0, 0.0, 0.0, 0.0, 0))
            thieu_q = round((qg / pg) * 100.0, 2) if pg > 0 else 0.0
            du_q = round((qn / pg) * 100.0, 2) if pg > 0 else 0.0
            dg_cspk = "Xấu" if (thieu_q > 19.0 or du_q > 1.9) else "Bình thường"
            tt_cspk = "Dư bù" if du_q > 2.0 else ("Thiếu bù" if thieu_q > 19.0 else "Bình thường")
            vi_tri = "Có dàn bù" if code in bu_set else "Cần kiểm tra lại"

            dspm_cspk_lookup[code] = {
                "xt": xt, "pg": pg, "pn": pn, "qg": qg, "qn": qn,
                "thieu_q": thieu_q, "du_q": du_q, "dg": dg_cspk,
                "days": a30_days.get(code, {}),
            }

            q_meta = json.dumps({"spikes_filtered": spike_cnt}, ensure_ascii=False) if spike_cnt > 0 else None

            cur.execute(
                """
                INSERT INTO tba_metrics (
                    run_id, he_thong, ma_diem_do, ten_diem_do, ten_dstb, tba_xt, xt, tai_san, hsn, loai_mba, sdm, idm,
                    va_max, vb_max, vc_max, va_min, vb_min, vc_min, time_u_max, danh_gia_u,
                    ia_max, ib_max, ic_max, ia_tb, ib_tb, ic_tb, time_i_max, qua_tai_cuon_day,
                    p_max, q_theo_pmax, s_max, time_s_max, mang_tai_pct, danh_gia_smax,
                    io_max, io_pct, ty_le_io_15, danh_gia_mcb, optimal_json,
                    q_giao_tong, q_nhan_tong, p_giao_tong, p_nhan_tong, thieu_q_pct, du_q_pct,
                    danh_gia_cspk, tinh_trang_cspk, vi_tri_bu, q_ngay_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, "DSPM", code, ten, ten_dstb, tba_xt, xt, tai_san, 1.0, "3 pha", sdm, idm,
                    round(va_max, 2), round(vb_max, 2), round(vc_max, 2),
                    round(va_min, 2), round(vb_min, 2), round(vc_min, 2),
                    time_u_max, dg_u,
                    round(ia_max, 2), round(ib_max, 2), round(ic_max, 2), ia_tb, ib_tb, ic_tb, time_i_max, qt_cd,
                    round(p_max, 2), round(q_at_pmax, 2), s_max, time_s_max, mang_tai_pct, dg_smax,
                    io_max, io_pct, ty_le_15, dg_mcb, json.dumps(opt, ensure_ascii=False) if opt else None,
                    qg, qn, pg, pn, thieu_q, du_q, dg_cspk, tt_cspk, vi_tri, q_meta,
                ),
            )

        # 3. Process RF SPIDER (Function 4 & 5 + Data processing_RF + CHI TIẾT Q TBA SPIDER_KQ)
        all_rf_days = set()
        for rows in spider_tsvh.values():
            for r in rows or []:
                dt = _parse_ts(r.get("NGAYGIO") or r.get("TIME"))
                if dt:
                    all_rf_days.add(dt.strftime("%Y-%m-%d"))
        top3_rf_days = sorted(all_rf_days, reverse=True)[:3]
        while len(top3_rf_days) < 3:
            top3_rf_days.append(d_n1)

        for code, rows in spider_tsvh.items():
            master = tba_map.get(code, {})
            meta = spider_meta.get(code, {})
            ten = str(meta.get("TEN_DIEMDO") or meta.get("TenDiemDo") or master.get("ten_tba") or "")
            ten_dstb = master.get("ten_tba") or ""
            tba_xt = master.get("ma_phu") or ""
            xt = master.get("xt") or ""
            tai_san = master.get("tai_san") or "Khác"
            hsn = _f(meta.get("HSN") or meta.get("hsn")) or 1.0
            sdm = master.get("sdm")

            va_max = vb_max = vc_max = 0.0
            ia_max = ib_max = ic_max = 0.0
            sum_ia = sum_ib = sum_ic = 0.0
            cnt_i3 = 0
            p_max = s_max_raw = 0.0
            time_u_max = time_i_max = time_s_max = ""
            over_15 = 0
            i_rows: List[Tuple[float, float, float, str]] = []
            q_by_day: Dict[str, List[Tuple[datetime, float, float]]] = {}

            for r in rows or []:
                ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                dt_obj = _parse_ts(ts)
                va, vb, vc = _f(r.get("VOL_PHASE_A")), _f(r.get("VOL_PHASE_B")), _f(r.get("VOL_PHASE_C"))
                if va and va > va_max: va_max = va
                if vb and vb > vb_max: vb_max = vb
                if vc and vc > vc_max: vc_max = vc

                ia, ib, ic = _f(r.get("CUR_PHASE_A")), _f(r.get("CUR_PHASE_B")), _f(r.get("CUR_PHASE_C"))
                if ia and ia > ia_max: ia_max = ia
                if ib and ib > ib_max: ib_max = ib
                if ic and ic > ic_max: ic_max = ic
                if ia and ib and ic and ia > 0 and ib > 0 and ic > 0:
                    cnt_i3 += 1
                    sum_ia += ia; sum_ib += ib; sum_ic += ic
                    _, pct = _calc_i0(ia, ib, ic)
                    if pct > 15.0:
                        over_15 += 1
                    i_rows.append((ia, ib, ic, ts))

                pa = _f(r.get("ACTIVE_POWER_PHASE_A")) or 0.0
                pb = _f(r.get("ACTIVE_POWER_PHASE_B")) or 0.0
                pc = _f(r.get("ACTIVE_POWER_PHASE_C")) or 0.0
                tot_p = pa + pb + pc
                if tot_p > p_max:
                    p_max = tot_p

                ca, cb, cc = _f(r.get("COSPHI_PHASE_A")), _f(r.get("COSPHI_PHASE_B")), _f(r.get("COSPHI_PHASE_C"))
                tot_s = 0.0
                for p_v, c_v in ((pa, ca), (pb, cb), (pc, cc)):
                    if c_v and abs(c_v) > 0.01:
                        tot_s += p_v / c_v
                if tot_s > s_max_raw:
                    s_max_raw = tot_s
                    time_s_max = ts

                qg_v = _f(r.get("VC") or r.get("C1") or r.get("QGIAO"))
                qn_v = _f(r.get("EX_VC") or r.get("C2") or r.get("QNHAN"))
                if dt_obj and (qg_v is not None or qn_v is not None):
                    q_by_day.setdefault(dt_obj.strftime("%Y-%m-%d"), []).append((dt_obj, qg_v or 0.0, qn_v or 0.0))

            for r in rows or []:
                ts = str(r.get("NGAYGIO") or r.get("TIME") or "")
                if not time_u_max and max(va_max, vb_max, vc_max) > 0:
                    if any(v and abs(v - max(va_max, vb_max, vc_max)) < 0.01 for v in (_f(r.get("VOL_PHASE_A")), _f(r.get("VOL_PHASE_B")), _f(r.get("VOL_PHASE_C")))):
                        time_u_max = ts
                if not time_i_max and max(ia_max, ib_max, ic_max) > 0:
                    if any(v and abs(v - max(ia_max, ib_max, ic_max)) < 0.01 for v in (_f(r.get("CUR_PHASE_A")), _f(r.get("CUR_PHASE_B")), _f(r.get("CUR_PHASE_C")))):
                        time_i_max = ts

            ia_h, ib_h, ic_h = round(ia_max * hsn, 2), round(ib_max * hsn, 2), round(ic_max * hsn, 2)
            s_max = round(s_max_raw * hsn, 2)
            p_max_h = round(p_max * hsn, 2)
            loai_mba = "1 pha" if sum(1 for v in (va_max, vb_max, vc_max) if v > 0) == 1 else "3 pha"
            idm = idm_map.get((loai_mba, float(sdm))) if sdm else None

            io_max, io_pct = _calc_i0(ia_h, ib_h, ic_h)
            ty_le_15 = round((over_15 / cnt_i3) * 100.0, 2) if cnt_i3 else 0.0
            opt = _find_optimal_phase(i_rows, sum_ia / cnt_i3, sum_ib / cnt_i3, sum_ic / cnt_i3, scale=hsn) if cnt_i3 else None

            mang_tai_pct, dg_smax = _classify_smax(s_max, sdm, tai_san)
            dg_u = "Điện áp max vượt 10% so với quy định" if max(va_max, vb_max, vc_max) > 242 else "Bình thường"
            qt_cd = "Quá tải cuộn dây" if (idm and max(ia_h, ib_h, ic_h) > idm) else ("Công tơ KH" if not idm else "Bình thường")
            dg_mcb = _classify_mcb(io_pct)
            vi_tri = "Có dàn bù" if code in bu_set else "Cần kiểm tra lại"

            q_ngay = {}
            for idx, d in enumerate(top3_rf_days):
                pts = sorted(q_by_day.get(d, []), key=lambda x: x[0])
                if len(pts) >= 2:
                    dt_hours = max(0.1, (pts[-1][0] - pts[0][0]).total_seconds() / 3600.0)
                    qg_tb = max(0.0, (pts[-1][1] - pts[0][1]) / dt_hours) * hsn
                    qn_tb = max(0.0, (pts[-1][2] - pts[0][2]) / dt_hours) * hsn
                    qg_day = round(qg_tb * 24.0, 2)
                    qn_day = round(qn_tb * 24.0, 2)
                else:
                    qg_tb = qn_tb = qg_day = qn_day = 0.0
                q_ngay[f"d{idx}"] = {"date": d, "q_giao_tb": round(qg_tb, 4), "q_nhan_tb": round(qn_tb, 4), "q_giao": qg_day, "q_nhan": qn_day}

            tt_cspk = (
                "Dư bù" if any(v["q_nhan"] > 10 for v in q_ngay.values())
                else ("Thiếu bù" if any(v["q_giao"] > 20 for v in q_ngay.values()) else "Bình thường")
            )

            cur.execute(
                """
                INSERT INTO tba_metrics (
                    run_id, he_thong, ma_diem_do, ten_diem_do, ten_dstb, tba_xt, xt, tai_san, hsn, loai_mba, sdm, idm,
                    va_max, vb_max, vc_max, time_u_max, danh_gia_u,
                    ia_max, ib_max, ic_max, time_i_max, qua_tai_cuon_day,
                    p_max, s_max, time_s_max, mang_tai_pct, danh_gia_smax,
                    io_max, io_pct, ty_le_io_15, danh_gia_mcb, optimal_json,
                    tinh_trang_cspk, vi_tri_bu, q_ngay_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, "RF", code, ten, ten_dstb, tba_xt, xt, tai_san, hsn, loai_mba, sdm, idm,
                    round(va_max, 2), round(vb_max, 2), round(vc_max, 2), time_u_max, dg_u,
                    ia_h, ib_h, ic_h, time_i_max, qt_cd,
                    p_max_h, s_max, time_s_max, mang_tai_pct, dg_smax,
                    io_max, io_pct, ty_le_15, dg_mcb, json.dumps(opt, ensure_ascii=False) if opt else None,
                    tt_cspk, vi_tri, json.dumps(q_ngay, ensure_ascii=False),
                ),
            )

        # 4. CSPK by Feeder (exact 13 rows + ĐMT 478_TAN solar compensation + exact EOMONTH forecast)
        dmt_ht_p_nhan = sum((dspm_cspk_lookup.get(c, {}).get("pn") or 0.0) for c in DMT_478_TAN_CODES)
        dmt_n1_p_nhan = sum((dspm_cspk_lookup.get(c, {}).get("days", {}).get(d_n1, [0, 0, 0, 0])[1]) for c in DMT_478_TAN_CODES)
        dmt_n2_p_nhan = sum((dspm_cspk_lookup.get(c, {}).get("days", {}).get(d_n2, [0, 0, 0, 0])[1]) for c in DMT_478_TAN_CODES)

        last_dom = calendar.monthrange(target_date.year, target_date.month)[1]
        remaining_days = max(0, last_dom - target_date.day)
        forecast_factor = max(0, remaining_days - 2)

        feeder_entries = xt_list if xt_list else [{"stt": i + 1, "xt": v["xt"] or k, "ma_diem_do": k} for i, (k, v) in enumerate(dspm_cspk_lookup.items()) if k.startswith("CT08")]
        xt_tot = xt_xau = 0

        for entry in feeder_entries:
            code = entry["ma_diem_do"]
            info = dspm_cspk_lookup.get(code)
            if not info:
                pg = pn = qg = qn = thieu_q = du_q = 0.0
                dg = "Chưa có dữ liệu"
                d1 = d2 = [0.0, 0.0, 0.0, 0.0]
            else:
                pg, pn, qg, qn = info["pg"], info["pn"], info["qg"], info["qn"]
                d1 = list(info["days"].get(d_n1, [0.0, 0.0, 0.0, 0.0]))
                d2 = list(info["days"].get(d_n2, [0.0, 0.0, 0.0, 0.0]))

                # Exact ĐMT 478_TAN adjustment from KẾT QUẢ CSPK!D5 & X5:
                # P_giao_478 = P_giao_CT0802008 + SUM(P_nhan_DMT) - P_nhan_CT0802008
                if code == "CT0802008":
                    pg = round(max(0.0, pg + dmt_ht_p_nhan - pn), 2)
                    d1[0] = round(max(0.0, d1[0] + dmt_n1_p_nhan - d1[1]), 2)
                    d2[0] = round(max(0.0, d2[0] + dmt_n2_p_nhan - d2[1]), 2)

                thieu_q = round((qg / pg) * 100.0, 2) if pg > 0 else 0.0
                du_q = round((qn / pg) * 100.0, 2) if pg > 0 else 0.0
                dg = "Xấu" if (thieu_q > 19.0 or du_q > 1.9) else "Bình thường"

            # Count official feeder KPI (rows with STT 1..10 excluding 486/TAN & 481/AMY if needed, or all numbered rows with data)
            if entry.get("stt") is not None and pg > 0 and code not in ("CT0802011", "CT0808481"):
                if dg == "Bình thường":
                    xt_tot += 1
                elif dg == "Xấu":
                    xt_xau += 1

            db_pg = round(pg + d1[0] * forecast_factor, 2)
            db_pn = round(pn + d1[1] * forecast_factor, 2)
            db_qg = round(qg + d1[2] * forecast_factor, 2)
            db_qn = round(qn + d1[3] * forecast_factor, 2)
            db_th = round((db_qg / db_pg) * 100.0, 2) if db_pg > 0 else 0.0
            db_du = round((db_qn / db_pg) * 100.0, 2) if db_pg > 0 else 0.0
            db_dg = "Chưa có dữ liệu" if db_pg == 0 else ("Xấu" if (db_th > 19.0 or db_du > 1.9) else "Bình thường")

            def _pct(q: float, p: float) -> float:
                return round((q / p) * 100.0, 2) if p > 0 else 0.0

            n1_th, n1_du = _pct(d1[2], d1[0]), _pct(d1[3], d1[0])
            n2_th, n2_du = _pct(d2[2], d2[0]), _pct(d2[3], d2[0])
            n1_dg = "Chưa có dữ liệu" if d1[0] == 0 else ("Xấu" if (n1_th > 19 or n1_du > 1.9) else "Bình thường")
            n2_dg = "Chưa có dữ liệu" if d2[0] == 0 else ("Xấu" if (n2_th > 19 or n2_du > 1.9) else "Bình thường")

            cur.execute(
                """
                INSERT INTO cspk_xt_metrics (
                    run_id, stt, xt, ma_diem_do,
                    ht_p_giao, ht_p_nhan, ht_q_giao, ht_q_nhan, ht_thieu_pct, ht_du_pct, ht_danh_gia,
                    db_p_giao, db_p_nhan, db_q_giao, db_q_nhan, db_thieu_pct, db_du_pct, db_danh_gia,
                    n1_p_giao, n1_p_nhan, n1_q_giao, n1_q_nhan, n1_thieu_pct, n1_du_pct, n1_danh_gia,
                    n2_p_giao, n2_p_nhan, n2_q_giao, n2_q_nhan, n2_thieu_pct, n2_du_pct, n2_danh_gia
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, entry.get("stt"), entry["xt"], code,
                    pg, pn, qg, qn, thieu_q, du_q, dg,
                    db_pg, db_pn, db_qg, db_qn, db_th, db_du, db_dg,
                    d1[0], d1[1], d1[2], d1[3], n1_th, n1_du, n1_dg,
                    d2[0], d2[1], d2[2], d2[3], n2_th, n2_du, n2_dg,
                ),
            )

        kh_kpi = xt_tot + xt_xau
        kpi_score = 0.0
        if kh_kpi > 0:
            kpi_score = 2.2 if xt_tot == kh_kpi else round(max(1.0, 2.0 * (1.0 + (xt_tot - kh_kpi) / kh_kpi)), 2)

        conn.commit()
        return {
            "dspm_processed": len(dspm_codes),
            "rf_processed": len(spider_tsvh),
            "n1_date": d_n1,
            "n2_date": d_n2,
            "rf_days": top3_rf_days,
            "spikes_filtered": total_spikes,
            "dmt_478_tan_kwh": round(dmt_ht_p_nhan, 2),
            "kpi": {"tot": xt_tot, "xau": xt_xau, "ke_hoach": kh_kpi, "diem": kpi_score},
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
