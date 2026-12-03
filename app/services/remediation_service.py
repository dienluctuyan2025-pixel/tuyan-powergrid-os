"""Remediation Lifecycle & Before/After Automated Verification Engine."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn, log_audit

ISSUE_LABELS: Dict[str, str] = {
    "overload_mba": "Mang tải MBA (Smax)",
    "overload_wire": "Quá tải cuộn dây (Imax)",
    "voltage": "Chất lượng Điện áp",
    "unbalance": "Lệch pha (Io%)",
    "cspk": "Bù CSPK & Tụ bù",
}


def load_remediations_map(conn: Any = None) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Load all active remediation records grouped by ma_diem_do -> issue_category."""
    close_conn = False
    if conn is None:
        conn = get_conn()
        close_conn = True
    try:
        rows = conn.execute("SELECT * FROM tba_remediations ORDER BY updated_at DESC").fetchall()
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for r in rows:
            d = dict(r)
            out.setdefault(d["ma_diem_do"], {})[d["issue_category"]] = d
        return out
    finally:
        if close_conn:
            conn.close()


def get_remediation_history(ma_diem_do: str) -> List[Dict[str, Any]]:
    """Return full remediation timeline for one substation."""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM tba_remediation_history WHERE ma_diem_do=? ORDER BY id DESC LIMIT 50",
            (ma_diem_do.strip(),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def upsert_remediation(
    ma_diem_do: str,
    issue_category: str,
    status: str = "resolved",
    resolved_date: str = "",
    planned_date: str = "",
    action_taken: str = "",
    target_ma_diem_do: str = "",
    new_sdm: Optional[float] = None,
    executor: str = "",
    note: str = "",
    conn: Any = None,
    skip_sdm_sync: bool = False,
) -> Dict[str, Any]:
    """Create or update a remediation ticket, append timeline history, and optionally sync SCD2 Sđm."""
    code = ma_diem_do.strip()
    cat = issue_category.strip()
    if cat not in ISSUE_LABELS:
        raise ValueError(f"Nhóm sự cố không hợp lệ: {cat}")
    now = datetime.now().isoformat(timespec="seconds")
    st = status.strip() or "resolved"
    r_date = resolved_date.strip()
    p_date = planned_date.strip()
    if st == "resolved" and not r_date:
        r_date = datetime.now().strftime("%Y-%m-%d")

    own_conn = conn is None
    if own_conn:
        conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO tba_remediations (
                ma_diem_do, issue_category, status, resolved_date, planned_date,
                action_taken, target_ma_diem_do, new_sdm, executor, note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ma_diem_do, issue_category) DO UPDATE SET
                status=excluded.status,
                resolved_date=excluded.resolved_date,
                planned_date=excluded.planned_date,
                action_taken=excluded.action_taken,
                target_ma_diem_do=excluded.target_ma_diem_do,
                new_sdm=excluded.new_sdm,
                executor=excluded.executor,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            (code, cat, st, r_date, p_date, action_taken.strip(), target_ma_diem_do.strip(), new_sdm, executor.strip(), note.strip(), now),
        )
        conn.execute(
            """
            INSERT INTO tba_remediation_history (
                ma_diem_do, issue_category, status, resolved_date, planned_date,
                action_taken, target_ma_diem_do, new_sdm, executor, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (code, cat, st, r_date, p_date, action_taken.strip(), target_ma_diem_do.strip(), new_sdm, executor.strip(), note.strip(), now),
        )

        # Auto-sync SCD2 Sđm if upgrading transformer capacity
        if not skip_sdm_sync and st == "resolved" and new_sdm and new_sdm > 0 and r_date:
            m_row = conn.execute("SELECT * FROM master_tba WHERE ma_diem_do=? AND status='active'", (code,)).fetchone()
            if m_row:
                m_dict = dict(m_row)
                if float(m_dict.get("sdm") or 0) != float(new_sdm):
                    prev_end = (datetime.strptime(r_date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
                    conn.execute(
                        "UPDATE master_asset_history SET effective_to=? WHERE ma_diem_do=? AND effective_to IS NULL",
                        (prev_end, code),
                    )
                    conn.execute(
                        """
                        INSERT INTO master_asset_history (ma_diem_do, ten_tba, ma_phu, xt, tai_san, sdm, hsn, effective_from, effective_to, reason, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                        """,
                        (
                            code, m_dict.get("ten_tba"), m_dict.get("ma_phu"), m_dict.get("xt"),
                            m_dict.get("tai_san"), float(new_sdm), float(m_dict.get("hsn") or 1.0),
                            r_date, f"Nâng MBA ({action_taken or 'Sau xử lý'})", now,
                        ),
                    )
                    conn.execute("UPDATE master_tba SET sdm=?, updated_at=? WHERE id=?", (float(new_sdm), now, m_dict["id"]))

        log_audit("REMEDIATION_UPSERT", f"{code}:{cat}", {"status": st, "resolved_date": r_date, "action": action_taken}, conn=conn)
        if own_conn:
            conn.commit()
    finally:
        if own_conn:
            conn.close()

    if own_conn:
        from app.services.mba_lifecycle import invalidate_lifecycle_cache
        from app.services.warehouse_engine import invalidate_warehouse_cache
        invalidate_warehouse_cache()
        invalidate_lifecycle_cache()
    return {"success": True, "ma_diem_do": code, "issue_category": cat, "status": st, "resolved_date": r_date}


def delete_remediation(ma_diem_do: str, issue_category: str) -> Dict[str, Any]:
    """Reopen / remove a remediation ticket so the substation returns to active tracking."""
    code = ma_diem_do.strip()
    cat = issue_category.strip()
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        conn.execute("DELETE FROM tba_remediations WHERE ma_diem_do=? AND issue_category=?", (code, cat))
        conn.execute(
            "INSERT INTO tba_remediation_history (ma_diem_do, issue_category, status, note, created_at) VALUES (?, ?, 'reopened', 'Mở lại theo dõi sự cố', ?)",
            (code, cat, now),
        )
        log_audit("REMEDIATION_REOPEN", f"{code}:{cat}", {}, conn=conn)
        conn.commit()
    finally:
        conn.close()
    from app.services.warehouse_engine import invalidate_warehouse_cache
    invalidate_warehouse_cache()
    return {"success": True, "ma_diem_do": code, "issue_category": cat}


def _calc_window_metrics(
    rows: List[Dict[str, Any]],
    sdm: Optional[float],
    idm: Optional[float],
    tai_san: str,
    he_thong: str,
) -> Dict[str, Any]:
    """Compute lightweight operational metrics over a slice of tba_daily_stats rows (zero DB calls)."""
    if not rows:
        return {"days": 0, "valid_load_days": 0}
    from app.services.grid_math import est_day_s
    day_s_vals = [est_day_s(r, sdm) for r in rows]
    s_max = max(day_s_vals) if day_s_vals else 0.0
    mang_tai = round((s_max / sdm) * 100.0, 1) if sdm and sdm > 0 else None
    i_vals = [max(r.get("ia_max") or 0.0, r.get("ib_max") or 0.0, r.get("ic_max") or 0.0) for r in rows]
    i_max = max(i_vals) if i_vals else 0.0
    i_pct = round((i_max / idm) * 100.0, 1) if idm and idm > 0 else None

    io_pct_vals = [r.get("simultaneous_io_pct_max") or r.get("io_pct_at_max") or 0.0 for r in rows]
    io_pct = round(max(io_pct_vals), 1) if io_pct_vals else 0.0

    pg = sum((r.get("p_giao") or 0.0) for r in rows)
    qg = sum((r.get("q_giao") or 0.0) for r in rows)
    qn = sum((r.get("q_nhan") or 0.0) for r in rows)
    thieu_q = round((qg / pg) * 100.0, 1) if pg > 10.0 else 0.0
    du_q = round((qn / pg) * 100.0, 1) if pg > 10.0 else 0.0

    ov_sev_days = sum(1 for r in rows if (r.get("severe_overvolt_samples") or 0) > 0)
    uv_days = sum(1 for r in rows if (r.get("undervolt_samples") or 0) > 0)
    i_ov_days = sum(1 for r, iv in zip(rows, i_vals) if idm and idm > 0 and iv >= idm)
    mba_ov_days = sum(1 for sv in day_s_vals if sdm and sdm > 0 and sv >= sdm)
    unb_days = sum(1 for v in io_pct_vals if v > 15.0)

    valid_load_days = sum(
        1 for r, sv in zip(rows, day_s_vals)
        if (r.get("completeness_pct") or 0.0) >= 40.0 and (sv > 1.0 or (r.get("p_giao") or 0.0) > 1.0)
    )
    has_weekend = any(datetime.strptime(r["stat_date"], "%Y-%m-%d").weekday() >= 5 for r in rows)

    return {
        "days": len(rows),
        "valid_load_days": valid_load_days,
        "has_weekend": has_weekend,
        "s_max": round(s_max, 1),
        "mang_tai_pct": mang_tai,
        "i_pct": i_pct,
        "io_pct": io_pct,
        "thieu_q_pct": thieu_q,
        "du_q_pct": du_q,
        "ov_sev_days": ov_sev_days,
        "uv_days": uv_days,
        "i_ov_days": i_ov_days,
        "mba_ov_days": mba_ov_days,
        "unb_days": unb_days,
    }


def _judge_category(
    cat: str,
    before_m: Dict[str, Any],
    after_m: Dict[str, Any],
    weekend_issue: bool,
) -> Tuple[str, str, List[str]]:
    """Return (verify_status, badge_text, side_effects) for one remediation category."""
    if after_m.get("valid_load_days", 0) < 2:
        got = after_m.get("valid_load_days", 0)
        return "waiting_data", f"⏳ Chờ đủ dữ liệu hậu kiểm ({got}/2 ngày có tải)", []

    side_effects: List[str] = []
    if cat != "overload_wire" and (before_m.get("i_ov_days") or 0) == 0 and (after_m.get("i_ov_days") or 0) >= 1:
        side_effects.append("Phát sinh quá tải cuộn dây sau xử lý")
    if cat != "voltage" and (before_m.get("ov_sev_days") or 0) == 0 and (after_m.get("ov_sev_days") or 0) >= 1:
        side_effects.append("Phát sinh quá áp cực đoan sau xử lý")
    if cat != "cspk" and (before_m.get("du_q_pct") or 0) <= 2.0 and (after_m.get("du_q_pct") or 0) > 2.5:
        side_effects.append("Phát sinh dư bù phát ngược sau xử lý")

    passed = False
    partial = False
    detail = ""

    if cat == "overload_mba":
        b_v = before_m.get("mang_tai_pct") or 0.0
        a_v = after_m.get("mang_tai_pct") or 0.0
        if a_v < 80.0 and (after_m.get("mba_ov_days") or 0) == 0:
            passed = True
            detail = f"Mang tải {b_v}% → {a_v}%"
        elif b_v > 0 and (b_v - a_v) / b_v >= 0.30 and (after_m.get("mba_ov_days") or 0) == 0:
            partial = True
            detail = f"Giảm tải {b_v}% → {a_v}% (Cần theo dõi)"
        else:
            detail = f"Sau sửa vẫn {a_v}% ({after_m.get('mba_ov_days', 0)} ngày ≥100%)"
    elif cat == "overload_wire":
        b_v = before_m.get("i_pct") or 0.0
        a_v = after_m.get("i_pct") or 0.0
        if a_v < 85.0 and (after_m.get("i_ov_days") or 0) == 0:
            passed = True
            detail = f"Imax {b_v}% → {a_v}%"
        elif b_v > 0 and (b_v - a_v) / b_v >= 0.30 and (after_m.get("i_ov_days") or 0) == 0:
            partial = True
            detail = f"Giảm dòng {b_v}% → {a_v}%"
        else:
            detail = f"Sau sửa Imax vẫn {a_v}% ({after_m.get('i_ov_days', 0)} ngày QT)"
    elif cat == "unbalance":
        b_v = before_m.get("io_pct") or 0.0
        a_v = after_m.get("io_pct") or 0.0
        if a_v <= 15.0 or ((after_m.get("unb_days") or 0) <= 1 and a_v <= 20.0):
            passed = True
            detail = f"Io% {b_v}% → {a_v}%"
        elif b_v > 0 and (b_v - a_v) / b_v >= 0.30 and a_v <= 30.0:
            partial = True
            detail = f"Giảm lệch pha {b_v}% → {a_v}%"
        else:
            detail = f"Sau sửa Io% vẫn {a_v}% ({after_m.get('unb_days', 0)} ngày >15%)"
    elif cat == "voltage":
        if (after_m.get("ov_sev_days") or 0) == 0 and (after_m.get("uv_days") or 0) == 0:
            passed = True
            detail = "Điện áp sau sửa ổn định"
        else:
            detail = f"Còn {after_m.get('ov_sev_days', 0)}n quá áp, {after_m.get('uv_days', 0)}n thấp áp"
    elif cat == "cspk":
        a_th = after_m.get("thieu_q_pct") or 0.0
        a_du = after_m.get("du_q_pct") or 0.0
        b_th = before_m.get("thieu_q_pct") or 0.0
        b_du = before_m.get("du_q_pct") or 0.0
        if a_th <= 19.0 and a_du <= 2.0:
            passed = True
            detail = f"Thiếu {a_th}% / Dư {a_du}% (Đạt)"
        elif (b_th > 19.0 and (b_th - a_th) >= 8.0) or (b_du > 2.0 and (b_du - a_du) >= 2.0):
            partial = True
            detail = f"Cải thiện: Thiếu {a_th}% / Dư {a_du}%"
        else:
            detail = f"Sau sửa vẫn Thiếu {a_th}% / Dư {a_du}%"

    if passed:
        if weekend_issue and not after_m.get("has_weekend"):
            return "passed_need_weekend", f"✅ Tạm ổn (Chờ T7–CN) • {detail}", side_effects
        return "passed", f"✅ Đạt ({detail})", side_effects
    if partial:
        return "partial", f"🟡 Giảm một phần • {detail}", side_effects
    return "failed", f"⚠️ Chưa đạt / Tái diễn • {detail}", side_effects


def evaluate_station_remediations(
    item: Dict[str, Any],
    station_rows: List[Dict[str, Any]],
    rem_dict: Dict[str, Dict[str, Any]],
    sdm: Optional[float],
    idm: Optional[float],
    end_date: str,
    view_mode: str = "active",
) -> Dict[str, Any]:
    """Attach remediation verification, before/after metrics, and auto-improvement hints to a station summary."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    weekend_issue = bool(item.get("tba_weekend_spike"))

    # Auto-detect natural/unrecorded improvement (first half bad -> last 5 days clean)
    auto_hint = ""
    if not rem_dict and len(station_rows) >= 8:
        early = _calc_window_metrics(station_rows[:-5], sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
        late = _calc_window_metrics(station_rows[-5:], sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
        if late["valid_load_days"] >= 3:
            if (early.get("io_pct") or 0) > 25.0 and (late.get("io_pct") or 0) <= 12.0:
                auto_hint = f"💡 Có dấu hiệu đã cân pha cuối kỳ (Io% {early['io_pct']}% → {late['io_pct']}%)"
            elif (early.get("i_pct") or 0) >= 100.0 and (late.get("i_pct") or 0) < 80.0:
                auto_hint = f"💡 Có dấu hiệu đã giảm tải cuối kỳ (Imax {early['i_pct']}% → {late['i_pct']}%)"

    evals: Dict[str, Dict[str, Any]] = {}
    all_side_effects: List[str] = []
    passed_cats: List[str] = []
    failed_cats: List[str] = []
    planned_overdue = 0

    for cat, rec in rem_dict.items():
        st = rec.get("status") or "resolved"
        r_date = rec.get("resolved_date") or ""
        p_date = rec.get("planned_date") or ""

        if st == "planned":
            overdue_d = 0
            if p_date and today_str > p_date:
                overdue_d = (datetime.strptime(today_str, "%Y-%m-%d") - datetime.strptime(p_date, "%Y-%m-%d")).days
            if overdue_d > 0:
                planned_overdue += 1
            evals[cat] = {
                **rec,
                "verify_status": "planned_overdue" if overdue_d > 0 else "planned",
                "verify_label": f"⏰ Quá hạn {overdue_d} ngày (Hẹn {p_date})" if overdue_d > 0 else f"📋 Chờ xử lý (Hẹn {p_date or 'Chưa chốt'})",
                "overdue_days": overdue_d,
            }
            continue

        if not r_date or end_date < r_date:
            continue

        rows_before = [r for r in station_rows if r["stat_date"] < r_date]
        rows_after = [r for r in station_rows if r["stat_date"] > r_date]
        before_m = _calc_window_metrics(rows_before, sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
        after_m = _calc_window_metrics(rows_after, sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
        v_status, v_label, s_eff = _judge_category(cat, before_m, after_m, weekend_issue)

        # Distinguish post-fix signal loss (>=4 days after R with 0 load days)
        if v_status == "waiting_data" and after_m.get("valid_load_days", 0) == 0:
            days_since_r = (datetime.strptime(today_str, "%Y-%m-%d") - datetime.strptime(r_date, "%Y-%m-%d")).days
            if days_since_r >= 4:
                v_status = "signal_lost"
                v_label = f"🔇 Mất tín hiệu sau ngày sửa {r_date} — Kiểm tra modem/công tơ"

        # Distinguish "was fixed well right after R, then relapsed later"
        if v_status == "failed" and len(rows_after) >= 7:
            early_after_m = _calc_window_metrics(rows_after[:5], sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
            early_st, _, _ = _judge_category(cat, before_m, early_after_m, False)
            if early_st in ("passed", "passed_need_weekend"):
                v_label = f"🔄 Đã ổn ngay sau {r_date}, mới tái phát gần đây"

        all_side_effects.extend(s_eff)
        if v_status in ("passed", "passed_need_weekend"):
            passed_cats.append(cat)
        elif v_status in ("failed", "partial", "signal_lost"):
            failed_cats.append(cat)

        evals[cat] = {
            **rec,
            "verify_status": v_status,
            "verify_label": v_label,
            "before_metrics": before_m,
            "after_metrics": after_m,
            "side_effects": s_eff,
        }

    # Determine overall station remediation state
    overall_status = "none"
    overall_label = ""
    if evals:
        statuses = [e["verify_status"] for e in evals.values()]
        if "failed" in statuses:
            overall_status = "failed"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "failed")
        elif "signal_lost" in statuses:
            overall_status = "signal_lost"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "signal_lost")
        elif "partial" in statuses:
            overall_status = "partial"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "partial")
        elif "planned_overdue" in statuses:
            overall_status = "planned_overdue"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "planned_overdue")
        elif "planned" in statuses:
            overall_status = "planned"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "planned")
        elif "waiting_data" in statuses:
            overall_status = "waiting_data"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] == "waiting_data")
        elif any(s in ("passed", "passed_need_weekend") for s in statuses):
            overall_status = "passed"
            overall_label = next(e["verify_label"] for e in evals.values() if e["verify_status"] in ("passed", "passed_need_weekend"))

    item["remediations"] = evals
    item["rem_overall_status"] = overall_status
    item["rem_overall_label"] = overall_label
    item["rem_side_effects"] = list(dict.fromkeys(all_side_effects))
    item["rem_auto_hint"] = auto_hint
    item["rem_resolved_date"] = max([e.get("resolved_date") or "" for e in evals.values()] or [""])

    if view_mode == "active" and overall_status == "waiting_data":
        item["health_score"] = max(item.get("health_score", 0), 75)
        item["risk_level"] = "Theo dõi"
        item["recommendations"] = [overall_label] + (item.get("recommendations") or [])

    # In 'active' (Điều hành) mode, refresh metrics/status for verified-passed categories
    if view_mode == "active" and passed_cats and not failed_cats and not all_side_effects:
        latest_r = item["rem_resolved_date"]
        after_rows = [r for r in station_rows if r["stat_date"] > latest_r]
        am = _calc_window_metrics(after_rows, sdm, idm, item.get("tai_san", ""), item.get("he_thong", ""))
        if am.get("valid_load_days", 0) >= 2:
            if "overload_mba" in passed_cats and am.get("mang_tai_pct") is not None:
                item["mang_tai_pct"] = am["mang_tai_pct"]
                item["s_max"] = am["s_max"]
                item["days_full_load"] = 0
                item["danh_gia_smax"] = "Bình thường"
            if "overload_wire" in passed_cats and am.get("i_pct") is not None:
                item["i_pct"] = am["i_pct"]
                item["days_i_overload"] = 0
                item["qua_tai_cuon_day"] = "Bình thường"
            if "unbalance" in passed_cats:
                item["io_pct"] = am["io_pct"]
                item["days_unbalance"] = 0
                item["danh_gia_mcb"] = "cân bằng pha"
                item["unb_priority_score"] = 0.0
            if "voltage" in passed_cats:
                item["days_severe_overvolt"] = 0
                item["days_undervolt"] = 0
                item["danh_gia_u"] = "Bình thường"
            if "cspk" in passed_cats:
                item["thieu_q_pct"] = am["thieu_q_pct"]
                item["du_q_pct"] = am["du_q_pct"]
                item["tinh_trang_cspk"] = "Đạt chuẩn"
                item["cspk_priority_score"] = 0
                item["cap_phase_fault"] = ""
                item["stuck_contactor"] = False

            # Recalculate active health_score & recommendation summary cleanly
            if item.get("danh_gia_smax") == "Bình thường" and item.get("qua_tai_cuon_day") == "Bình thường" and item.get("danh_gia_mcb") in ("cân bằng pha", "MBA 1 pha", "Không tải / Rỗng") and item.get("danh_gia_u") == "Bình thường":
                item["health_score"] = max(item.get("health_score", 0), 92)
                item["risk_level"] = "Ổn định"
                item["issue_type"] = "Đã khắc phục (Đạt)"
                item["action_group"] = "Đã xử lý"
                item["recommendations"] = [f"✅ Đã xử lý từ {latest_r} — Hậu kiểm sau xử lý Đạt chuẩn ({overall_label})."]

    return item
