"""Automated DTXD 2028 Workbook Populator & Financial Audit Exporter (v17 -> v18)."""

from __future__ import annotations

import os
import re
import shutil
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.db.database import get_conn
from app.services.lv_investment_planner import (
    INVESTMENT_UNIT_COSTS,
    calc_financial_metrics,
    compute_feeder_radii_and_lengths,
    evaluate_tba_investment,
    load_annual_energy_metrics,
)
from app.services.lv_conductor_resolver import CONDUCTOR_SPECS
from app.services.lv_transfer import (
    _build_lv_tree_and_bfs,
    _load_station_1p_map,
    _load_station_cosphi,
    _load_station_cutoff_dates,
    _load_station_imbalance,
    _load_station_p95_peak,
    _load_station_peaks,
    _resolve_rolling_30d_window,
)

DEFAULT_DTXD_V17_PATH = r"C:\Users\mrthu\OneDrive\Máy tính\Project đầu tư xây dựng 2028\Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v17.xlsx"
DEFAULT_DTXD_V18_PATH = r"C:\Users\mrthu\OneDrive\Máy tính\Project đầu tư xây dựng 2028\Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v18.xlsx"


def _norm_xt(txt: str) -> str:
    m = re.search(r"(4\d{2})\s*/?\s*(TAN|AMY)", str(txt or "").upper())
    return f"{m.group(1)}{m.group(2)}" if m else ""


def _build_station_matcher(conn: Any) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    rows = conn.execute(
        """
        SELECT m.ma_diem_do, m.ten_tba, m.ma_phu, m.sdm, m.xt, g.lat, g.lon, g.ttht_ma_tram, g.so_cot, g.ttht_ten_tram
        FROM master_tba m LEFT JOIN ttht_tba_gis g ON g.ma_diem_do=m.ma_diem_do
        WHERE m.status='active' AND m.tai_san='Ngành điện'
        """
    ).fetchall()
    by_num_xt: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_num: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        rd = dict(r)
        xt_n = _norm_xt(rd.get("xt") or rd.get("ten_tba") or "")
        nums: set[str] = set()
        for field in (rd.get("ten_tba"), rd.get("ma_phu"), rd.get("so_cot"), rd.get("ttht_ten_tram")):
            for m in re.finditer(r"(?:^|[^0-9])(\d{3,4}[A-Z]?)(?:$|[^0-9])", str(field or "").upper()):
                nums.add(m.group(1))
        for n in nums:
            by_num.setdefault(n, []).append(rd)
            if xt_n:
                by_num_xt[(n, xt_n)] = rd
    return by_num_xt, by_num


def _match_hm_station(
    aw_text: str,
    b_text: str,
    by_num_xt: Dict[Tuple[str, str], Dict[str, Any]],
    by_num: Dict[str, List[Dict[str, Any]]],
) -> Tuple[Optional[Dict[str, Any]], str]:
    xt_hm = _norm_xt(aw_text) or _norm_xt(b_text)
    t_nums = re.findall(r"T\.?\s*(\d{3,4}[A-Z]?)", str(aw_text or "").upper()) or re.findall(
        r"T\.?\s*(\d{3,4}[A-Z]?)", str(b_text or "").upper()
    )
    for n in t_nums:
        if xt_hm and (n, xt_hm) in by_num_xt:
            return by_num_xt[(n, xt_hm)], "Exact (T.xxx + XT)"
        cands = by_num.get(n) or []
        if len(cands) == 1:
            return cands[0], "Unique (T.xxx)"
        if len(cands) > 1 and xt_hm:
            for c in cands:
                if _norm_xt(c.get("xt") or c.get("ten_tba") or "") == xt_hm:
                    return c, "Matched (T.xxx + XT)"
    return None, ""


