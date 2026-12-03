"""Atomic 1-click execution service for Tab 7 (Swap 1-1, Spare MBA, Downsize, Company Loaner MBA)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.db.database import get_conn, log_audit, record_asset_version
from app.services.remediation_service import upsert_remediation

LOAN_TAG = "[Đang mượn máy Công ty]"
VALID_EXECUTION_TYPES = {"swap_1_1", "spare_mba", "downsize", "company_loan", "return_company_loan"}


def _validate_date(date_str: str) -> str:
    val = (date_str or "").strip()
    try:
        datetime.strptime(val, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Ngày đóng điện hiệu lực không hợp lệ (cần YYYY-MM-DD): {date_str}") from exc
    return val


def _apply_loan_tag(note: str, add_tag: bool) -> str:
    cleaned = re.sub(r"\s*\[Đang mượn máy Công ty\]\s*", " ", note or "").strip()
    if add_tag:
        return f"{LOAN_TAG} {cleaned}".strip() if cleaned else LOAN_TAG
    return cleaned


def _update_station_asset(
    conn: Any,
    station: Dict[str, Any],
    new_sdm: float,
    new_hsn: Optional[float],
    effective_from: str,
    reason: str,
    now_iso: str,
    loan_tag_action: Optional[str] = None,
) -> Dict[str, Any]:
    """Update master_tba and append an SCD Type 2 version in master_asset_history."""
    code = station["ma_diem_do"]
    old_sdm = float(station.get("sdm") or 0)
    old_hsn = float(station.get("hsn") or 1.0)
    eff_hsn = float(new_hsn) if (new_hsn is not None and float(new_hsn) > 0) else old_hsn

    note_val = station.get("note") or ""
    if loan_tag_action == "add":
        note_val = _apply_loan_tag(note_val, True)
    elif loan_tag_action == "remove":
        note_val = _apply_loan_tag(note_val, False)

    conn.execute(
        """
        UPDATE master_tba
        SET sdm = ?, hsn = ?, note = ?, verified_flags = '', updated_at = ?
        WHERE id = ?
        """,
        (float(new_sdm), eff_hsn, note_val, now_iso, station["id"]),
    )
    record_asset_version(
        conn,
        ma_diem_do=code,
        ten_tba=station.get("ten_tba") or "",
        ma_phu=station.get("ma_phu") or "",
        xt=station.get("xt") or "",
        tai_san=station.get("tai_san") or "",
        sdm=float(new_sdm),
        effective_from=effective_from,
        reason=reason,
        hsn=eff_hsn,
        force_new=True,
    )
    return {
        "ma_diem_do": code,
        "ten_tba": station.get("ten_tba") or code,
        "old_sdm": old_sdm,
        "new_sdm": float(new_sdm),
        "old_hsn": old_hsn,
        "new_hsn": eff_hsn,
        "hsn_changed": abs(eff_hsn - old_hsn) > 1e-6,
    }


def _adjust_warehouse_mba(conn: Any, sdm: float, delta: int, now_str: str, note: str = "") -> Dict[str, Any]:
    """Adjust warehouse_spare_mba quantity by +1 or -1 for the given kVA rating."""
    if delta == 0 or sdm <= 0:
        return {"changed": False, "sdm": sdm, "delta": 0}
    if delta < 0:
        row = conn.execute(
            "SELECT id, phase_type, qty FROM warehouse_spare_mba WHERE sdm=? AND qty > 0 "
            "ORDER BY CASE WHEN phase_type='3P' THEN 0 ELSE 1 END, id LIMIT 1",
            (float(sdm),),
        ).fetchone()
        if not row:
            return {"changed": False, "sdm": sdm, "delta": 0, "warning": f"Kho dự phòng hiện không có máy {int(sdm)} kVA (tồn = 0)"}
        cur_qty = int(row["qty"])
        if cur_qty <= 1:
            conn.execute("DELETE FROM warehouse_spare_mba WHERE id=?", (row["id"],))
        else:
            conn.execute("UPDATE warehouse_spare_mba SET qty = qty - 1, updated_at = ? WHERE id=?", (now_str, row["id"]))
        return {"changed": True, "sdm": sdm, "delta": -1, "phase_type": row["phase_type"], "new_qty": max(0, cur_qty - 1)}

    # delta > 0: return usable old transformer to warehouse
    phase = "1P" if float(sdm) <= 50 else "3P"
    existing = conn.execute(
        "SELECT id, phase_type, qty FROM warehouse_spare_mba WHERE sdm=? "
        "ORDER BY CASE WHEN phase_type='3P' THEN 0 ELSE 1 END, id LIMIT 1",
        (float(sdm),),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE warehouse_spare_mba SET qty = qty + ?, updated_at = ? WHERE id=?",
            (delta, now_str, existing["id"]),
        )
        return {"changed": True, "sdm": sdm, "delta": delta, "phase_type": existing["phase_type"], "new_qty": int(existing["qty"]) + delta}

    conn.execute(
        "INSERT INTO warehouse_spare_mba(sdm, phase_type, qty, note, updated_at) VALUES(?,?,?,?,?)",
        (float(sdm), phase, delta, note or "Thu hồi sau thi công", now_str),
    )
    return {"changed": True, "sdm": sdm, "delta": delta, "phase_type": phase, "new_qty": delta}


def _build_reason_and_action(
    execution_type: str,
    ten_a: str,
    code_a: str,
    old_sdm_a: float,
    new_sdm_a: float,
    ten_b: str = "",
    code_b: str = "",
    old_sdm_b: float = 0.0,
    new_sdm_b: float = 0.0,
    note: str = "",
) -> Dict[str, str]:
    suffix = f" ({note.strip()})" if note and note.strip() else ""
    if execution_type == "swap_1_1":
        return {
            "reason_a": f"Hoán đổi MBA với {ten_b} ({code_b}): {int(old_sdm_a)} → {int(new_sdm_a)} kVA{suffix}",
            "reason_b": f"Hoán đổi MBA với {ten_a} ({code_a}): {int(old_sdm_b)} → {int(new_sdm_b)} kVA{suffix}",
            "action_a": f"Đã thi công hoán đổi 1-1 với {ten_b} ({code_b}): {int(old_sdm_a)} → {int(new_sdm_a)} kVA",
        }
    if execution_type == "spare_mba":
        return {
            "reason_a": f"Nâng công suất MBA từ Kho dự phòng: {int(old_sdm_a)} → {int(new_sdm_a)} kVA{suffix}",
            "reason_b": "",
            "action_a": f"Đã thi công nâng công suất từ Kho: {int(old_sdm_a)} → {int(new_sdm_a)} kVA",
        }
    if execution_type == "downsize":
        return {
            "reason_a": f"Hạ công suất MBA non tải: {int(old_sdm_a)} → {int(new_sdm_a)} kVA{suffix}",
            "reason_b": "",
            "action_a": f"Đã thi công hạ công suất MBA: {int(old_sdm_a)} → {int(new_sdm_a)} kVA",
        }
    if execution_type == "company_loan":
        return {
            "reason_a": f"{LOAN_TAG} Thay MBA sự cố bằng máy mượn Công ty {int(new_sdm_a)} kVA{suffix}",
            "reason_b": "",
            "action_a": f"{LOAN_TAG} Đang lắp tạm máy mượn {int(new_sdm_a)} kVA (thay máy {int(old_sdm_a)} kVA)",
        }
    return {
        "reason_a": f"Trả máy mượn Công ty, lắp lại MBA chính thức {int(new_sdm_a)} kVA{suffix}",
        "reason_b": "",
        "action_a": f"Đã trả máy Công ty và đóng điện MBA chính thức {int(new_sdm_a)} kVA",
    }


def get_execution_context(ma_diem_do_a: str, ma_diem_do_b: str = "") -> Dict[str, Any]:
    """Return current master_tba metadata for A/B and current warehouse stock."""
    conn = get_conn()
    try:
        def _fetch_station(code: str) -> Optional[Dict[str, Any]]:
            if not code or not code.strip():
                return None
            r = conn.execute(
                "SELECT id, ma_diem_do, ten_tba, xt, sdm, hsn, note FROM master_tba WHERE ma_diem_do=? AND status='active'",
                (code.strip(),),
            ).fetchone()
            if not r:
                return None
            d = dict(r)
            d["is_loaned"] = LOAN_TAG in (d.get("note") or "")
            return d

        st_a = _fetch_station(ma_diem_do_a)
        st_b = _fetch_station(ma_diem_do_b)
        spare_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT sdm, phase_type, qty, note FROM warehouse_spare_mba WHERE qty > 0 ORDER BY sdm, phase_type"
            ).fetchall()
        ]
        loaned_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT ma_diem_do, ten_tba, xt, sdm, hsn, note FROM master_tba WHERE status='active' AND note LIKE ? ORDER BY ten_tba",
                (f"%{LOAN_TAG}%",),
            ).fetchall()
        ]
        return {
            "station_a": st_a,
            "station_b": st_b,
            "warehouse_spare": spare_rows,
            "loaned_stations": loaned_rows,
        }
    finally:
        conn.close()


def confirm_capacity_execution(
    execution_type: str,
    ma_diem_do_a: str,
    new_sdm_a: float,
    effective_from: str,
    new_hsn_a: Optional[float] = None,
    ma_diem_do_b: str = "",
    new_sdm_b: Optional[float] = None,
    new_hsn_b: Optional[float] = None,
    deduct_warehouse: bool = False,
    return_old_to_warehouse: bool = False,
    old_mba_usable: bool = True,
    remediation_status: str = "passed",
    note: str = "",
) -> Dict[str, Any]:
    """Atomically execute transformer swap/upgrade/loaner confirmation across all tables."""
    if execution_type not in VALID_EXECUTION_TYPES:
        raise ValueError(f"Loại thi công không hợp lệ: {execution_type}")
    eff_date = _validate_date(effective_from)
    code_a = (ma_diem_do_a or "").strip()
    code_b = (ma_diem_do_b or "").strip()
    if not code_a:
        raise ValueError("Thiếu mã điểm đo Trạm A")
    if float(new_sdm_a or 0) <= 0:
        raise ValueError("Công suất mới Trạm A phải lớn hơn 0 kVA")
    if new_hsn_a is not None and float(new_hsn_a) <= 0:
        raise ValueError("Hệ số nhân công tơ Trạm A phải lớn hơn 0")
    if execution_type == "swap_1_1":
        if not code_b or code_b == code_a:
            raise ValueError("Hoán đổi 1-1 bắt buộc có Trạm B đối ứng khác Trạm A")
        if float(new_sdm_b or 0) <= 0:
            raise ValueError("Công suất mới Trạm B phải lớn hơn 0 kVA")
        if new_hsn_b is not None and float(new_hsn_b) <= 0:
            raise ValueError("Hệ số nhân công tơ Trạm B phải lớn hơn 0")

    now_iso = datetime.now().isoformat(timespec="seconds")
    now_wh = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_a = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=? AND status='active'", (code_a,)).fetchone()
        if not row_a:
            raise ValueError(f"Không tìm thấy Trạm A đang vận hành: {code_a}")
        st_a = dict(row_a)

        st_b: Optional[Dict[str, Any]] = None
        if execution_type == "swap_1_1":
            row_b = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=? AND status='active'", (code_b,)).fetchone()
            if not row_b:
                raise ValueError(f"Không tìm thấy Trạm B đang vận hành: {code_b}")
            st_b = dict(row_b)

        old_sdm_a = float(st_a.get("sdm") or 0)
        old_sdm_b = float(st_b.get("sdm") or 0) if st_b else 0.0
        eff_new_sdm_b = float(new_sdm_b or old_sdm_a) if st_b else 0.0

        texts = _build_reason_and_action(
            execution_type=execution_type,
            ten_a=st_a.get("ten_tba") or code_a,
            code_a=code_a,
            old_sdm_a=old_sdm_a,
            new_sdm_a=float(new_sdm_a),
            ten_b=(st_b.get("ten_tba") or code_b) if st_b else "",
            code_b=code_b,
            old_sdm_b=old_sdm_b,
            new_sdm_b=eff_new_sdm_b,
            note=note,
        )

        loan_action = "add" if execution_type == "company_loan" else ("remove" if execution_type == "return_company_loan" else None)
        res_a = _update_station_asset(
            conn, st_a, float(new_sdm_a), new_hsn_a, eff_date, texts["reason_a"], now_iso, loan_tag_action=loan_action
        )

        res_b: Optional[Dict[str, Any]] = None
        if execution_type == "swap_1_1" and st_b:
            res_b = _update_station_asset(
                conn, st_b, eff_new_sdm_b, new_hsn_b, eff_date, texts["reason_b"], now_iso
            )

        wh_changes: List[Dict[str, Any]] = []
        if deduct_warehouse:
            wh_changes.append(_adjust_warehouse_mba(conn, float(new_sdm_a), -1, now_wh))
        if return_old_to_warehouse and old_mba_usable and old_sdm_a > 0:
            wh_changes.append(_adjust_warehouse_mba(conn, old_sdm_a, +1, now_wh, note=f"Thu hồi từ {st_a.get('ten_tba') or code_a}"))

        rem_note = note.strip()
        if remediation_status == "monitoring" and "[Theo dõi]" not in rem_note:
            rem_note = f"[Theo dõi sau đóng điện] {rem_note}".strip()

        upsert_remediation(
            ma_diem_do=code_a,
            issue_category="overload_mba",
            status="resolved",
            resolved_date=eff_date,
            planned_date="",
            action_taken=texts["action_a"],
            target_ma_diem_do=code_b if execution_type == "swap_1_1" else "",
            new_sdm=float(new_sdm_a),
            executor="",
            note=rem_note,
            conn=conn,
            skip_sdm_sync=True,
        )

        # If station B also had an active overload_mba remediation ticket, mark it resolved too
        if execution_type == "swap_1_1" and st_b:
            has_b_ticket = conn.execute(
                "SELECT 1 FROM tba_remediations WHERE ma_diem_do=? AND issue_category='overload_mba'",
                (code_b,),
            ).fetchone()
            if has_b_ticket:
                upsert_remediation(
                    ma_diem_do=code_b,
                    issue_category="overload_mba",
                    status="resolved",
                    resolved_date=eff_date,
                    planned_date="",
                    action_taken=f"Đã hoán đổi 1-1 với {st_a.get('ten_tba') or code_a} ({code_a}): {int(old_sdm_b)} → {int(eff_new_sdm_b)} kVA",
                    target_ma_diem_do=code_a,
                    new_sdm=eff_new_sdm_b,
                    executor="",
                    note=rem_note,
                    conn=conn,
                    skip_sdm_sync=True,
                )

        post_hsn_affected_days = 0
        if res_a["hsn_changed"] or (res_b and res_b["hsn_changed"]):
            codes_check = [code_a] + ([code_b] if res_b else [])
            ph = ",".join("?" for _ in codes_check)
            cnt_row = conn.execute(
                f"SELECT COUNT(*) FROM tba_daily_stats WHERE ma_diem_do IN ({ph}) AND stat_date >= ?",
                (*codes_check, eff_date),
            ).fetchone()
            post_hsn_affected_days = int(cnt_row[0] or 0) if cnt_row else 0

        log_audit(
            "CONFIRM_EXECUTION",
            code_a,
            {
                "execution_type": execution_type,
                "effective_from": eff_date,
                "station_a": res_a,
                "station_b": res_b,
                "warehouse": wh_changes,
                "note": note.strip(),
            },
            conn=conn,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    from app.services.capacity_planner import _CAP_MEM_CACHE
    from app.services.mba_lifecycle import invalidate_lifecycle_cache
    from app.services.warehouse_engine import invalidate_warehouse_cache

    _CAP_MEM_CACHE.clear()
    invalidate_warehouse_cache()
    invalidate_lifecycle_cache()

    return {
        "success": True,
        "execution_type": execution_type,
        "effective_from": eff_date,
        "station_a": res_a,
        "station_b": res_b,
        "warehouse": wh_changes,
        "post_hsn_affected_days": post_hsn_affected_days,
    }
