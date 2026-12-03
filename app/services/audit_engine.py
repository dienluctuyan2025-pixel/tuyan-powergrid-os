import re
from typing import Any, Dict, List, Set

from app.db.database import get_conn


def clean_id(val: Any) -> str:
    """Normalize meter point ID and strip Excel summary rows (SL, Tong cong, So luong)."""
    if val is None:
        return ""
    s = str(val).strip()
    if not s:
        return ""
    if re.match(r"^(SL|TỔNG\s*CỘNG|TONG\s*CONG|SỐ\s*LƯỢNG|SO\s*LUONG)\b", s, re.IGNORECASE):
        return ""
    return s


def run_audit(
    dspm_catalog: List[Dict[str, Any]],
    spider_catalog: List[Dict[str, Any]],
    dspm_active_codes: Set[str],
    spider_active_codes: Set[str],
) -> Dict[str, Any]:
    """
    Replicates & upgrades 'XU LY DATA MA DIEM DO' audit logic:
    - Union of EVN live catalog + active fetched data
    - Cross-check against master_tba (DU LIEU TBA) for missing, virtual, and blank-ID stations.
    """
    conn = get_conn()
    tba_rows = conn.execute("SELECT ma_diem_do, ten_tba, ma_phu, xt FROM master_tba").fetchall()
    conn.close()

    dspm_map: Dict[str, Dict[str, Any]] = {}
    for item in dspm_catalog:
        code = clean_id(item.get("MA_DIEMDO") or item.get("maDiemDo") or item.get("MaDiemDo"))
        if not code:
            continue
        dspm_map[code] = {
            "ma_diem_do": code,
            "ten_diem_do": item.get("TEN_DIEMDO") or item.get("tenDiemDo") or item.get("TenDiemDo") or "",
            "hsn_catalog": item.get("HSN") or item.get("hsn") or 1,
            "source": "Danh mục + Data" if code in dspm_active_codes else "Chỉ có ở Danh mục",
        }
    for code in dspm_active_codes:
        c = clean_id(code)
        if c and c not in dspm_map:
            dspm_map[c] = {
                "ma_diem_do": c,
                "ten_diem_do": "",
                "hsn_catalog": 1,
                "source": "Chỉ có ở Data (Orphan)",
            }

    rf_map: Dict[str, Dict[str, Any]] = {}
    for item in spider_catalog:
        code = clean_id(item.get("MA_DIEMDO") or item.get("maDiemDo") or item.get("MaDiemDo"))
        if not code:
            continue
        rf_map[code] = {
            "ma_diem_do": code,
            "ten_diem_do": item.get("TEN_DIEMDO") or item.get("tenDiemDo") or item.get("TenDiemDo") or "",
            "hsn_catalog": item.get("HSN") or item.get("hsn") or 1,
            "source": "Danh mục + Data" if code in spider_active_codes else "Chỉ có ở Danh mục",
        }
    for code in spider_active_codes:
        c = clean_id(code)
        if c and c not in rf_map:
            rf_map[c] = {
                "ma_diem_do": c,
                "ten_diem_do": "",
                "hsn_catalog": 1,
                "source": "Chỉ có ở Data (Orphan)",
            }

    all_evn_codes = set(dspm_map.keys()) | set(rf_map.keys())

    tba_valid_codes: Set[str] = set()
    tba_khong_co_ma: List[Dict[str, Any]] = []
    tba_trong_ma: List[Dict[str, Any]] = []

    for r in tba_rows:
        code = clean_id(r["ma_diem_do"])
        ten = (r["ten_tba"] or "").strip()
        ma_phu = (r["ma_phu"] or "").strip()
        if not code:
            if ten:
                tba_trong_ma.append(
                    {
                        "ten_tba": ten,
                        "ma_phu": ma_phu,
                        "trang_thai": "Khai báo Tên trạm nhưng chưa nhập Mã điểm đo",
                    }
                )
        else:
            tba_valid_codes.add(code)
            if code not in all_evn_codes:
                tba_khong_co_ma.append(
                    {
                        "ma_diem_do": code,
                        "ten_tba": ten,
                        "ma_phu": ma_phu,
                        "trang_thai": "Mã ảo/rác (không có trong Danh mục & Data EVN)",
                    }
                )

    thieu_tong_hop: List[Dict[str, Any]] = []
    for code in sorted(all_evn_codes - tba_valid_codes):
        sys_name = "DSPM" if code in dspm_map else "RF"
        ten = (dspm_map.get(code) or rf_map.get(code) or {}).get("ten_diem_do", "")
        thieu_tong_hop.append(
            {
                "ma_diem_do": code,
                "ten_diem_do": ten,
                "he_thong": sys_name,
            }
        )

    summary = {
        "tong_dspm": len(dspm_map),
        "tong_rf": len(rf_map),
        "so_thieu_tong_hop": len(thieu_tong_hop),
        "so_ma_ao": len(tba_khong_co_ma),
        "so_trong_ma": len(tba_trong_ma),
    }

    return {
        "summary": summary,
        "details": {
            "thieu_tong_hop": thieu_tong_hop,
            "tba_khong_co_ma": tba_khong_co_ma,
            "tba_trong_ma": tba_trong_ma,
            "dspm_orphan": [v for v in dspm_map.values() if "Orphan" in v["source"]],
            "rf_orphan": [v for v in rf_map.values() if "Orphan" in v["source"]],
        },
    }
