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


def fb_put_record(table: str, key: str, data: Dict[str, Any]) -> bool:
    if not fb_is_enabled():
        return False
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                _fb_url(f"ops_state/{table}/{_safe_key(key)}"),
                data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
            urllib.request.urlopen(req, timeout=8.0).read()
            return True
        except Exception as exc:
            if attempt == 0:
                continue
            print(f"[firebase_sync] fb_put_record({table}/{key}) failed: {exc}")
    return False


def fb_delete_record(table: str, key: str) -> bool:
    if not fb_is_enabled():
        return False
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                _fb_url(f"ops_state/{table}/{_safe_key(key)}"),
                method="DELETE",
            )
            urllib.request.urlopen(req, timeout=8.0).read()
            return True
        except Exception as exc:
            if attempt == 0:
                continue
            print(f"[firebase_sync] fb_delete_record({table}/{key}) failed: {exc}")
    return False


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
    fb_apply_ops_state(conn, state)


def fb_apply_ops_state(conn: Any, state: Dict[str, Any]) -> None:
    """Apply an `ops_state` snapshot dict onto SQLite deterministically."""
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

    from app.services.lv_repair_engine import ensure_repair_tables, refresh_lv_diagnostic_index

    ensure_repair_tables(conn)
    touched_codes: set = set()

    topo_ovs = state.get("lv_topology_overrides")
    if isinstance(topo_ovs, dict):
        fb_codes: set = set()
        for ov in topo_ovs.values():
            if not isinstance(ov, dict) or not ov.get("ma_diem_do"):
                continue
            mc = str(ov.get("ma_diem_do")).strip()
            fb_codes.add(mc)
            conn.execute(
                """
                INSERT INTO lv_topology_overrides (ma_diem_do, override_json, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    override_json=excluded.override_json, note=excluded.note, updated_at=excluded.updated_at
                """,
                (mc, ov.get("override_json", "{}"), ov.get("note", ""), ov.get("updated_at", "")),
            )
            touched_codes.add(mc)
        # Reconcile deleted overrides when Firebase explicitly holds lv_topology_overrides key
        local_codes = {r[0] for r in conn.execute("SELECT ma_diem_do FROM lv_topology_overrides").fetchall()}
        for stale_c in (local_codes - fb_codes):
            conn.execute("DELETE FROM lv_topology_overrides WHERE ma_diem_do=?", (stale_c,))
            touched_codes.add(stale_c)
    elif "lv_topology_overrides" in state or state:
        # Firebase node deleted/emptied cleanly
        stale_all = [r[0] for r in conn.execute("SELECT ma_diem_do FROM lv_topology_overrides").fetchall()]
        if stale_all:
            conn.execute("DELETE FROM lv_topology_overrides")
            touched_codes.update(stale_all)

    wire_ovs = state.get("lv_span_wire_overrides")
    if isinstance(wire_ovs, dict):
        fb_w_codes: set = set()
        for st_obj in wire_ovs.values():
            if not isinstance(st_obj, dict) or not st_obj.get("ma_diem_do"):
                continue
            code_w = str(st_obj["ma_diem_do"]).strip()
            fb_w_codes.add(code_w)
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
            touched_codes.add(code_w)
        local_w_codes = {r[0] for r in conn.execute("SELECT DISTINCT ma_diem_do FROM lv_span_wire_overrides").fetchall()}
        for stale_w in (local_w_codes - fb_w_codes):
            conn.execute("DELETE FROM lv_span_wire_overrides WHERE ma_diem_do=?", (stale_w,))
            touched_codes.add(stale_w)
    elif "lv_span_wire_overrides" in state:
        stale_w_all = [r[0] for r in conn.execute("SELECT DISTINCT ma_diem_do FROM lv_span_wire_overrides").fetchall()]
        if stale_w_all:
            conn.execute("DELETE FROM lv_span_wire_overrides")
            touched_codes.update(stale_w_all)

    revs_map = state.get("lv_topology_revisions")
    if isinstance(revs_map, dict):
        for r_wrap in revs_map.values():
            if not isinstance(r_wrap, dict) or not r_wrap.get("ma_diem_do"):
                continue
            mc_r = str(r_wrap["ma_diem_do"]).strip()
            rlist = r_wrap.get("revisions") or []
            if isinstance(rlist, list) and rlist:
                conn.execute("DELETE FROM lv_topology_revisions WHERE ma_diem_do=?", (mc_r,))
                for rv in rlist:
                    if not isinstance(rv, dict):
                        continue
                    conn.execute(
                        "INSERT INTO lv_topology_revisions (ma_diem_do, version, before_json, after_json, span_before_json, span_after_json, author, note, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            mc_r, int(rv.get("version") or 1),
                            str(rv.get("before_json") or "{}"), str(rv.get("after_json") or "{}"),
                            str(rv.get("span_before_json") or "[]"), str(rv.get("span_after_json") or "[]"),
                            str(rv.get("author") or "admin"), str(rv.get("note") or ""), str(rv.get("created_at") or ""),
                        ),
                    )

    st_maps = state.get("ttht_station_mapping")
    if isinstance(st_maps, dict):
        for sm in st_maps.values():
            if not isinstance(sm, dict) or not sm.get("ttht_ma_tram") or not sm.get("ma_diem_do"):
                continue
            t_m = str(sm["ttht_ma_tram"]).strip()
            m_d = str(sm["ma_diem_do"]).strip()
            conn.execute(
                "INSERT INTO ttht_station_mapping (ttht_ma_tram, ma_diem_do, source, note, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(ttht_ma_tram) DO UPDATE SET ma_diem_do=excluded.ma_diem_do, source=excluded.source, note=excluded.note, updated_at=excluded.updated_at",
                (t_m, m_d, str(sm.get("source") or "manual"), str(sm.get("note") or ""), str(sm.get("updated_at") or "")),
            )
            conn.execute("UPDATE ttht_all_substations SET matched_ma_diem_do=? WHERE ttht_ma_tram=?", (m_d, t_m))
            sub_r = conn.execute("SELECT * FROM ttht_all_substations WHERE ttht_ma_tram=?", (t_m,)).fetchone()
            if sub_r:
                conn.execute(
                    "INSERT INTO ttht_tba_gis (ma_diem_do, ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen, so_cot, lat, lon, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(ma_diem_do) DO UPDATE SET ttht_ma_tram=excluded.ttht_ma_tram, ttht_ten_tram=excluded.ttht_ten_tram, tram_type=excluded.tram_type, xuattuyen=excluded.xuattuyen, so_cot=excluded.so_cot, lat=excluded.lat, lon=excluded.lon, updated_at=excluded.updated_at",
                    (m_d, t_m, sub_r["ttht_ten_tram"], sub_r["tram_type"], sub_r["xuattuyen"], sub_r["so_cot"], sub_r["lat"], sub_r["lon"], str(sm.get("updated_at") or "")),
                )
            touched_codes.add(m_d)

    conn.commit()
    for tc in sorted(touched_codes):
        try:
            refresh_lv_diagnostic_index(conn, tc, commit=False)
        except Exception:
            pass
    if touched_codes:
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
