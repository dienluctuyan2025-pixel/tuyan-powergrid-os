import io
import json
from typing import List, Optional

import openpyxl

from app.db.database import get_conn
from app.services.warehouse_engine import query_feeder_period, query_period_analytics


def _save_wb_bytes(wb: openpyxl.Workbook) -> io.BytesIO:
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_run_excel_bytes(rid: int) -> io.BytesIO:
    conn = get_conn()
    tba_rows = [dict(r) for r in conn.execute("SELECT * FROM tba_metrics WHERE run_id = ?", (rid,)).fetchall()]
    xt_rows = [dict(r) for r in conn.execute("SELECT * FROM cspk_xt_metrics WHERE run_id = ?", (rid,)).fetchall()]
    audit_row = conn.execute("SELECT * FROM audit_reports WHERE run_id = ? ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
    conn.close()

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "TBA_Van_Hanh"
    ws1.append([
        "Hệ thống", "Mã điểm đo", "XT", "Tên điểm đo", "Tên ĐSTB", "TBA/XT", "Tài sản", "HSN",
        "Sđm (kVA)", "Smax (kVA)", "% Mang tải", "Đánh giá Smax", "Thời điểm Smax",
        "Iđm (A)", "IA max", "IB max", "IC max", "Quá tải cuộn dây", "Thời điểm Imax",
        "Io (A)", "Io%", "Mất cân bằng pha", "VA max", "VB max", "VC max", "Đánh giá U",
        "Tình trạng CSPK", "Vị trí bù",
    ])
    for r in tba_rows:
        ws1.append([
            r["he_thong"], r["ma_diem_do"], r["xt"], r["ten_diem_do"], r["ten_dstb"], r["tba_xt"], r["tai_san"], r["hsn"],
            r["sdm"], r["s_max"], r["mang_tai_pct"], r["danh_gia_smax"], r["time_s_max"],
            r["idm"], r["ia_max"], r["ib_max"], r["ic_max"], r["qua_tai_cuon_day"], r["time_i_max"],
            r["io_max"], r["io_pct"], r["danh_gia_mcb"], r["va_max"], r["vb_max"], r["vc_max"], r["danh_gia_u"],
            r["tinh_trang_cspk"], r["vi_tri_bu"],
        ])

    ws2 = wb.create_sheet("CSPK_Xuat_Tuyen")
    ws2.append([
        "STT", "Xuất tuyến", "Mã điểm đo",
        "HT P Giao", "HT P Nhận", "HT Q Giao", "HT Q Nhận", "HT % Thiếu", "HT % Dư", "HT Đánh giá",
        "DB P Giao", "DB Q Giao", "DB % Thiếu", "DB % Dư", "DB Đánh giá",
        "N-1 P Giao", "N-1 Q Giao", "N-1 % Thiếu", "N-1 Đánh giá",
        "N-2 P Giao", "N-2 Q Giao", "N-2 % Thiếu", "N-2 Đánh giá",
    ])
    for r in xt_rows:
        ws2.append([
            r["stt"], r["xt"], r["ma_diem_do"],
            r["ht_p_giao"], r["ht_p_nhan"], r["ht_q_giao"], r["ht_q_nhan"], r["ht_thieu_pct"], r["ht_du_pct"], r["ht_danh_gia"],
            r["db_p_giao"], r["db_q_giao"], r["db_thieu_pct"], r["db_du_pct"], r["db_danh_gia"],
            r["n1_p_giao"], r["n1_q_giao"], r["n1_thieu_pct"], r["n1_danh_gia"],
            r["n2_p_giao"], r["n2_q_giao"], r["n2_thieu_pct"], r["n2_danh_gia"],
        ])

    if audit_row:
        details = json.loads(audit_row["details_json"])
        ws3 = wb.create_sheet("Doi_Soat_Thieu_TBA")
        ws3.append(["Mã điểm đo", "Tên điểm đo", "Hệ thống"])
        for x in details.get("thieu_tong_hop", []):
            ws3.append([x.get("ma_diem_do"), x.get("ten_diem_do"), x.get("he_thong")])

        ws4 = wb.create_sheet("Doi_Soat_Ma_Ao")
        ws4.append(["Mã điểm đo", "Tên TBA", "Mã phụ", "Trạng thái"])
        for x in details.get("tba_khong_co_ma", []):
            ws4.append([x.get("ma_diem_do"), x.get("ten_tba"), x.get("ma_phu"), x.get("trang_thai")])

    return _save_wb_bytes(wb)


def build_master_tba_excel_bytes() -> io.BytesIO:
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM master_tba ORDER BY id").fetchall()]
    bu_set = {r["ma_diem_do"] for r in conn.execute("SELECT ma_diem_do FROM master_bu_ha").fetchall()}
    conn.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DU LIEU TBA"
    ws.append([
        "ID", "TT", "MADIEMDO", "TÊN TRẠM BIẾN ÁP", "Source", "Mã phụ (TBA)",
        "XT", "Tài sản", "N.Điện (kVA)", "K.Hàng (kVA)", "Tổng CS (kVA)",
        "HSN", "Dàn bù HT", "Trạng thái", "Đã xác nhận", "Ghi chú",
    ])
    for idx, r in enumerate(rows, start=1):
        ts = r.get("tai_san") or ""
        sdm = r.get("sdm")
        nd = sdm if ts == "Ngành điện" else None
        kh = sdm if ts == "Khách hàng" else None
        code = (r.get("ma_diem_do") or "").strip()
        ws.append([
            r.get("id"), idx, code, r.get("ten_tba"), r.get("source"), r.get("ma_phu"),
            r.get("xt"), ts, nd, kh, sdm, r.get("hsn") or 1.0,
            "Có" if code and code in bu_set else "Không",
            r.get("status"), r.get("verified_flags") or "", r.get("note"),
        ])
    return _save_wb_bytes(wb)


def build_warehouse_excel_bytes(
    start_date: str,
    end_date: str,
    filter_codes: Optional[List[str]] = None,
    filter_summary: Optional[str] = None,
) -> Optional[io.BytesIO]:
    wh = query_period_analytics(start_date, end_date)
    f_res = query_feeder_period(start_date, end_date)
    items = wh.get("items") or []
    if filter_codes is not None:
        allowed = set(filter_codes)
        items = [r for r in items if r.get("ma_diem_do") in allowed]
    if not items and not f_res.get("items"):
        return None

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Phan_Tich_TBA_Ky"
    ws1.append([
        "Điểm Sức Khỏe", "Xếp loại", "Vấn đề chính", "Hệ thống", "Mã điểm đo", "Mã phụ", "XT", "Tên ĐSTB", "Tài sản", "Loại MBA",
        "Số ngày DL", "Số ngày kỳ", "Độ đủ mẫu (%)", "Sđm (kVA)", "Smax Đỉnh (kVA)", "% Mang tải", "Đánh giá Smax",
        "Pmax kỳ (kW)", "P tại đỉnh Smax (kW)", "Qđỉnh (kVar)", "cosφ Đỉnh", "cosφ Kỳ", "Thời điểm Smax",
        "Ngày quá tải", "Ngày ≥80%", "Tần suất ngày ≥80% (%)", "Chuỗi ≥80% liên tiếp (ngày)", "% Thời gian mẫu ≥80%", "Tính chất lặp tải",
        "Hệ số điền đầy (%)", "Khung giờ CĐ TB", "Khung giờ lặp ≥80%", "Khung biểu giá EVN", "Biến động cuối kỳ (%)",
        "Iđm (A)", "% Imax/Iđm", "Pha nặng nhất", "Itb 3 pha (% Iđm)", "Ngày I≥Iđm", "Chuỗi I≥Iđm", "Tính chất lặp dòng",
        "IA đỉnh", "IB đỉnh", "IC đỉnh", "Quá tải cuộn dây", "Thời điểm Imax",
        "Hệ đo áp", "Đánh giá áp", "% Lệch áp (TT05)", "Ngày quá áp >15%", "Ngày cao áp 10-15%", "Ngày thấp áp <-10%",
        "U1 max", "U2 max", "U3 max", "U1 min", "U2 min", "U3 min", "U min tải (V)", "ΔU (V)", "Thời điểm Umax",
        "Mức độ Lệch pha", "Kiểu lệch pha", "Điểm ưu tiên Đảo pha", "Io đỉnh (A)", "Io% đồng thời", "Io% TB kỳ",
        "IA TB kỳ", "IB TB kỳ", "IC TB kỳ", "Mục tiêu (≈A/pha)", "% Giảm tải khi đảo pha", "% TG Io>15%", "Ngày >15%",
        "P Giao (kWh)", "Q Giao (kVarh)", "Q Nhận (kVarh)", "% Thiếu Q", "% Dư Q", "Tình trạng CSPK", "Vị trí bù", "Khuyến nghị kỹ thuật", "Báo Tổ & Hậu kiểm",
    ])
    for r in items:
        pk = f"{str(r['peak_hour']).zfill(2)}h–{str((r['peak_hour'] + 1) % 24).zfill(2)}h" if r["peak_hour"] is not None else ""
        pk_rep = f"{str(r['peak_repeat_hour']).zfill(2)}h–{str((r['peak_repeat_hour'] + 1) % 24).zfill(2)}h ({r.get('peak_repeat_days', 0)}n)" if r.get("peak_repeat_hour") is not None else ""
        ws1.append([
            r["health_score"], r["risk_level"], r.get("issue_type"), r["he_thong"], r["ma_diem_do"], r.get("tba_xt"), r["xt"],
            r["ten_dstb"], r["tai_san"], r.get("loai_mba"), r["days_total"], r.get("expected_days"), r.get("completeness_pct"),
            r["sdm"], r["s_max"], r["mang_tai_pct"], r["danh_gia_smax"],
            r["p_max"], r.get("p_at_smax"), r.get("q_at_smax"), r.get("cosphi"), r.get("cosphi_ky"), r.get("time_s_max"),
            r["days_overload"], r["days_full_load"], r.get("freq_day_pct"), r.get("max_streak_full"), r.get("freq_sample_pct"), r.get("recurrence_level"),
            r["load_factor_pct"], pk, pk_rep, r.get("peak_band"), r["trend_smax_pct"],
            r["idm"], r["i_pct"], r.get("i_max_phase"), r.get("i_avg_pct"), r.get("days_i_overload"), r.get("max_streak_i"), r.get("recurrence_i_level"),
            r.get("ia_max"), r.get("ib_max"), r.get("ic_max"), r["qua_tai_cuon_day"], r.get("time_i_max"),
            r.get("u_mode"), r.get("danh_gia_u"), r.get("u_dev_pct"), r.get("days_severe_overvolt"), r.get("days_overvolt"), r.get("days_undervolt"),
            r["va_max"], r["vb_max"], r["vc_max"], r.get("va_min"), r.get("vb_min"), r.get("vc_min"), r.get("u_min"), r.get("delta_u"), r.get("time_u_max"),
            r.get("danh_gia_mcb"), r.get("unb_pattern"), r.get("unb_priority_score"), r.get("io_max"), r["io_pct"], r.get("io_pct_avg"), r.get("avg_ia"), r.get("avg_ib"), r.get("avg_ic"), r.get("i_avg_3"), r.get("load_reduction_pct"), r["ty_le_io_15"], r.get("days_unbalance"),
            r.get("p_giao_tong"), r.get("q_giao_tong"), r.get("q_nhan_tong"), r.get("thieu_q_pct"), r.get("du_q_pct"),
            r["tinh_trang_cspk"], r["vi_tri_bu"], " | ".join(r.get("recommendations") or []), r.get("rem_overall_label") or "Chưa xử lý",
        ])

    ws2 = wb.create_sheet("CSPK_Xuat_Tuyen_Ky")
    ws2.append(["STT", "Xuất tuyến", "Mã điểm đo", "Số ngày", "P Giao (kWh)", "P Nhận (kWh)", "Q Giao (kVarh)", "Q Nhận (kVarh)", "% Thiếu", "% Dư", "Đánh giá"])
    for x in f_res.get("items") or []:
        ws2.append([x["stt"], x["xt"], x["ma_diem_do"], x["days"], x["p_giao"], x["p_nhan"], x["q_giao"], x["q_nhan"], x["thieu_pct"], x["du_pct"], x["danh_gia"]])

    if filter_summary:
        ws3 = wb.create_sheet("Tieu_Chi_Loc")
        ws3.append(["Kỳ phân tích", f"{start_date} -> {end_date}"])
        ws3.append(["Số TBA xuất ra", len(items)])
        ws3.append(["Tiêu chí Siêu bộ lọc", filter_summary])

    return _save_wb_bytes(wb)


def build_cspk_dispatch_excel_bytes(start_date: str, end_date: str) -> io.BytesIO:
    """Build 5-sheet engineering dispatch workbook for reactive power (CSPK) operations."""
    d = query_feeder_period(start_date, end_date)
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = "1_Xuat_Tuyen_3KhungGio"
    ws1.append([
        "STT", "Xuất tuyến", "Mã ĐĐ", "Số ngày", "P Giao (kWh)", "Q Giao (kVarh)", "Q Nhận (kVarh)", "cosφ kỳ",
        "Đêm P(kW)", "Đêm Qg(kVar)", "Đêm Qn(kVar)", "Nắng P(kW)", "Nắng Qg(kVar)", "Nắng Qn(kVar)",
        "CĐ Tối P(kW)", "CĐ Tối Qg(kVar)", "CĐ Tối Qn(kVar)", "T2-T6 Qn(kVar)", "T7-CN Qn(kVar)",
        "Đỉnh Qn (kVar)", "Giờ đỉnh Qn", "Giờ Qn/24h", "Tổn thất Q (kWh)", "Lịch đóng/cắt tụ tối ưu",
        "Bẫy cosφ ĐMTMN", "Chế độ vận hành", "Phương án Trung áp", "Phương án Khách hàng", "Phương án TBA Ngành điện",
    ])
    for x in d.get("items") or []:
        ws1.append([
            x["stt"], x["xt"], x["ma_diem_do"], x["days"], x["p_giao"], x["q_giao"], x["q_nhan"], x["cosphi_ky"],
            x["night_p_kw"], x["night_qg_kvar"], x["night_qn_kvar"],
            x["solar_p_kw"], x["solar_qg_kvar"], x["solar_qn_kvar"],
            x["peak_p_kw"], x["peak_qg_kvar"], x["peak_qn_kvar"],
            x.get("wd_qn_kvar"), x.get("we_qn_kvar"),
            x.get("max_qn_kvar"), x.get("peak_qn_hour"), x.get("reverse_q_hours"),
            x.get("q_loss_kwh"), x.get("opt_schedule"), "Có" if x.get("solar_cos_trap") else "Không",
            x.get("op_state"), x.get("mv_plan"), x.get("kh_plan"), x.get("tba_plan"),
        ])

    ws2 = wb.create_sheet("2_Nguon_Phat_Nguoc_Q")
    ws2.append(["Mã ĐĐ", "Số hiệu & Tên TBA/KH", "Xuất tuyến", "Tài sản", "P Giao (kWh)", "Q Nhận (kVarh)", "Qn TB (kVar)", "Umax (V)", "Lệch áp (%)", "Phương án xử lý"])
    for r in d.get("overcomp_sources") or []:
        ws2.append([r["ma_diem_do"], r["ten_dstb"], r["xt"], r["tai_san"], r["p_giao_tong"], r["q_nhan_tong"], r["q_nhan_kvar"], r["u_max_all"], r["u_dev_pct"], r["action_plan"]])

    ws3 = wb.create_sheet("3_Tu_Su_Co_&_Chua_KB")
    ws3.append(["Loại cảnh báo", "Mã ĐĐ", "Số hiệu & Tên TBA", "Xuất tuyến", "Sđm (kVA)", "P Giao (kWh)", "Q Giao (kVarh)", "Q Nhận (kVarh)", "cosφ kỳ", "Phương án xử lý"])
    for r in d.get("dead_caps") or []:
        ws3.append(["Tụ nghi sự cố", r["ma_diem_do"], r["ten_dstb"], r["xt"], r["sdm"], r["p_giao_tong"], r["q_giao_tong"], r["q_nhan_tong"], r["cosphi_ky"], r["action_plan"]])
    for r in d.get("unreported_caps") or []:
        ws3.append(["Tụ chưa khai báo Master", r["ma_diem_do"], r["ten_dstb"], r["xt"], "", r["p_giao_tong"], r["q_giao_tong"], r["q_nhan_tong"], "", r["action_plan"]])

    ws4 = wb.create_sheet("4_TBA_Thieu_Bu_Tai_Cao")
    ws4.append(["Mã ĐĐ", "Số hiệu & Tên TBA", "Xuất tuyến", "Sđm (kVA)", "% Tải hiện tại", "% Tải sau bù", "Giải phóng MBA (kVA)", "% Iđm", "% Thiếu Q", "cosφ kỳ", "Bù đề xuất (+kVar)", "% Giảm tổn thất ΔP", "Phương án bù"])
    for r in d.get("undercomp_heavy") or []:
        ws4.append([r["ma_diem_do"], r["ten_dstb"], r["xt"], r["sdm"], r["mang_tai_pct"], r.get("new_load_pct"), r.get("freed_kva"), r["i_pct"], r["thieu_q_pct"], r["cosphi_ky"], r["kvar_need"], r.get("loss_drop_pct"), r["action_plan"]])

    ws5 = wb.create_sheet("5_Bien_Dong_Nong_3Ngay")
    ws5.append(["Loại biến động", "Mã ĐĐ", "Số hiệu & Tên TBA", "Xuất tuyến", "Tài sản", "Nền 14 ngày", "3 ngày gần nhất", "Cảnh báo & Hành động"])
    for r in d.get("recent_anomalies") or []:
        ws5.append([r["kind"], r["ma_diem_do"], r["ten_dstb"], r["xt"], r["tai_san"], r["base_val"], r["recent_val"], r["action_plan"]])

    return _save_wb_bytes(wb)
