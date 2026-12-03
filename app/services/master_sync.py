import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn, log_audit, record_asset_version
from app.services.audit_engine import clean_id

CORP_KEYWORDS = (
    "công ty", "tnhh", "cổ phần", "cp ", "htx", "hợp tác xã", "doanh nghiệp",
    "nhà máy", "xí nghiệp", "ubnd", "trường", "bệnh viện", "trung tâm y tế",
    "bưu điện", "viễn thông", "petrolimex", "hộ kinh doanh", "trang trại",
)


def _extract_codes(ten: str, is_feeder: bool) -> Tuple[str, str]:
    """Extract secondary station code (T.xxx / 477 TAN) and clean station name."""
    if is_feeder:
        return ten.strip(), ten.strip()

    m_t = re.search(r"\b(T\.\d{2,4}[A-Z]?)\b", ten, re.IGNORECASE)
    m_e = re.search(r"\b(E\d{2,4}[A-Z]?)\b", ten, re.IGNORECASE)
    ma_phu = m_t.group(1).upper() if m_t else (f"T.{m_e.group(1)[1:].upper()}" if m_e else "")

    clean_name = ten.strip()
    if m_e and clean_name.upper().startswith(m_e.group(1).upper()):
        clean_name = re.sub(r"^E\d{2,4}[A-Z]?\s*[-–]\s*", "", clean_name, flags=re.IGNORECASE).strip()
    return ma_phu, clean_name or ten.strip()


def _classify_asset(code: str, ten: str, tchat_ddo: str, is_rf: bool) -> str:
    tc = tchat_ddo.upper()
    low = ten.lower()
    if code.startswith(("CT08", "PC08AA")):
        return "Đầu nguồn"
    if tc == "CC":
        return "Ngành điện"
    if tc in ("CD", "KH"):
        return "Khách hàng"
    if tc == "RG":
        return "Ranh giới"
    if tc == "DN":
        return "Đầu nguồn" if code.startswith("CT") else "Khách hàng"
    if is_rf:
        return "Khách hàng" if any(k in low for k in CORP_KEYWORDS) else "Ngành điện"
    return "Khách hàng" if any(k in low for k in CORP_KEYWORDS) else "Ngành điện"


