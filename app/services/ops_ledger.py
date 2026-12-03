"""Unified Operational Ledger aggregating Tab 7 (MBA swaps/warehouse), Tab 8 (SCD2/loans), Tab 9 (LV transfers), and Remediations."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
from typing import Any, Dict, List


def _safe_rows(conn: Any, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except Exception:
        return []


def get_operational_ledger(conn: Any) -> Dict[str, Any]:
    """Build a single-source-of-truth operational ledger and per-station live badges."""
    today_dt = datetime.now().date()
    master_map: Dict[str, Dict[str, Any]] = {}
    for r in _safe_rows(conn, "SELECT ma_diem_do, ten_tba, xt, sdm, hsn, loai_mba, note, status FROM master_tba WHERE status='active'"):
        master_map[r["ma_diem_do"]] = r

    badges: Dict[str, List[Dict[str, str]]] = defaultdict(list)

    # 1. Loaned MBAs (company_loan / emergency temporary borrow)
    loaned_mbas: List[Dict[str, Any]] = []
    hist_rows = _safe_rows(
        conn,
        "SELECT ma_diem_do, sdm, hsn, effective_from, effective_to, reason, created_at "
        "FROM master_asset_history ORDER BY ma_diem_do, effective_from ASC, id ASC",
    )
    hist_by_code: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for hr in hist_rows:
        hist_by_code[hr["ma_diem_do"]].append(hr)

    for code, st in master_map.items():
        note_str = str(st.get("note") or "")
        ch_list = hist_by_code.get(code) or []
        latest_h = ch_list[-1] if ch_list else {}
        is_loan = ("[Đang mượn máy]" in note_str) or ("Mượn máy" in str(latest_h.get("reason") or ""))
        if not is_loan:
            continue
        eff_from = str(latest_h.get("effective_from") or "")[:10]
        days_loaned = None
        if eff_from:
            try:
                days_loaned = max(0, (today_dt - datetime.strptime(eff_from, "%Y-%m-%d").date()).days)
            except Exception:
                pass
        prev_sdm = ch_list[-2]["sdm"] if len(ch_list) >= 2 else None
        loaned_mbas.append({
            "ma_diem_do": code,
            "ten_tba": st.get("ten_tba") or code,
            "xt": st.get("xt") or "",
            "sdm": st.get("sdm"),
            "prev_sdm": prev_sdm,
            "hsn": st.get("hsn") or 1,
            "effective_from": eff_from,
            "days_loaned": days_loaned,
            "reason": latest_h.get("reason") or "",
            "note": note_str,
        })
        badges[code].append({"code": "loan", "label": f"🛠️ Mượn {int(st.get('sdm') or 0)}kVA", "tone": "amber"})

    # 2. LV 0.4kV Committed Transfers (Tab 9)
    lv_transfers: List[Dict[str, Any]] = []
    receiving_kva: Dict[str, float] = defaultdict(float)
    receiving_from: Dict[str, List[str]] = defaultdict(list)
    for sp in _safe_rows(conn, "SELECT ma_diem_do, scenario_rank, priority_tier, summary_text, scenario_json, status, note, updated_at FROM lv_saved_plans ORDER BY updated_at DESC"):
        code = sp["ma_diem_do"]
        st = master_map.get(code) or {}
        try:
            sc_obj = json.loads(sp.get("scenario_json") or "{}")
        except Exception:
            sc_obj = {}
        cuts = sc_obj.get("cuts") or []
        total_kva = round(sum(float(c.get("transfer_kva") or 0.0) for c in cuts), 1)
        total_cust = sum(int(c.get("transfer_cust") or 0) for c in cuts)
        targets_brief: List[str] = []
        for c in cuts:
            tc = (c.get("target_code") or "").strip()
            tk = float(c.get("transfer_kva") or 0.0)
            tn = c.get("target_name") or (master_map.get(tc) or {}).get("ten_tba") or tc
            if tc:
                receiving_kva[tc] += tk
                if (st.get("ten_tba") or code) not in receiving_from[tc]:
                    receiving_from[tc].append(st.get("ten_tba") or code)
            targets_brief.append(f"{c.get('so_cot') or ''} → {tn} ({round(tk, 1)} kVA)")
        lv_transfers.append({
            "ma_diem_do": code,
            "ten_tba": st.get("ten_tba") or code,
            "xt": st.get("xt") or "",
            "sdm": st.get("sdm"),
            "status": sp.get("status") or "approved",
            "total_kva": total_kva,
            "total_cust": total_cust,
            "cut_count": len(cuts),
            "targets_summary": "; ".join(targets_brief) or (sp.get("summary_text") or ""),
            "note": sp.get("note") or "",
            "updated_at": str(sp.get("updated_at") or "")[:10],
        })
        badges[code].append({"code": "lv_out", "label": f"⚡ San -{total_kva}kVA", "tone": "sky"})
    for tc, tk_sum in receiving_kva.items():
        badges[tc].append({"code": "lv_in", "label": f"⚡ Gánh +{round(tk_sum, 1)}kVA", "tone": "indigo"})

    # 3. Recent MBA Swaps / Upgrades / Downsizes (last 90 days)
    recent_asset_changes: List[Dict[str, Any]] = []
    for code, ch_list in hist_by_code.items():
        if len(ch_list) < 2:
            continue
        for idx in range(1, len(ch_list)):
            cur_h = ch_list[idx]
            prev_h = ch_list[idx - 1]
            eff_d = str(cur_h.get("effective_from") or "")[:10]
            reason = str(cur_h.get("reason") or "")
            if not eff_d or "khởi tạo" in reason.lower() or "seed" in reason.lower():
                continue
            try:
                age_d = (today_dt - datetime.strptime(eff_d, "%Y-%m-%d").date()).days
            except Exception:
                age_d = 0
            if age_d > 90:
                continue
            st = master_map.get(code) or {}
            recent_asset_changes.append({
                "ma_diem_do": code,
                "ten_tba": st.get("ten_tba") or code,
                "xt": st.get("xt") or "",
                "old_sdm": prev_h.get("sdm"),
                "new_sdm": cur_h.get("sdm"),
                "old_hsn": prev_h.get("hsn") or 1,
                "new_hsn": cur_h.get("hsn") or 1,
                "effective_from": eff_d,
                "reason": reason,
            })
            if age_d <= 30 and not any(b["code"] == "recent_mba" for b in badges[code]):
                badges[code].append({"code": "recent_mba", "label": f"🔄 Đổi MBA ({eff_d[5:]})", "tone": "emerald"})
    recent_asset_changes.sort(key=lambda x: x["effective_from"], reverse=True)

    # 4. Active Remediations ("Đã báo Tổ / Đang theo dõi")
    active_remediations: List[Dict[str, Any]] = []
    for rem in _safe_rows(
        conn,
        "SELECT ma_diem_do, issue_category, status, planned_date, action_taken, target_ma_diem_do, new_sdm, executor, note, updated_at "
        "FROM tba_remediations WHERE status NOT IN ('passed', 'resolved') ORDER BY updated_at DESC",
    ):
        code = rem["ma_diem_do"]
        st = master_map.get(code) or {}
        active_remediations.append({
            "ma_diem_do": code,
            "ten_tba": st.get("ten_tba") or code,
            "xt": st.get("xt") or "",
            "issue_category": rem.get("issue_category") or "",
            "status": rem.get("status") or "",
            "action_taken": rem.get("action_taken") or "",
            "executor": rem.get("executor") or "",
            "planned_date": rem.get("planned_date") or "",
            "note": rem.get("note") or "",
            "updated_at": str(rem.get("updated_at") or "")[:10],
        })
        if not any(b["code"] == "rem" for b in badges[code]):
            badges[code].append({"code": "rem", "label": "⏳ Đang xử lý", "tone": "rose"})

    warehouse_spare = _safe_rows(conn, "SELECT sdm, phase_type, qty, note FROM warehouse_spare_mba WHERE qty > 0 ORDER BY phase_type, sdm")

    return {
        "summary": {
            "loaned_count": len(loaned_mbas),
            "lv_transfer_count": len(lv_transfers),
            "lv_receiving_count": len(receiving_kva),
            "asset_change_count": len(recent_asset_changes),
            "remediation_active_count": len(active_remediations),
            "warehouse_spare_qty": sum(int(w.get("qty") or 0) for w in warehouse_spare),
        },
        "loaned_mbas": loaned_mbas,
        "lv_transfers": lv_transfers,
        "recent_asset_changes": recent_asset_changes,
        "active_remediations": active_remediations,
        "warehouse_spare": warehouse_spare,
        "station_badges": dict(badges),
    }
