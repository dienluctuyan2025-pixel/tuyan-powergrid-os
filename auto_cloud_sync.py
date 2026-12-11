"""Unified VPN-aware Doxa2 (TBA + 0.4kV KH) sync -> GitHub Release -> Vercel refresh pipeline.

Runs via Windows Task Scheduler (every 30 minutes) cleanly under pythonw.exe:
1. Guards stdout/stderr under pythonw.exe to data/auto_sync.log.
2. Uses a single-instance PID/lock file so overlapping runs never corrupt SQLite.
3. Checks real SQLite freshness for BOTH `tba_daily_stats` (Doxa2 TBA) AND
   `lv_doxa_sync_log` (0.4kV customer metering across all 454 TBAs).
4. Whenever VPN (`doxa2.cpc.vn:443`) is reachable and either source is behind
   today (or has pending failures), pulls only what is missing, retries failed
   streams, hydrates Firebase edits, uploads `sieu_web_app.db.gz` to Release
   `v1.0-db`, and calls `/api/cloud/reload-db` (without empty GitHub commits).
5. Always updates Firebase `sync_queue/worker_heartbeat` so the Web UI reflects
   live status cleanly without annoying popups.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

LOG_FILE = BASE_DIR / "data" / "auto_sync.log"
LOCK_FILE = BASE_DIR / "data" / "auto_sync.lock"
STATE_FILE = BASE_DIR / "data" / "cloud_sync_state.json"
REPO = "dienluctuyan2025-pixel/tuyan-powergrid-os"
GH_EXE = r"C:\Program Files\GitHub CLI\gh.exe"
CLOUD_URL = os.getenv("CLOUD_BASE_URL", "https://tuyan-powergrid-os.vercel.app").rstrip("/")

_USING_LOG_STDOUT = False
if sys.stdout is None or sys.stderr is None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        _lf = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _lf
            _USING_LOG_STDOUT = True
        if sys.stderr is None:
            sys.stderr = _lf
    except Exception:
        pass

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except Exception:
    pass


def _log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    if not _USING_LOG_STDOUT:
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def _load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _can_reach_doxa2() -> bool:
    try:
        socket.getaddrinfo("doxa2.cpc.vn", 443)
        with socket.create_connection(("doxa2.cpc.vn", 443), timeout=3.0):
            return True
    except Exception:
        return False


def _acquire_lock() -> bool:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.exists():
        try:
            age_sec = datetime.now().timestamp() - LOCK_FILE.stat().st_mtime
            if age_sec < 1500:  # 25 minutes max active run guard
                return False
        except Exception:
            pass
    LOCK_FILE.write_text(f"{os.getpid()}|{datetime.now().isoformat()}", encoding="utf-8")
    return True


def _release_lock() -> None:
    try:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()
    except Exception:
        pass


def _reload_vercel_db(db_ver: str = "") -> None:
    try:
        pin = os.getenv("ADMIN_PIN", "811912").strip()
        body = {"db_ver": db_ver or str(int(datetime.now().timestamp()))}
        req = urllib.request.Request(
            f"{CLOUD_URL}/api/cloud/reload-db",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Pin": pin},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            resp.read()
    except Exception as exc:
        _log(f"reload-db note: {exc}")


def _is_bridge_listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 18120), timeout=0.4):
            return True
    except Exception:
        return False


def _cloud_get_sync_job() -> dict | None:
    try:
        req = urllib.request.Request(f"{CLOUD_URL}/api/cloud/sync-status", method="GET")
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            job = data.get("job")
            return job if isinstance(job, dict) else None
    except Exception:
        return None


def _cloud_set_sync_job(job: dict) -> None:
    try:
        pin = os.getenv("ADMIN_PIN", "811912").strip()
        req = urllib.request.Request(
            f"{CLOUD_URL}/api/cloud/worker-job",
            data=json.dumps(job, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Pin": pin},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            resp.read()
    except Exception as exc:
        _log(f"worker-job note: {exc}")


def _push_heartbeat(vpn_ok: bool, info: dict, last_error: str = "") -> None:
    payload = {
        "host": socket.gethostname(),
        "online": True,
        "vpn_online": vpn_ok,
        "bridge_up": _is_bridge_listening(),
        "doxa2_last_date": info.get("doxa2_last_date", ""),
        "lv_pole_tbas": info.get("lv_pole_tbas", 0),
        "lv_doxa_tbas": info.get("lv_doxa_tbas", 0),
        "lv_doxa_last_at": info.get("lv_doxa_last_at", ""),
        "last_error": last_error[:200],
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        from app.db.firebase_sync import fb_is_enabled, fb_put_json
        if fb_is_enabled():
            fb_put_json("sync_queue/worker_heartbeat", payload)
            return
    except Exception as exc:
        _log(f"firebase heartbeat note: {exc}")
    try:
        pin = os.getenv("ADMIN_PIN", "811912").strip()
        req = urllib.request.Request(
            f"{CLOUD_URL}/api/cloud/worker-heartbeat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Pin": pin},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            resp.read()
    except Exception as exc:
        _log(f"cloud heartbeat note: {exc}")


def _inspect_freshness() -> dict:
    from app.db.database import get_conn
    from app.services.lv_doxa_loader import CURRENT_LV_SYNC_VER
    today = datetime.now().strftime("%Y-%m-%d")
    info = {
        "doxa2_last_date": "",
        "doxa2_today_count": 0,
        "pending_failures": 0,
        "lv_pole_tbas": 0,
        "lv_doxa_tbas": 0,
        "lv_today_synced": 0,
        "lv_doxa_last_at": "",
        "doxa2_ok": False,
        "lv_ok": False,
    }
    conn = get_conn()
    try:
        # Clean up stale interrupted runs left from sudden kills
        try:
            conn.execute(
                "UPDATE sync_runs SET status='interrupted', finished_at=datetime('now','localtime') "
                "WHERE status='running' AND started_at < datetime('now','localtime','-30 minutes')"
            )
            conn.commit()
        except Exception:
            pass
        r1 = conn.execute("SELECT MAX(stat_date) FROM tba_daily_stats").fetchone()
        info["doxa2_last_date"] = str(r1[0] or "") if r1 else ""
        r1c = conn.execute("SELECT COUNT(*) FROM tba_daily_stats WHERE stat_date = ?", (today,)).fetchone()
        info["doxa2_today_count"] = int(r1c[0] or 0) if r1c else 0
        r2 = conn.execute("SELECT COUNT(*) FROM sync_failures WHERE status='pending'").fetchone()
        info["pending_failures"] = int(r2[0] or 0) if r2 else 0
        r3 = conn.execute("SELECT COUNT(DISTINCT ma_diem_do) FROM ttht_lv_poles").fetchone()
        info["lv_pole_tbas"] = int(r3[0] or 0) if r3 else 0
        r4 = conn.execute("SELECT COUNT(DISTINCT ma_diem_do), MAX(updated_at) FROM lv_customer_loads WHERE is_actual=1").fetchone()
        info["lv_doxa_tbas"] = int(r4[0] or 0) if r4 else 0
        lv_max_load = str(r4[1] or "") if r4 else ""
        r5 = conn.execute(
            """
            SELECT COUNT(DISTINCT p.ma_diem_do), COALESCE(MAX(s.updated_at), '')
            FROM ttht_lv_poles p
            JOIN lv_doxa_sync_log s ON s.ma_diem_do = p.ma_diem_do
            WHERE s.sync_ver >= ? AND s.updated_at LIKE ?
            """,
            (CURRENT_LV_SYNC_VER, f"{today}%"),
        ).fetchone()
        info["lv_today_synced"] = int(r5[0] or 0) if r5 else 0
        info["lv_doxa_last_at"] = str((r5[1] if r5 and r5[1] else lv_max_load) or "")
    finally:
        conn.close()

    info["doxa2_ok"] = bool(info["doxa2_last_date"] >= today and info["pending_failures"] == 0)
    info["lv_ok"] = bool(
        info["lv_pole_tbas"] > 0
        and info["lv_today_synced"] >= info["lv_pole_tbas"]
        and info["lv_doxa_last_at"].startswith(today)
    )
    return info


def main() -> int:
    if not _acquire_lock():
        _log("Previous sync run still active — skipping.")
        return 0

    try:
        from app.db.database import get_conn, init_db
        from app.db.firebase_sync import fb_hydrate_sqlite, fb_is_enabled

        init_db()
        today = datetime.now().strftime("%Y-%m-%d")
        st = _load_state()
        info = _inspect_freshness()
        vpn_ok = _can_reach_doxa2()

        if not vpn_ok:
            _push_heartbeat(False, info, "")
            _log(f"VPN offline — skipping pull (doxa2={info['doxa2_last_date']}, lv={info['lv_doxa_last_at'][:16]})")
            return 0

        changed = False
        err_msgs = []
        pending_job = _cloud_get_sync_job()
        force_doxa = False
        force_lv = False
        if pending_job and pending_job.get("status") == "pending":
            req_mode = str(pending_job.get("mode") or "all").lower()
            force_doxa = req_mode in ("doxa2", "all")
            force_lv = req_mode in ("doxa2", "all", "lv_doxa2")
            pending_job.update({
                "status": "running",
                "worker_host": socket.gethostname(),
                "message": f"Máy {socket.gethostname()} đang thực thi lệnh ({req_mode.upper()})...",
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            _cloud_set_sync_job(pending_job)

        # 1) Doxa2 TBA daily pipeline + afternoon top-up for late meters (<508 stations)
        now_dt = datetime.now()
        last_doxa_topup = str(st.get("last_doxa_topup_date_hour") or "")
        need_afternoon_topup = (
            now_dt.hour >= 13
            and info["doxa2_today_count"] < 508
            and last_doxa_topup != f"{today}_{now_dt.hour // 3}"
        )
        if not info["doxa2_ok"] or need_afternoon_topup or force_doxa:
            try:
                from app.main import _run_pipeline_bg, _run_retry_failures_bg, compute_smart_quick_range
                s_date, e_date = compute_smart_quick_range(max_gap_days=90)
                _log(f"Syncing Doxa2 TBA {s_date} -> {e_date} (today_cnt={info['doxa2_today_count']})...")
                _run_pipeline_bg(s_date, e_date, None, True)
                if _inspect_freshness()["pending_failures"] > 0:
                    try:
                        _run_retry_failures_bg()
                    except Exception:
                        pass
                st["last_doxa_topup_date_hour"] = f"{today}_{now_dt.hour // 3}"
                changed = True
            except Exception as exc:
                err_msgs.append(f"Doxa2 TBA: {exc}")
                _log(f"ERROR Doxa2 TBA: {exc}")

        # 2) Doxa2 0.4kV customer metering batch sync (fill any stations not synced today)
        if not info["lv_ok"] or force_lv:
            try:
                from app.services.lv_doxa_loader import sync_all_lv_doxa2_customers
                _log(f"Syncing 0.4kV customer meters (today_done={info['lv_today_synced']}/{info['lv_pole_tbas']})...")
                lv_res = sync_all_lv_doxa2_customers(
                    madviqly="PC08EE",
                    max_workers=10,
                    only_stale_hours=12.0 if not force_lv else 1.0,
                )
                _log(f"0.4kV sync result: {lv_res}")
                if lv_res.get("synced", 0) > 0:
                    changed = True
                if lv_res.get("failed_count", 0) > 0:
                    err_msgs.append(f"KH 0.4kV loi {lv_res['failed_count']} tram")
            except Exception as exc:
                err_msgs.append(f"KH 0.4kV: {exc}")
                _log(f"ERROR KH 0.4kV: {exc}")

        if pending_job and pending_job.get("status") == "running":
            pending_job.update({
                "status": "done" if not err_msgs else "error",
                "message": "Đã hoàn tất đồng bộ Doxa2 TBA & KH 0.4kV!" if not err_msgs else f"Hoàn tất với cảnh báo: {' | '.join(err_msgs)[:120]}",
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            _cloud_set_sync_job(pending_job)

        # 3) Hydrate Firebase edits & publish DB if changed or not yet published today
        need_publish = changed or st.get("last_published_date") != today
        if need_publish:
            try:
                if fb_is_enabled():
                    conn = get_conn()
                    try:
                        fb_hydrate_sqlite(conn)
                    finally:
                        conn.close()
                try:
                    from app.services.lv_investment_planner import invalidate_lv_investment_cache, screen_all_stations_for_investment
                    invalidate_lv_investment_cache()
                    screen_all_stations_for_investment()
                except Exception as exc_snap:
                    _log(f"investment snapshot note: {exc_snap}")
                from prepare_firebase_db import build_compressed_db
                gz_path = build_compressed_db()
                gh_cmd = GH_EXE if Path(GH_EXE).exists() else "gh"
                subprocess.run(
                    [gh_cmd, "release", "upload", "v1.0-db", str(gz_path), "--clobber", "-R", REPO],
                    check=True,
                    timeout=180,
                )
                db_ver = datetime.now().strftime("%Y%m%d%H%M%S")
                _reload_vercel_db(db_ver)
                st["last_published_date"] = today
                st["last_db_ver"] = db_ver
                _log(f"Published DB v{db_ver} to Release v1.0-db & notified Vercel.")
            except Exception as exc:
                err_msgs.append(f"Cloud upload: {exc}")
                _log(f"ERROR publish: {exc}")
        else:
            _log(f"Data already fresh today (doxa2={info['doxa2_today_count']} TBA, lv={info['lv_today_synced']}/{info['lv_pole_tbas']}). Heartbeat refreshed.")

        info_after = _inspect_freshness()
        last_err = " | ".join(err_msgs)
        _push_heartbeat(True, info_after, last_err)

        st.update({
            "last_synced_date": today if (info_after["doxa2_ok"] and info_after["lv_ok"]) else st.get("last_synced_date", ""),
            "last_status": "ok" if not err_msgs else "partial",
            "last_synced_at": datetime.now().isoformat(timespec="seconds"),
            "doxa2_last_date": info_after["doxa2_last_date"],
            "lv_today_synced": info_after["lv_today_synced"],
            "lv_pole_tbas": info_after["lv_pole_tbas"],
            "pending_failures": info_after["pending_failures"],
            "last_error": last_err,
        })
        _save_state(st)
        return 0 if not err_msgs else 2
    except Exception as exc:
        _log(f"FATAL auto_cloud_sync: {exc}")
        return 3
    finally:
        _release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