def sync_master_from_evn(dspm_cat: List[Dict[str, Any]], spider_cat: List[Dict[str, Any]]) -> Dict[str, int]:
    """
    Auto-detect new meters from EVN live catalog, classify TaiSan/MaPhu,
    infer XT/Sdm from existing stations with same T.xxx, and flag inactive meters.
    """
    now_str = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    cur = conn.cursor()

    existing_rows = [dict(r) for r in cur.execute("SELECT * FROM master_tba").fetchall()]
    by_code: Dict[str, Dict[str, Any]] = {}
    by_maphu: Dict[str, List[Dict[str, Any]]] = {}
    for r in existing_rows:
        c = clean_id(r.get("ma_diem_do"))
        if c:
            by_code[c] = r
        mp = (r.get("ma_phu") or "").strip().upper()
        if mp:
            by_maphu.setdefault(mp, []).append(r)

    evn_items: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for x in dspm_cat:
        c = clean_id(x.get("MaDiemDo") or x.get("MA_DIEMDO"))
        if c:
            evn_items[c] = ("DSPM", x)
    for x in spider_cat:
        c = clean_id(x.get("MaDiemDo") or x.get("MA_DIEMDO"))
        if c and c not in evn_items:
            evn_items[c] = ("SPIDER", x)

    evn_codes = set(evn_items.keys())
    added = 0
    reactivated = 0
    marked_inactive = 0

    for code, (src, item) in evn_items.items():
        if code in by_code:
            row = by_code[code]
            updates = []
            params: List[Any] = []
            if not row.get("source"):
                updates.append("source=?"); params.append(src)
            try:
                evn_hsn = float(item.get("HSN") or 1.0)
            except Exception:
                evn_hsn = 1.0
            if evn_hsn > 1.0 and float(row.get("hsn") or 1.0) == 1.0:
                updates.append("hsn=?"); params.append(evn_hsn)
            if row.get("status") == "inactive_on_evn":
                updates.append("status=?"); params.append("active")
                reactivated += 1
            if updates:
                updates.append("updated_at=?"); params.append(now_str)
                params.append(row["id"])
                cur.execute(f"UPDATE master_tba SET {', '.join(updates)} WHERE id=?", params)
            continue

        # New meter not yet in DU LIEU TBA -> Auto-classify & infer
        raw_ten = str(item.get("TenDiemDo") or item.get("TEN_DIEMDO") or "").strip()
        tc = str(item.get("TchatDdo") or "").strip()
        is_rf = (src == "SPIDER")
        tai_san = _classify_asset(code, raw_ten, tc, is_rf)
        is_feeder = (tai_san == "Đầu nguồn")
        ma_phu, clean_ten = _extract_codes(raw_ten, is_feeder)

        xt_guess = ""
        sdm_guess: Optional[float] = None
        note_parts = [f"Tự động thêm từ EVN ({src}, Tchat={tc or 'RF'})"]

        if ma_phu and ma_phu.upper() in by_maphu:
            peers = by_maphu[ma_phu.upper()]
            xt_guess = next((p["xt"] for p in peers if p.get("xt")), "")
            if xt_guess:
                note_parts.append(f"Tự suy XT từ {ma_phu}")
            # If same station T.xxx has an old meter missing on EVN and same TaiSan -> inherit Sdm
            replaced_peer = next(
                (p for p in peers if p.get("sdm") and p.get("tai_san") == tai_san and clean_id(p.get("ma_diem_do")) not in evn_codes),
                None,
            )
            if replaced_peer:
                sdm_guess = replaced_peer["sdm"]
                note_parts.append(f"Nghi thay công tơ mã cũ {replaced_peer['ma_diem_do']} (kế thừa Sđm={int(sdm_guess)})")
            elif tai_san == "Ngành điện":
                same_tba = next((p for p in peers if p.get("sdm") and p.get("tai_san") == "Ngành điện"), None)
                if same_tba:
                    sdm_guess = same_tba["sdm"]
                    note_parts.append(f"Gợi ý Sđm={int(sdm_guess)} từ {ma_phu}")

        try:
            evn_hsn = float(item.get("HSN") or 1.0)
        except Exception:
            evn_hsn = 1.0

        cur.execute(
            """
            INSERT INTO master_tba (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, source, status, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'auto_new', ?, ?)
            """,
            (code, clean_ten, ma_phu, xt_guess, tai_san, sdm_guess, evn_hsn, src, " • ".join(note_parts), now_str),
        )
        record_asset_version(
            cur.connection, code, clean_ten, ma_phu, xt_guess, tai_san, sdm_guess,
            reason=f"EVN auto_new ({src})", hsn=evn_hsn,
        )
        log_audit("AUTO_NEW_METER", code, {"ten": clean_ten, "xt": xt_guess, "sdm": sdm_guess, "tai_san": tai_san}, conn=cur.connection)
        added += 1

    # Flag meters in DU LIEU TBA that are no longer present in EVN live catalog
    for code, row in by_code.items():
        if code not in evn_codes and row.get("status") != "inactive_on_evn":
            cur.execute(
                "UPDATE master_tba SET status='inactive_on_evn', note=?, updated_at=? WHERE id=?",
                ("Không còn trong danh mục EVN hiện tại (có thể đã thay công tơ hoặc mã ảo)", now_str, row["id"]),
            )
            log_audit("MARK_INACTIVE_EVN", code, {"ten": row.get("ten_tba")}, conn=cur.connection)
            marked_inactive += 1

    conn.commit()
    total = cur.execute("SELECT COUNT(*) FROM master_tba").fetchone()[0]
    conn.close()
    return {"added": added, "reactivated": reactivated, "marked_inactive": marked_inactive, "total": total}
