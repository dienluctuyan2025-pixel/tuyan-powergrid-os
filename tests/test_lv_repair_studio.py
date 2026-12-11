"""Tests for 0.4kV Visual Repair Studio v4.9: Engine v2, Hard Guards, Preview/Commit/Rollback & Zero-Regression."""

import asyncio
import json
import os
import sqlite3
import sys

import pytest
from starlette.requests import Request

ROOT = os.path.dirname(os.path.dirname(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.db.database import get_conn
from app.db.firebase_sync import fb_apply_ops_state, fb_hydrate_sqlite
from app.main import (
    LvRepairCommitRequest,
    LvRepairRollbackRequest,
    LvTopologyPreviewRequest,
    api_lv_repair_commit,
    api_lv_repair_queue,
    api_lv_repair_rollback,
    api_lv_topology_preview,
    app,
    public_readonly_guard,
)
from app.services.lv_repair_engine import (
    commit_lv_repair,
    ensure_repair_tables,
    get_lv_repair_queue,
    preview_lv_repair,
    reconcile_overrides_with_ttht,
    rollback_lv_repair,
)
from app.services.lv_transfer import _build_lv_tree_and_bfs, CONDUCTOR_SPECS


def _make_sample_grid():
    poles = [
        {"so_cot": "T100", "feeder": "TBA_TU", "lat": 13.3000, "lon": 109.2000, "lk_next": "A1$B1", "lk_prev": "", "lk_type": "SPUBLIC"},
        {"so_cot": "A1", "feeder": "A", "lat": 13.3003, "lon": 109.2000, "lk_next": "A2", "lk_prev": "T100", "lk_type": "P"},
        {"so_cot": "A2", "feeder": "A", "lat": 13.3006, "lon": 109.2000, "lk_next": "", "lk_prev": "A1", "lk_type": "P"},
        {"so_cot": "B1", "feeder": "B", "lat": 13.3000, "lon": 109.2003, "lk_next": "B2", "lk_prev": "T100", "lk_type": "P"},
        {"so_cot": "B2", "feeder": "B", "lat": 13.3000, "lon": 109.2006, "lk_next": "", "lk_prev": "B1", "lk_type": "P"},
        # Isolated pole C4 overlapping GPS with B2 (0.0m)
        {"so_cot": "C4", "feeder": "C", "lat": 13.3000, "lon": 109.2006, "lk_next": "", "lk_prev": "", "lk_type": "P"},
    ]
    loads = {
        "A2": {"so_cot": "A2", "cust_1p": 4, "cust_3p": 0, "cust_sxkd": 0, "load_weight": 4.0},
        "B2": {"so_cot": "B2", "cust_1p": 4, "cust_3p": 0, "cust_sxkd": 0, "load_weight": 4.0},
        "C4": {"so_cot": "C4", "cust_1p": 2, "cust_3p": 0, "cust_sxkd": 0, "load_weight": 2.0},
    }
    return poles, loads


def test_engine_v2_edge_surgery_and_open_switches():
    poles, loads = _make_sample_grid()
    # Connect isolated C4 -> B2 and mark open switch A2 <-> B2
    ov = {
        "connect_edges": [["B2", "C4"]],
        "open_switches": [["A2", "B2"]],
        "pole_feeders": {"C4": "B"},
    }
    res = _build_lv_tree_and_bfs(
        poles, loads, 50.0, 13.3000, 109.2000,
        CONDUCTOR_SPECS["ABC70"], branch_spec=CONDUCTOR_SPECS["ABC50"],
        extra_topo_override=ov,
    )
    assert res["island_poles"] == []
    assert res["disconnected_kva"] == 0.0
    no_edges = [e for e in res["edges"] if e.get("is_open_switch")]
    assert len(no_edges) == 1
    assert {no_edges[0]["from"], no_edges[0]["to"]} == {"A2", "B2"}
    assert not any(a["code"] == "FAKE_TIE_LOOP" for a in res["topology_anomalies"])


def test_real_station_previews_no_db_mutation():
    # 1. An Nghiep Bac 6: Uncross crossing B8-B9 x B10-B11
    pv_cross = preview_lv_repair(
        ma_diem_do="PC08EE000305001",
        topo_override={
            "remove_edges": [["B8", "B9"], ["B10", "B11"]],
            "connect_edges": [["B8", "B10"], ["B9", "B11"]],
        },
    )
    assert any(it["code"] == "WIRE_CROSSING" for it in preview_lv_repair(ma_diem_do="PC08EE000305001")["diagnostic_items"])
    # Check Tan An 1: mark B1 <-> CA1 as open switch NO
    pv_tan_an_before = preview_lv_repair(ma_diem_do="PC08EE000337001")
    assert any(it["code"] == "FAKE_TIE_LOOP" for it in pv_tan_an_before["diagnostic_items"])
    pv_tan_an_after = preview_lv_repair(
        ma_diem_do="PC08EE000337001",
        topo_override={"open_switches": [["B1", "CA1"]]},
    )
    assert pv_tan_an_after["ok"] is True
    assert not any(it["code"] == "FAKE_TIE_LOOP" for it in pv_tan_an_after["diagnostic_items"])

    # 2. Tan Long 4: auto-resolved from verified 0.4kV SPUBLIC pole (T649), zero GPS_CLUSTER_OFFSET & zero VDROP mismatch
    pv_tl4 = preview_lv_repair(ma_diem_do="PC08EET000039001")
    assert not any(it["code"] in ("GPS_CLUSTER_OFFSET", "GPS_OUTLIER_POLE", "VDROP_OBS_MISMATCH") for it in pv_tl4["diagnostic_items"])
    assert pv_tl4["metrics_after"]["vdrop_max_pct"] < 4.5
    pm = pv_tl4["tree"]["pole_map"]
    a1 = pm["A1"]
    pv_tl4_ov = preview_lv_repair(
        ma_diem_do="PC08EET000039001",
        topo_override={"tba_coords": {"lat": a1["lat"], "lon": a1["lon"]}},
    )
    assert pv_tl4_ov["ok"] is True
    assert not any(it["code"] in ("GPS_CLUSTER_OFFSET", "GPS_OUTLIER_POLE") for it in pv_tl4_ov["diagnostic_items"])

    # 3. Phu Quy 4: Both DISCONNECTED_POLES (singleton C4) & OVERLAP_POLES (B6 / C4) detected + connect_edge rescue clears island
    pv_pq4 = preview_lv_repair(ma_diem_do="PC08EE000299001")
    assert any(it["code"] == "DISCONNECTED_POLES" and "C4" in it["focus_nodes"] for it in pv_pq4["diagnostic_items"])
    assert any(it["code"] == "OVERLAP_POLES" and "B6" in it["focus_nodes"] and "C4" in it["focus_nodes"] for it in pv_pq4["diagnostic_items"])
    pv_pq4_fixed = preview_lv_repair(
        ma_diem_do="PC08EE000299001",
        topo_override={"connect_edges": [["C4", "C3"]] if "C3" in pv_pq4["tree"]["pole_map"] else [["C4", "B6"]]},
    )
    assert pv_pq4_fixed["metrics_after"]["island_poles_cnt"] == 0

    # 4. Ha Yen 2: VDROP_OBS_MISMATCH detected & riser span wire override works cleanly
    pv_hy2 = preview_lv_repair(ma_diem_do="PC08EE000300001")
    assert any(it["code"] == "VDROP_OBS_MISMATCH" for it in pv_hy2["diagnostic_items"])
    pv_hy2_sw = preview_lv_repair(
        ma_diem_do="PC08EE000300001",
        span_wire_overrides=[{"pole_from": "A6", "pole_to": "A7", "wire_type": "ABC50"}],
    )
    assert pv_hy2_sw["ok"] is True

    # 5. Dien luc Tuy An: unmatched customers exposed in detail
    pv_dl = preview_lv_repair(ma_diem_do="PC08EE000451001")
    assert len(pv_dl["unmatched_customers"]) == 11
    assert any(it["code"] == "UNMATCHED_CUSTOMER_POLES" for it in pv_dl["diagnostic_items"])


def test_hard_guards_and_guest_readonly_api(monkeypatch):
    # Blank ma_diem_do guard
    pv_blank = preview_lv_repair(ma_diem_do="")
    assert pv_blank["ok"] is False

    # Loop guard on Phu Quy 4 (connecting two already connected poles A2 <-> A4)
    pv_loop = preview_lv_repair(
        ma_diem_do="PC08EE000299001",
        topo_override={"connect_edges": [["A2", "A4"]]},
    )
    assert pv_loop["ok"] is False
    assert len(pv_loop["guards"]["loop_blocked"]) == 1

    # Naming guard ($) & Load preservation guard (deleting C4 which has 1.33 kVA)
    pv_bad_pole = preview_lv_repair(
        ma_diem_do="PC08EE000299001",
        topo_override={"added_poles": [{"so_cot": "A1$BAD", "feeder": "A"}], "deleted_poles": ["C4"]},
    )
    assert pv_bad_pole["ok"] is False
    assert len(pv_bad_pole["guards"]["errors"]) >= 2

    # FastAPI Readonly Guard + route verification without requiring httpx
    route_paths = {getattr(r, "path", "") for r in app.routes}
    assert {
        "/api/capacity/lv-repair-queue",
        "/api/capacity/lv-repair-revisions/{ma_diem_do}",
        "/api/capacity/lv-topology-preview",
        "/api/capacity/lv-repair-commit",
        "/api/capacity/lv-repair-rollback",
        "/api/capacity/lv-repair-resync-fb/{ma_diem_do}",
        "/api/capacity/ttht-substations",
    }.issubset(route_paths)

    monkeypatch.setenv("VERCEL", "1")

    def _mock_req(method: str, path: str):
        scope = {"type": "http", "method": method, "path": path, "headers": []}
        return Request(scope)

    async def _pass_next(req):
        from starlette.responses import JSONResponse
        return JSONResponse({"passed": True})

    r_prev = asyncio.run(public_readonly_guard(_mock_req("POST", "/api/capacity/lv-topology-preview"), _pass_next))
    assert r_prev.status_code == 200
    r_docx = asyncio.run(public_readonly_guard(_mock_req("POST", "/api/capacity/lv-export-docx"), _pass_next))
    assert r_docx.status_code == 200
    r_comm = asyncio.run(public_readonly_guard(_mock_req("POST", "/api/capacity/lv-repair-commit"), _pass_next))
    assert r_comm.status_code == 403
    r_rb = asyncio.run(public_readonly_guard(_mock_req("POST", "/api/capacity/lv-repair-rollback"), _pass_next))
    assert r_rb.status_code == 403
    r_fb = asyncio.run(public_readonly_guard(_mock_req("POST", "/api/capacity/lv-repair-resync-fb/PC08EE000299001"), _pass_next))
    assert r_fb.status_code == 403

    from fastapi.encoders import jsonable_encoder
    res_prev_api = api_lv_topology_preview(LvTopologyPreviewRequest(ma_diem_do="PC08EE000299001"))
    assert jsonable_encoder(res_prev_api)["ma_diem_do"] == "PC08EE000299001"
    assert res_prev_api["station"]["ma_diem_do"] == "PC08EE000299001"
    assert len(res_prev_api["overlap_clusters"]) >= 1
    assert isinstance(res_prev_api["customers_by_pole"], dict)
    res_q = api_lv_repair_queue(filter="vdrop_green_trap")
    assert res_q["counts"]["total"] >= 380


def test_atomic_commit_conflict_rollback_and_reconcile(tmp_path, monkeypatch):
    # Test commit + 409 conflict + rollback + Firebase hydrate + transfer propagation on a temporary DB copy
    from pathlib import Path
    from app.core.config import settings
    from app.services.lv_transfer import analyze_lv_transfer

    monkeypatch.setenv("FIREBASE_SYNC_ENABLED", "0")
    db_src = os.path.join(ROOT, "data", "sieu_web_app.db")
    db_tmp = tmp_path / "test_repair.db"
    src_c = sqlite3.connect(db_src)
    dst_c = sqlite3.connect(str(db_tmp))
    src_c.backup(dst_c)
    src_c.close()
    dst_c.close()

    old_db = settings.DB_PATH
    settings.DB_PATH = Path(db_tmp)
    try:
        # Clean state for PC08EE000337001 (Tan An 1)
        st_code = "PC08EE000337001"
        c_init = get_conn()
        try:
            ensure_repair_tables(c_init)
            c_init.execute("DELETE FROM lv_topology_overrides WHERE ma_diem_do=?", (st_code,))
            c_init.execute("DELETE FROM lv_span_wire_overrides WHERE ma_diem_do=?", (st_code,))
            c_init.commit()
        finally:
            c_init.close()

        # Commit v1
        sc1, res1 = commit_lv_repair(
            ma_diem_do=st_code,
            expected_version=0,
            topo_override={"open_switches": [["B1", "CA1"]]},
            span_wire_overrides=[{"pole_from": "B1", "pole_to": "B2", "wire_type": "ABC95"}],
            note="Test NO + wire",
        )
        assert sc1 == 200 and res1["version"] == 1
        rev1 = res1["revision_id"]
        assert len(res1["ttht_action_checklist"]) == 2

        # Stale expected_version=0 must return 409 Conflict
        sc_409, res_409 = commit_lv_repair(
            ma_diem_do=st_code,
            expected_version=0,
            topo_override={},
        )
        assert sc_409 == 409

        # Reconcile when TTHT adds a previously missing pole (simulate added_poles auto-retire)
        sc2, _ = commit_lv_repair(
            ma_diem_do=st_code,
            expected_version=1,
            topo_override={
                "open_switches": [["B1", "CA1"]],
                "added_poles": [{"so_cot": "B99_TEST", "feeder": "B", "connect_to": "B1", "lat": 13.30, "lon": 109.20}],
            },
        )
        assert sc2 == 200
        c_rec = get_conn()
        try:
            c_rec.execute(
                "INSERT INTO ttht_lv_poles (ma_diem_do, so_cot, lk_next, lk_prev, lk_type, feeder, lat, lon, updated_at) "
                "VALUES (?, 'B99_TEST', 'B1', 'B1', 'P', 'B', 13.30, 109.20, '2026-12-06')",
                (st_code,),
            )
            rec_out = reconcile_overrides_with_ttht(c_rec, st_code)
            assert "added_pole:B99_TEST" in (rec_out.get("retired_items") or [])
            c_rec.commit()
        finally:
            c_rec.close()

        # Rollback back before rev1
        sc_rb, res_rb = rollback_lv_repair(st_code, rev1)
        assert sc_rb == 200
        c_chk = get_conn()
        try:
            ov_after = c_chk.execute("SELECT * FROM lv_topology_overrides WHERE ma_diem_do=?", (st_code,)).fetchone()
            assert ov_after is None

            # Verify Firebase empty `{}` delete reconciliation + ttht_station_mapping replay
            c_chk.execute(
                "INSERT INTO lv_topology_overrides (ma_diem_do, override_json, note, updated_at) VALUES (?, '{\"version\": 1, \"open_switches\": [[\"B1\", \"CA1\"]]}', 'stale', '2026-12-06')",
                (st_code,),
            )
            c_chk.execute(
                "INSERT INTO lv_span_wire_overrides (ma_diem_do, pole_from, pole_to, wire_type, note, updated_at) VALUES (?, 'B1', 'B2', 'ABC95', 'stale', '2026-12-06')",
                (st_code,),
            )
            c_chk.commit()
            fb_apply_ops_state(c_chk, {
                "lv_topology_overrides": {},
                "lv_span_wire_overrides": {},
                "ttht_station_mapping": {
                    "T_FAKE_99": {
                        "ttht_ma_tram": "T_FAKE_99",
                        "ma_diem_do": st_code,
                        "source": "firebase_replay",
                        "note": "Test replay",
                        "updated_at": "2026-12-06",
                    }
                },
            })
            assert c_chk.execute("SELECT * FROM lv_topology_overrides WHERE ma_diem_do=?", (st_code,)).fetchone() is None
            assert c_chk.execute("SELECT * FROM lv_span_wire_overrides WHERE ma_diem_do=?", (st_code,)).fetchone() is None
            assert c_chk.execute("SELECT ma_diem_do FROM ttht_station_mapping WHERE ttht_ma_tram='T_FAKE_99'").fetchone()[0] == st_code
        finally:
            c_chk.close()

        # Verify extra_topo_overrides_by_station propagates cleanly through analyze_lv_transfer
        plan_ov = analyze_lv_transfer(
            ma_diem_do=st_code,
            extra_topo_overrides_by_station={st_code: {"open_switches": [["B1", "CA1"]]}},
        )
        assert not any(it["code"] == "FAKE_TIE_LOOP" for it in (plan_ov["station"].get("diagnostic_items") or []))

        # Verify unmatched_customers is populated cleanly on Dien luc Tuy An
        plan_dl = analyze_lv_transfer(ma_diem_do="PC08EE000451001")
        assert len(plan_dl.get("unmatched_customers") or []) == 11
    finally:
        settings.DB_PATH = old_db


def test_ch3_investment_delta_and_remote_db_retry(tmp_path, monkeypatch):
    import gzip
    import io
    import urllib.error
    import urllib.request
    from pathlib import Path
    from app.core.config import settings
    from app.db import database as db_mod
    from app.services.lv_investment_planner import (
        evaluate_tba_investment,
        invalidate_lv_investment_cache,
        screen_all_stations_for_investment,
    )
    from app.services.dtxd_2028_exporter import DEFAULT_DTXD_V17_PATH, export_dtxd_2028_workbook

    # 1. Verify _ensure_remote_db_downloaded retries transient HTTP 404 (e.g. gh release --clobber gap)
    raw_db = sqlite3.connect(":memory:")
    raw_db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    raw_db.close()
    empty_gz = gzip.compress(b"SQLite format 3\x00" + b"\x00" * 100)
    attempts = {"n": 0}

    class _FakeResp:
        def __init__(self, data: bytes):
            self._data = data
            self.headers = {"ETag": "e1", "Last-Modified": "now", "Content-Length": str(len(data))}
        def read(self) -> bytes:
            return self._data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=60.0):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
        return _FakeResp(empty_gz)

    dl_db = tmp_path / "dl_test.db"
    old_db = settings.DB_PATH
    monkeypatch.setattr(settings, "DB_PATH", dl_db)
    monkeypatch.setenv("REMOTE_DB_URL", "https://example.invalid/sieu_web_app.db.gz")
    monkeypatch.setattr(db_mod, "_LAST_REMOTE_CHK_TS", 0.0)
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(db_mod.time, "sleep", lambda _s: None)
    assert db_mod._ensure_remote_db_downloaded(force=True) is True
    assert attempts["n"] == 2 and dl_db.exists()

    # 2. Chặng 3: Delta recompute in screen_all_stations_for_investment + DTXD exporter test on tmp DB copy
    monkeypatch.setenv("REMOTE_DB_URL", "")
    monkeypatch.setenv("FIREBASE_SYNC_ENABLED", "0")
    db_src = os.path.join(ROOT, "data", "sieu_web_app.db")
    db_tmp = tmp_path / "ch3_test.db"
    src_c = sqlite3.connect(db_src)
    dst_c = sqlite3.connect(str(db_tmp))
    src_c.backup(dst_c)
    src_c.close()
    dst_c.close()

    monkeypatch.setattr(settings, "DB_PATH", Path(db_tmp))
    try:
        invalidate_lv_investment_cache()
        c_t = get_conn()
        try:
            ensure_repair_tables(c_t)
            a1_r = c_t.execute("SELECT lat, lon FROM ttht_lv_poles WHERE ma_diem_do='PC08EET000039001' AND so_cot='A1'").fetchone()
        finally:
            c_t.close()

        sc_res, _ = commit_lv_repair(
            ma_diem_do="PC08EET000039001",
            expected_version=0,
            topo_override={"tba_coords": {"lat": float(a1_r["lat"]), "lon": float(a1_r["lon"])}},
            note="Test Ch3 delta screen",
        )
        assert sc_res == 200
        scr = screen_all_stations_for_investment()
        tl4 = next(s for s in scr["stations"] if s["ma_diem_do"] == "PC08EET000039001")
        assert tl4["max_radius_m"] < 1500.0
        assert tl4["max_vdrop_pct"] < 5.0

        ev_tl4 = evaluate_tba_investment("PC08EET000039001")
        assert ev_tl4["station"]["ma_diem_do"] == "PC08EET000039001"

        if os.path.exists(DEFAULT_DTXD_V17_PATH):
            out_xlsx = tmp_path / "DTXD_v21_test.xlsx"
            exp_res = export_dtxd_2028_workbook(src_path=DEFAULT_DTXD_V17_PATH, out_path=str(out_xlsx))
            assert exp_res["status"] == "ok" and os.path.exists(out_xlsx)
            assert exp_res["filled_counts"]["matched_hm"] >= 10
    finally:
        settings.DB_PATH = old_db
        invalidate_lv_investment_cache()


def test_grid_wide_invariants_454_stations():
    """Lock cross-module invariants so 0.4kV GPS, Doxa2 vdrop filtering, and ĐTXD snapshot never regress."""
    from collections import defaultdict
    from app.services.lv_transfer import haversine_km, resolve_station_04kv_gps
    from app.services.lv_investment_planner import _compute_inv_db_rev, screen_all_stations_for_investment
    from app.services.lv_repair_engine import get_lv_repair_queue, preview_lv_repair

    conn = get_conn()
    try:
        poles_by_st = defaultdict(list)
        for pr in conn.execute("SELECT ma_diem_do, so_cot, feeder, lk_type, lat, lon FROM ttht_lv_poles").fetchall():
            poles_by_st[str(pr["ma_diem_do"] or "")].append(dict(pr))
        for gr in conn.execute("SELECT ma_diem_do, lat, lon FROM ttht_tba_gis WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall():
            code = str(gr["ma_diem_do"] or "")
            p_list = poles_by_st.get(code)
            if not p_list:
                continue
            r_lat, r_lon = resolve_station_04kv_gps(p_list, gr["lat"], gr["lon"])
            if r_lat is not None and r_lon is not None:
                assert haversine_km(float(gr["lat"]), float(gr["lon"]), float(r_lat), float(r_lon)) * 1000.0 < 5.0, (
                    f"ttht_tba_gis drifted from 0.4kV root on {code}"
                )
        q = get_lv_repair_queue("all")
        assert q["counts"]["gps_outlier"] <= 1
        from app.services.lv_investment_planner import _topo_rev_prefix
        snap_p = os.path.join(ROOT, "app", "data_static", "lv_investment_screen_snapshot.json")
        assert os.path.exists(snap_p)
        snap = json.load(open(snap_p, encoding="utf-8"))
        cur_rev = _compute_inv_db_rev(conn)
        assert _topo_rev_prefix(snap.get("db_rev")) == _topo_rev_prefix(cur_rev)
        db_snap_row = conn.execute("SELECT value_json FROM app_settings WHERE key='lv_investment_screen_snapshot'").fetchone()
        if db_snap_row and db_snap_row[0]:
            db_snap = json.loads(db_snap_row[0])
            assert db_snap.get("db_rev") == cur_rev
    finally:
        conn.close()

    # No fake spike / >=10V cross-phase phantom VDROP downgrades on known stations
    for code in ("PC08EE000315001", "PC08EE000323001", "PC08EE0515287001", "PC08EE0515313001", "PC08EE000390001"):
        pv = preview_lv_repair(ma_diem_do=code)
        assert not any(d["code"] == "VDROP_OBS_MISMATCH" for d in pv["diagnostic_items"]), (
            f"Unexpected phantom VDROP_OBS_MISMATCH on {code}: {pv['diagnostic_items']}"
        )

    scr = screen_all_stations_for_investment()
    by_code = {s["ma_diem_do"]: s for s in scr["stations"]}
    assert by_code["PC08EET000039001"]["max_vdrop_pct"] < 5.0
    assert by_code["PC08EET000039001"]["max_radius_m"] < 600.0
    assert by_code["PC08EET000039001"]["recommended_action"] == "Bình thường"
    assert by_code["PC08EET000108001"]["max_vdrop_pct"] < 7.0

