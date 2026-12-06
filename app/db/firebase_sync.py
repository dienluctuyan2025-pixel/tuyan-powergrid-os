"""Pure-Python Firebase Realtime Database REST sync for persistent ops writes on Vercel."""

import json
import os
import re
import urllib.request
from datetime import datetime
from typing import Any, Dict


def fb_is_enabled() -> bool:
    return bool(os.getenv("FIREBASE_RTDB_URL", "").strip())


def _fb_url(path: str) -> str:
    base = os.getenv("FIREBASE_RTDB_URL", "").strip().rstrip("/")
    secret = os.getenv("FIREBASE_RTDB_SECRET", "").strip()
    clean = path.lstrip("/")
    url = f"{base}/{clean}.json"
    if secret:
        url += f"?auth={secret}"
    return url


def _safe_key(key: str) -> str:
    return re.sub(r"[.#$\[\]/]+", "_", str(key or "").strip()) or "empty"


def fb_put_record(table: str, key: str, data: Dict[str, Any]) -> None:
    if not fb_is_enabled():
        return
    try:
        req = urllib.request.Request(
            _fb_url(f"ops_state/{table}/{_safe_key(key)}"),
            data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        urllib.request.urlopen(req, timeout=8.0).read()
    except Exception:
        pass


def fb_delete_record(table: str, key: str) -> None:
    if not fb_is_enabled():
        return
    try:
        req = urllib.request.Request(
            _fb_url(f"ops_state/{table}/{_safe_key(key)}"),
            method="DELETE",
        )
        urllib.request.urlopen(req, timeout=8.0).read()
    except Exception:
        pass


def fb_hydrate_sqlite(conn: Any) -> None:
    """Pull saved operational records from Firebase RTDB into local/tmp SQLite."""
    if not fb_is_enabled():
        return
    try:
        req = urllib.request.Request(_fb_url("ops_state"), method="GET")
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            state = json.loads(resp.read().decode("utf-8")) or {}
    except Exception:
        return
    if not isinstance(state, dict):
        return

    rems = state.get("tba_remediations") or {}
    if isinstance(rems, dict):
        for r in rems.values():
            if not isinstance(r, dict) or not r.get("ma_diem_do") or not r.get("issue_category"):
                continue
            conn.execute(
                """
                INSERT INTO tba_remediations (
                    ma_diem_do, issue_category, status, resolved_date, planned_date,
                    action_taken, target_ma_diem_do, new_sdm, note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ma_diem_do, issue_category) DO UPDATE SET
                    status=excluded.status, resolved_date=excluded.resolved_date,
                    planned_date=excluded.planned_date, action_taken=excluded.action_taken,
                    target_ma_diem_do=excluded.target_ma_diem_do, new_sdm=excluded.new_sdm,
                    note=excluded.note, updated_at=excluded.updated_at
                """,
                (
                    r.get("ma_diem_do"), r.get("issue_category"), r.get("status", "resolved"),
                    r.get("resolved_date"), r.get("planned_date"), r.get("action_taken", ""),
                    r.get("target_ma_diem_do"), r.get("new_sdm"), r.get("note", ""),
                    r.get("updated_at", ""),
                ),
            )

    plans = state.get("lv_saved_plans") or {}
    if isinstance(plans, dict):
        for p in plans.values():
            if not isinstance(p, dict) or not p.get("ma_diem_do"):
                continue
            conn.execute(
                """
                INSERT INTO lv_saved_plans (
                    ma_diem_do, scenario_rank, priority_tier, summary_text,
                    scenario_json, status, note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    scenario_rank=excluded.scenario_rank, priority_tier=excluded.priority_tier,
                    summary_text=excluded.summary_text, scenario_json=excluded.scenario_json,
                    status=excluded.status, note=excluded.note, updated_at=excluded.updated_at
                """,
                (
                    p.get("ma_diem_do"), p.get("scenario_rank", 1), p.get("priority_tier", ""),
                    p.get("summary_text", ""), p.get("scenario_json", "{}"),
                    p.get("status", "approved"), p.get("note", ""), p.get("updated_at", ""),
                ),
            )

    cspks = state.get("cspk_tba_actions") or {}
    if isinstance(cspks, dict):
        for c in cspks.values():
            if not isinstance(c, dict) or not c.get("ma_diem_do"):
                continue
            conn.execute(
                """
                INSERT OR REPLACE INTO cspk_tba_actions (
                    ma_diem_do, workflow_status, cap_config, action_note, action_date, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    c.get("ma_diem_do"), c.get("workflow_status", "Chưa xử lý"),
                    c.get("cap_config", ""), c.get("action_note", ""),
                    c.get("action_date", ""), c.get("updated_at", ""),
                ),
            )

    ttht_sess = (state.get("ttht_session") or {}).get("current")
    if isinstance(ttht_sess, dict) and ttht_sess.get("ttht_cookie"):
        sess_ts = ttht_sess.get("updated_at") or datetime.now().isoformat(timespec="seconds")
        for k in ("ttht_cookie", "ttht_user_info"):
            if ttht_sess.get(k):
                conn.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (k, ttht_sess[k], sess_ts),
                )

    topo_ovs = state.get("lv_topology_overrides") or {}
    if isinstance(topo_ovs, dict):
        for ov in topo_ovs.values():
            if not isinstance(ov, dict) or not ov.get("ma_diem_do"):
                continue
            conn.execute(
                """
                INSERT INTO lv_topology_overrides (ma_diem_do, override_json, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    override_json=excluded.override_json, note=excluded.note, updated_at=excluded.updated_at
                """,
                (ov.get("ma_diem_do"), ov.get("override_json", "{}"), ov.get("note", ""), ov.get("updated_at", "")),
            )

    wire_ovs = state.get("lv_span_wire_overrides") or {}
    if isinstance(wire_ovs, dict) and wire_ovs:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lv_span_wire_overrides (
                ma_diem_do TEXT NOT NULL,
                pole_from TEXT NOT NULL,
                pole_to TEXT NOT NULL,
                wire_type TEXT NOT NULL,
                note TEXT DEFAULT '',
                updated_at TEXT DEFAULT '',
                PRIMARY KEY (ma_diem_do, pole_from, pole_to)
            )
            """
        )
        for st_obj in wire_ovs.values():
            if not isinstance(st_obj, dict) or not st_obj.get("ma_diem_do"):
                continue
            code_w = str(st_obj["ma_diem_do"]).strip()
            spans_w = st_obj.get("spans") or []
            if not isinstance(spans_w, list):
                continue
            conn.execute("DELETE FROM lv_span_wire_overrides WHERE ma_diem_do=?", (code_w,))
            for sp in spans_w:
                if not isinstance(sp, dict) or not sp.get("pole_from") or not sp.get("pole_to") or not sp.get("wire_type"):
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO lv_span_wire_overrides
                        (ma_diem_do, pole_from, pole_to, wire_type, note, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code_w,
                        str(sp["pole_from"]).strip(),
                        str(sp["pole_to"]).strip(),
                        str(sp["wire_type"]).strip(),
                        str(sp.get("note") or ""),
                        str(sp.get("updated_at") or ""),
                    ),
                )
    conn.commit()


def fb_get_json(path: str, timeout: float = 8.0) -> Any:
    """Read arbitrary JSON node from Firebase RTDB."""
    if not fb_is_enabled():
        return None
    try:
        req = urllib.request.Request(_fb_url(path), method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def fb_put_json(path: str, data: Any, timeout: float = 8.0) -> bool:
    """Write arbitrary JSON node to Firebase RTDB."""
    if not fb_is_enabled():
        return False
    try:
        req = urllib.request.Request(
            _fb_url(path),
            data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        urllib.request.urlopen(req, timeout=timeout).read()
        return True
    except Exception:
        return False