def export_dtxd_2028_workbook(
    src_path: str = DEFAULT_DTXD_V17_PATH,
    out_path: str = DEFAULT_DTXD_V18_PATH,
) -> Dict[str, Any]:
    """Populate v17.xlsx with real Doxa2/TTHT telemetry & BFS techno-economic outputs into v18.xlsx."""
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Không tìm thấy file gốc: {src_path}")

    shutil.copy2(src_path, out_path)
    wb = openpyxl.load_workbook(out_path)
    ws = wb["PL1-Luoidien-DK2028"]

    conn = get_conn()
    try:
        eff_sd, eff_ed = _resolve_rolling_30d_window(conn)
        cutoffs = _load_station_cutoff_dates(conn)
        peaks = _load_station_peaks(conn, eff_sd, eff_ed, cutoff_dates=cutoffs)
        by_num_xt, by_num = _build_station_matcher(conn)
        sdm_map = {c["ma_diem_do"]: float(c.get("sdm") or 0.0) for lst in by_num.values() for c in lst}
        is1p_map = _load_station_1p_map(conn, sdm_map)

        poles_by_st: Dict[str, List[Dict[str, Any]]] = {}
        for r in conn.execute("SELECT ma_diem_do, so_cot, feeder, lat, lon, lk_prev, lk_next FROM ttht_lv_poles").fetchall():
            poles_by_st.setdefault(r["ma_diem_do"], []).append(dict(r))
        loads_by_st: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for r in conn.execute("SELECT * FROM ttht_lv_pole_loads").fetchall():
            loads_by_st.setdefault(r["ma_diem_do"], {})[r["so_cot"]] = dict(r)

        from app.services.lv_repair_engine import ensure_repair_tables
        ensure_repair_tables(conn)
        eval_cache: Dict[str, Dict[str, Any]] = {}
        audit_rows: List[List[Any]] = []
        fin_rows: List[List[Any]] = []
        filled_counts = {"matched_hm": 0, "ax": 0, "radii": 0, "bc_pmax": 0, "be_cust": 0, "bf_bg": 0, "after_2029": 0, "as_khaitoan": 0}

        rows_child = list(range(12, 94)) + list(range(95, 118))
        for r in rows_child:
            hm_code = str(ws.cell(r, 1).value or "")
            b_txt = str(ws.cell(r, 2).value or "")
            aw_txt = str(ws.cell(r, 49).value or "")
            st, match_mode = _match_hm_station(aw_txt, b_txt, by_num_xt, by_num)
            if not st:
                continue

            filled_counts["matched_hm"] += 1
            code = st["ma_diem_do"]
            sdm = float(st.get("sdm") or 0.0)
            s_max = float(peaks.get(code, 0.0))
            sd_c = eff_sd
            if cutoffs.get(code) and cutoffs[code] > sd_c:
                sd_c = cutoffs[code]
            cosphi = _load_station_cosphi(conn, code, sd_c, eff_ed)
            k_kcb, _ = _load_station_imbalance(conn, code, sd_c, eff_ed)
            is_1p = is1p_map.get(code, False)
            if is_1p:
                k_kcb = 1.0
            energy = load_annual_energy_metrics(conn, code, sdm, sd_c, eff_ed)

            changed_cols: List[str] = []
            # 1) Hiện trạng 2026: AX, AY:BB, BC, BE, BF, BG
            if ws.cell(r, 50).value in (None, "") and sdm > 0:
                ws.cell(r, 50, sdm)
                filled_counts["ax"] += 1
                changed_cols.append("AX(kVA)")

            p_max_kw = round(s_max * cosphi, 1) if s_max > 0 else None
            if ws.cell(r, 55).value in (None, "") and p_max_kw is not None:
                ws.cell(r, 55, p_max_kw)
                filled_counts["bc_pmax"] += 1
                changed_cols.append("BC(Pmax)")

            if ws.cell(r, 57).value in (None, "") and energy["cust_count"] > 0:
                ws.cell(r, 57, energy["cust_count"])
                filled_counts["be_cust"] += 1
                changed_cols.append("BE(KH)")

            if ws.cell(r, 58).value in (None, "") and energy["tba_kwh_yr"] > 0:
                ws.cell(r, 58, energy["tba_kwh_yr"])
                changed_cols.append("BF(ĐN)")
            if ws.cell(r, 59).value in (None, "") and energy["cust_kwh_yr"] > 0:
                ws.cell(r, 59, energy["cust_kwh_yr"])
                filled_counts["bf_bg"] += 1
                changed_cols.append("BG(TP)")

            # Radii & BFS (honor sibling ttht_station_mapping / added_poles when raw ttht_lv_poles has 0 rows)
            from app.services.lv_repair_engine import load_station_poles_and_loads, parse_topo_override
            poles = poles_by_st.get(code) or []
            if not poles:
                poles, _, _ = load_station_poles_and_loads(conn, code)
            ov_r_exp = conn.execute("SELECT override_json FROM lv_topology_overrides WHERE ma_diem_do=?", (code,)).fetchone()
            has_added_exp = bool(ov_r_exp and parse_topo_override(ov_r_exp["override_json"]).get("added_poles"))
            geom = None
            if (poles or has_added_exp) and s_max > 0:
                if code not in eval_cache:
                    try:
                        eval_cache[code] = evaluate_tba_investment(code)
                    except Exception:
                        eval_cache[code] = {}
                ev = eval_cache[code]
                st_ev = ev.get("station") or {}
                radii_dict = st_ev.get("feeder_radii_m") or {}
                r_vals = [radii_dict[k] for k in sorted(radii_dict.keys())][:4]
                if r_vals and ws.cell(r, 51).value in (None, ""):
                    for i_r, rv in enumerate(r_vals):
                        ws.cell(r, 51 + i_r, round(rv, 0))
                    filled_counts["radii"] += 1
                    changed_cols.append("AY:BB(Bán kính)")

                # 2) Sau đầu tư 2029 & Khái toán (for NEW_TBA, UPGRADE_MBA, RECONDUCTOR)
                q_new = ws.cell(r, 17).value
                r_new_kva = ws.cell(r, 18).value
                s_ncs = ws.cell(r, 24).value
                opts = {o["type"]: o for o in (ev.get("options") or [])}
                chosen_opt = None
                if q_new and int(q_new or 0) >= 1:
                    chosen_opt = opts.get("NEW_TBA")
                elif ws.cell(r, 19).value and int(ws.cell(r, 19).value or 0) >= 1:
                    chosen_opt = opts.get("UPGRADE_MBA")
                elif any(kw in b_txt.lower() for kw in ("hạ áp", "tiết diện", "kéo bổ sung")):
                    chosen_opt = opts.get("RECONDUCTOR")

                if chosen_opt:
                    aft = chosen_opt["after"]
                    fin = chosen_opt["financial"]
                    if chosen_opt["type"] == "NEW_TBA":
                        bk_kva = round(sdm + float(r_new_kva or aft.get("new_sdm_kva") or 160.0), 0)
                        bp_pmax = round(float(aft.get("old_p_max_kw", 0)) + float(aft.get("new_p_max_kw", 0)), 1)
                    elif chosen_opt["type"] == "UPGRADE_MBA":
                        bk_kva = round(float(s_ncs or aft.get("sdm_kva") or sdm), 0)
                        bp_pmax = round(float(aft.get("p_max_kw") or (p_max_kw or 0)) * 1.05, 1)
                    else:
                        bk_kva = sdm
                        bp_pmax = round(float(aft.get("p_max_kw") or (p_max_kw or 0)) * 1.05, 1)

                    if ws.cell(r, 62).value in (None, ""):
                        ws.cell(r, 62, f"{aw_txt} (Sau ĐT)" if chosen_opt["type"] != "NEW_TBA" else f"{aw_txt} + Trạm cấy mới")
                    if ws.cell(r, 63).value in (None, ""):
                        ws.cell(r, 63, bk_kva)
                    if ws.cell(r, 64).value in (None, "") and aft.get("max_radius_m"):
                        ws.cell(r, 64, round(float(aft["max_radius_m"]), 0))
                    if ws.cell(r, 68).value in (None, "") and bp_pmax > 0:
                        ws.cell(r, 68, bp_pmax)
                    if ws.cell(r, 70).value in (None, "") and energy["cust_count"] > 0:
                        ws.cell(r, 70, energy["cust_count"])

                    saved_yr = max(0.0, float(chosen_opt.get("saved_loss_kwh_yr") or 0.0))
                    if ws.cell(r, 71).value in (None, "") and energy["tba_kwh_yr"] > 0:
                        # 2029 forecast: +5% commercial demand, minus saved technical losses
                        tp_2029 = round(energy["cust_kwh_yr"] * 1.05, 0) if energy["cust_kwh_yr"] > 0 else 0.0
                        dn_2029 = round(max(tp_2029, energy["tba_kwh_yr"] * 1.05 - saved_yr), 0)
                        ws.cell(r, 71, dn_2029)
                        if tp_2029 > 0:
                            ws.cell(r, 72, tp_2029)
                    filled_counts["after_2029"] += 1
                    changed_cols.append("BK:BT(Sau ĐT 2029)")

                    # Fix T.603B (R98) missing MBA 160kVA cost OR fill blank Khái toán AS
                    cur_as = ws.cell(r, 45).value
                    if (cur_as in (None, "")) or (r == 98 and float(cur_as or 0) < 150.0):
                        ws.cell(r, 45, chosen_opt["capex_tr"])
                        filled_counts["as_khaitoan"] += 1
                        changed_cols.append("AS(Khái toán)")

                    fin_rows.append([
                        r,
                        "CT I" if r < 94 else "CT II",
                        hm_code,
                        b_txt[:80],
                        chosen_opt["type"],
                        ws.cell(r, 45).value or chosen_opt["capex_tr"],
                        round(saved_yr, 0),
                        fin["npv_tr"],
                        fin["bc_ratio"],
                        fin["irr_pct"],
                        fin["payback_years"] if fin["payback_years"] is not None else ">15",
                        "Đạt hiệu quả" if fin["is_feasible"] else "Cần xem xét bổ sung",
                    ])

            audit_rows.append([
                r, hm_code, st["ma_diem_do"], st["ten_tba"], match_mode,
                ", ".join(changed_cols) if changed_cols else "Giữ nguyên (đã đủ / chỉ ĐZ 22kV)",
                f"Pmax={p_max_kw}kW, KH={energy['cust_count']}, TTĐN_đo={energy['loss_pct']}%"
            ])

        # Add Financial Analysis sheet, Audit sheet & 22kV + 0.4kV Gap Proposal sheet
        for sh_name in ("PhanTich_KTTC_NPV_IRR", "DoiChieu_NguonSoLieu", "DeXuat_BoSung_DTXD_2028"):
            if sh_name in wb.sheetnames:
                del wb[sh_name]

        ws_fin = wb.create_sheet("PhanTich_KTTC_NPV_IRR")
        ws_fin.append(["BẢNG PHÂN TÍCH HIỆU QUẢ KINH TẾ - TÀI CHÍNH 15 NĂM (NPV / B/C / IRR / Thv)"])
        ws_fin.append([f"Tham số: Chiết khấu={INVESTMENT_UNIT_COSTS['discount_rate']*100:.2f}%/năm | O&M={INVESTMENT_UNIT_COSTS['om_rate']*100:.1f}% | Giá mua={INVESTMENT_UNIT_COSTS['buy_price_vnd_kwh']:,.0f} đ/kWh | Giá bán={INVESTMENT_UNIT_COSTS['sell_price_vnd_kwh']:,.0f} đ/kWh"])
        ws_fin.append(["Dòng PL1", "Công trình", "Mã HM", "Tên hạng mục", "Phương án", "Khái toán (Tr.đ)", "TTĐN giảm (kWh/năm)", "NPV (Tr.đ)", "B/C", "IRR (%)", "Hoàn vốn (năm)", "Đánh giá"])
        for fr in fin_rows:
            ws_fin.append(fr)

        ws_aud = wb.create_sheet("DoiChieu_NguonSoLieu")
        ws_aud.append(["BẢNG KIỂM TOÁN ĐỐI CHIẾU NGUỒN SỐ LIỆU THỰC TẾ (DOXA2 + TTHT + BFS 0.4kV)"])
        ws_aud.append(["Dòng PL1", "Mã HM", "Mã ĐĐ DB", "Tên TBA DB", "Kiểu khớp", "Các cột đã điền", "Thông số đo xa tóm tắt"])
        for ar in audit_rows:
            ws_aud.append(ar)

        ws_gap = wb.create_sheet("DeXuat_BoSung_DTXD_2028")
        ws_gap.append(["ĐỀ XUẤT BỔ SUNG DANH MỤC ĐTXD 2028 (HẠ ÁP 0.4kV BỊ SÓT + GIẢI TÍCH 10 XUẤT TUYẾN 22kV)"])
        try:
            from app.services.mv_investment_planner import load_mv_snapshot
            snap = load_mv_snapshot()
            lv_gap = snap.get("lv_gap_analysis") or {}
            mv_list = (snap.get("mv_screening") or {}).get("feeders") or []
            ws_gap.append(["A. DANH SÁCH TBA 0.4kV VI PHẠM NẶNG CHƯA CÓ TRONG PL1-Luoidien-DK2028"])
            ws_gap.append(["Mức ưu tiên", "Mã ĐĐ", "Tên TBA", "Xuất tuyến", "Sđm (kVA)", "Tải (%)", "Bán kính (m)", "Sụt áp (%)", "Đề xuất xử lý", "Khái toán (Tr.đ)", "Điểm ưu tiên"])
            for s in (lv_gap.get("missing_urgent_top15") or []):
                ws_gap.append(["Khẩn cấp 2027", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
            for s in (lv_gap.get("missing_plan_top15") or []):
                ws_gap.append(["Kế hoạch 2028", s["ma_diem_do"], s["ten_tba"], s["xt"], s["sdm_kva"], s["load_pct"], s["max_radius_m"], s["max_vdrop_pct"], s["recommended_action"], s.get("est_capex_tr", 0), s["priority_score"]])
            ws_gap.append([])
            ws_gap.append(["B. KẾT QUẢ POWER FLOW 10 XUẤT TUYẾN 22kV (PSS/ADEPT 2027)"])
            ws_gap.append(["Xuất tuyến", "Số TBA", "Chiều dài (km)", "P đỉnh (kW)", "I max (A)", "Tải dây (%)", "Sụt áp 22kV (%)", "Tổn thất ĐZ 22kV (kW)", "Đoạn dây nhỏ/tổn thất cao", "Định hướng 22kV"])
            for f in mv_list:
                note_22 = "Trọng điểm TTĐN 22kV — ưu tiên san tải 22kV & cải tạo dây trần xuống cấp" if f["line_loss_kw"] >= 20.0 else "Vận hành ổn định"
                ws_gap.append([f["xt"], f["tba_count"], f["len_km"], f["p_peak_kw"], f["max_i_a"], f["max_loading_pct"], f["max_mv_vdrop_pct"], f["line_loss_kw"], f["hot_spans_count"], note_22])
        except Exception as _g_exc:
            ws_gap.append([f"Lưu ý: Chưa nạp snapshot 22kV ({_g_exc})"])

        # Clean header styling
        hdr_fill = PatternFill("solid", fgColor="1E3A8A")
        hdr_font = Font(bold=True, color="FFFFFF")
        for sheet_x in (ws_fin, ws_aud, ws_gap):
            sheet_x.cell(1, 1).font = Font(bold=True, size=12, color="1E3A8A")
            hdr_r = 3 if sheet_x in (ws_fin, ws_gap) else 2
            for cell in sheet_x[hdr_r]:
                cell.fill = hdr_fill
                cell.font = hdr_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        wb.save(out_path)
        return {
            "status": "ok",
            "output_path": out_path,
            "filled_counts": filled_counts,
            "financial_items_count": len(fin_rows),
            "audit_items_count": len(audit_rows),
        }
    finally:
        conn.close()
